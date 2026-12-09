"""Tests for keel.ai. No network: the Anthropic client is always a fake."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import keel.ai as ai  # noqa: E402
from keel.ai import _client  # noqa: E402
from keel.ai.evidence import build_evidence_pack, validate_explanation  # noqa: E402
from keel.ai.prompts import DISCLAIMER, EXPLAIN_INSTRUCTIONS  # noqa: E402

SERVICE = "keel_demo/brake_ctrl"


# --------------------------------------------------------------------------- fakes


class FakeStream:
    def __init__(self, message: Any) -> None:
        self._message = message

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def get_final_message(self) -> Any:
        if isinstance(self._message, Exception):
            raise self._message
        return self._message


class FakeClient:
    """Mimics ``client.beta.messages.stream(**kw)``; replies with queued JSON answers."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs: Any) -> FakeStream:
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception) or hasattr(answer, "stop_reason"):
            return FakeStream(answer)
        return FakeStream(message(json.dumps(answer)))


def message(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        stop_details=None,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=1200, output_tokens=300, cache_read_input_tokens=900,
                              cache_creation_input_tokens=0),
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
        "scenario_yaml": "scenario: x\nlaunch:\n  - {component: fusion, path: /tmp/keel/fusion, args: ['-p', '10']}\n"
                         "  - {component: cpu_hog, path: /tmp/keel/cpu_hog, priority: 30, observe: false}\n",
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
    text = client.calls[call]["messages"][0]["content"][0]["text"]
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


