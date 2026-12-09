"""Differential test: the simulator's Python checker against the real C engine.

``keel.sim.checker`` is a port of ``target/engine/src/checker.c``.  This test compiles
libkeel-engine on the host with ``zig cc`` together with a small driver (written below), feeds
*identical* observation scripts through both, and requires every evidence event (msg, reply,
pulse, violation: rule, expected/observed/message text, evidence seqs, corr, decoded values) and
the final statistics to be equal.  The observation scripts are

* the exact observation streams the behavioural model produces for every demo scenario
  (recorded from :class:`keel.sim.model.Simulation`, including its 1 ms tick schedule), and
* a synthetic script that drives every violation rule and message variant, on a contract that
  uses every field type.

It also compares stub replies built by ``keel_contracts_build_stub_reply`` with
:meth:`keel.sim.kct.ServiceDef.build_stub_reply`.  Skipped when zig is not installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from conftest import EXAMPLES_DIR, PROJECT_DIR
from keel.sim.checker import (OBS_ERROR, OBS_PULSE, OBS_REPLY, OBS_SEND, Checker, Endpoint,
                              Observation)
from keel.sim.kct import parse_kct
from keel.sim.kst import parse_kst
from keel.sim.model import Simulation

ENGINE = PROJECT_DIR / "target" / "engine"

DRIVER_C = r"""
/* Replays an observation script through libkeel-engine and prints every event as JSON. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "keel_engine.h"

static void emit(void *ctx, const keel_event *ev)
{
    static char buf[16384];
    (void)ctx;
    if (keel_event_to_json(ev, "parity", buf, sizeof buf) < sizeof buf)
        printf("%s\n", buf);
}

static size_t unhex(const char *h, unsigned char *out, size_t cap)
{
    size_t n = 0;
    if (strcmp(h, "-") == 0)
        return 0;
    while (h[0] && h[1] && n < cap) {
        unsigned v;
        sscanf(h, "%2x", &v);
        out[n++] = (unsigned char)v;
        h += 2;
    }
    return n;
}

static void endpoint(keel_endpoint *e, const char *comp, long pid, long tid, long prio)
{
    memset(e, 0, sizeof *e);
    if (strcmp(comp, "-") != 0)
        strncpy(e->comp, comp, sizeof e->comp - 1);
    e->pid = (int32_t)pid;
    e->tid = (int32_t)tid;
    e->prio = (int32_t)prio;
}

int main(int argc, char **argv)
{
    static char text[1 << 20], line[16384];
    static unsigned char data[8192], reply[1024];
    char err[256];
    keel_contracts *c = NULL;
    keel_checker *k;
    keel_checker_stats st;
    size_t n;
    FILE *f;

    if (argc != 3 || (f = fopen(argv[1], "rb")) == NULL)
        return 2;
    n = fread(text, 1, sizeof text - 1, f);
    fclose(f);
    if (keel_contracts_parse(text, n, &c, err, sizeof err) != 0) {
        fprintf(stderr, "KCT rejected: %s\n", err);
        return 1;
    }
    k = keel_checker_new(c, 1, emit, NULL);
    if ((f = fopen(argv[2], "rb")) == NULL)
        return 2;
    while (fgets(line, sizeof line, f) != NULL) {
        char kind[4], service[160], sc[80], dc[80], hex[8192];
        unsigned long long t, corr;
        long status, code, value, sp, stid, sprio, dp, dtid, dprio;
        keel_observation o;
        if (line[0] == 'T') {
            sscanf(line, "T %llu", &t);
            keel_checker_tick(k, (uint64_t)t);
            continue;
        }
        if (line[0] == 'B') {
            int si, len;
            char mid[KEEL_NAME_MAX];
            size_t i;
            sscanf(line, "B %159s %8191s", service, hex);
            n = unhex(hex, data, sizeof data);
            si = keel_contracts_find_service(c, service);
            len = keel_contracts_build_stub_reply(c, (size_t)si, data, n, reply, sizeof reply, mid);
            printf("{\"stub\":%d,\"msg_id\":\"%s\",\"hex\":\"", len, len > 0 ? mid : "");
            for (i = 0; len > 0 && i < (size_t)len; i++)
                printf("%02x", reply[i]);
            printf("\"}\n");
            continue;
        }
        if (sscanf(line, "%3s %llu %159s %llu %ld %ld %ld %79s %ld %ld %ld %79s %ld %ld %ld %8191s",
                   kind, &t, service, &corr, &status, &code, &value, sc, &sp, &stid, &sprio,
                   dc, &dp, &dtid, &dprio, hex) != 16)
            return 3;
        memset(&o, 0, sizeof o);
        o.kind = kind[0] == 'S' ? KEEL_OBS_SEND : kind[0] == 'R' ? KEEL_OBS_REPLY :
                 kind[0] == 'P' ? KEEL_OBS_PULSE : KEEL_OBS_ERROR;
        o.t_ns = (uint64_t)t;
        strncpy(o.service, service, sizeof o.service - 1);
        endpoint(&o.src, sc, sp, stid, sprio);
        endpoint(&o.dst, dc, dp, dtid, dprio);
        o.corr = (uint64_t)corr;
        o.status = (int32_t)status;
        o.pulse_code = (int32_t)code;
        o.pulse_value = (int32_t)value;
        n = unhex(hex, data, sizeof data);
        o.data = n ? data : NULL;
        o.len = n;
        keel_checker_observe(k, &o);
    }
    fclose(f);
    keel_checker_get_stats(k, &st);
    printf("{\"stats\":[%llu,%llu,%llu,%llu,%llu]}\n", (unsigned long long)st.msgs,
           (unsigned long long)st.replies, (unsigned long long)st.pulses,
           (unsigned long long)st.violations_error, (unsigned long long)st.violations_warning);
    keel_checker_free(k);
    keel_contracts_free(c);
    return 0;
}
"""

KIND_CODES = {OBS_SEND: "S", OBS_REPLY: "R", OBS_PULSE: "P", OBS_ERROR: "E"}


def _zig() -> str | None:
    found = shutil.which("zig")
    if found:
        return found
    pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if pkgs.is_dir():
        for hit in pkgs.rglob("zig.exe"):
            return str(hit)
    return None


@pytest.fixture(scope="module")
def driver(tmp_path_factory) -> Path:
    zig = _zig()
    if zig is None:
        pytest.skip("zig is not installed; cannot build libkeel-engine on the host")
    out = tmp_path_factory.mktemp("parity")
    src = out / "parity_driver.c"
    src.write_text(DRIVER_C, encoding="utf-8")
    exe = out / ("parity_driver.exe" if os.name == "nt" else "parity_driver")
    srcs = [str(p) for p in sorted((ENGINE / "src").glob("*.c"))] + [str(src)]
    proc = subprocess.run([zig, "cc", "-std=c99", "-O1", "-I", str(ENGINE / "include"),
                           "-I", str(ENGINE / "src"), "-o", str(exe), *srcs],
                          capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return exe


# ---------------------------------------------------------------------------------- scripting


def _ep(e: Endpoint) -> str:
    return f"{e.comp or '-'} {e.pid} {e.tid} {e.prio}"


def _script_line(item: tuple[str, object]) -> str:
    kind, payload = item
    if kind == "tick":
        return f"T {payload}"
    if kind == "stub":
        service, data = payload  # type: ignore[misc]
        return f"B {service} {data.hex() or '-'}"
    o: Observation = payload  # type: ignore[assignment]
    return (f"{KIND_CODES[o.kind]} {o.t_ns} {o.service} {o.corr} {o.status} {o.pulse_code} "
            f"{o.pulse_value} {_ep(o.src)} {_ep(o.dst)} {o.data.hex() or '-'}")


def _run_c(driver: Path, kct: str, items: list, tmp_path: Path) -> list[dict]:
    kct_path, script = tmp_path / "bundle.kct", tmp_path / "script.txt"
    kct_path.write_text(kct, encoding="utf-8", newline="\n")
    script.write_text("\n".join(_script_line(i) for i in items) + "\n", encoding="utf-8", newline="\n")
    proc = subprocess.run([str(driver), str(kct_path), str(script)], capture_output=True,
                          text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def _run_py(kct: str, items: list) -> list[dict]:
    contracts = parse_kct(kct)
    out: list[dict] = []
    seq = iter(range(1, 1 << 62))
    checker = Checker(contracts, lambda: next(seq),
                      lambda ev: out.append({"seq": ev["seq"], "t_ns": ev["t_ns"], "kind": ev["kind"],
                                             "run_id": "parity", "simulated": False,
                                             **{k: v for k, v in ev.items()
                                                if k not in ("seq", "t_ns", "kind")}}))
    for kind, payload in items:
        if kind == "tick":
            checker.tick(payload)  # type: ignore[arg-type]
        elif kind == "stub":
            service, data = payload  # type: ignore[misc]
            status, reply, rid = contracts.service(service).build_stub_reply(data)
            out.append({"stub": len(reply) if status > 0 else status, "msg_id": rid if status > 0 else "",
                        "hex": reply.hex() if status > 0 else ""})
        else:
            checker.observe(payload)  # type: ignore[arg-type]
    s = checker.stats
    out.append({"stats": [s.msgs, s.replies, s.pulses, s.violations_error, s.violations_warning]})
    return out


_STRERROR = re.compile(r"(failed(?: after [0-9.]+ [mu]s)?: ).*( \(errno \d+\))$")


def _normalise(ev: dict) -> dict:
    """strerror() texts come from the C library the engine is linked with (the host's, in this
    test, not QNX's); everything else must match byte for byte."""
    if ev.get("rule") == "transport.error":
        ev = dict(ev, message=_STRERROR.sub(r"\1<strerror>\2", ev["message"]))
    return ev


def _assert_same(c_events: list[dict], py_events: list[dict]) -> None:
    assert len(c_events) == len(py_events), (len(c_events), len(py_events))
    for c_ev, py_ev in zip(c_events, py_events):
        c_ev, py_ev = _normalise(c_ev), _normalise(py_ev)
        assert list(c_ev) == list(py_ev), (c_ev, py_ev)          # same keys, same order
        assert c_ev == py_ev, (c_ev, py_ev)


# ------------------------------------------------------------------------------- demo traffic


def _recording(scenario_name: str) -> tuple[str, list]:
    from keel.workspace import Workspace
    ws = Workspace(EXAMPLES_DIR)
    entry = ws.scenario(scenario_name)
    assert entry is not None and entry.result.ok
    kct = ws.bundle_kct(entry.result.model["contracts"])
    sim = Simulation(parse_kct(kct), parse_kst(entry.result.kst), "parity", {})
    sim.recording = []
    sim.build()
    return kct, sim.recording


@pytest.mark.parametrize("scenario", ["nominal", "priority_inversion", "priority_fixed", "clamp_bug",
                                      "protocol_skip_init", "stubbed_brake", "fault_injection"])
def test_demo_observations_produce_identical_evidence(driver, tmp_path, scenario):
    kct, items = _recording(scenario)
    c_events = _run_c(driver, kct, items, tmp_path)
    py_events = _run_py(kct, items)
    _assert_same(c_events, py_events)
    assert sum(1 for e in c_events if e.get("kind") == "msg") > 100


# ----------------------------------------------------------------------------- every rule

EDGE_KCT = """kct 1
service test/edge edge
msg PING type 0x3000 size 8 24 reply PONG within_us 1000 min_prio 20
field PING ver u8 2 eq 3
field PING mode i8 3 oneof -1,0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25
field PING ctr u32 4 monotonic
field PING big u64 8 range 0 0xFFFFFFFFFFFFFFF0
field PING x f64 16 range -1.5 1e300 monotonic
msg FIRE type 0x3001 size 8 8
field FIRE level f32 4 range 0.25 9.81
rmsg PONG type 0x3080 size 8 8
field PONG status i16 2 oneof 0,1
field PONG ctr u32 4 monotonic
rmsg OTHER type 0x3081 size 4 4
stub PONG ctr $req.ctr
pulse TICK code 5 period_us 2000 jitter_us 100
pulse ONCE code 6
state initial off
trans off PING on
trans on FIRE done
end
service test/plain plain
msg ECHO type 0x10 size 2 2
end
"""

CLIENT = Endpoint("client", 300, 3, 25)
SERVER = Endpoint("server", 301, -1, -1)
ANON = Endpoint("", 302, 1, 5)
NOBODY = Endpoint("", -1, -1, 4)


def _ping(ver=3, mode=0, ctr=1, big=7, x=0.5, size=24) -> bytes:
    b = struct.pack("<HBbIQd", 0x3000, ver, mode, ctr, big, x)
    return b[:size] if size <= len(b) else b + bytes(size - len(b))


def _pong(status=0, ctr=1, rtype=0x3080, size=8) -> bytes:
    b = struct.pack("<HhI", rtype, status, ctr)
    return b[:size] if size <= len(b) else b + bytes(size - len(b))


def _edge_items() -> list:
    items: list = []
    t = 0
    corr = 0

    def send(data: bytes, src=CLIENT, svc="test/edge", **kw) -> int:
        nonlocal t, corr
        t += 100_000
        corr += 1
        items.append(("obs", Observation(OBS_SEND, t, svc, src, SERVER, corr=corr, data=data, **kw)))
        return corr

    def reply(c: int, data: bytes, dt=200_000, status=0, svc="test/edge", kind=OBS_REPLY) -> None:
        nonlocal t
        t += dt
        items.append(("obs", Observation(kind, t, svc, CLIENT, SERVER, corr=c, status=status, data=data)))

    def pulse(code: int, dt: int, value: int = 0, svc="test/edge") -> None:
        nonlocal t
        t += dt
        items.append(("obs", Observation(OBS_PULSE, t, svc, CLIENT, pulse_code=code, pulse_value=value)))

    def tick(dt: int) -> None:
        nonlocal t
        t += dt
        items.append(("tick", t))

    # FIRE while 'off': protocol.order (no prior transition) + clean f32 range at its bound.
    reply(send(struct.pack("<HHf", 0x3001, 0, 9.81)[:4]), b"")   # 4-byte FIRE: level cut off
    c = send(_ping())                                            # clean PING: off -> on
    reply(c, _pong(ctr=1))
    reply(send(_ping(ver=4, mode=30, ctr=1, big=0xFFFFFFFFFFFFFFFF, x=float("nan"))),
          _pong(status=7, ctr=1))                                 # eq, oneof (truncated set), monotonic,
    #                                                               u64 range, NaN range+monotonic,
    #                                                               reply.field oneof + monotonic
    reply(send(_ping(ctr=5, x=-2.25), src=ANON), _pong(ctr=9), dt=3_000_000)   # prio (pid), late
    c = send(_ping(ctr=6, x=1e301), src=NOBODY)                  # prio ("the sender"), range hi
    tick(500_000)
    tick(1_000_000)                                              # late, but within the grace
    tick(100_000_000)                                            # timing.no_reply (1 ms + 100 ms)
    reply(c, _pong(ctr=10), dt=50_000)                           # recorded, not re-reported
    reply(send(_ping(ctr=7, size=12)), _pong(ctr=11, size=6))    # size, reply.size
    reply(send(_ping(ctr=8)), _pong(rtype=0x3081, size=4))       # reply.type (known other reply)
    reply(send(_ping(ctr=9)), _pong(rtype=0x3999))               # reply.type (unknown type)
    reply(send(_ping(ctr=10)), b"\x80")                          # 1-byte reply: reply.size
    reply(send(_ping(ctr=11)), b"", status=-260)                 # reply with error status
    reply(send(_ping(ctr=12)), b"", status=-3, kind=OBS_ERROR)   # transport error observation
    reply(9999, b"", status=-89, kind=OBS_ERROR)                 # error for an unknown send
    reply(9998, _pong(ctr=1))                                    # unpaired reply (checked by type)
    reply(send(b"\x01"), b"")                                    # 1-byte request
    reply(send(struct.pack("<HI", 0x3080, 0)), b"")              # a reply type sent as request
    reply(send(struct.pack("<HI", 0x3555, 0)), b"")              # unknown type
    reply(send(struct.pack("<HHf", 0x3001, 0, 12.5)), b"")       # FIRE: on -> done, range
    reply(send(_ping(ctr=13)), _pong(ctr=12))                    # PING in final state 'done'
    reply(send(b"\x10\x00", svc="test/plain"), b"", svc="test/plain")   # service without protocol
    reply(send(b"\x10\x00\x00", svc="test/plain"), b"", svc="test/plain", status=-4, kind=OBS_ERROR)
    reply(send(b"\x10\x00", svc="test/nocontract"), b"\x00\x00", svc="test/nocontract")
    reply(77, b"", status=-5, svc="test/nocontract", kind=OBS_ERROR)
    pulse(5, 100_000, 1)
    pulse(5, 2_050_000, 2)                                       # within jitter
    pulse(5, 2_400_000, 3)                                       # pulse.period (late)
    pulse(5, 1_000_000, 4)                                       # pulse.period (early)
    tick(2_000_000)
    tick(1_000_000)                                              # pulse.missing, once per gap
    pulse(5, 500_000, 5)                                         # period violation cites missing
    pulse(6, 300_000, 6)                                         # pulse without period
    pulse(9, 300_000, 7)                                         # unknown pulse code
    pulse(1, 300_000, 8, svc="test/nocontract")                  # pulse to an unknown service
    tick(5)                                                      # sub-10 us durations
    reply(send(_ping(ctr=100)), _pong(ctr=50), dt=5_000)
    # Stub replies: copied field, defaults, short and unknown requests.
    for data in (_ping(ctr=0xDEADBEEF), _ping(size=6), struct.pack("<HHf", 0x3001, 0, 1.0),
                 struct.pack("<H", 0x3555), b"\x00"):
        items.append(("stub", ("test/edge", data)))
    return items


def test_every_rule_and_message_variant_matches_the_engine(driver, tmp_path):
    items = _edge_items()
    c_events = _run_c(driver, EDGE_KCT, items, tmp_path)
    py_events = _run_py(EDGE_KCT, items)
    _assert_same(c_events, py_events)
    rules = {e["rule"] for e in c_events if e.get("kind") == "violation"}
    assert rules == {"size", "unknown_type", "field.eq", "field.range", "field.oneof",
                     "field.monotonic", "reply.type", "reply.size", "reply.field",
                     "timing.reply_within", "timing.no_reply", "pulse.period", "pulse.missing",
                     "protocol.order", "prio.min", "transport.error"}
