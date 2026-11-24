"""The report card page, served on this computer only.

``flagsmith-doctor report`` starts a small web server on 127.0.0.1 and opens
the page in your browser. The page asks the server for:

* ``GET /api/report``: run every check now and return the results as JSON;
* ``GET /api/selftest?environment=<name>``: run the live self-test, sending
  each step the moment it happens (Server-Sent Events).
"""

from __future__ import annotations

import json
import threading
import webbrowser
from dataclasses import asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlparse

from .api import DoctorAPIError, FlagsmithAdmin
from .checks import RED, build_context, run_checks, verdict
from .selftest import run_selftest


def serve(admin: FlagsmithAdmin, port: int = 8765, open_browser: bool = True) -> None:
    page = resources.files("flagsmith_doctor").joinpath("web/index.html").read_bytes()
    lock = threading.Lock()  # one self-test at a time

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            url = urlparse(self.path)
            if url.path == "/":
                self._send(200, "text/html; charset=utf-8", page)
            elif url.path == "/api/report":
                self._json(_report(admin))
            elif url.path == "/api/selftest":
                wanted = (parse_qs(url.query).get("environment") or [None])[0]
                self._selftest(wanted)
            else:
                self._send(404, "text/plain", b"Not found")

        def _selftest(self, wanted: str | None) -> None:
            if not lock.acquire(blocking=False):
                self._json({"error": "A self-test is already running."}, 409)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    env = admin.find_environment(wanted)
                except DoctorAPIError as e:
                    self._event("error", {"message": str(e)})
                    return
                self._event("start", {"environment": env.name})
                result = run_selftest(admin, env, on_step=lambda s: self._event("step", asdict(s)))
                self._event("done", {"ok": result.ok, "summary": result.summary})
            except (BrokenPipeError, ConnectionResetError):
                pass  # the page was closed mid-test; the self-test still tidied up
            finally:
                lock.release()

        def _event(self, kind: str, data: dict) -> None:
            self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        def _json(self, data: dict, status: int = 200) -> None:
            self._send(status, "application/json", json.dumps(data).encode())

        def _send(self, status: int, kind: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # keep the terminal quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Report card: {address}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _report(admin: FlagsmithAdmin) -> dict:
    try:
        ctx = build_context(admin)
        results = run_checks(ctx)
    except DoctorAPIError as e:
        return {"error": str(e)}
    head, sub = verdict(results)
    return {
        "server": admin.base_url,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "verdict": head,
        "summary": sub,
        "has_red": any(r.status == RED for r in results),
        "environments": [e.name for e in ctx.environments],
        "checks": [{**asdict(r), "shown_title": r.shown_title} for r in results],
    }
