"""Native Windows raw-frame and lossless-render checks in a disposable workspace."""
import http.client
import io
import json
from pathlib import Path
import platform
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import numpy as np
from PIL import Image
from pickasso import processing
from pickasso.server import make_handler
from pickasso.workspace import Workspace


def main():
    assert platform.system() == "Windows"
    report = {"platform": platform.platform(), "python": sys.version,
              "fixture": "Synthetic temporary native Windows workspace; live projects not accessed", "checks": []}
    with tempfile.TemporaryDirectory(prefix="pickasso-scroll-native-") as temporary:
        workspace = Workspace(Path(temporary) / "workspace")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, token="scroll-native"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def request(path):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                return response.status, response.read(), dict(response.getheaders())
            finally:
                connection.close()
        try:
            for dtype in (np.float32, np.float64, ">f8", np.int16, np.uint8, np.uint64):
                data = np.arange(5 * 7 * 9).reshape(5, 7, 9).astype(dtype)
                if data.dtype.kind == "f":
                    data += .16071339416504
                    data[2, 2, 2] = np.nan
                elif data.dtype == np.uint64:
                    data += np.uint64(2**60)
                path = Path(temporary) / "source.npy"
                np.save(path, data)
                project = workspace.import_volume(path)
                identity = project["id"]
                for axis in ("x", "y", "z"):
                    status, content, headers = request(f"/api/projects/{identity}/frame?axis={axis}&index=2")
                    assert status == 200, (status, content)
                    metadata = json.loads(headers["X-Pickasso-Frame"])
                    pixels = np.frombuffer(content, dtype=metadata["dtype"]).reshape(metadata["shape"])
                    expected = processing.plane(data, axis, 2)
                    np.testing.assert_array_equal(pixels, expected)
                    assert pixels.dtype.kind == expected.dtype.kind and pixels.dtype.itemsize == expected.dtype.itemsize
                    finite = expected[np.isfinite(expected)].astype(np.float64)
                    np.testing.assert_array_equal([metadata["p2"], metadata["p98"]], np.percentile(finite, [2, 98]))
                assert workspace.project(identity)["revision"] == project["revision"]
                assert not workspace.mask(identity).any()
                np.testing.assert_array_equal(workspace.volume(identity), data)
                report["checks"].append({"raw_dtype": str(np.dtype(dtype)), "axes": ["x", "y", "z"], "status": "passed"})
                workspace.remove(identity)
            pixels = np.random.default_rng(18).integers(0, 256, (1024, 1024), dtype=np.uint8)
            encoded = processing._grayscale_png(pixels)
            with Image.open(io.BytesIO(encoded)) as image:
                image.verify()
            with Image.open(io.BytesIO(encoded)) as image:
                np.testing.assert_array_equal(np.asarray(image), pixels)
            report["checks"].append({"lossless_png": [1024, 1024], "crc_valid": True, "status": "passed"})
        finally:
            server.shutdown()
            server.server_close()
            workspace.close()
            thread.join()
    (ROOT / "docs/evidence/scroll-windows-backend.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
