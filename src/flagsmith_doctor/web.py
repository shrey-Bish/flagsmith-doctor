"""The report card page, served on this computer only.

``flagsmith-doctor report`` starts a small web server on 127.0.0.1 and opens
the page in your browser. The page asks the server for:

* ``GET /api/report``: run every check now and return the results as JSON;
* ``GET /api/selftest?environment=<name>``: run the live self-test, sending
  each step the moment it happens (Server-Sent Events);
* ``GET /api/fix/<id>/plan``, ``POST /api/fix/<id>/apply`` and
  ``POST /api/fix/<id>/undo``: approve-to-fix.

Anything that changes your server needs a token that only this page knows,
and requests must be addressed to 127.0.0.1, so another website open in
your browser can't trigger a fix.
"""

from __future__ import annotations

import json
import secrets
import threading
import webbrowser
from dataclasses import asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlparse

from .api import DoctorAPIError, FlagsmithAdmin
from .checks import RED, build_context, run_checks, verdict
from .fixes import FixError, apply_fix, can_undo, plan_fix, plan_json, undo_fix, undo_warning
from .selftest import run_selftest


def serve(admin: FlagsmithAdmin, port: int = 8765, open_browser: bool = True) -> None:
    token = secrets.token_urlsafe(24)
    page = (
        resources.files("flagsmith_doctor").joinpath("web/index.html").read_text().replace("__DOCTOR_TOKEN__", token)
    ).encode()
    lock = threading.Lock()  # one self-test or fix at a time

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            url = urlparse(self.path)
            if not self._local():
                return
            fix = url.path.removeprefix("/api/fix/").removesuffix("/plan")
            if url.path.startswith("/api/fix/") and url.path.endswith("/plan"):
                try:
                    plan = plan_fix(fix, build_context(admin))
                    self._json(plan_json(plan))
                except (FixError, DoctorAPIError) as e:
                    self._json({"error": str(e)}, 400)
            elif url.path.startswith("/api/fix/") and url.path.endswith("/undo-warning"):
                try:
                    fix_id = url.path.removeprefix("/api/fix/").removesuffix("/undo-warning")
                    self._json({"warning": undo_warning(fix_id, build_context(admin))})
                except (FixError, DoctorAPIError) as e:
                    self._json({"error": str(e)}, 400)
            elif url.path == "/":
                self._send(200, "text/html; charset=utf-8", page)
            elif url.path == "/api/report":
                self._json(_report(admin))
            elif url.path == "/api/selftest":
                wanted = (parse_qs(url.query).get("environment") or [None])[0]
                self._selftest(wanted)
            else:
                self._send(404, "text/plain", b"Not found")

        def do_POST(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            if not self._local():
                return
            if not secrets.compare_digest(self.headers.get("X-Doctor-Token", ""), token):
                self._json({"error": "This request didn't come from Doctor's own page."}, 403)
                return
            parts = url.path.strip("/").split("/")  # api / fix / <id> / apply|undo
            if len(parts) != 4 or parts[:2] != ["api", "fix"] or parts[3] not in ("apply", "undo"):
                self._send(404, "text/plain", b"Not found")
                return
            fix_id, action = parts[2], parts[3]
            if not lock.acquire(blocking=False):
                self._json({"error": "Doctor is busy with something else. Try again in a moment."}, 409)
                return
            try:
                ctx = build_context(admin)
                if action == "apply":
                    message = apply_fix(plan_fix(fix_id, ctx), ctx)
                else:
                    message = undo_fix(fix_id, ctx)
                report = _report(admin)
                self._json({"message": message, "report": report, "can_undo": can_undo(fix_id)})
            except (FixError, DoctorAPIError) as e:
                self._json({"error": str(e)}, 400)
            finally:
                lock.release()

        def _local(self) -> bool:
            """Refuse requests addressed to any other name (DNS rebinding)."""
            host = self.headers.get("Host", "")
            if host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
                return True
            self._send(403, "text/plain", b"Doctor only answers on 127.0.0.1")
            return False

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
                self._event("done", {
                    "ok": result.ok, "level": result.level, "headline": result.headline, "summary": result.summary,
                    "evidence": [e for step in result.steps for e in step.evidence],
                })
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
        "checks": [{**asdict(r), "shown_title": r.shown_title, "can_undo": bool(r.fix) and can_undo(r.fix)} for r in results],
    }
