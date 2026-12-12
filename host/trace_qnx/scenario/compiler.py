"""Scenario YAML -> validated model -> KST v1 compiler (PROTOCOL.md section 3).

``compile_scenario`` validates structure on its own. When the caller also passes the contract
models the scenario will run against (``contracts={id: model}``, as ``trace_qnx.workspace`` does), it
additionally cross-checks contract ids, stubbed services, fault targets, corrupt fields and
expectation message ids, so typos are caught on the host instead of silently never matching.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from trace_qnx.contracts.diagnostics import Diagnostic, DiagnosticSink
from trace_qnx.contracts.kct import fmt_number
from trace_qnx.contracts.compiler import type_bounds
from trace_qnx.contracts.yamlnodes import YMap, Validator, load_located

FAULT_KINDS = ("delay_us", "drop", "corrupt", "duplicate")
EXPECT_KINDS = ("no_violation", "violation", "max_latency_us")
# Closed set of violation rule ids (PROTOCOL.md section 5).
RULES = (
    "size", "unknown_type", "field.eq", "field.range", "field.oneof", "field.monotonic",
    "reply.type", "reply.size", "reply.field", "timing.reply_within", "timing.no_reply",
    "pulse.period", "pulse.missing", "protocol.order", "prio.min", "transport.error",
)

SCENARIO_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
COMPONENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
CONTRACT_ID_RE = re.compile(r"^[a-z0-9_]+$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
MSG_REF_RE = re.compile(r"^(\*|[A-Z0-9_]+)$")
FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TOKEN_RE = re.compile(r"^[^\s#]+$")   # one KST token: no whitespace, no comment marker
HEX_RE = re.compile(r"^(?:[0-9a-fA-F]{2})+$")

TOP_KEYS = ("scenario", "description", "contracts", "duration_ms", "trace", "launch", "stubs",
            "faults", "marks", "sends", "expect")
LAUNCH_KEYS = ("component", "path", "args", "priority", "observe")
FAULT_KEYS = ("at_ms", "kind", "service", "message", "value", "count", "field")
SEND_KEYS = ("at_us", "service", "payload_hex")
DEFAULT_DURATION_MS = 5000
MAX_DURATION_MS = 24 * 3600 * 1000
EVIDENCE_PAYLOAD_MAX = 256


@dataclass
class ScenarioResult:
    ok: bool
    kst: str
    model: dict
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "error"]

    def to_dict(self) -> dict:
        return {"ok": self.ok, "kst": self.kst, "model": self.model,
                "diagnostics": [d.to_dict() for d in self.diagnostics]}


def compile_scenario(text: str, path: str | None = None, *,
                     contracts: Mapping[str, dict] | None = None) -> ScenarioResult:
    """Compile one scenario YAML document.

    ``contracts`` (optional) maps contract id -> contract model for every contract available in
    the workspace; when given, references are cross-checked against them.
    """
    sink = DiagnosticSink()
    doc = load_located(text, sink)
    if doc is None:
        return ScenarioResult(False, "", {}, sink.sorted())
    if not isinstance(doc, YMap):
        sink.error(1, "a scenario file must be a YAML mapping with a 'scenario:' key at the top level")
        return ScenarioResult(False, "", {}, sink.sorted())
    model = _ScenarioCompiler(sink, contracts).compile(doc)
    ok = not sink.has_errors
    return ScenarioResult(ok, render_kst(model) if ok else "", model, sink.sorted())


class _ScenarioCompiler(Validator):
    def __init__(self, sink: DiagnosticSink, contracts: Mapping[str, dict] | None) -> None:
        super().__init__(sink)
        self.available = contracts

    def compile(self, doc: YMap) -> dict:
        self.check_keys(doc, TOP_KEYS, "scenario")
        model: dict[str, Any] = {
            "name": self.name(doc, "scenario", "scenario name", pattern=SCENARIO_NAME_RE,
                              pattern_desc="[A-Za-z0-9_-]+"),
            "description": self.text(doc, "description", "description"),
        }
        duration = self.integer(doc, "duration_ms", "duration_ms", lo=1, hi=MAX_DURATION_MS)
        model["duration_ms"] = duration if duration is not None else DEFAULT_DURATION_MS
        model["trace"] = self.boolean(doc, "trace", "trace", False)
        model["contracts"] = self._contract_ids(doc)
        self.services = self._services(model["contracts"])
        model["launch"] = self._launch(doc)
        model["stubs"] = self._stubs(doc, model["launch"])
        model["faults"] = self._items(doc, "faults", lambda m: self._fault(m, model["duration_ms"]))
        model["marks"] = self._items(doc, "marks", lambda m: self._mark(m, model["duration_ms"]))
        model["sends"] = self._items(doc, "sends", lambda m: self._send(m, model["duration_ms"]))
        model["expect"] = self._items(doc, "expect", self._expect)
        if not model["launch"] and not model["sends"] and not model["stubs"]:
            self.warning(doc.line, "scenario launches no components, stubs no services and sends nothing; "
                                   "it will observe nothing")
        return model

    # ------------------------------------------------------------------ helpers

    def _items(self, doc: YMap, key: str, fn) -> list[dict]:
        seq = self.sequence(doc, key, f"'{key}'")
        out: list[dict] = []
        if seq is None:
            return out
        for i, item in enumerate(seq):
            m = self.mapping(item, seq.line_at(i), f"each entry of '{key}'")
            if m is not None:
                result = fn(m)
                if result is not None:
                    out.append(result)
        return out

    def _contract_ids(self, doc: YMap) -> list[str]:
        seq = self.sequence(doc, "contracts", "'contracts'")
        ids: list[str] = []
        if seq is None:
            self.warning(doc.line, "scenario lists no contracts; traffic will be recorded but nothing is checked")
            return ids
        for i in range(len(seq)):
            cid = self.name_item(seq, i, "contract id", pattern=CONTRACT_ID_RE, pattern_desc="[a-z0-9_]+")
            if cid is None:
                continue
            if cid in ids:
                self.warning(seq.line_at(i), f"contract '{cid}' is listed twice")
                continue
            if self.available is not None and cid not in self.available:
                known = ", ".join(sorted(self.available)) or "none"
                self.error(seq.line_at(i), f"unknown contract '{cid}' (available in workspace: {known})")
                continue
            ids.append(cid)
        return ids

    def _services(self, contract_ids: list[str]) -> dict[str, dict] | None:
        """service name -> contract model for the contracts this scenario loads (None: unknown)."""
        if self.available is None:
            return None
        return {self.available[c]["service"]: self.available[c] for c in contract_ids
                if self.available[c].get("service")}

    def _service_ref(self, m: YMap, key: str, what: str, *, must_be_contracted: bool) -> str | None:
        service = self.name(m, key, what, pattern=SERVICE_RE, pattern_desc="[A-Za-z0-9_./-]+", maxlen=127)
        if service is None or self.services is None:
            return service
        if service not in self.services:
            known = ", ".join(sorted(self.services)) or "none"
            msg = f"{what} '{service}' is not provided by any contract this scenario loads (loaded: {known})"
            if must_be_contracted:
                self.error(m.line_of(key), msg)
                return None
            self.warning(m.line_of(key), msg + "; it will not be checked")
        return service

    def _token(self, text: str, line: int, what: str) -> bool:
        if not TOKEN_RE.match(text):
            self.error(line, f"{what} '{text}' contains whitespace or '#', which KST v1 cannot encode")
            return False
        return True

    # ------------------------------------------------------------------ sections

    def _launch(self, doc: YMap) -> list[dict]:
        seq = self.sequence(doc, "launch", "'launch'")
        out: list[dict] = []
        if seq is None:
            return out
        names: dict[str, int] = {}
        for i, item in enumerate(seq):
            m = self.mapping(item, seq.line_at(i), "each launch entry")
            if m is None:
                continue
            self.check_keys(m, LAUNCH_KEYS, "a launch entry")
            comp = self.name(m, "component", "component name", pattern=COMPONENT_RE,
                             pattern_desc="[A-Za-z0-9_.-]+")
            path = self.name(m, "path", f"path of '{comp}'", maxlen=1023)
            if path is not None:
                if not self._token(path, m.line_of("path"), "path"):
                    path = None
                elif not path.startswith("/"):
                    self.warning(m.line_of("path"), f"path '{path}' of '{comp}' is not absolute; it is resolved "
                                                    f"relative to the agent's working directory")
            args: list[str] = []
            arg_seq = self.sequence(m, "args", f"args of '{comp}'")
            for j in range(len(arg_seq or [])):
                value = arg_seq[j]
                if value is None or isinstance(value, (dict, list)):
                    self.error(arg_seq.line_at(j), f"each argument of '{comp}' must be a scalar")
                    continue
                text = value if isinstance(value, str) else (arg_seq.raw[j] or str(value))
                if self._token(text, arg_seq.line_at(j), "argument"):
                    args.append(text)
            prio = self.integer(m, "priority", f"priority of '{comp}'", lo=1, hi=255)
            observe = self.boolean(m, "observe", f"observe of '{comp}'", True)
            if comp is None or path is None:
                continue
            if comp in names:
                self.error(m.line, f"component '{comp}' is launched twice (line {names[comp]}); give each "
                                   f"instance a unique component name")
                continue
            names[comp] = m.line
            out.append({"component": comp, "path": path, "args": args, "priority": prio, "observe": observe})
        return out

    def _stubs(self, doc: YMap, launch: list[dict]) -> list[str]:
        seq = self.sequence(doc, "stubs", "'stubs'")
        out: list[str] = []
        if seq is None:
            return out
        launched = {entry["component"] for entry in launch}
        for i in range(len(seq)):
            service = self.name_item(seq, i, "stubbed service", pattern=SERVICE_RE,
                                     pattern_desc="[A-Za-z0-9_./-]+", maxlen=127)
            if service is None:
                continue
            line = seq.line_at(i)
            if service in out:
                self.warning(line, f"service '{service}' is stubbed twice")
                continue
            if self.services is not None:
                if service not in self.services:
                    self.error(line, f"cannot stub '{service}': no loaded contract defines it, so the stub "
                                     f"would not know how to reply")
                    continue
                cid = self.services[service]["id"]
                if cid in launched or service.rsplit("/", 1)[-1] in launched:
                    self.warning(line, f"'{service}' is stubbed but a component named like it is also "
                                       f"launched; two servers would compete for the name")
            out.append(service)
        return out

    def _message_ref(self, m: YMap, key: str, what: str, service: str | None,
                     *, requests_only: bool = False) -> str | None:
        if key not in m or m[key] is None:
            return "*"
        msg = self.name(m, key, what, pattern=MSG_REF_RE, pattern_desc="a message id [A-Z0-9_]+ or '*'")
        if msg is None or msg == "*" or self.available is None:
            return msg
        contracts = [self.services[service]] if service and self.services and service in self.services \
            else list((self.services or {}).values())
        if not contracts:
            return msg
        ids: set[str] = set()
        for c in contracts:
            ids |= {x["id"] for x in c.get("messages") or []}
            if not requests_only:
                ids |= {x["id"] for x in c.get("replies") or []} | {x["id"] for x in c.get("pulses") or []}
        if msg not in ids:
            where = f"service '{service}'" if service else "the loaded contracts"
            self.error(m.line_of(key), f"{what} '{msg}' is not defined in {where}")
            return None
        return msg

    def _find_message(self, service: str | None, msg_id: str) -> dict | None:
        if not self.services:
            return None
        candidates = [self.services[service]] if service in self.services else list(self.services.values())
        for c in candidates:
            for x in c.get("messages") or []:
                if x["id"] == msg_id:
                    return x
        return None

    def _fault(self, m: YMap, duration_ms: int) -> dict | None:
        self.check_keys(m, FAULT_KEYS, "a fault")
        at_ms = self.integer(m, "at_ms", "fault at_ms", required=True, lo=0)
        kind = self.name(m, "kind", "fault kind")
        if kind is not None and kind not in FAULT_KINDS:
            self.error(m.line_of("kind"), f"unknown fault kind '{kind}'; expected one of {', '.join(FAULT_KINDS)}")
            kind = None
        service = self._service_ref(m, "service", "fault service", must_be_contracted=True)
        message = self._message_ref(m, "message", "fault message", service, requests_only=True)
        count = self.integer(m, "count", "fault count", lo=0)
        count = 1 if count is None else count
        value: int | float | None = None
        fld: str | None = None
        if kind == "delay_us":
            value = self.integer(m, "value", "delay_us value (microseconds)", required=True, lo=1)
        elif kind == "corrupt":
            value = self.number(m, "value", "corrupt value", required=True)
            fld = self.name(m, "field", "corrupt field", pattern=FIELD_NAME_RE,
                            pattern_desc="[A-Za-z_][A-Za-z0-9_]*")
            if fld is not None and message == "*":
                self.error(m.line_of("message"), "a corrupt fault must name one message so the field layout is known")
            elif fld is not None and message is not None and self.services:
                target = self._find_message(service, message)
                if target is not None:
                    fdef = next((f for f in target.get("fields") or [] if f["name"] == fld), None)
                    if fdef is None:
                        self.error(m.line_of("field"), f"message '{message}' has no field '{fld}' to corrupt")
                        fld = None
                    elif value is not None:
                        lo, hi = type_bounds(fdef["type"])
                        if not lo <= value <= hi:
                            self.warning(m.line_of("value"), f"corrupt value {value} does not fit {fdef['type']} "
                                                             f"field '{fld}' and will be truncated")

        elif kind in ("drop", "duplicate") and m.get("value") is not None:
            self.warning(m.line_of("value"), f"'value' is ignored for {kind} faults")
        if kind is not None and kind != "corrupt" and m.get("field") is not None:
            self.warning(m.line_of("field"), "'field' is only used by corrupt faults")
        if at_ms is not None and at_ms >= duration_ms:
            self.warning(m.line_of("at_ms"), f"fault at {at_ms} ms is at or after the end of the run "
                                             f"({duration_ms} ms) and will never fire")
        if at_ms is None or kind is None or service is None or message is None:
            return None
        if kind in ("delay_us", "corrupt") and value is None:
            return None
        if kind == "corrupt" and fld is None:
            return None
        return {"at_ms": at_ms, "kind": kind, "service": service, "message": message, "value": value,
                "count": count, "field": fld}

    def _mark(self, m: YMap, duration_ms: int) -> dict | None:
        self.check_keys(m, ("at_ms", "label"), "a mark")
        at_ms = self.integer(m, "at_ms", "mark at_ms", required=True, lo=0)
        label = self.text(m, "label", "mark label")
        if label is None or not label.strip():
            self.error(m.line, "a mark needs a non-empty 'label'")
            return None
        if "#" in label or "\n" in label or "\r" in label:
            self.error(m.line_of("label"), "mark label must be one line without '#'")
            return None
        if at_ms is not None and at_ms > duration_ms:
            self.warning(m.line_of("at_ms"), f"mark at {at_ms} ms is after the end of the run ({duration_ms} ms)")
        if at_ms is None:
            return None
        return {"at_ms": at_ms, "label": " ".join(label.split())}

    def _send(self, m: YMap, duration_ms: int) -> dict | None:
        self.check_keys(m, SEND_KEYS, "a send")
        at_us = self.integer(m, "at_us", "send at_us", required=True, lo=0)
        service = self._service_ref(m, "service", "send service", must_be_contracted=False)
        payload = None
        if "payload_hex" not in m or m["payload_hex"] is None:
            self.error(m.line, "a send needs 'payload_hex'")
        else:
            value = m["payload_hex"]
            raw = value if isinstance(value, str) else m.raw.get("payload_hex", str(value))
            text = "".join(str(raw).split()).lower()
            if text.startswith("0x"):
                text = text[2:]
            if not HEX_RE.match(text):
                self.error(m.line_of("payload_hex"), "payload_hex must be an even number of hex digits")
            else:
                payload = text
                nbytes = len(text) // 2
                if nbytes < 2:
                    self.error(m.line_of("payload_hex"), "payload must contain at least the 2-byte type header")
                    payload = None
                elif nbytes > EVIDENCE_PAYLOAD_MAX:
                    self.warning(m.line_of("payload_hex"), f"payload is {nbytes} bytes; only the first "
                                                           f"{EVIDENCE_PAYLOAD_MAX} are kept as evidence")
                if payload and service and self.services and service in self.services:
                    mtype = int.from_bytes(bytes.fromhex(payload[:4]), "little")
                    known = {x["type"]: x for x in self.services[service].get("messages") or []}
                    if mtype not in known:
                        self.warning(m.line_of("payload_hex"), f"payload type 0x{mtype:04x} is not a message of "
                                                               f"'{service}'; expect an unknown_type violation")
                    else:
                        spec = known[mtype]
                        if not spec["size_min"] <= nbytes <= spec["size_max"]:
                            self.warning(m.line_of("payload_hex"), f"payload is {nbytes} bytes but {spec['id']} "
                                                                   f"is {spec['size_min']}..{spec['size_max']}")
        if at_us is not None and at_us >= duration_ms * 1000:
            self.warning(m.line_of("at_us"), f"send at {at_us} us is after the end of the run and never happens")
        if at_us is None or service is None or payload is None:
            return None
        return {"at_us": at_us, "service": service, "payload_hex": payload}

    def _expect(self, m: YMap) -> dict | None:
        kinds = [k for k in EXPECT_KINDS if k in m]
        if len(kinds) != 1:
            self.error(m.line, "each expect entry needs exactly one of: no_violation, violation, max_latency_us")
            return None
        kind = kinds[0]
        self.check_keys(m, (kind, "message"), f"an expect {kind} entry")
        if kind == "max_latency_us":
            value = self.integer(m, kind, "max_latency_us", required=True, lo=1)
            if "message" not in m or m.get("message") in (None, "*"):
                self.error(m.line, "max_latency_us needs a specific 'message' (the request whose reply is timed)")
                return None
            message = self._message_ref(m, "message", "expect message", None, requests_only=True)
            if message is not None and self.available is not None and self.services:
                target = self._find_message(None, message)
                if target is not None and not target.get("reply"):
                    self.warning(m.line_of("message"), f"'{message}' has no reply in its contract, so its "
                                                       f"latency may never be measured")
            if value is None or message is None:
                return None
            return {"kind": kind, "rule": None, "message": message, "value": value}
        rule = self.name(m, kind, f"{kind} rule", maxlen=31)
        if rule is not None and not (rule in RULES or (rule == "*" and kind == "no_violation")):
            allowed = ", ".join(RULES)
            star = "'*' or " if kind == "no_violation" else ""
            self.error(m.line_of(kind), f"unknown rule '{rule}'; expected {star}one of {allowed}")
            rule = None
        message = self._message_ref(m, "message", "expect message", None)
        if rule is None or message is None:
            return None
        return {"kind": kind, "rule": rule, "message": message, "value": None}


# ---------------------------------------------------------------------------- KST rendering

def render_kst(model: dict) -> str:
    """KST v1 text for a validated scenario model."""
    lines = ["kst 1", f"name {model['name']}", f"duration_ms {model['duration_ms']}",
             f"trace {'on' if model.get('trace') else 'off'}"]
    for entry in model.get("launch") or []:
        prio = str(entry["priority"]) if entry.get("priority") is not None else "-"
        parts = ["launch", entry["component"], prio, "1" if entry.get("observe", True) else "0", entry["path"]]
        parts += list(entry.get("args") or [])
        lines.append(" ".join(parts))
    for service in model.get("stubs") or []:
        lines.append(f"stub {service}")
    for f in model.get("faults") or []:
        value = fmt_number(f["value"]) if f.get("value") is not None else "-"
        parts = ["fault", str(f["at_ms"]), f["kind"], f["service"], f["message"], value, str(f["count"])]
        if f.get("field"):
            parts.append(f["field"])
        lines.append(" ".join(parts))
    for mk in model.get("marks") or []:
        lines.append(f"mark {mk['at_ms']} {mk['label']}")
    for s in model.get("sends") or []:
        lines.append(f"send {s['at_us']} {s['service']} {s['payload_hex']}")
    for e in model.get("expect") or []:
        if e["kind"] == "max_latency_us":
            lines.append(f"expect max_latency_us {e['message']} {e['value']}")
        else:
            lines.append(f"expect {e['kind']} {e['rule']} {e['message']}")
    lines.append("end")
    return "\n".join(lines) + "\n"
