"""One paired browser tab mediates every tool call. No workspace lock while polling."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field

from .assistant import Assistant


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass
class Call:
    tool: str
    args: dict
    deadline: float
    uid: str = field(default_factory=lambda: secrets.token_hex(16))
    delivered: bool = False
    executing: bool = False
    result: dict | None = None
    response: dict | None = None


class Bridge:
    def __init__(self, workspace, jobs):
        self.workspace, self.jobs = workspace, jobs
        self.lock = threading.Condition()
        self.tab = self.client = self.pending = self.call = self.session = None
        self.seen = self.expires = self.requested = 0
        self.paused = False

    def _finish(self, response):
        if self.call:
            self.call.response = response
            self.call = None
        self.lock.notify_all()

    def _close(self):
        self._finish({"error": "Disconnected. Check the current state before proceeding."})
        self.tab = self.client = self.pending = self.session = None

    def _expire(self):
        now = time.monotonic()
        if self.tab and (now > self.expires or now - self.seen > 35):
            self._close()
        if self.pending and now - self.requested > 90:
            self.pending = None
        if self.call and self.call.deadline < now:
            self._finish({"error": "Call expired. Check the view and receipt before any retry."})

    def command(self, key, data):
        require(isinstance(key, str) and len(key) == 64, "Invalid adapter identity")
        client = hashlib.sha256(key.encode()).hexdigest()
        with self.lock:
            self._expire()
            require(self.tab, "Open a volume and choose Codex → Connect in Pickasso.")
            if not self.client:
                require(data.get("tool") == "get_context", "Pair with get_context first.")
                require(self.pending in (None, client), "Another adapter is waiting for approval.")
                self.pending, self.requested = client, time.monotonic()
                self.lock.notify_all()
                return {
                    "pairing": client[:8],
                    "message": "Accept this code in Pickasso, then call get_context again.",
                }
            require(self.client == client, "A different adapter is paired. Disconnect it in Pickasso first.")
            require(not self.paused, "Paused in Pickasso.")
            if data.get("cancel"):
                if self.call and self.call.uid == data["cancel"]:
                    self._finish({"error": "Cancelled. Check the current state."})
                return {}
            require(self.call is None, "Another request is in progress. Wait for its result.")
            require(isinstance(data.get("args"), dict), "Expected tool arguments")
            call = self.call = Call(data["tool"], data["args"], time.monotonic() + 100)
            if isinstance(data.get("uid"), str) and len(data["uid"]) == 32:
                call.uid = data["uid"]
            self.lock.notify_all()
            while call.response is None:
                self.lock.wait(2)
                self._expire()
            return call.response

    def browser(self, action, data):
        with self.lock:
            self._expire()
            if action == "open":
                require(not self.tab, "Another tab is connected. Disconnect it first.")
                self.workspace.project(data["project"])
                self.tab = secrets.token_hex(24)
                self.seen = time.monotonic()
                self.expires = self.seen + 4 * 3600
                self.session = Assistant(self.workspace, self.jobs, data["project"])
                self.paused = False
                return {"tab": self.tab}
            tab = data.get("tab")
            require(self.tab and self.tab == tab, "Session expired. Reconnect in Pickasso.")
            self.seen = time.monotonic()
            session = self.session
            if action == "close":
                self._close()
                return {}
            if action == "accept":
                require(self.pending and data["code"] == self.pending[:8], "Pairing request expired")
                self.client, self.pending = self.pending, None
                self.lock.notify_all()
                return {}
            if action == "mode":
                self.paused = data.get("paused") is True
                session.editable = data.get("editable") is True
                self._finish({"error": "Session permissions changed. Refresh context."})
                return {}
            if action == "poll":

                def wake():
                    return self.tab != tab or self.pending or (self.call and not self.call.delivered)

                if not wake():
                    self.lock.wait_for(wake, timeout=6)
                require(self.tab == tab, "Disconnected")
                result = {"pending": (self.pending or "")[:8], "connected": bool(self.client)}
                if self.call and not self.call.delivered:
                    self.call.delivered = True
                    result["call"] = {"uid": self.call.uid, "tool": self.call.tool, "args": self.call.args}
                return result
            if action == "heartbeat":
                return {}
            require(not self.paused, "Session paused")
            if action in ("execute", "ack"):
                call = self.call
                require(call and call.uid == data.get("uid") and call.delivered, "Superseded request")
                if action == "ack":
                    if data.get("error"):
                        self._finish({"error": str(data["error"])[:300]})
                    else:
                        require(call.result is not None, "Command was not executed")
                        self._finish({**call.result, "view": data["view"]})
                    return {}
                require(not call.executing, "Request already executed")
                call.executing = True
                tool, args = call.tool, call.args
            elif action == "local":
                require(
                    self.client and data.get("tool") in ("refine_mask", "review_result"),
                    "Pair this tab first.",
                )
                tool, args = data["tool"], data["args"]
                call = None
            elif action in ("overlay", "mesh"):
                call = None
            else:
                raise ValueError("Unknown assistant operation")
        # A long image read or job submission must not block pause/disconnect.
        if action == "overlay":
            return session.overlay(data)
        if action == "mesh":
            return session.mesh(data["proposal"])
        with session.lock:

            def active():
                return self.tab == tab and not self.paused and (call is None or self.call is call)

            require(active(), "Superseded request")
            result = session.run(tool, args, data["view"], active)
            require(active(), "Superseded request. Check state before retrying.")
            if call:
                call.result = result
            return {k: v for k, v in result.items() if k != "_images"}
