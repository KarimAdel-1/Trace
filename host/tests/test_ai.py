"""Tests for trace_qnx.ai. No network: the OpenAI client is always a fake."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import trace_qnx.ai as ai  # noqa: E402
from trace_qnx.ai import _client  # noqa: E402
from trace_qnx.ai.evidence import build_evidence_pack, validate_explanation  # noqa: E402
from trace_qnx.ai.prompts import DISCLAIMER, EXPLAIN_INSTRUCTIONS  # noqa: E402

SERVICE = "trace_demo/brake_ctrl"


# --------------------------------------------------------------------------- fakes


class FakeStream:
    """A Responses API event stream: progress events, then one terminal event (or an error)."""

    def __init__(self, response: Any) -> None:
        self._response = response

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def __iter__(self) -> Any:
        if isinstance(self._response, Exception):
            raise self._response
        yield SimpleNamespace(type="response.created")
        if self._response is not None:
            yield SimpleNamespace(type=f"response.{self._response.status}", response=self._response)


class FakeClient:
    """Mimics ``client.responses.create(stream=True)``; replies with queued JSON answers."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self.responses = SimpleNamespace(create=self._create)

    def _create(self, **kwargs: Any) -> FakeStream:
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if answer is None or isinstance(answer, Exception) or hasattr(answer, "status"):
            return FakeStream(answer)
        return FakeStream(message(json.dumps(answer)))


def message(text: str, status: str = "completed", reason: str | None = None,
            refusal: str | None = None, error: Any = None) -> SimpleNamespace:
    part = (SimpleNamespace(type="refusal", refusal=refusal) if refusal
            else SimpleNamespace(type="output_text", text=text))
    return SimpleNamespace(
        output=[SimpleNamespace(type="reasoning", summary=[]), SimpleNamespace(type="message", content=[part])],
        status=status,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        error=error,
        model="gpt-6.2-sol",
        usage=SimpleNamespace(input_tokens=1200, output_tokens=300,
                              input_tokens_details=SimpleNamespace(cached_tokens=900),
                              output_tokens_details=SimpleNamespace(reasoning_tokens=120)),
    )


# --------------------------------------------------------------------------- fixture run


def ev(seq: int, t_ms: float, kind: str, **extra: Any) -> dict[str, Any]:
    return {"seq": seq, "t_ns": int(t_ms * 1e6), "kind": kind, "run_id": "r1", "simulated": True, **extra}


