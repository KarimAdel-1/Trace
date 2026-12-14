"""Trace HTTP server: JSON API, live run streams (SSE) and the Studio web app.

``serve(workspace_root, host, port, open_browser)`` blocks until Ctrl+C.  Built on the standard
library's ``ThreadingHTTPServer``; no third-party web framework is needed.

Security model (local developer tool):

* Binds to 127.0.0.1 by default.  When bound to loopback, requests whose ``Host`` header is not a
  loopback name are refused (DNS-rebinding protection).
* CORS is granted only to the Studio dev server origins (``http://localhost:5173`` and
  ``http://127.0.0.1:5173``).
* Request bodies must be JSON (``Content-Type: application/json``), which forces a CORS preflight
  for cross-site callers, and are size-limited.
* Static files are served only from ``trace_qnx/server/static``; traversal and dotfiles are refused.
"""

from __future__ import annotations

import json
import logging
import re
import signal
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, unquote, urlsplit

from trace_qnx.workspace import Workspace

from . import static
from .api import ApiError, TraceApi, Reply
from .runs import RunManager, is_orphaned

log = logging.getLogger("trace_qnx.server")

ALLOWED_ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173"}
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
MAX_BODY_BYTES = 4 * 1024 * 1024
SSE_POLL_S = 0.05
SSE_HEARTBEAT_S = 10.0
SSE_WAIT_FOR_RUN_S = 15.0       # a just-started run may take a moment to appear in the store
SSE_VERDICT_WAIT_S = 120.0      # after run_end: fetching a 40 MB kernel trace can take a while

Route = tuple[str, re.Pattern, Callable]


class TraceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # on Windows SO_REUSEADDR lets two servers share a port

    def __init__(self, addr, ws: Workspace) -> None:
        super().__init__(addr, TraceRequestHandler)
        self.ws = ws
        self.runs = RunManager(ws)
        self.api = TraceApi(ws, self.runs)
        self.shutting_down = threading.Event()
        self.loopback_only = addr[0] in ("127.0.0.1", "localhost", "::1")