def test_contract_resolved_from_keel_workspace_env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server calls explain_violation(run, events, seq) without a workspace; the excerpt is
    still found through KEEL_WORKSPACE (or a workspace-looking cwd)."""
    pytest.importorskip("keel.workspace")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "brake.yaml").write_text(
        "contract: brake_ctrl\nversion: 1\nservice: keel_demo/brake_ctrl\n"
        "messages:\n  - id: BRAKE_CMD\n    type: 0x0101\n    size: 16\n    reply: BRAKE_ACK\n"
        "    reply_within_us: 2000\n    min_sender_priority: 15\n"
        "replies:\n  - id: BRAKE_ACK\n    size: 8\n",
        encoding="utf-8",
    )
    from keel.workspace import Workspace

    if not any(e.service == SERVICE for e in Workspace(tmp_path).contracts()):
        pytest.skip("contract fixture does not compile with the current contract compiler")
    monkeypatch.setenv("KEEL_WORKSPACE", str(tmp_path))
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
    assert out["model"] == "claude-opus-5-5"
    assert out["hypotheses"][0]["confidence"] == "medium"
    assert out["hypotheses"][1]["confidence"] == "low" and out["hypotheses"][1]["uncited"] is True
    assert out["violation_seq"] == vseq and vseq in out["evidence_seqs"]
    assert out["simulated"] is True
    assert out["usage"]["cache_read_input_tokens"] == 900

    call = client.calls[0]
    assert call["model"] == ai.model_name()
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert "tool_choice" not in call  # forced tool use is rejected on current Opus models
    # Static system prompt is cached; nothing run-specific leaks into it.
    assert call["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "r1" not in json.dumps(call["system"]) and "QNX Neutrino" in call["system"][0]["text"]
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
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, vseq, client=FakeClient(message("", stop_reason="refusal")))
    assert e.value.status == 422 and e.value.code == "refused"
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, vseq, client=FakeClient(message("not json")))
    assert e.value.code == "invalid_output"
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, vseq, client=FakeClient(TimeoutError()))
    assert e.value.status == 504


def test_sdk_errors_are_translated() -> None:
    anthropic = pytest.importorskip("anthropic")
    import httpx2  # anthropic 1.x+ transport

    run, events = priority_inversion_run()
    vseq = violation_seq(events)
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(429, request=request, json={"error": {"message": "slow down"}})
    err = anthropic.RateLimitError("slow down", response=response, body=None)
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, vseq, client=FakeClient(err))
    assert e.value.status == 429 and e.value.code == "rate_limited"
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, vseq, client=FakeClient(anthropic.APITimeoutError(request=request)))
    assert e.value.status == 504


# --------------------------------------------------------------------------- disabled behaviour


def test_disabled_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert ai.is_enabled() is False
    run, events = priority_inversion_run()
    with pytest.raises(ai.AIError) as e:
        ai.explain_violation(run, events, violation_seq(events))
    assert e.value.status == 503 and e.value.code == "disabled"
    assert "ANTHROPIC_API_KEY" in e.value.message
    with pytest.raises(ai.AIError) as e:
        ai.draft_contract("A brake service")
    assert e.value.status == 503
    assert e.value.to_dict() == {"error": e.value.message, "code": "disabled"}


def test_enabled_needs_key_and_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    monkeypatch.setattr(_client, "sdk_available", lambda: False)
    assert ai.is_enabled() is False
    assert "anthropic" in _client.disabled_reason()
    monkeypatch.setattr(_client, "sdk_available", lambda: True)
    assert ai.is_enabled() is True


def test_model_name_and_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KEEL_AI_MODEL", raising=False)
    assert ai.model_name() == "claude-opus-5-5"
    monkeypatch.setenv("KEEL_AI_MODEL", "claude-sonnet-5-5")
    assert ai.model_name() == "claude-sonnet-5-5"
    monkeypatch.setenv("KEEL_AI_EFFORT", "bogus")
    assert _client._effort() == "high"
    monkeypatch.setenv("KEEL_AI_FALLBACKS", "0")
    assert _client._fallbacks_enabled("claude-opus-5-5") is False


def test_fallbacks_only_for_supporting_models(monkeypatch: pytest.MonkeyPatch) -> None:
    run, events = priority_inversion_run()
    answer = {"summary": "s", "facts": [], "hypotheses": [], "next_steps": []}
    monkeypatch.delenv("KEEL_AI_FALLBACKS", raising=False)
    monkeypatch.delenv("KEEL_AI_MODEL", raising=False)
    client = FakeClient(answer)
    ai.explain_violation(run, events, violation_seq(events), client=client)
    assert client.calls[0]["fallbacks"] == "default" and client.calls[0]["betas"]
    monkeypatch.setenv("KEEL_AI_MODEL", "claude-haiku-5-5")
    client = FakeClient(answer)
    ai.explain_violation(run, events, violation_seq(events), client=client)
    assert "fallbacks" not in client.calls[0] and "betas" not in client.calls[0]


# --------------------------------------------------------------------------- draft_contract


@dataclass
class FakeCompile:
    """Stands in for keel.contracts.compile_yaml: fails while the YAML contains 'BAD'."""

    seen: list[str] = field(default_factory=list)

    def __call__(self, text: str) -> Any:
        self.seen.append(text)
        if "BAD" in text:
            diag = SimpleNamespace(level="error", line=7, message="field 'x' extends past message size",
                                   to_dict=lambda: {"level": "error", "line": 7, "message": "field 'x' extends past message size"})
            return SimpleNamespace(ok=False, kct="", model={}, diagnostics=[diag])
        warn = {"level": "warning", "line": 3, "message": "reply without reply_within_us"}
        return SimpleNamespace(ok=True, kct="kct 1\n", model={"id": "brake_ctrl"}, diagnostics=[warn])


GOOD_YAML = "contract: brake_ctrl\nversion: 1\nservice: keel_demo/brake_ctrl\nmessages: []\n"


def test_draft_compiles_first_time() -> None:
    compiler = FakeCompile()
    client = FakeClient({"yaml": "```yaml\n" + GOOD_YAML + "```", "notes": ["Assumed packed layout."]})
    out = ai.draft_contract("Brake controller accepts BRAKE_REQ", header="struct x { uint16_t type; };",
                            client=client, compile_fn=compiler)
    assert out["ok"] is True and out["attempts"] == 1
    assert out["yaml"] == GOOD_YAML  # code fences stripped
    assert out["notes"] == ["Assumed packed layout."]
    assert out["diagnostics"][0]["level"] == "warning"
    assert out["contract"] == {"id": "brake_ctrl"} and out["model"] == "claude-opus-5-5"
    text = client.calls[0]["messages"][0]["content"][0]["text"]
    assert "<requirements>" in text and "<c_header>" in text
    assert "Keel contract YAML format" in client.calls[0]["system"][-1]["text"]


def test_draft_repair_loop_feeds_diagnostics_back() -> None:
    compiler = FakeCompile()
    client = FakeClient({"yaml": "BAD 1", "notes": []}, {"yaml": GOOD_YAML, "notes": ["Fixed field x size."]})
    out = ai.draft_contract("reqs", client=client, compile_fn=compiler)
    assert out["ok"] is True and out["attempts"] == 2 and len(client.calls) == 2
    repair = client.calls[1]["messages"][0]["content"][0]["text"]
    assert "line 7: field 'x' extends past message size" in repair
    assert "<previous_yaml>\nBAD 1" in repair and "<requirements>\nreqs" in repair
    # The cached system prefix is identical across rounds.
    assert client.calls[0]["system"] == client.calls[1]["system"]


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
    contracts = pytest.importorskip("keel.contracts")
    yaml_text = (
        "contract: brake_ctrl\nversion: 1\nservice: keel_demo/brake_ctrl\ndescription: d\n"
        "messages:\n  - id: BRAKE_INIT\n    type: 0x2000\n    size: 4\n    reply: BRAKE_ACK\n    reply_within_us: 5000\n"
        "    fields:\n      - {name: version, offset: 2, type: u16, eq: 1}\n"
        "replies:\n  - id: BRAKE_ACK\n    type: 0x2081\n    size: 8\n    fields:\n"
        "      - {name: status, offset: 2, type: u16, oneof: [0, 1]}\n    stub: {status: 0}\n"
    )
    assert hasattr(contracts, "compile_yaml")
    out = ai.draft_contract("reqs", client=FakeClient({"yaml": yaml_text, "notes": []}))
    assert out["ok"] is True, out["diagnostics"]
    assert out["contract"]["service"] == "keel_demo/brake_ctrl"