def priority_inversion_run() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    events = [
        ev(1, 0, "run_start", scenario="priority_inversion_under_load",
           target={"os": "QNX", "release": "8.0.0", "arch": "x86_64"}, contracts=["brake_ctrl"]),
        ev(2, 1, "component", comp="brake_ctrl", pid=101, state="spawned", priority=20),
        ev(3, 1, "component", comp="fusion", pid=102, state="spawned", priority=10),
        ev(4, 1, "component", comp="cpu_hog", pid=103, state="spawned", priority=30),
        ev(5, 1000, "mark", label="load phase begins"),
    ]
    seq = 6
    # Background traffic far from the violation (must not be in the pack window).
    for i in range(20):
        events.append(ev(seq, 100 + i * 20, "msg", service=SERVICE, msg_id="BRAKE_REQ", type=0x2001, size=16,
                         src={"comp": "fusion", "pid": 102, "tid": 1, "prio": 10}, dst={"comp": "brake_ctrl", "pid": 101},
                         payload_hex="0120" + "00" * 14, decoded={"seq": i}, corr=1000 + i))
        events.append(ev(seq + 1, 100.8 + i * 20, "reply", service=SERVICE, msg_id="BRAKE_ACK", type=0x2081, size=8,
                         corr=1000 + i, latency_ns=800_000, status=0, payload_hex="8120" + "00" * 6, decoded={"status": 0}))
        seq += 2
    # The slow exchange at t=2000 ms.
    req, rep, vio, prio_vio = seq, seq + 1, seq + 2, seq + 3
    events.append(ev(req, 2000, "msg", service=SERVICE, msg_id="BRAKE_REQ", type=0x2001, size=16,
                     src={"comp": "fusion", "pid": 102, "tid": 1, "prio": 10}, dst={"comp": "brake_ctrl", "pid": 101},
                     payload_hex="0120" + "ab" * 150, decoded={"seq": 99, "decel_mps2": 3.2}, corr=5000))
    events.append(ev(rep, 2007.2, "reply", service=SERVICE, msg_id="BRAKE_ACK", type=0x2081, size=8,
                     corr=5000, latency_ns=7_200_000, status=0, payload_hex="8120" + "00" * 6, decoded={"status": 0}))
    events.append(ev(vio, 2007.2, "violation", rule="timing.reply_within", severity="error", service=SERVICE,
                     msg_id="BRAKE_REQ", expected="<= 5000 us", observed="7200 us",
                     message="BRAKE_ACK arrived 7200 us after BRAKE_REQ (limit 5000 us).", evidence=[req, rep]))
    events.append(ev(prio_vio, 2000, "violation", rule="prio.min", severity="error", service=SERVICE,
                     msg_id="BRAKE_REQ", expected=">= 15", observed="10",
                     message="BRAKE_REQ sent at priority 10 (minimum 15).", evidence=[req]))
    events.append(ev(prio_vio + 1, 5000, "run_end", reason="duration", stats={"msgs": 21, "violations": 2}))
    run = {
        "run_id": "r1", "scenario": "priority_inversion_under_load", "target": "sim", "simulated": True,
        "scenario_yaml": "scenario: x\nlaunch:\n  - {component: fusion, path: /tmp/trace/fusion, args: ['-p', '10']}\n"
                         "  - {component: cpu_hog, path: /tmp/trace/cpu_hog, priority: 30, observe: false}\n",
    }
    return run, events


CONTRACT = {
    "id": "brake_ctrl", "version": 1, "service": SERVICE, "description": "Brake controller",
    "messages": [
        {"id": "BRAKE_INIT", "type": 0x2000, "size_min": 4, "size_max": 4, "reply": "BRAKE_ACK", "reply_within_us": 5000,
         "min_sender_priority": None, "fields": []},
        {"id": "BRAKE_REQ", "type": 0x2001, "size_min": 16, "size_max": 16, "reply": "BRAKE_ACK", "reply_within_us": 5000,
         "min_sender_priority": 15, "fields": []},
    ],
    "replies": [{"id": "BRAKE_ACK", "type": 0x2081, "size_min": 8, "size_max": 8, "fields": [], "stub": {}}],
    "pulses": [{"id": "SENSOR_TICK", "code": 1, "period_us": 10000, "jitter_us": 2000}],
    "protocol": {"initial": "idle", "transitions": []},
}


def sent_pack(client: FakeClient, call: int = 0) -> dict[str, Any]:
    """The evidence pack JSON the fake client received in the user turn."""
    text = client.calls[call]["input"]
    assert text.startswith(EXPLAIN_INSTRUCTIONS)
    return json.loads(text[len(EXPLAIN_INSTRUCTIONS):])


def violation_seq(events: list[dict[str, Any]], rule: str = "timing.reply_within") -> int:
    return next(e["seq"] for e in events if e["kind"] == "violation" and e["rule"] == rule)


# --------------------------------------------------------------------------- evidence pack


def test_pack_contains_violation_citations_and_partners() -> None:
    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    req, rep = vseq - 2, vseq - 1
    pack = build_evidence_pack(run, events, vseq, contract_model=CONTRACT)

    assert {vseq, req, rep} <= pack.seqs
    assert [e["seq"] for e in pack.payload["cited_events"]] == [req, rep]
    # Cited events keep their full payload; boilerplate is stripped; t_ms is added.
    cited_req = pack.payload["cited_events"][0]
    assert "..." not in cited_req["payload_hex"]
    assert "run_id" not in cited_req and "simulated" not in cited_req
    assert cited_req["t_ms"] == 2000.0
    assert pack.simulated is True and pack.payload["run"]["simulated"] is True
    assert pack.payload["run"]["target"]["release"] == "8.0.0"


