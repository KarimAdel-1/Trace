"""TCP client for the trace-agent control protocol (PROTOCOL.md section 4).

The wire protocol is asymmetric: the host writes ASCII command lines (some followed by a byte
body), the agent writes JSON Lines - exactly one ``ack`` per command, interleaved with evidence
events once a run is going, plus a raw byte body after ``trace_blob``.

Design:

* One receive buffer handles partial lines, several lines per segment and raw byte bodies.
* Commands wait for the ack whose ``cmd`` matches. Events that arrive meanwhile (e.g. a
  ``run_start`` sent before the ``RUN`` ack) are queued and later yielded by ``events()``.
* While ``events()`` is iterating, ``stop()`` may be called from another thread: it only writes
  ``STOP``; the ack is consumed by the event iterator. Reading happens on one thread only.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections import deque
from typing import Any, Iterator

PROTOCOL_HELLO = "trace/1"
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
MAX_LINE_BYTES = 16 * 1024 * 1024
MAX_TRACE_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_PORT = 7878


class AgentError(Exception):
    """Any failure talking to the agent: connection, timeout, protocol, or a negative ack."""


def parse_target(target: str, default_port: int = DEFAULT_PORT) -> tuple[str, int]:
    """``"host:port"`` / ``"host"`` / ``"[v6]:port"`` -> (host, port)."""
    t = target.strip()
    if not t:
        raise ValueError("empty target")
    if t.startswith("["):
        host, _, rest = t[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    elif t.count(":") == 1:
        host, port = t.split(":")
    else:
        host, port = t, ""
    if not host:
        raise ValueError(f"invalid target '{target}'")
    try:
        port_n = int(port) if port else default_port
    except ValueError:
        raise ValueError(f"invalid port in target '{target}'") from None
    if not 0 < port_n < 65536:
        raise ValueError(f"port out of range in target '{target}'")
    return host, port_n


class AgentClient:
    """Synchronous client for one agent connection. Not for concurrent commands."""

    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        try:
            self._sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            raise AgentError(f"cannot connect to agent at {host}:{port}: {exc}") from exc
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buf = bytearray()
        self._pending: deque[dict] = deque()     # events received while waiting for an ack
        self._owed_acks: dict[str, int] = {}     # acks we stopped waiting for; skip when they arrive
        self._send_lock = threading.Lock()
        self._streaming = False
        self._closed = False
        self.info: dict = {}
        self.last_acks: deque[dict] = deque(maxlen=32)

    # ------------------------------------------------------------------ context manager

    def __enter__(self) -> "AgentClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ low level I/O

    def _send(self, line: str, body: bytes | None = None) -> None:
        data = line.encode("ascii") + b"\n" + (body or b"")
        with self._send_lock:
            if self._closed:
                raise AgentError("connection is closed")
            try:
                self._sock.sendall(data)
            except OSError as exc:
                raise AgentError(f"send to agent failed: {exc}") from exc

    def _fill(self, deadline: float | None) -> None:
        """Receive more bytes into the buffer, honouring an absolute monotonic deadline."""
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AgentError("timed out waiting for the agent")
            self._sock.settimeout(min(remaining, 3600.0))
        else:
            self._sock.settimeout(None)
        try:
            chunk = self._sock.recv(65536)
        except socket.timeout:
            raise AgentError("timed out waiting for the agent") from None
        except OSError as exc:
            raise AgentError(f"connection to agent failed: {exc}") from exc
        if not chunk:
            raise AgentError("agent closed the connection")
        self._buf += chunk

    def _read_line(self, deadline: float | None) -> bytes:
        while True:
            idx = self._buf.find(b"\n")
            if idx >= 0:
                line = bytes(self._buf[:idx])
                del self._buf[: idx + 1]
                return line.rstrip(b"\r")
            if len(self._buf) > MAX_LINE_BYTES:
                raise AgentError("agent sent an over-long line")
            self._fill(deadline)

    def _read_exact(self, n: int, deadline: float | None) -> bytes:
        while len(self._buf) < n:
            self._fill(deadline)
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def _read_obj(self, deadline: float | None) -> dict:
        while True:
            line = self._read_line(deadline)
            if not line.strip():
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AgentError(f"agent sent malformed JSON: {line[:120]!r}") from exc
            if not isinstance(obj, dict):
                raise AgentError(f"agent sent a non-object JSON line: {line[:120]!r}")
            return obj

    def _deadline(self, timeout: float | None = None) -> float:
        return time.monotonic() + (self.timeout if timeout is None else timeout)

    def _is_owed(self, obj: dict) -> bool:
        cmd = str(obj.get("cmd", ""))
        if obj.get("kind") == "ack" and self._owed_acks.get(cmd, 0) > 0:
            self._owed_acks[cmd] -= 1
            return True
        return False

    def _await_ack(self, cmd: str, deadline: float) -> dict:
        while True:
            obj = self._read_obj(deadline)
            if obj.get("kind") == "ack":
                if self._is_owed(obj):
                    continue
                self.last_acks.append(obj)
                if obj.get("cmd") == cmd:
                    if not obj.get("ok", False):
                        raise AgentError(f"{cmd} rejected by agent: {obj.get('error') or obj.get('detail') or 'no reason given'}")
                    return obj
                continue  # stale ack for another command
            self._pending.append(obj)

    def _command(self, cmd: str, args: str = "", body: bytes | None = None,
                 timeout: float | None = None) -> dict:
        if self._streaming:
            raise AgentError(f"cannot send {cmd} while a run is streaming (only STOP is allowed)")
        line = f"{cmd} {args}".rstrip()
        self._send(line, body)
        return self._await_ack(cmd, self._deadline(timeout))

    # ------------------------------------------------------------------ commands

    def hello(self) -> dict:
        """Handshake; returns the agent info object (agent, version, os, release, arch, hostname)."""
        ack = self._command("HELLO", PROTOCOL_HELLO)
        info = ack.get("info")
        detail = ack.get("detail")
        if not isinstance(info, dict) and isinstance(detail, dict):
            info = detail.get("info") if isinstance(detail.get("info"), dict) else detail
        if not isinstance(info, dict):
            info = {"agent": "unknown", "detail": detail}
        self.info = info
        return info

    def load(self, kct: str) -> dict:
        """Send compiled contracts (KCT text). Returns the ack."""
        body = kct.encode("utf-8")
        return self._command("LOAD", str(len(body)), body)

    def scenario(self, kst: str) -> dict:
        """Send a compiled scenario (KST text). Returns the ack."""
        body = kst.encode("utf-8")
        return self._command("SCENARIO", str(len(body)), body)

    def run(self, run_id: str) -> dict:
        """Start the loaded scenario. Events are then read with ``events()``."""
        if not RUN_ID_RE.match(run_id):
            raise ValueError(f"invalid run id '{run_id}': must match [A-Za-z0-9_-]{{1,40}}")
        return self._command("RUN", run_id)

    def status(self) -> dict:
        return self._command("STATUS")

    def stop(self, wait: bool = True) -> dict | None:
        """Ask the agent to end the current run.

        If ``events()`` is iterating (possibly on another thread) this only sends ``STOP`` and
        returns None; the run then ends with a ``run_end`` event. Otherwise waits for the ack.
        Pass ``wait=False`` when another thread is about to iterate: it would take the ack.
        """
        if self._streaming or not wait:
            self._send("STOP")
            return None
        return self._command("STOP")

    def events(self, deadline: float | None = None) -> Iterator[dict]:
        """Yield evidence events until (and including) ``run_end``.

        ``deadline`` is an absolute ``time.monotonic()`` value; None waits indefinitely (runs can
        be long and quiet). Acks that arrive during the stream (e.g. for STOP) are recorded in
        ``last_acks`` and not yielded.
        """
        self._streaming = True
        try:
            while self._pending:
                ev = self._pending.popleft()
                yield ev
                if ev.get("kind") == "run_end":
                    return
            while True:
                # _fill() only checks the deadline when it has to wait for bytes: an agent that
                # never stops talking (and never sends run_end) must still hit the deadline.
                if deadline is not None and time.monotonic() >= deadline:
                    raise AgentError("timed out waiting for run_end from the agent")
                obj = self._read_obj(deadline)
                if obj.get("kind") == "ack":
                    if not self._is_owed(obj):
                        self.last_acks.append(obj)
                    continue
                yield obj
                if obj.get("kind") == "run_end":
                    return
        finally:
            self._streaming = False

    def fetch_trace(self, run_id: str, timeout: float = 120.0) -> bytes:
        """Download the kernel trace (.kev) captured during ``run_id``."""
        if not RUN_ID_RE.match(run_id):
            raise ValueError(f"invalid run id '{run_id}'")
        if self._streaming:
            raise AgentError("cannot fetch a trace while a run is streaming")
        self._send(f"FETCH_TRACE {run_id}")
        deadline = self._deadline(timeout)
        acked = False
        while True:
            obj = self._read_obj(deadline)
            kind = obj.get("kind")
            if kind == "ack":
                if self._is_owed(obj):
                    continue
                self.last_acks.append(obj)
                if obj.get("cmd") != "FETCH_TRACE":
                    continue
                if not obj.get("ok", False):
                    raise AgentError(f"FETCH_TRACE rejected by agent: {obj.get('error') or 'no reason given'}")
                acked = True
                continue
            if kind == "trace_blob":
                nbytes = obj.get("nbytes")
                if not isinstance(nbytes, int) or nbytes < 0 or nbytes > MAX_TRACE_BYTES:
                    raise AgentError(f"agent sent an invalid trace_blob size: {nbytes!r}")
                data = self._read_exact(nbytes, deadline)
                if not acked:
                    # The ack may follow the blob; don't block on it, but skip it when it arrives.
                    self._owed_acks["FETCH_TRACE"] = self._owed_acks.get("FETCH_TRACE", 0) + 1
                return data
            self._pending.append(obj)

    def close(self) -> None:
        """Say BYE (best effort) and close the socket. Safe to call twice."""
        if self._closed:
            return
        try:
            if not self._streaming:
                self._send("BYE")
                try:
                    self._await_ack("BYE", self._deadline(min(self.timeout, 1.0)))
                except AgentError:
                    pass
        except AgentError:
            pass
        finally:
            with self._send_lock:
                self._closed = True
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self._sock.close()


def probe(target: str, timeout: float = 3.0) -> dict[str, Any]:
    """Connect + HELLO; returns the agent info. Raises AgentError/ValueError."""
    host, port = parse_target(target)
    with AgentClient(host, port, timeout=timeout) as client:
        return client.hello()
