"""Local HTTP host for Pickasso."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
from pathlib import Path
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote
import webbrowser
import socket
import http.client

from . import __version__
from .workspace import Workspace
from . import processing

STATIC = Path(__file__).parent / "static"


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_handler(workspace, jobs=None, token=None):
    token = token or secrets.token_urlsafe(32)
    from .selection import SelectionStore
    from .tasks import Tasks
    from .display import display_view, probe
    from .visualization import volume as render_volume
    selections = getattr(workspace, "selections", None) or SelectionStore(workspace)
    workspace.selections = selections
    tasks = getattr(workspace, "tasks", None) or Tasks(workspace)
    workspace.tasks = tasks
    from .assistant_bridge import Bridge
    bridge = Bridge(workspace, jobs)

    class Handler(BaseHTTPRequestHandler):
        server_version = "Pickasso/" + __version__

        def log_message(self, fmt, *args):
            if args and str(args[1] if len(args) > 1 else "").startswith("5"):
                super().log_message(fmt, *args)

        def send(self, value, status=200, content_type="application/json", headers=None):
            if content_type == "application/json":
                value = json.dumps(value, allow_nan=False).encode()
            if isinstance(value, str):
                value = value.encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(value)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src 'self'; worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'")
                for key, item in (headers or {}).items():
                    self.send_header(key, item)
                self.end_headers()
                self.wfile.write(value)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

        def allowed(self, mutation=False):
            port = self.server.server_port
            hosts = (f"localhost:{port}", f"127.0.0.1:{port}")
            if self.headers.get("Host") not in hosts:
                return False
            origin = self.headers.get("Origin")
            if origin and origin not in [f"http://{h}" for h in hosts]:
                return False
            return not mutation or secrets.compare_digest(self.headers.get("X-Pickasso-Token", ""), token)

        def file(self, path, attachment=False):
            path = Path(path)
            if not path.is_file():
                return self.send({"error": "File not found"}, 404)
            try:
                self.send_response(200)
                content_type = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}.get(path.suffix)
                self.send_header("Content-Type", content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("X-Content-Type-Options", "nosniff")
                if attachment:
                    self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
                self.end_headers()
                with path.open("rb") as f:
                    while chunk := f.read(1024 * 1024):
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

        def do_GET(self):
            if not self.allowed():
                return self.send({"error": "Localhost access only"}, 403)
            route = urlparse(self.path)
            parts = route.path.strip("/").split("/")
            query = {k: v[0] for k, v in parse_qs(route.query).items()}
            try:
                if route.path == "/api/state":
                    return self.send(workspace.state())
                if route.path == "/api/health":
                    return self.send({"application": "Pickasso", "version": __version__, "workspace": str(workspace.root)})
                if route.path == "/api/capabilities":
                    return self.send(jobs.capabilities() if jobs else {"etsam": False})
                if route.path == "/api/tasks":
                    return self.send(tasks.list())
                if parts[:2] == ["api", "tasks"] and len(parts) == 3:
                    return self.send(tasks.status(parts[2], include_result=query.get("result") == "1"))
                if route.path == "/api/jobs":
                    return self.send(jobs.list() if jobs else [])
                if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] in ("preview", "preview-mesh", "preview-frame"):
                    if jobs is None:
                        raise ValueError("Inference jobs are not enabled")
                    if parts[3] == "preview-mesh":
                        return self.send(jobs.preview_mesh(parts[2], query))
                    if parts[3] == "preview-frame":
                        payload, metadata = jobs.preview_frame(parts[2], query)
                        return self.send(payload, content_type="application/octet-stream", headers={"X-Pickasso-Labels": json.dumps(metadata)})
                    return self.send(jobs.preview(parts[2], query), content_type="image/png")
                if parts[:2] == ["api", "projects"] and len(parts) in (3, 4):
                    identity = parts[2]
                    action = parts[3] if len(parts) > 3 else "project"
                    if action == "project": return self.send(workspace.project(identity))
                    if action == "cache": return self.send(workspace.cache_status(identity))
                    if action == "selection": return self.send(selections.status(identity, query.get("axis", "z"), query.get("index", 0)))
                    if action == "selection-overlay": return self.send(selections.overlay(identity, query), content_type="image/png")
                    if action == "label-frame":
                        from .label_frames import label_frame
                        pixels, metadata = label_frame(workspace, identity, query)
                        return self.send(pixels, content_type="application/octet-stream",
                                         headers={"X-Pickasso-Labels": json.dumps(metadata, allow_nan=False)})
                    if action == "snapshots": return self.send(workspace.label_snapshots(identity))
                    if action == "locate": return self.send(workspace.locate_material(identity, query["label_id"]))
                    if action == "components":
                        from .components import components
                        return self.send(components(workspace, identity, query))
                    if action in ("probe", "mesh", "statistics", "overlay", "volume"):
                        with display_view(workspace, identity, query.get("snapshot_id")) as view:
                            if action == "volume": return self.send(render_volume(view, identity, query))
                            if action == "probe": return self.send(probe(view, identity, query))
                            if action == "mesh": return self.send(processing.mesh(view, identity, query))
                            if action == "statistics": return self.send(processing.statistics(view, identity))
                            return self.send(processing.image(view, identity, query, overlay=True), content_type="image/png")
                    if action == "histogram": return self.send(processing.histogram(workspace, identity, query))
                    if action == "frame":
                        pixels, metadata = processing.source_frame(workspace, identity, query)
                        return self.send(pixels, content_type="application/octet-stream",
                                         headers={"X-Pickasso-Frame": json.dumps(metadata, allow_nan=False)})
                    if action == "image":
                        return self.send(processing.image(workspace, identity, query), content_type="image/png")
                    if action == "threshold":
                        return self.send(processing.threshold_image(workspace, identity, query), content_type="image/png")
                if parts[:2] == ["api", "download"] and len(parts) == 3:
                    name = unquote(parts[2])
                    if Path(name).name != name or "\\" in name:
                        raise ValueError("Invalid download")
                    return self.file(workspace.root / "exports" / name, attachment=True)
                if route.path == "/":
                    return self.send((STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token), content_type="text/html; charset=utf-8")
                relative = unquote(route.path).lstrip("/")
                path = (STATIC / relative).resolve()
                if path.is_relative_to(STATIC.resolve()) and path.is_file():
                    return self.file(path)
                self.send({"error": "Not found"}, 404)
            except (ValueError, KeyError, IndexError, OSError) as exc:
                self.send({"error": str(exc)}, 400)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self.send({"error": str(exc) or "Unexpected operation failure"}, 500)

        def do_POST(self):
            adapter = self.path == "/api/assistant/command" and not self.headers.get("Origin")
            if not self.allowed(not adapter):
                return self.send({"error": "Invalid local request token"}, 403)
            route = urlparse(self.path)
            parts = route.path.strip("/").split("/")
            try:
                length = int(self.headers.get("Content-Length", 0))
                if route.path == "/api/upload":
                    if not 0 < length <= 32 * 1024**3:
                        raise ValueError("File is empty or larger than 32 GiB. Import larger data by local path.")
                    name = Path(parse_qs(route.query).get("name", ["volume.npy"])[0].replace("\\", "/")).name
                    suffix = Path(name).suffix.lower()
                    if suffix not in (".mrc", ".rec", ".map", ".tif", ".tiff", ".npy", ".pickasso"):
                        raise ValueError("Choose an MRC, TIFF, NPY or Pickasso project")
                    folder = workspace.root / "uploads"
                    folder.mkdir(exist_ok=True)
                    path = folder / (secrets.token_hex(6) + "-" + name)
                    try:
                        with path.open("wb") as f:
                            remaining = length
                            while remaining:
                                chunk = self.rfile.read(min(1024**2, remaining))
                                if not chunk: raise ValueError("Upload interrupted")
                                f.write(chunk)
                                remaining -= len(chunk)
                        query = parse_qs(route.query)
                        if query.get("mask_for"):
                            if tasks.active(query["mask_for"][0]):
                                raise ValueError("Wait for this dataset's processing task or cancel it before editing")
                            result = workspace.import_mask(query["mask_for"][0], str(path))
                        else:
                            result = workspace.import_volume(str(path), name=Path(name).stem, source_description="Uploaded file: " + name)
                    finally:
                        path.unlink(missing_ok=True)
                    return self.send(result)
                if not 0 < length <= 16 * 1024**2:
                    raise ValueError("Invalid request size")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict): raise ValueError("Expected an object")
                if adapter:
                    return self.send(bridge.command(self.headers.get("X-Pickasso-Adapter"), data))
                if parts[:2] == ["api", "assistant"] and len(parts) == 3:
                    if parts[2] == "practice":
                        from .assistant_masks import practice
                        return self.send(practice(workspace))
                    return self.send(bridge.browser(parts[2], data))
                if route.path == "/api/import":
                    return self.send(workspace.import_volume(data["path"], data.get("name"), data.get("voxel_size")))
                if route.path == "/api/demo": return self.send(workspace.demo())
                if route.path == "/api/jobs":
                    return self.send(jobs.submit(data["project_id"], data.get("settings", {})))
                if parts[:2] == ["api", "jobs"] and len(parts) == 4:
                    if jobs is None:
                        raise ValueError("Inference jobs are not enabled")
                    if parts[3] == "cancel": return self.send(jobs.cancel(parts[2]))
                    if parts[3] == "retry": return self.send(jobs.retry(parts[2]))
                    if parts[3] == "apply":
                        job = next((record for record in jobs.list() if record["id"] == parts[2]), None)
                        if job and tasks.active(job["project_id"]):
                            raise ValueError("Wait for this dataset's processing task or cancel it before editing")
                        return self.send(jobs.apply(parts[2], data["label_id"], data.get("threshold"), data.get("replace", False)))
                if parts[:2] == ["api", "tasks"] and len(parts) == 4 and parts[3] == "cancel":
                    return self.send(tasks.cancel(parts[2]))
                if parts[:2] == ["api", "projects"] and (len(parts) == 4 or
                        len(parts) == 5 and parts[3] in ("selection", "materials", "snapshots")):
                    identity, action = parts[2:4]
                    if action not in ("cache", "export") and tasks.active(identity):
                        raise ValueError("Wait for this dataset's processing task or cancel it before editing")
                    if action == "selection":
                        method = parts[4] if len(parts) > 4 else "edit"
                        if method == "tasks":
                            operation = data.get("action", "edit")
                            if operation not in ("edit", "refine", "apply"):
                                raise ValueError("Unknown selection operation")
                            payload = data.get("data", {})
                            if not isinstance(payload, dict): raise ValueError("Expected selection settings")
                            name = payload.get("kind", payload.get("operation", operation))
                            if not isinstance(name, str): raise ValueError("Selection operation name must be text")
                            return self.send(tasks.submit(workspace.project(identity), "Selection " + name,
                                lambda task: getattr(selections, operation)(identity, payload, task=task)), 202)
                        if method not in ("edit", "refine", "apply"):
                            raise ValueError("Unknown selection operation")
                        return self.send(getattr(selections, method)(identity, data))
                    if action == "materials":
                        method = parts[4] if len(parts) > 4 else ""
                        if method == "merge": return self.send(workspace.merge_materials(identity, data["source_ids"], data["target_id"]))
                        if method == "clear": return self.send(workspace.clear_material(identity, data["label_id"], data.get("scope", "volume"), data.get("axis", "z"), data.get("index"), data.get("first"), data.get("last")))
                    if action == "snapshots":
                        method = parts[4] if len(parts) > 4 else "save"
                        if method == "save": return self.send(workspace.save_label_snapshot(identity, data["name"]))
                        if method == "restore": return self.send(workspace.restore_label_snapshot(identity, data["snapshot_id"]))
                        if method == "remove": return self.send(workspace.remove_label_snapshot(identity, data["snapshot_id"]))
                    if action == "cache": return self.send(workspace.cache_control(identity, data))
                    if action == "update": return self.send(workspace.update(identity, data))
                    if action == "edit": return self.send(processing.edit(workspace, identity, data))
                    if action == "pick": return self.send(processing.pick(workspace, identity, data))
                    if action == "undo": return self.send(workspace.undo(identity))
                    if action == "redo": return self.send(workspace.redo(identity))
                    if action == "import-mask": return self.send(workspace.import_mask(identity, data["path"]))
                    if action == "remove":
                        if jobs and any(j["project_id"] == identity and j["status"] in ("queued", "running") for j in jobs.list()):
                            raise ValueError("Cancel this dataset’s jobs before removing it")
                        workspace.remove(identity)
                        return self.send({"ok": True})
                    if action == "export":
                        path = Path(workspace.export(identity, data["format"], data.get("options")))
                        return self.send({"url": "/api/download/" + path.name, "name": path.name})
                self.send({"error": "Unknown operation"}, 404)
            except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
                self.send({"error": str(exc)}, 400)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self.send({"error": str(exc) or "Unexpected operation failure"}, 500)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Pickasso — local volume workbench")
    parser.add_argument("--workspace", default=str(Path(__file__).resolve().parent.parent / "workspace"))
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--open", action="store_true", help="Open your browser")
    parser.add_argument("--worker-python", help="Python environment containing CUDA PyTorch and ETSAM dependencies")
    parser.add_argument("--etsam-repo", help="Local ETSAM source checkout with checkpoints")
    args = parser.parse_args()
    from .jobs import Jobs
    from .locking import WorkspaceLock
    # Windows permits ambiguous bind/reuse combinations. Reopen a matching
    # instance before attempting to claim its port or its writer lock.
    if args.port:
        connection = http.client.HTTPConnection("127.0.0.1", args.port, timeout=.8)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            existing = json.loads(response.read(16384))
            if existing.get("application") == "Pickasso":
                address = f"http://127.0.0.1:{args.port}"
                if os.path.normcase(os.path.abspath(existing.get("workspace", ""))) == os.path.normcase(os.path.abspath(args.workspace)):
                    print(f"Pickasso is already running at {address}", flush=True)
                    if args.open: webbrowser.open(address)
                    return
                parser.exit(1, f"Pickasso is already serving another workspace on port {args.port}. Choose a different --port.\n")
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            connection.close()
    # Claim port before opening writable workspace.
    try:
        server = LocalServer(("127.0.0.1", args.port), BaseHTTPRequestHandler)
    except OSError:
        address = f"http://127.0.0.1:{args.port}"
        try:
            from urllib.request import urlopen
            with urlopen(address + "/api/health", timeout=2) as response:
                existing = json.loads(response.read())
            same_workspace = os.path.normcase(os.path.abspath(existing.get("workspace", ""))) == os.path.normcase(os.path.abspath(args.workspace))
            if existing.get("application") == "Pickasso" and same_workspace:
                print(f"Pickasso is already running at {address}", flush=True)
                if args.open:
                    webbrowser.open(address)
                return
        except (OSError, ValueError):
            pass
        parser.exit(1, f"Port {args.port} is in use. Open {address} for the existing application, or choose --port with another number.\n")
    try:
        writer_lock = WorkspaceLock(args.workspace)
    except RuntimeError as exc:
        server.server_close()
        parser.exit(1, str(exc) + "\n")
    workspace = Workspace(args.workspace)
    jobs = Jobs(workspace, args.worker_python, args.etsam_repo)
    server.RequestHandlerClass = make_handler(workspace, jobs)
    address = f"http://127.0.0.1:{server.server_port}"
    print(f"\n  Pickasso {__version__}\n  {address}\n  Workspace: {workspace.root}\n  Press Ctrl+C to stop.\n", flush=True)
    if args.open:
        threading.Timer(.5, lambda: webbrowser.open(address)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Pickasso…", flush=True)
    finally:
        jobs.close()
        workspace.close()
        writer_lock.close()
        server.server_close()


if __name__ == "__main__":
    main()