def test_pack_window_is_bounded_and_same_service() -> None:
    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    pack = build_evidence_pack(run, events, vseq, window_ms=100)
    window = pack.payload["context_window"]["events"]
    # Background traffic ends at t=480 ms, far outside +-100 ms of t=2007 ms.
    assert all(abs(e["t_ns"] - 2_007_200_000) <= 100_000_000 for e in window)
    assert all(e["service"] == SERVICE for e in window)

    wide = build_evidence_pack(run, events, vseq, window_ms=10_000, max_context=5)
    assert len(wide.payload["context_window"]["events"]) == 5
    assert wide.truncated is True
    assert any("omitted" in n for n in wide.payload["pack_notes"])


def test_pack_context_components_contract_and_stats() -> None:
    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    pack = build_evidence_pack(run, events, vseq, contract_model=CONTRACT)
    payload = pack.payload

    comps = {c["comp"]: c for c in payload["components"]}
    assert comps["fusion"]["priority"] == 10
    assert comps["fusion"]["observed_send_priorities"] == [10]
    assert comps["fusion"]["args"] == ["-p", "10"]
    assert comps["cpu_hog"]["launch_priority"] == 30 and comps["cpu_hog"]["observed"] is False

    assert [o["rule"] for o in payload["other_violations"]] == ["prio.min"]
    kinds = {e["kind"] for e in payload["scenario_events"]}
    assert {"run_start", "component", "mark", "run_end"} <= kinds

    lat = payload["derived"]["latency"]
    assert lat["requests"] == 21 and lat["replies"] == 21 and lat["latency_us_max"] == 7200.0
    assert lat["worst_reply_seq"] == vseq - 1 and lat["sender_priorities"] == [10]

    excerpt = payload["contract_excerpt"]
    assert [m["id"] for m in excerpt["messages"]] == ["BRAKE_REQ"]
    assert [r["id"] for r in excerpt["replies"]] == ["BRAKE_ACK"]
    assert excerpt["pulses"] == [] and excerpt["all_message_ids"] == ["BRAKE_INIT", "BRAKE_REQ"]
    json.dumps(payload)  # must be serialisable


def test_pack_shows_other_services_while_the_client_waited() -> None:
    """The cause of a late RADAR_FRAME reply is a BRAKE_REQ on another service."""
    radar = {"comp": "radar", "pid": 3, "tid": 1, "prio": 35}
    fusion = {"comp": "fusion", "pid": 2, "tid": 1, "prio": 40}
    events = [
        ev(1, 0, "component", comp="cpu_hog", pid=9, state="spawned"),
        ev(2, 5, "msg", service="brake", msg_id="BRAKE_REQ", corr=1, src=fusion),
        ev(3, 6, "reply", service="brake", msg_id="BRAKE_ACK", corr=1, latency_ns=1_000_000),
        ev(4, 20, "msg", service="fusion", msg_id="RADAR_FRAME", corr=1, src=radar),
        ev(5, 20.1, "msg", service="brake", msg_id="BRAKE_REQ", corr=2, src=fusion),
        ev(6, 23.2, "reply", service="brake", msg_id="BRAKE_ACK", corr=2, latency_ns=3_100_000),
        ev(7, 23.5, "reply", service="fusion", msg_id="RADAR_ACK", corr=1, latency_ns=3_500_000),
        ev(8, 23.5, "violation", rule="timing.reply_within", severity="error", service="fusion",
           msg_id="RADAR_FRAME", expected="<= 2000", observed="3500", message="late", evidence=[4, 7]),
    ]
    run = {"run_id": "r", "scenario_yaml": 'launch: [{component: cpu_hog, path: /x, args: ["-p", "30"]}]'}
    pack = build_evidence_pack(run, events, 8)
    wait = pack.payload["during_wait"]
    assert (wait["waiting_component"], wait["waiting_priority"]) == ("radar", 35)
    assert [e["seq"] for e in wait["events_on_other_services"]] == [5, 6]      # 2 and 3 came before
    assert {5, 6} <= pack.seqs                                                 # so they can be cited
    assert [(r["priority"], r["component"]) for r in pack.payload["priority_landscape"]] == \
        [(40, "fusion"), (35, "radar"), (30, "cpu_hog")]