class TraceRequestHandler(BaseHTTPRequestHandler):
    server: TraceHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "trace-server"
    sys_version = ""

    # ------------------------------------------------------------------------- dispatching

    def _routes(self) -> list[Route]:
        a = self.server.api
        return [
            ("GET", re.compile(r"^/api/status$"), lambda m: a.status()),
            ("GET", re.compile(r"^/api/contracts$"), lambda m: a.list_contracts()),
            ("POST", re.compile(r"^/api/contracts/compile$"), lambda m: a.compile_contract(self._json())),
            ("GET", re.compile(r"^/api/contracts/([^/]+)$"), lambda m: a.get_contract(m[1])),
            ("PUT", re.compile(r"^/api/contracts/([^/]+)$"), lambda m: a.put_contract(m[1], self._json())),
            ("GET", re.compile(r"^/api/scenarios$"), lambda m: a.list_scenarios()),
            ("GET", re.compile(r"^/api/scenarios/([^/]+)$"), lambda m: a.get_scenario(m[1])),
            ("GET", re.compile(r"^/api/targets$"), lambda m: a.targets()),
            ("POST", re.compile(r"^/api/runs$"), lambda m: a.start_run(self._json())),
            ("GET", re.compile(r"^/api/runs$"), lambda m: a.list_runs()),
            ("GET", re.compile(r"^/api/runs/([^/]+)$"),
             lambda m: a.get_run(m[1], since=self._query_int("since", 0, 0),
                                 limit=self._query_int("limit", None, 1))),
            ("GET", re.compile(r"^/api/runs/([^/]+)/stream$"), lambda m: self._stream(m[1])),
            ("POST", re.compile(r"^/api/runs/([^/]+)/stop$"), lambda m: a.stop_run(m[1])),
            ("POST", re.compile(r"^/api/runs/([^/]+)/regression$"),
             lambda m: a.make_regression(m[1], self._json(allow_empty=True))),
            ("GET", re.compile(r"^/api/runs/([^/]+)/report$"),
             lambda m: a.report(m[1], self._query_flag("download"))),
            ("GET", re.compile(r"^/api/runs/([^/]+)/trace$"), lambda m: a.trace(m[1])),
            ("GET", re.compile(r"^/api/runs/([^/]+)/why$"), lambda m: a.why_summary(m[1])),
            ("GET", re.compile(r"^/api/runs/([^/]+)/why/(\d{1,12})$"), lambda m: a.why(m[1], int(m[2]))),
            ("POST", re.compile(r"^/api/tunes$"), lambda m: a.start_tune(self._json())),
            ("GET", re.compile(r"^/api/tunes$"), lambda m: a.list_tunes()),
            ("GET", re.compile(r"^/api/tunes/([^/]+)$"), lambda m: a.get_tune(m[1])),
            ("POST", re.compile(r"^/api/tunes/([^/]+)/stop$"), lambda m: a.stop_tune(m[1])),
            ("POST", re.compile(r"^/api/tunes/([^/]+)/save$"), lambda m: a.save_tune(m[1])),
            ("POST", re.compile(r"^/api/fixes$"), lambda m: a.start_fix(self._json())),
            ("GET", re.compile(r"^/api/fixes$"), lambda m: a.list_fixes()),
            ("GET", re.compile(r"^/api/fixes/([^/]+)$"), lambda m: a.get_fix(m[1])),
            ("POST", re.compile(r"^/api/fixes/([^/]+)/stop$"), lambda m: a.stop_fix(m[1])),
            ("POST", re.compile(r"^/api/fixes/([^/]+)/save$"), lambda m: a.save_fix(m[1])),
            ("POST", re.compile(r"^/api/ai/explain$"), lambda m: a.ai_explain(self._json())),
            ("POST", re.compile(r"^/api/ai/draft-contract$"), lambda m: a.ai_draft_contract(self._json())),
        ]

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:
        if not self._host_allowed():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors_headers(preflight=True)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle(self, method: str) -> None:
        if not self._host_allowed():
            return
        if method not in ("GET", "HEAD") and not self._origin_allowed():
            return
        self._parsed = urlsplit(self.path)
        path = unquote(self._parsed.path)
        try:
            if path == "/api" or path.startswith("/api/"):
                self._dispatch_api(method, path)
            elif method in ("GET", "HEAD"):
                self._serve_static(path, head=(method == "HEAD"))
            else:
                raise ApiError(405, f"{method} is not allowed here")
        except ApiError as exc:
            self._send_json(exc.status, exc.body())
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:                          # never leak a traceback to the client
            log.exception("unhandled error for %s %s", method, self.path)
            try:
                self._send_json(500, {"error": f"internal server error: {type(exc).__name__}: {exc}"})
            except OSError:
                self.close_connection = True

    def _dispatch_api(self, method: str, path: str) -> None:
        allowed = []
        lookup = "GET" if method == "HEAD" else method
        for route_method, pattern, fn in self._routes():
            m = pattern.match(path)
            if not m:
                continue
            if route_method != lookup:
                allowed.append(route_method)
                continue
            reply = fn(m)
            if reply is not None:                         # None: the handler streamed itself
                self._send_reply(reply, head=(method == "HEAD"))
            return
        if allowed:
            raise ApiError(405, f"{method} is not allowed on {path}", allowed=sorted(set(allowed)))
        raise ApiError(404, f"no such endpoint: {method} {path}")

    # ------------------------------------------------------------------------------ request

    def _host_allowed(self) -> bool:
        if not self.server.loopback_only:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if name in LOOPBACK_HOSTS:
            return True
        self._send_json(403, {"error": f"refusing request for host '{host}' (Trace serves localhost only)"})
        return False

    def _origin_allowed(self) -> bool:
        """CSRF guard for state-changing requests.

        Browsers attach ``Origin`` to every cross-origin POST/PUT/DELETE, including "simple"
        requests that skip the CORS preflight (a form post, or ``fetch(..., {mode: 'no-cors'})``
        without a body - e.g. ``POST /api/runs/<id>/stop``).  Such a request from any other web
        page is refused; same-origin Studio, the Studio dev server and non-browser clients
        (curl, scripts: no ``Origin``) are allowed.
        """
        origin = (self.headers.get("Origin") or "").strip()
        if not origin or origin in ALLOWED_ORIGINS:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if origin.lower() in (f"http://{host}", f"https://{host}"):
            return True
        self._send_json(403, {"error": f"refusing cross-origin request from '{origin}'"})
        return False

    def _query_int(self, key: str, default, minimum: int):
        values = parse_qs(self._parsed.query).get(key)
        if not values:
            return default
        try:
            value = int(values[0])
        except ValueError:
            raise ApiError(400, f"query parameter '{key}' must be an integer") from None
        if value < minimum:
            raise ApiError(400, f"query parameter '{key}' must be >= {minimum}")
        return value

    def _query_flag(self, key: str) -> bool:
        values = parse_qs(self._parsed.query).get(key, [])
        return any(v.lower() in ("1", "true", "yes") for v in values)

    def _json(self, allow_empty: bool = False) -> dict:
        length_hdr = self.headers.get("Content-Length")
        try:
            length = int(length_hdr) if length_hdr else 0
        except ValueError:
            raise ApiError(400, "invalid Content-Length") from None
        if length > MAX_BODY_BYTES:
            raise ApiError(413, f"request body too large (max {MAX_BODY_BYTES} bytes)")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw.strip():
            if allow_empty:
                return {}
            raise ApiError(400, "request body must be a JSON object")
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "Content-Type must be application/json")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, f"invalid JSON body: {exc}") from None
        if not isinstance(body, dict):
            raise ApiError(400, "request body must be a JSON object")
        return body

    # ----------------------------------------------------------------------------- response

    def _cors_headers(self, preflight: bool = False) -> None:
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            if preflight:
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Last-Event-ID")
                self.send_header("Access-Control-Max-Age", "600")
            else:
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition, X-Trace-Simulated")

    def _send_json(self, status: int, body) -> None:
        self._send_reply(Reply(status=status, body=body))

    def _send_reply(self, reply: Reply, head: bool = False) -> None:
        if isinstance(reply.body, (bytes, bytearray)):
            data = bytes(reply.body)
        elif isinstance(reply.body, str) and not reply.content_type.startswith("application/json"):
            data = reply.body.encode("utf-8")
        else:
            data = json.dumps(reply.body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(reply.status)
        self.send_header("Content-Type", reply.content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if "Cache-Control" not in reply.headers and reply.content_type.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        for k, v in reply.headers.items():
            self.send_header(k, v)
        self._cors_headers()
        self.end_headers()
        if not head:
            self.wfile.write(data)

    def _serve_static(self, path: str, head: bool) -> None:
        target = static.resolve(path)
        if target is None:
            if static.looks_like_asset(path):
                raise ApiError(404, f"not found: {path}")
            target = static.resolve("/index.html")        # SPA fallback for client-side routes
        if target is None:
            self._send_reply(Reply(body=static.NOT_BUILT_PAGE, content_type="text/html; charset=utf-8",
                                   headers={"Cache-Control": "no-cache"}), head=head)
            return
        data = target.read_bytes()
        self._send_reply(Reply(body=data, content_type=static.content_type(target),
                               headers={"Cache-Control": static.cache_control(target)}), head=head)

    # ---------------------------------------------------------------------------------- SSE

    def _stream(self, run_id: str) -> None:
        """``text/event-stream`` of a run: stored events first, then live ones until ``run_end``.

        Each event is sent as ``id: <seq>`` + ``data: <json>``; reconnecting clients resume after
        ``Last-Event-ID`` (or ``?since=<seq>``).  The stream ends with ``event: end`` whose data
        carries the run id and its stored verdict.
        """
        store, runs = self.server.ws.store, self.server.runs
        if not re.match(r"^[A-Za-z0-9_-]{1,40}$", run_id):
            raise ApiError(400, "invalid run id")
        since = 0
        for candidate in (self.headers.get("Last-Event-ID"),
                          (parse_qs(self._parsed.query).get("since") or [None])[0]):
            if candidate and candidate.isdigit():
                since = max(since, int(candidate))
        waited = time.monotonic()
        run = store.get_run(run_id)
        while run is None and runs.is_active(run_id) and time.monotonic() - waited < SSE_WAIT_FOR_RUN_S:
            time.sleep(SSE_POLL_S)
            run = store.get_run(run_id)
        if run is None:
            raise ApiError(404, f"unknown run '{run_id}'")

        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._cors_headers()
        self.end_headers()

        def write(chunk: str) -> None:
            self.wfile.write(chunk.encode("utf-8"))
            self.wfile.flush()

        write("retry: 2000\n\n")
        last_seq = since
        last_write = time.monotonic()
        orphan_check_at = 0.0
        ended = False
        while not self.server.shutting_down.is_set():
            events = store.get_events(run_id, since_seq=last_seq)
            for ev in events:
                seq = ev.get("seq")
                if not isinstance(seq, int) or seq <= last_seq:
                    continue
                write(f"id: {seq}\ndata: {json.dumps(ev, ensure_ascii=False, separators=(',', ':'))}\n\n")
                last_seq = seq
                last_write = time.monotonic()
                if ev.get("kind") == "run_end":
                    ended = True
            if ended:
                break
            if not events and not runs.is_active(run_id):
                run = store.get_run(run_id)
                if run is None or run.get("finished_at"):
                    break                                   # finished without run_end (error)
                if time.monotonic() >= orphan_check_at:
                    # Not running here; maybe live in another process (trace run) - or abandoned
                    # by a crashed host, in which case it would otherwise stream forever.
                    if is_orphaned(run):
                        break
                    orphan_check_at = time.monotonic() + 5.0
            if time.monotonic() - last_write >= SSE_HEARTBEAT_S:
                write(": keepalive\n\n")
                last_write = time.monotonic()
            time.sleep(SSE_POLL_S)

        # The runner stores run_end, fetches the trace, stores the verdict and lets go of the
        # target. Wait briefly for all of it: the end event carries the final verdict, and what
        # the client asks for next (the run, a regression, another run) finds the run finished.
        deadline = time.monotonic() + SSE_VERDICT_WAIT_S
        run = store.get_run(run_id)
        while (run is not None and runs.is_active(run_id)
               and time.monotonic() < deadline and not self.server.shutting_down.is_set()):
            if time.monotonic() - last_write >= SSE_HEARTBEAT_S:
                write(": keepalive\n\n")
                last_write = time.monotonic()
            time.sleep(SSE_POLL_S)
        run = store.get_run(run_id)
        end = {"run_id": run_id, "verdict": (run or {}).get("verdict"), "last_seq": last_seq}
        write(f"event: end\ndata: {json.dumps(end, ensure_ascii=False, separators=(',', ':'))}\n\n")
        return None

    # ------------------------------------------------------------------------------ logging

    def log_message(self, fmt: str, *args) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)


def exposure_warning(host: str, port: int) -> str | None:
    """The warning printed when the server is reachable from other machines (None on loopback)."""
    if host in ("127.0.0.1", "localhost", "::1"):
        return None
    return (f"WARNING: Trace is listening on {host}:{port}, not only on localhost. Anyone who can "
            "reach this address can read your contracts and evidence, edit contracts and start "
            "runs on your targets: Trace has no authentication. Use --host 127.0.0.1 unless this "
            "network is trusted.")


def make_server(workspace_root: str, host: str = "127.0.0.1", port: int = 8787) -> TraceHTTPServer:
    """Create (but do not start) a server; used by :func:`serve` and the tests."""
    ws = Workspace(workspace_root)
    return TraceHTTPServer((host, port), ws)


def serve(workspace_root: str, host: str = "127.0.0.1", port: int = 8787,
          open_browser: bool = False, page: str = "") -> None:
    """Serve the Trace API and Studio until Ctrl+C. ``page`` is the Studio page to open first."""
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        httpd = make_server(workspace_root, host, port)
    except OSError as exc:
        raise SystemExit(f"trace serve: cannot listen on {host}:{port}: {exc}") from None
    actual_port = httpd.server_address[1]
    shown_host = "localhost" if host in ("127.0.0.1", "::1") else host
    url = f"http://{shown_host}:{actual_port}/" + (f"#/{page}" if page else "")
    studio = "Studio" if static.resolve("/index.html") else "API only (Studio not built)"
    print(f"Trace {studio} at {url}  (workspace {httpd.ws.root})  Ctrl+C to stop", flush=True)
    warning = exposure_warning(host, actual_port)
    if warning:
        bar = "!" * 78
        print("", bar, warning, bar, "", sep="\n", file=sys.stderr, flush=True)

    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.25},
                              name="trace-http", daemon=True)
    thread.start()
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    stop = threading.Event()
    previous: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        # Ctrl+C everywhere, SIGTERM from service managers, Ctrl+Break on Windows consoles.
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is None:
                continue
            try:
                previous[signum] = signal.signal(signum, lambda *_: stop.set())
            except (OSError, ValueError):
                pass
    try:
        while not stop.wait(0.25):              # short waits keep Ctrl+C responsive on Windows
            if not thread.is_alive():
                break
    except KeyboardInterrupt:
        pass
    finally:
        print("\nTrace server stopping...", flush=True)
        httpd.shutting_down.set()
        httpd.runs.shutdown(timeout=5.0)
        httpd.shutdown()
        httpd.server_close()
        for signum, handler in previous.items():
            signal.signal(signum, handler)  # type: ignore[arg-type]
        print("Trace server stopped.", flush=True)
