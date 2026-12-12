"""trace_qnx.client.AgentClient against fake agents: framing, ordering, errors and timeouts."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from conftest import make_events
from trace_qnx.client import AgentClient, AgentError, parse_target, probe


class RawAgent:
    """A one-connection TCP server driven by a script function ``script(conn, read_line)``."""

    def __init__(self, script) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.lines: list[str] = []
        self.thread = threading.Thread(target=self._run, args=(script,), daemon=True)
        self.thread.start()

    def _run(self, script) -> None:
        conn, _ = self.sock.accept()
        buf = bytearray()

        def read_line() -> str | None:
            while b"\n" not in buf:
                data = conn.recv(4096)
                if not data:
                    return None
                buf.extend(data)
            i = buf.index(b"\n")
            line = buf[:i].decode()
            del buf[: i + 1]
            self.lines.append(line)
            return line

        try:
            script(conn, read_line)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        self.sock.close()


def send(conn, obj) -> None:
    conn.sendall((json.dumps(obj) + "\n").encode())


def ack(cmd, **kw) -> dict:
    return {"kind": "ack", "cmd": cmd, "ok": True, **kw}


@pytest.mark.parametrize("chunk", [1, 3, 4096])
def test_partial_lines_are_reassembled(fake_agent, chunk):
    agent = fake_agent(chunk=chunk)
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        client.hello()
        client.load("kct 1\nend\n")
        client.scenario("kst 1\nname x\nend\n")
        client.run("r-1")
        evs = list(client.events())
    assert [e["seq"] for e in evs] == [e["seq"] for e in agent.events]
    assert evs[0]["run_id"] == "r-1"


def test_bodies_are_framed_by_byte_length(fake_agent):
    agent = fake_agent()
    kct = "kct 1\n# ünïcödé comment\nend\n"           # multi-byte UTF-8: length is in bytes
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        client.hello()
        client.load(kct)
        client.status()                                # the next command parses: framing was exact
    assert agent.received["LOAD"] == kct
    assert agent.commands == ["HELLO", "LOAD", "STATUS", "BYE"]


def test_events_arriving_before_the_ack_are_not_lost():
    def script(conn, read_line):
        read_line()
        send(conn, ack("HELLO", detail="trace-agent 0.1.0", info={"agent": "trace-agent", "os": "QNX"}))
        read_line()                                     # RUN
        send(conn, {"seq": 1, "t_ns": 0, "kind": "run_start", "run_id": "x"})
        send(conn, {"seq": 2, "t_ns": 5, "kind": "log", "run_id": "x", "level": "info", "text": "hi"})
        send(conn, ack("RUN"))
        conn.sendall(b"\n")                             # blank lines are tolerated
        send(conn, ack("STOP"))                         # stray ack during the stream: not yielded
        send(conn, {"seq": 3, "t_ns": 9, "kind": "run_end", "run_id": "x", "reason": "duration", "stats": {}})
        send(conn, {"seq": 99, "kind": "log"})          # after run_end: must not be consumed
        read_line()

    agent = RawAgent(script)
    try:
        client = AgentClient("127.0.0.1", agent.port, timeout=5)
        assert client.hello()["agent"] == "trace-agent"
        client.run("x")
        assert [e["seq"] for e in client.events()] == [1, 2, 3]
        assert any(a.get("cmd") == "STOP" for a in client.last_acks)
        client.close()
    finally:
        agent.close()


def test_hello_info_inside_detail_object_is_accepted():
    def script(conn, read_line):
        read_line()
        send(conn, ack("HELLO", detail={"info": {"agent": "trace-agent", "release": "8.0.0"}}))
        read_line()

    agent = RawAgent(script)
    try:
        with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
            assert client.hello() == {"agent": "trace-agent", "release": "8.0.0"}
    finally:
        agent.close()


def test_negative_ack_raises_with_the_agent_reason(fake_agent):
    agent = fake_agent(reject={"SCENARIO": "line 3: launch needs a path"})
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        client.hello()
        with pytest.raises(AgentError, match="SCENARIO rejected by agent: line 3: launch needs a path"):
            client.scenario("kst 1\n")


def test_ack_timeout_raises_instead_of_hanging():
    release = threading.Event()

    def script(conn, read_line):
        read_line()
        release.wait(5)                                 # never answers HELLO

    agent = RawAgent(script)
    try:
        client = AgentClient("127.0.0.1", agent.port, timeout=0.3)
        started = time.monotonic()
        with pytest.raises(AgentError, match="timed out"):
            client.hello()
        assert time.monotonic() - started < 3
        release.set()
        client.close()
    finally:
        agent.close()


def test_event_deadline_and_dropped_connection():
    def script(conn, read_line):
        read_line()
        send(conn, ack("RUN"))
        send(conn, {"seq": 1, "t_ns": 0, "kind": "run_start", "run_id": "y"})
        conn.sendall(b'{"seq": 2, "kind": "msg", "run_id"')   # half a line, then the agent dies

    agent = RawAgent(script)
    try:
        client = AgentClient("127.0.0.1", agent.port, timeout=5)
        client.run("y")
        seen = []
        with pytest.raises(AgentError, match="closed the connection"):
            for ev in client.events(deadline=time.monotonic() + 5):
                seen.append(ev)
        assert [e["seq"] for e in seen] == [1]
        client.close()
    finally:
        agent.close()


def test_events_deadline_expires():
    hold = threading.Event()

    def script(conn, read_line):
        read_line()
        send(conn, ack("RUN"))
        hold.wait(5)

    agent = RawAgent(script)
    try:
        client = AgentClient("127.0.0.1", agent.port, timeout=5)
        client.run("z")
        with pytest.raises(AgentError, match="timed out"):
            list(client.events(deadline=time.monotonic() + 0.3))
        hold.set()
        client.close()
    finally:
        agent.close()


def test_malformed_json_is_a_protocol_error():
    def script(conn, read_line):
        read_line()
        conn.sendall(b"this is not json\n")
        read_line()

    agent = RawAgent(script)
    try:
        client = AgentClient("127.0.0.1", agent.port, timeout=2)
        with pytest.raises(AgentError, match="malformed JSON"):
            client.hello()
        client.close()
    finally:
        agent.close()


def test_stop_from_another_thread_ends_the_stream(fake_agent):
    agent = fake_agent(hold_open=True, event_delay=0.001)
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        client.hello()
        client.run("held")
        timer = threading.Timer(0.3, client.stop)
        timer.start()
        evs = list(client.events(deadline=time.monotonic() + 10))
        timer.join()
        assert evs[-1]["kind"] == "run_end" and evs[-1]["reason"] == "stopped"
        assert "STOP" in agent.commands
        client.status()                              # the STOP ack was consumed in the stream


def test_commands_are_refused_while_streaming(fake_agent):
    agent = fake_agent(event_delay=0.01)
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        client.run("s1")
        stream = client.events()
        next(stream)
        with pytest.raises(AgentError, match="while a run is streaming"):
            client.status()
        with pytest.raises(AgentError, match="while a run is streaming"):
            client.fetch_trace("s1")
        for _ in stream:
            pass


@pytest.mark.parametrize("ack_first", [False, True])
def test_fetch_trace_binary_body(fake_agent, ack_first):
    blob = bytes(range(256)) * 40 + b"\n\n{not json}\n"     # raw bytes, including newlines
    agent = fake_agent(trace=blob, trace_ack_first=ack_first, chunk=97)
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        client.run("t1")
        list(client.events())
        assert client.fetch_trace("t1") == blob
        assert client.status()["cmd"] == "STATUS"


def test_invalid_run_ids_are_rejected_locally(fake_agent):
    agent = fake_agent()
    with AgentClient("127.0.0.1", agent.port, timeout=5) as client:
        for bad in ("", "has space", "x" * 41, "semi;colon"):
            with pytest.raises(ValueError):
                client.run(bad)
    assert "RUN" not in agent.commands


def test_connect_failure_is_an_agent_error():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]          # nothing listens once the socket closes
    with pytest.raises(AgentError, match="cannot connect"):
        AgentClient("127.0.0.1", port, timeout=1)


def test_probe_returns_target_info(fake_agent):
    agent = fake_agent()
    info = probe(agent.target)
    assert info["os"] == "QNX" and info["release"] == "8.0.0"


@pytest.mark.parametrize("text, expected", [
    ("10.0.2.15:7878", ("10.0.2.15", 7878)),
    ("qnx-pi", ("qnx-pi", 7878)),
    ("[fe80::1]:9000", ("fe80::1", 9000)),
    ("fe80::1", ("fe80::1", 7878)),
])
def test_parse_target(text, expected):
    assert parse_target(text) == expected


@pytest.mark.parametrize("bad", ["", ":7878", "host:notaport", "host:0", "host:70000"])
def test_parse_target_rejects(bad):
    with pytest.raises(ValueError):
        parse_target(bad)


def test_close_is_idempotent(fake_agent):
    agent = fake_agent(make_events())
    client = AgentClient("127.0.0.1", agent.port, timeout=5)
    client.close()
    client.close()
    with pytest.raises(AgentError):
        client.hello()