def test_pack_rejects_non_violation() -> None:
    run, events = priority_inversion_run()
    with pytest.raises(LookupError):
        build_evidence_pack(run, events, 1)


def test_contract_resolved_from_workspace_object() -> None:
    run, events = priority_inversion_run()

    @dataclass
    class Entry:
        id: str
        service: str
        result: Any = field(default=None)

    class WS:
        def contracts(self) -> list[Entry]:
            return [Entry("other", "x/y", SimpleNamespace(model={})), Entry("brake_ctrl", SERVICE, SimpleNamespace(model=CONTRACT))]

    client = FakeClient({"summary": "s", "facts": [], "hypotheses": [], "next_steps": []})
    ai.explain_violation(run, events, violation_seq(events), workspace=WS(), client=client)
    pack = sent_pack(client)
    assert pack["contract_excerpt"]["contract"] == "brake_ctrl"


def test_contract_resolved_from_trc_workspace_env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server calls explain_violation(run, events, seq) without a workspace; the excerpt is
    still found through TRACE_WORKSPACE (or a workspace-looking cwd)."""
    pytest.importorskip("trace_qnx.workspace")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "brake.yaml").write_text(
        "contract: brake_ctrl\nversion: 1\nservice: trace_demo/brake_ctrl\n"
        "messages:\n  - id: BRAKE_CMD\n    type: 0x0101\n    size: 16\n    reply: BRAKE_ACK\n"
        "    reply_within_us: 2000\n    min_sender_priority: 15\n"
        "replies:\n  - id: BRAKE_ACK\n    size: 8\n",
        encoding="utf-8",
    )
    from trace_qnx.workspace import Workspace

    if not any(e.service == SERVICE for e in Workspace(tmp_path).contracts()):
        pytest.skip("contract fixture does not compile with the current contract compiler")
    monkeypatch.setenv("TRACE_WORKSPACE", str(tmp_path))
    run, events = priority_inversion_run()
    client = FakeClient({"summary": "s", "facts": [], "hypotheses": [], "next_steps": []})
    ai.explain_violation(run, events, violation_seq(events), client=client)
    assert sent_pack(client)["contract_excerpt"]["contract"] == "brake_ctrl"


# --------------------------------------------------------------------------- citation validation


def test_validation_drops_unknown_citations_and_downgrades() -> None:
    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    req, rep = vseq - 2, vseq - 1
    pack = build_evidence_pack(run, events, vseq)
    raw = {
        "summary": f"BRAKE_ACK was late [#{rep}] after a request at prio 10 [#{req}]; see also [#99999].",
        "facts": [
            {"text": "Reply latency 7.2 ms", "evidence": [rep, 99999]},
            {"text": "Invented fact", "evidence": [99998]},
        ],
        "hypotheses": [
            {"text": "Priority inversion via inheritance", "confidence": "high", "evidence": [req, rep, 424242]},
            {"text": "Cosmic rays", "confidence": "high", "evidence": [777777]},
            {"text": "Odd confidence", "confidence": "certain", "evidence": [str(req)]},
            {"text": "   ", "confidence": "low", "evidence": []},
        ],
        "next_steps": ["Run fusion at priority 40", "", 5],
    }
    out = validate_explanation(raw, pack)

    assert out["hypotheses"][0] == {"text": "Priority inversion via inheritance", "confidence": "high",
                                    "evidence": [req, rep], "uncited": False, "dropped_evidence": [424242]}
    assert out["hypotheses"][1]["confidence"] == "low" and out["hypotheses"][1]["uncited"] is True
    assert out["hypotheses"][1]["evidence"] == []
    assert out["hypotheses"][2]["confidence"] == "low" and out["hypotheses"][2]["evidence"] == [req]
    assert len(out["hypotheses"]) == 3
    assert [f["text"] for f in out["facts"]] == ["Reply latency 7.2 ms"]
    assert out["facts"][0]["evidence"] == [rep]
    assert "[#99999 not in evidence]" in out["summary"] and f"[#{rep}]" in out["summary"]
    assert out["next_steps"] == ["Run fusion at priority 40"]
    v = out["validation"]
    assert v["dropped_citations"] == [99998, 99999, 424242, 777777]
    assert v["invalid_inline_refs"] == [99999]
    assert v["dropped_facts"] == 1 and v["uncited_hypotheses"] == 1


# --------------------------------------------------------------------------- explain_violation


def test_explain_end_to_end_with_fake_client() -> None:
    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    req, rep = vseq - 2, vseq - 1
    client = FakeClient({
        "summary": f"Late reply [#{rep}].",
        "facts": [{"text": "fusion sent at priority 10", "evidence": [req]}],
        "hypotheses": [{"text": "cpu_hog preempts brake_ctrl running at inherited prio 10", "confidence": "medium",
                        "evidence": [req, rep]},
                       {"text": "made up", "confidence": "high", "evidence": [123456]}],
        "next_steps": ["Raise fusion priority above 30."],
    })
    out = ai.explain_violation(run, events, vseq, contract=CONTRACT, client=client)

    assert out["disclaimer"] == DISCLAIMER == "AI-generated hypothesis. Verify against the cited evidence."
    assert out["model"] == "gpt-6.2-sol"
    assert out["hypotheses"][0]["confidence"] == "medium"
    assert out["hypotheses"][1]["confidence"] == "low" and out["hypotheses"][1]["uncited"] is True
    assert out["violation_seq"] == vseq and vseq in out["evidence_seqs"]
    assert out["simulated"] is True
    assert out["usage"]["cached_input_tokens"] == 900

    call = client.calls[0]
    assert call["model"] == ai.model_name()
    assert call["reasoning"] == {"effort": "high"}
    assert call["text"]["format"]["type"] == "json_schema" and call["text"]["format"]["strict"] is True
    assert call["store"] is False and call["stream"] is True
    # The static instructions form the cacheable prefix; nothing run-specific leaks into them.
    assert "r1" not in call["instructions"] and "QNX Neutrino" in call["instructions"]
    pack = sent_pack(client)
    assert pack["violation"]["seq"] == vseq
    assert pack["contract_excerpt"]["messages"][0]["min_sender_priority"] == 15


def test_explain_input_errors() -> None:
    run, events = priority_inversion_run()
    client = FakeClient()
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, 424242, client=client)
    assert e.value.status == 404
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, 1, client=client)
    assert e.value.status == 400
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, "abc", client=client)  # type: ignore[arg-type]
    assert e.value.status == 400
    assert client.calls == []


def test_refusal_and_bad_output_map_to_ai_error() -> None:
    run, events = priority_inversion_run()
    vseq = violation_seq(events)

    def fail(answer: Any) -> ai.AIError:
        with pytest.raises(ai.AIError) as e:
            ai.explain_violation(run, events, vseq, client=FakeClient(answer))
        return e.value

    for declined in (message("", refusal="no"), message("", status="incomplete", reason="content_filter")):
        err = fail(declined)
        assert err.status == 422 and err.code == "refused"
    cut = fail(message('{"summary": "half', status="incomplete", reason="max_output_tokens"))
    assert cut.code == "invalid_output" and "max_output_tokens" in cut.message
    assert fail(message("not json")).code == "invalid_output"
    assert fail(message("[1, 2]")).code == "invalid_output"
    broken = fail(message("", status="failed", error=SimpleNamespace(code="server_error", message="boom")))
    assert broken.code == "upstream" and "boom" in broken.message
    limited = fail(message("", status="failed", error=SimpleNamespace(code="rate_limit_exceeded", message="slow")))
    assert limited.status == 429
    assert "closed before" in fail(None).message  # stream ended with no terminal event
    assert fail(TimeoutError()).status == 504


def test_sdk_errors_are_translated() -> None:
    openai = pytest.importorskip("openai")
    import httpx2  # openai 3.x transport

    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")

    def status_error(cls: Any, status: int, **body: Any) -> Any:
        response = httpx2.Response(status, request=request, json={"error": body})
        return cls("boom", response=response, body=body or None)

    def fail(exc: Exception) -> ai.AIError:
        with pytest.raises(ai.AIError) as e:
            ai.explain_violation(run, events, vseq, client=FakeClient(exc))
        return e.value

    err = fail(status_error(openai.RateLimitError, 429, message="slow down"))
    assert err.status == 429 and err.code == "rate_limited" and "try again" in err.message
    assert "quota" in fail(status_error(openai.RateLimitError, 429, code="insufficient_quota")).message
    assert "rejected the configured API key" in fail(status_error(openai.AuthenticationError, 401)).message
    assert "TRACE_AI_MODEL" in fail(status_error(openai.NotFoundError, 404)).message
    assert fail(openai.APITimeoutError(request=request)).status == 504
    assert fail(httpx2.ReadTimeout("slow")).status == 504  # raised unwrapped while streaming
    assert "Lost the connection" in fail(httpx2.ReadError("reset")).message


# --------------------------------------------------------------------------- disabled behaviour


def test_disabled_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert ai.is_enabled() is False
    run, events = priority_inversion_run()
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, violation_seq(events))
    assert e.value.status == 503 and e.value.code == "disabled"
    assert "OPENAI_API_KEY" in e.value.message
    with pytest.raises(ai.AIError) as e:
        ai.draft_contract("A brake service")
    assert e.value.status == 503
    assert e.value.to_dict() == {"error": e.value.message, "code": "disabled"}


def test_enabled_needs_key_and_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    monkeypatch.setattr(_client, "sdk_available", lambda: False)
    assert ai.is_enabled() is False
    assert "openai" in _client.disabled_reason()
    monkeypatch.setattr(_client, "sdk_available", lambda: True)
    assert ai.is_enabled() is True


def test_model_name_and_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRACE_AI_MODEL", raising=False)
    assert ai.model_name() == "gpt-6.2-sol"
    monkeypatch.setenv("TRACE_AI_MODEL", "gpt-6-luna")
    assert ai.model_name() == "gpt-6-luna"
    monkeypatch.setenv("TRACE_AI_EFFORT", "bogus")
    assert _client._effort() == "high"
    monkeypatch.setenv("TRACE_AI_EFFORT", "low")
    run, events = priority_inversion_run()
    client = FakeClient({"summary": "s", "facts": [], "hypotheses": [], "next_steps": []})
    ai.explain_violation(run, events, violation_seq(events), client=client)
    assert client.calls[0]["model"] == "gpt-6-luna" and client.calls[0]["reasoning"] == {"effort": "low"}


# --------------------------------------------------------------------------- draft_contract


@dataclass
class FakeCompile:
    """Stands in for trace_qnx.contracts.compile_yaml: fails while the YAML contains 'BAD'."""

    seen: list[str] = field(default_factory=list)

    def __call__(self, text: str) -> Any:
        self.seen.append(text)
        if "BAD" in text:
            diag = SimpleNamespace(level="error", line=7, message="field 'x' extends past message size",
                                   to_dict=lambda: {"level": "error", "line": 7, "message": "field 'x' extends past message size"})
            return SimpleNamespace(ok=False, kct="", model={}, diagnostics=[diag])
        warn = {"level": "warning", "line": 3, "message": "reply without reply_within_us"}
        return SimpleNamespace(ok=True, kct="kct 1\n", model={"id": "brake_ctrl"}, diagnostics=[warn])


GOOD_YAML = "contract: brake_ctrl\nversion: 1\nservice: trace_demo/brake_ctrl\nmessages: []\n"


def test_draft_compiles_first_time() -> None:
    compiler = FakeCompile()
    client = FakeClient({"yaml": "```yaml\n" + GOOD_YAML + "```", "notes": ["Assumed packed layout."]})
    out = ai.draft_contract("Brake controller accepts BRAKE_REQ", header="struct x { uint16_t type; };",
                            client=client, compile_fn=compiler)
    assert out["ok"] is True and out["attempts"] == 1
    assert out["yaml"] == GOOD_YAML  # code fences stripped
    assert out["notes"] == ["Assumed packed layout."]
    assert out["diagnostics"][0]["level"] == "warning"
    assert out["contract"] == {"id": "brake_ctrl"} and out["model"] == "gpt-6.2-sol"
    text = client.calls[0]["input"]
    assert "<requirements>" in text and "<c_header>" in text
    assert "Trace contract YAML format" in client.calls[0]["instructions"]


def test_draft_repair_loop_feeds_diagnostics_back() -> None:
    compiler = FakeCompile()
    client = FakeClient({"yaml": "BAD 1", "notes": []}, {"yaml": GOOD_YAML, "notes": ["Fixed field x size."]})
    out = ai.draft_contract("reqs", client=client, compile_fn=compiler)
    assert out["ok"] is True and out["attempts"] == 2 and len(client.calls) == 2
    repair = client.calls[1]["input"]
    assert "line 7: field 'x' extends past message size" in repair
    assert "<previous_yaml>\nBAD 1" in repair and "<requirements>\nreqs" in repair
    # The cached system prefix is identical across rounds.
    assert client.calls[0]["instructions"] == client.calls[1]["instructions"]


def test_draft_gives_up_after_two_repairs() -> None:
    compiler = FakeCompile()
    client = FakeClient(*({"yaml": f"BAD {i}", "notes": []} for i in range(3)))
    out = ai.draft_contract("reqs", client=client, compile_fn=compiler)
    assert out["ok"] is False and out["attempts"] == 3 and len(client.calls) == 3
    assert out["contract"] is None and out["kct"] is None
    assert out["diagnostics"][0]["message"].startswith("field 'x'")
    assert "still reports errors" in out["notes"][-1]


def test_draft_compiler_exception_becomes_diagnostic() -> None:
    def broken(_text: str) -> Any:
        raise ValueError("boom")

    client = FakeClient(*({"yaml": GOOD_YAML, "notes": []} for _ in range(3)))
    out = ai.draft_contract("reqs", client=client, compile_fn=broken)
    assert out["ok"] is False and "compiler failed: boom" in out["diagnostics"][0]["message"]


def test_draft_input_validation() -> None:
    client = FakeClient()
    with pytest.raises(ai.AIError) as e:
        ai.draft_contract("   ", header=None, client=client)
    assert e.value.status == 400
    with pytest.raises(ai.AIError) as e:
        ai.draft_contract("x" * 70_000, client=client)
    assert e.value.status == 400
    with pytest.raises(ai.AIError) as e:
        ai.draft_contract("reqs", client=FakeClient({"yaml": "", "notes": []}), compile_fn=FakeCompile())
    assert e.value.code == "invalid_output"


def test_draft_with_real_compiler_if_available() -> None:
    contracts = pytest.importorskip("trace_qnx.contracts")
    yaml_text = (
        "contract: brake_ctrl\nversion: 1\nservice: trace_demo/brake_ctrl\ndescription: d\n"
        "messages:\n  - id: BRAKE_INIT\n    type: 0x2000\n    size: 4\n    reply: BRAKE_ACK\n    reply_within_us: 5000\n"
        "    fields:\n      - {name: version, offset: 2, type: u16, eq: 1}\n"
        "replies:\n  - id: BRAKE_ACK\n    type: 0x2081\n    size: 8\n    fields:\n"
        "      - {name: status, offset: 2, type: u16, oneof: [0, 1]}\n    stub: {status: 0}\n"
    )
    assert hasattr(contracts, "compile_yaml")
    out = ai.draft_contract("reqs", client=FakeClient({"yaml": yaml_text, "notes": []}))
    assert out["ok"] is True, out["diagnostics"]
    assert out["contract"]["service"] == "trace_demo/brake_ctrl"
