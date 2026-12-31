"""Exercise MCP over stdio, loopback server and rendered Chromium tab in an isolated workspace."""

import argparse
import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


async def exercise(port, args):
    win = str(ROOT / ".venv-pickasso-mcp/Scripts/python.exe")
    adapter = StdioServerParameters(
        command=win if args.windows else sys.executable,
        args=["-m", "pickasso.assistant_mcp", "--port", str(port)],
        cwd=ROOT,
    )
    async with async_playwright() as pw, stdio_client(adapter) as io, ClientSession(*io) as client:
        await client.initialize()
        tools = [t.name for t in (await client.list_tools()).tools]
        assert "observe_view" in tools and len(tools) == 12
        print("Tools", tools, flush=True)
        browser = await pw.chromium.launch(
            channel="msedge" if args.windows else None, args=["--enable-unsafe-swiftshader"]
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("pageerror", lambda e: print("JS", e, flush=True))
        await page.goto(f"http://127.0.0.1:{port}")
        await page.click("#assistant-toggle")
        await page.click("#assist-practice")
        await expect(page.locator("#slice-number")).to_have_value("8")
        await page.click("#assist-connect")
        await expect(page.locator("#assist-state")).to_have_text("Waiting")
        frame = None

        async def ask(name, error=False, **kwargs):
            nonlocal frame
            if name not in ("get_context", "observe_view", "job_status", "cancel_job"):
                kwargs.setdefault("frame", frame)
            start = time.monotonic()
            response = await client.call_tool(name, kwargs)
            print(name, round(time.monotonic() - start, 3), response.content[0].text[:135], flush=True)
            assert response.isError == error, response.content[0].text
            if error:
                return
            result = json.loads(response.content[0].text)
            if "view" in result:
                frame = result["view"]["frame"]
            if name == "observe_view":
                if result.get("unchanged"):
                    assert len(response.content) == 1
                else:
                    image = response.content[1]
                    assert image.mimeType == "image/jpeg" and base64.b64decode(image.data).startswith(b"\xff\xd8")
            if "tiles" in result:
                assert len(response.content) - 1 == sum(len(t["images"]) for t in result["tiles"])
                for i, image in enumerate(response.content[1:]):
                    assert image.type == "image" and base64.b64decode(image.data).startswith(b"\x89PNG")
                    if args.output:
                        (args.output / f"tile-{i}.png").write_bytes(base64.b64decode(image.data))
            return result

        code = (await ask("get_context"))["pairing"]
        await expect(page.locator("#assist-accept")).to_contain_text(code)
        await page.click("#assist-accept")
        current = await ask("get_context")
        assert current["view"]["slice_number"] == 8
        await ask("set_view", slice_number=9)
        await expect(page.locator(".slice-view[data-axis=z]")).to_have_attribute("data-loaded-slice", "8")
        await ask("set_view", axis="z", slice_number=8)
        result = await ask("inspect_region")
        assert result["tiles"][0]["origin_uv"] == [0, 111]
        await visual_review(ask, page)
        if args.output:
            await page.screenshot(path=args.output / "assistant.png")
        if not args.quick:
            await workflow(ask, page, args)
        await page.click("#assist-screen")
        await expect(page.locator("#assist-source")).to_have_text("Screen available")
        await page.click("#assist-connect")
        assert await page.evaluate("window.testTrack.readyState") == "ended"
        await expect(page.locator("#assist-state")).to_have_text("Offline")
        await ask("get_context", error=True)
        assert not errors, errors
        await browser.close()


async def visual_review(ask, page):
    canvas = page.locator(".slice-view[data-axis=z] canvas")
    rect = await canvas.bounding_box()
    scale = min((rect["width"] - 24) / 168, (rect["height"] - 34) / 112)
    await canvas.hover(position={"x": rect["width"]/2 - 52.5*scale, "y": rect["height"]/2 - 5.5*scale})
    await expect(page.locator("#assist-focus")).to_contain_text("X 31")
    first = await ask("observe_view")
    assert first["editable"] is False
    assert first["view"]["pointer"] == [31, 61, 7]
    await ask("observe_view", after=first["cursor"], error=True)
    await page.check("#assist-follow")
    ready = await ask("observe_view")
    pending = asyncio.create_task(ask("observe_view", after=ready["cursor"], seconds=4))
    await expect(page.locator("#assist-visual-status")).to_contain_text("Watching")
    await page.click("#slice-next")
    await page.click("#slice-next")
    settled = await pending
    assert settled["view"]["slice_number"] == 10 and settled["view"]["pointer"] is None
    assert (await ask("observe_view", after=settled["cursor"], seconds=1))["unchanged"]
    await ask("observe_view", source="screen", error=True)
    # Substitute a drawn canvas for the browser picker. Never capture a real display during a test.
    await page.evaluate("""() => {
        navigator.mediaDevices.getDisplayMedia = async options => {
            if (options.audio !== false) throw Error('Screen capture must not request audio');
            const c = window.testVideo = document.createElement('canvas');
            c.width=400; c.height=300;
            const stream = c.captureStream(4);
            window.testTrack = stream.getVideoTracks()[0];
            c.getContext('2d').fillRect(0,0,400,300);
            return stream;
        };
    }""")
    await page.click("#assist-screen")
    await expect(page.locator("#assist-source")).to_have_text("Screen available")
    shot = await ask("observe_view", source="screen")
    assert shot["size"] == [400, 300]
    await page.evaluate("""() => {
        const ctx = testVideo.getContext('2d');
        ctx.fillStyle='#b23'; ctx.fillRect(0,0,200,300);
        testTrack.requestFrame();
    }""")
    assert (await ask("observe_view", source="screen", after=shot["cursor"], seconds=4)).get("size")
    await page.evaluate("testTrack.stop(); testTrack.dispatchEvent(new Event('ended'))")
    await expect(page.locator("#assist-source")).to_have_text("Slice only")
    await ask("observe_view", source="screen", error=True)
    await page.click("#assist-screen")
    await expect(page.locator("#assist-source")).to_have_text("Screen available")
    await page.click("#assist-pause")
    await expect(page.locator("#assist-state")).to_have_text("Paused")
    assert await page.evaluate("testTrack.readyState") == "ended"
    await page.click("#assist-pause")
    await expect(page.locator("#assist-state")).to_have_text("Sharing on request")
    await ask("get_context")
    await ask("set_view", slice_number=8)


async def workflow(ask, page, args):
    # A non-advancing request should fail if there is a manual move.
    first = (await ask("get_context"))["view"]["frame"]
    await page.click("#slice-next")
    await ask("set_view", frame=first, delta=1, error=True)
    await ask("get_context")
    await ask("set_view", axis="z", slice_number=8)
    # Exercise browser-native picking at a known unzoomed pixel.
    canvas = page.locator(".slice-view[data-axis=z] canvas")
    rect = await canvas.bounding_box()
    scale = min((rect["width"] - 24) / 168, (rect["height"] - 34) / 112)
    point = {"x": rect["width"] / 2 + (31.5 - 84) * scale, "y": rect["height"] / 2 - (61.5 - 56) * scale}
    await page.click("#assist-pin")
    await canvas.click(position=point)
    assert (await ask("get_context"))["view"]["pin"] == [31, 61, 7]
    a = await ask("propose_mask", target="Left ring wall", box=[22, 28, 84, 89], method="dark")
    assert a["proposal"]["pixels"] == 543
    b = await ask("refine_mask", proposal=a["proposal"]["id"], operation="widen")
    assert b["proposal"]["pixels"] > a["proposal"]["pixels"]
    restored = await ask("refine_mask", proposal=b["proposal"]["id"], operation="back")
    assert restored["proposal"]["id"] == a["proposal"]["id"]
    await expect(page.locator("#assist-versions button")).to_have_count(1)
    if args.output:
        await page.screenshot(path=args.output / "draft.png")

    await page.click('[data-refine="exclude"]')
    await canvas.click(position=point)
    await expect(page.locator("#assist-draft")).not_to_contain_text(a["proposal"]["id"][:6])
    await expect(page.locator("#assist-note")).to_contain_text("Teal preview")
    await page.click('[data-refine="back"]')
    await expect(page.locator("#assist-draft")).to_contain_text(a["proposal"]["id"][:6])
    await ask("get_context")

    async def run(proposal, interval=None):
        job = await ask("propagate_mask", proposal=proposal, engine="track", interval=interval)
        for _ in range(60):
            status = await ask("job_status", job=job["job"])
            if status["status"] == "completed":
                return status
            assert status["status"] in ("queued", "running"), status
            await asyncio.sleep(0.25)
        raise TimeoutError()

    job = await run(a["proposal"]["id"])
    assert job["coverage"] == [1, 21]
    assert 15 in [r["slice_number"] for r in job["warnings"]]
    await ask("review_result", job=job["job"])
    await expect(page.locator("#assist-warnings button").filter(has_text="Z 15")).to_be_visible()
    await ask("set_view", layout="quad")
    await expect(page.locator(".slice-view")).to_have_count(3)
    await expect(page.locator("#three-container canvas.volume-3d-canvas")).to_be_visible()
    for _ in range(20):
        if (await ask("get_context"))["view"]["mesh"] == "ready":
            break
        await asyncio.sleep(0.25)
    else:
        raise AssertionError("3D proposal mesh didn't load")
    if args.output:
        await expect(page.locator(".toasts > *")).to_have_count(0)
        await page.screenshot(path=args.output / "quad.png")
    await ask("set_view", axis="y", slice_number=61)
    await ask("inspect_region", neighbours=True)
    await ask("set_view", layout="single", axis="z", slice_number=16)
    improved = await ask("propose_mask", correct_result=True, target="Left ring wall", box=[22, 28, 84, 89])
    assert improved["proposal"]["correction"] == job["job"]
    updated = await run(improved["proposal"]["id"], [15, 21])
    assert updated["anchors"] == [8, 16] and updated["voxel_count"] > job["voxel_count"]
    final = await ask("review_result", job=updated["job"], new_material="Accepted")
    assert final["summary"]["verified_anchors"] == [8, 16]
    assert final["summary"]["added"] == updated["voxel_count"]
    await ask("apply_reviewed", review=final["review"], request_id="demo-1", error=True)
    await page.check("#assist-edits")
    await ask("get_context")
    if args.output:
        await page.screenshot(path=args.output / "review.png")
    saved = await ask("apply_reviewed", review=final["review"], request_id="demo-1")
    assert saved["receipt"]["status"] == "complete"
    await ask("apply_reviewed", review=final["review"], request_id="demo-1", error=True)
    context = await ask("get_context", receipt="demo-1")
    assert context["materials"][-1]["name"] == "Accepted"
    await ask("undo_application", application="demo-1", request_id="demo-2")
    assert len((await ask("get_context"))["materials"]) == 2
    await page.click("#assist-pause")
    await expect(page.locator("#assist-state")).to_have_text("Paused")
    await ask("get_context", error=True)
    await page.click("#assist-pause")
    await expect(page.locator("#assist-state")).to_have_text("Sharing on request")


def main():
    sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--windows",
        action="store_true",
        help="Use native Windows Pickasso, Edge and adapter (run in Windows Python)",
    )
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.windows and sys.platform != "win32":
        parser.error("--windows requires Windows Python")
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT if args.windows else None) as tmp:
        exe = str(ROOT / ".venv-windows/Scripts/python.exe") if args.windows else sys.executable
        workspace = Path(tmp).name if args.windows else tmp
        proc = subprocess.Popen(
            [exe, "-u", "-m", "pickasso", "--port", "0", "--workspace", workspace],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            for line in proc.stdout:
                if "http://" in line:
                    port = int(line.strip().split(":")[-1])
                    break
            else:
                raise RuntimeError("No server")
            asyncio.run(exercise(port, args))
        finally:
            if sys.platform == "win32" and proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=True)
            else:
                proc.terminate()
            proc.wait(timeout=10)
            if args.windows:
                time.sleep(0.6)


if __name__ == "__main__":
    main()
