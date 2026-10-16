"""Lossless interactive rendering, raw frames and short workspace read locks."""
import io
import json
import os
import threading

import numpy as np
import pytest
from PIL import Image

from pickasso import processing as p
from test_processing import MemoryWorkspace, decode
from test_server import host


@pytest.mark.parametrize("shape", [(1, 1), (7, 13), (512, 1024)])
def test_fast_png_round_trips_every_pixel_and_passes_crc_verification(shape):
    pixels = np.random.default_rng(90).integers(0, 256, shape, dtype=np.uint8)
    encoded = p._grayscale_png(pixels)
    with Image.open(io.BytesIO(encoded)) as image:
        assert image.format == "PNG" and image.mode == "L"
        image.verify()
    np.testing.assert_array_equal(decode(encoded), pixels)


@pytest.mark.parametrize("axis", ["x", "y", "z"])
@pytest.mark.parametrize("average", [1, 3])
def test_display_mapping_retains_float64_precision_and_percentile_semantics(axis, average):
    source = np.random.default_rng(2).normal(1e8, 0.15, (5, 7, 9))
    source[1, 1, 1] = np.nan
    source[2, 1, 1] = np.inf
    workspace = MemoryWorkspace(source)
    dimension = p.AXES[axis]
    slab = np.take(source, range(2 - (average - 1) // 2, 2 + average // 2 + 1), axis=dimension)
    valid = np.isfinite(slab)
    counts = valid.sum(axis=dimension)
    means = np.divide(np.where(valid, slab, 0).sum(axis=dimension), counts,
                      out=np.zeros(counts.shape), where=counts > 0)
    for explicit in (False, True):
        params = {"axis": axis, "index": 2, "average": average, "gamma": 1.7, "invert": True,
                  "p_low": 13, "p_high": 87}
        low, high = np.percentile(means[counts > 0], [13, 87])
        if explicit:
            low, high = 1e8 - .11, 1e8 + .14
            params.update(low=low, high=high)
        expected = 1 - np.clip((means - low) / (high - low), 0, 1) ** (1 / 1.7)
        expected[counts == 0] = 0
        np.testing.assert_array_equal(decode(p.image(workspace, "fixture", params)),
                                      np.rint(expected * 255).astype(np.uint8))
    np.testing.assert_array_equal(workspace.source, source)


def _while_another_thread_owns_lock(lock):
    acquired = threading.Event()
    def reader():
        with lock:
            acquired.set()
    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    assert acquired.wait(2), "Rendering held the workspace lock during expensive work"
    thread.join()


def test_png_encoding_and_histogram_quantiles_do_not_hold_workspace_lock(monkeypatch):
    workspace = MemoryWorkspace()
    encode = p._grayscale_png
    percentile = np.percentile
    def unlocked_encode(pixels):
        _while_another_thread_owns_lock(workspace.lock)
        return encode(pixels)
    def unlocked_percentile(*args, **kwargs):
        _while_another_thread_owns_lock(workspace.lock)
        return percentile(*args, **kwargs)
    monkeypatch.setattr(p, "_grayscale_png", unlocked_encode)
    monkeypatch.setattr(np, "percentile", unlocked_percentile)
    p.image(workspace, "fixture", {"p_low": 2, "p_high": 98})
    p.histogram(workspace, "fixture", {})
    p.source_frame(workspace, "fixture", {})


@pytest.mark.parametrize("dtype", [np.float32, np.float64, ">f8", np.int16, np.uint8, np.uint64])
def test_raw_frame_preserves_dtype_precision_axes_and_finite_percentiles(dtype):
    source = np.arange(3 * 4 * 5).reshape(3, 4, 5).astype(dtype)
    if source.dtype.kind == "f":
        source += .16071339416504
        source[1, 1, 1] = np.nan
        source[1, 2, 1] = np.inf
    elif source.dtype == np.uint64:
        source += np.uint64(2**60)
    workspace = MemoryWorkspace(source)
    for axis in ("x", "y", "z"):
        encoded, info = p.source_frame(workspace, "fixture", {"axis": axis, "index": 1})
        actual = np.frombuffer(encoded, dtype=info["dtype"]).reshape(info["shape"])
        expected = p.plane(source, axis, 1)
        np.testing.assert_array_equal(actual, expected)
        assert actual.dtype.kind == expected.dtype.kind and actual.dtype.itemsize == expected.dtype.itemsize
        finite = expected[np.isfinite(expected)].astype(np.float64)
        np.testing.assert_array_equal([info["p2"], info["p98"]], np.percentile(finite, [2, 98]))
        assert info["samples"] == finite.size and info["stride"] == 1


def test_raw_frame_http_contract_and_read_only_behavior(host):
    request, workspace = host
    source = (np.arange(3 * 4 * 5, dtype=np.float64).reshape(3, 4, 5) + .16071339416504)
    stream = io.BytesIO()
    np.save(stream, source)
    status, project, _ = request("/api/upload?name=precise.npy", raw=stream.getvalue())
    assert status == 200
    identity = project["id"]
    status, content, headers = request(f"/api/projects/{identity}/frame?axis=y&index=2")
    assert status == 200 and headers["Content-Type"] == "application/octet-stream"
    metadata = json.loads(headers["X-Pickasso-Frame"])
    assert metadata["shape"] == [3, 5] and metadata["dtype"] == "<f8"
    np.testing.assert_array_equal(np.frombuffer(content, dtype=metadata["dtype"]).reshape(metadata["shape"]),
                                  source[:, 2, :])
    for query in ("axis=z&index=-1", "axis=no", "max_size=0"):
        assert request(f"/api/projects/{identity}/frame?{query}")[0] == 400
    assert workspace.project(identity)["revision"] == project["revision"]
    assert not workspace.mask(identity).any()
    np.testing.assert_array_equal(workspace.volume(identity), source)


def test_raw_frame_sampling_and_nonfinite_plane():
    workspace = MemoryWorkspace(np.array([[[np.nan, np.inf, -np.inf], [np.nan, np.nan, np.nan]]]))
    encoded, metadata = p.source_frame(workspace, "fixture", {"max_size": 2})
    assert metadata["stride"] == 2 and metadata["shape"] == [1, 2]
    assert metadata["samples"] == 0 and (metadata["p2"], metadata["p98"]) == (0, 1)
    np.testing.assert_array_equal(np.frombuffer(encoded, dtype=metadata["dtype"]).reshape(metadata["shape"]),
                                  workspace.source[0, ::2, ::2])


@pytest.mark.skipif(os.environ.get("PICKASSO_BROWSER_TESTS") != "1", reason="Opt-in Chromium scrolling race test")
def test_three_dimensional_return_to_cached_contrast_cancels_obsolete_texture(tmp_path):
    from http.server import ThreadingHTTPServer
    from playwright.sync_api import sync_playwright
    from pickasso.server import make_handler
    from pickasso.workspace import Workspace

    workspace = Workspace(tmp_path / "workspace")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, token="scroll-test"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--enable-unsafe-swiftshader"])
            page = browser.new_page()
            page.route("**/viewer-test", lambda route: route.fulfill(content_type="text/html", body='''
              <script type="importmap">{"imports":{"three":"/vendor/three.module.js"}}</script>
              <div id="viewer" style="position:relative;width:400px;height:320px"></div>'''))
            page.goto(f"http://127.0.0.1:{server.server_port}/viewer-test")
            result = page.evaluate('''async () => {
              const {Volume3D}=await import('/viewer3d.js');
              const canvas=document.createElement('canvas');canvas.width=7;canvas.height=5;
              const ctx=canvas.getContext('2d');ctx.fillStyle='#aabbcc';ctx.fillRect(0,0,7,5);
              const blob=await new Promise(resolve=>canvas.toBlob(resolve));
              const realFetch=window.fetch;let release,countA=0,countB=0;
              window.fetch=(url,options)=>{
                if(String(url).startsWith('/slice-a')){countA++;return Promise.resolve(new Response(blob));}
                if(String(url).startsWith('/slice-b')){countB++;return new Promise(resolve=>release=()=>resolve(new Response(blob)));}
                return realFetch(url,options);
              };
              const viewer=new Volume3D(document.querySelector('#viewer'));
              try{
                await viewer.load({id:'fixture',shape:[3,5,7],voxel_size:[1,1,1],origin:[0,0,0],slices:{z:1},labels:[],picks:[]},
                                  {bounds:[7,5,3],meshes:[]},{z:'/slice-a?revision=0'});
                const original=viewer._planes.z.material.map;
                const pending=viewer.updateSlices({z:1},{z:'/slice-b?gamma=2'});
                const controller=viewer._sliceRequests.z;
                await viewer.updateSlices({z:1},{z:'/slice-b?gamma=2'});
                await viewer.updateSlices({z:1},{z:'/slice-a?revision=7'});
                const aborted=controller.signal.aborted;
                release();await pending;
                return {aborted,countA,countB,sameTexture:viewer._planes.z.material.map===original,
                        sourceKey:viewer._planes.z.userData.sourceKey,pending:Object.keys(viewer._sliceRequests).length};
              }finally{viewer.dispose();window.fetch=realFetch;}
            }''')
            assert result == {"aborted": True, "countA": 1, "countB": 1, "sameTexture": True,
                              "sourceKey": "/slice-a", "pending": 0}
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        workspace.close()
        thread.join()
