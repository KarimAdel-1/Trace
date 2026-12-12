"""Differential test: the simulator's Python checker against the real C engine.

``trace_qnx.sim.checker`` is a port of ``target/engine/src/checker.c``.  This test compiles
libtrace-engine on the host with ``zig cc`` together with a small driver (written below), feeds
*identical* observation scripts through both, and requires every evidence event (msg, reply,
pulse, violation: rule, expected/observed/message text, evidence seqs, corr, decoded values) and
the final statistics to be equal.  The observation scripts are

* the exact observation streams the behavioural model produces for every demo scenario
  (recorded from :class:`trace_qnx.sim.model.Simulation`, including its 1 ms tick schedule), and
* a synthetic script that drives every violation rule and message variant, on a contract that
  uses every field type.

It also compares stub replies built by ``trc_contracts_build_stub_reply`` with
:meth:`trace_qnx.sim.kct.ServiceDef.build_stub_reply`.  Skipped when zig is not installed.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from conftest import EXAMPLES_DIR, PROJECT_DIR
from trace_qnx.sim.checker import (OBS_ERROR, OBS_PULSE, OBS_REPLY, OBS_SEND, Checker, Endpoint,
                              Observation)
from trace_qnx.sim.kct import parse_kct
from trace_qnx.sim.kst import parse_kst
from trace_qnx.sim.model import Simulation

ENGINE = PROJECT_DIR / "target" / "engine"

DRIVER_C = r"""
/* Replays an observation script through libtrace-engine and prints every event as JSON. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "trc_engine.h"

static void emit(void *ctx, const trc_event *ev)
{
    static char buf[16384];
    (void)ctx;
    if (trc_event_to_json(ev, "parity", buf, sizeof buf) < sizeof buf)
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

static void endpoint(trc_endpoint *e, const char *comp, long pid, long tid, long prio)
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
    trc_contracts *c = NULL;
    trc_checker *k;
    trc_checker_stats st;
    size_t n;
    FILE *f;

    if (argc != 3 || (f = fopen(argv[1], "rb")) == NULL)
        return 2;
    n = fread(text, 1, sizeof text - 1, f);
    fclose(f);
    if (trc_contracts_parse(text, n, &c, err, sizeof err) != 0) {
        fprintf(stderr, "KCT rejected: %s\n", err);
        return 1;
    }
    k = trc_checker_new(c, 1, emit, NULL);
    if ((f = fopen(argv[2], "rb")) == NULL)
        return 2;
    while (fgets(line, sizeof line, f) != NULL) {
        char kind[4], service[160], sc[80], dc[80], hex[8192];
        unsigned long long t, corr;
        long status, code, value, sp, stid, sprio, dp, dtid, dprio;
        trc_observation o;
        if (line[0] == 'T') {
            sscanf(line, "T %llu", &t);
            trc_checker_tick(k, (uint64_t)t);
            continue;
        }
        if (line[0] == 'X') {
            long pid;
            sscanf(line, "X %ld", &pid);
            trc_checker_sender_exited(k, (int32_t)pid);
            continue;
        }
        if (line[0] == 'B') {
            int si, len;
            char mid[TRC_NAME_MAX];
            size_t i;
            sscanf(line, "B %159s %8191s", service, hex);
            n = unhex(hex, data, sizeof data);
            si = trc_contracts_find_service(c, service);
            len = trc_contracts_build_stub_reply(c, (size_t)si, data, n, reply, sizeof reply, mid);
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
        o.kind = kind[0] == 'S' ? TRC_OBS_SEND : kind[0] == 'R' ? TRC_OBS_REPLY :
                 kind[0] == 'P' ? TRC_OBS_PULSE : TRC_OBS_ERROR;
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
        trc_checker_observe(k, &o);
    }
    fclose(f);
    trc_checker_get_stats(k, &st);
    printf("{\"stats\":[%llu,%llu,%llu,%llu,%llu]}\n", (unsigned long long)st.msgs,
           (unsigned long long)st.replies, (unsigned long long)st.pulses,
           (unsigned long long)st.violations_error, (unsigned long long)st.violations_warning);
    trc_checker_free(k);
    trc_contracts_free(c);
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
        pytest.skip("zig is not installed; cannot build libtrace-engine on the host")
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
    if kind == "exit":
        return f"X {payload}"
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
    # The engine writes UTF-8 JSON; decode it as such, not with the locale's code page.
    proc = subprocess.run([str(driver), str(kct_path), str(script)], capture_output=True,
                          encoding="utf-8", timeout=300)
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
        elif kind == "exit":
            checker.sender_exited(payload)  # type: ignore[arg-type]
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
    from trace_qnx.workspace import Workspace
    ws = Workspace(EXAMPLES_DIR)
    entry = ws.scenario(scenario_name)
    assert entry is not None and entry.result.ok
    kct = ws.bundle_kct(entry.result.model["contracts"])
    sim = Simulation(parse_kct(kct), parse_kst(entry.result.kst), "parity", {})
    sim.recording = []
    sim.build()
    return kct, sim.recording


@pytest.mark.parametrize("scenario", ["nominal", "priority_inversion", "priority_fixed",
                                      "priority_overcorrected", "clamp_bug",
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
service test/header header type_at 6
msg MOVE type 1 size 12 12 reply ACK within_us 1000
field MOVE magic u32 0 eq 0x56435243
field MOVE seq u32 8 monotonic
rmsg ACK type 1 size 12 12
field ACK seq u32 8
stub ACK seq $req.seq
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

    def pulse(code: int, dt: int, value: int = 0, svc="test/edge", src=CLIENT) -> None:
        nonlocal t
        t += dt
        items.append(("obs", Observation(OBS_PULSE, t, svc, src, pulse_code=code, pulse_value=value)))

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
    # A service whose type sits behind a magic number, with type 1 for both request and reply.
    def move(seq=1, mtype=1, magic=0x56435243) -> bytes:
        return struct.pack("<IHHI", magic, 1, mtype, seq)
    hdr = {"svc": "test/header"}
    reply(send(move(), **hdr), move(), **hdr)
    reply(send(move(1, magic=7), **hdr), move(2), dt=2_000_000, **hdr)   # eq, monotonic, late
    reply(send(move(3), **hdr), move(3, mtype=2), **hdr)                 # reply.type
    reply(send(move(4), **hdr), move(4)[:7], **hdr)                      # reply too short for a type
    reply(send(move(5)[:7], **hdr), b"", **hdr)                          # request too short for a type
    reply(send(move(6, mtype=9), **hdr), move(6), **hdr)                 # unknown type
    items.append(("stub", ("test/header", move(0xABCD))))
    items.append(("stub", ("test/header", move()[:7])))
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
    pulse(5, 100_000, 9)
    items.append(("exit", 999))                                  # another process: no effect
    items.append(("exit", CLIENT.pid))                           # the TICK sender exits
    tick(10_000_000)                                             # not missing: sender is gone
    pulse(5, 100_000, 10)                                        # late record from the same pid
    tick(10_000_000)                                             # still quiet
    pulse(5, 100_000, 11, src=ANON)                              # a new sender re-arms the check
    tick(3_000_000)                                              # pulse.missing again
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


# ------------------------------------------------------------------- random differential streams
#
# Seeded random observation streams, fed to both checkers.  They cover what hand-written scripts
# miss: out-of-order and unpaired replies, reused corr values, time going backwards, gaps of
# minutes, timestamps near UINT64_MAX, errno values down to INT32_MIN, NaN/inf/denormal floats,
# payloads shorter and longer than declared, reply types sent as requests, overflow of the
# 1024-entry pending table, and contract text with CRLF line endings, tabs and trailing comments.

WIDE_KCT = (
    "kct 1   # header comment\n"
    "service\tsvc/wide\twide\n"
    "msg\tW\ttype 0x4000 size 2 64 reply WR within_us 1 # 1 us deadline\n"
    "field W a i64 2 range -9223372036854775808 9223372036854775807\n"
    "field W b u64 10 eq 18446744073709551615\n"
    "field W c i16 18 range -5 5 monotonic\n"
    "field W d f32 20 oneof 0.1,0.2,0.5 monotonic\n"
    "field W e i32 24 eq -1\n"
    "field W f f64 28 range -1e-300 1e-300\n"
    "msg N type 0x4001 size 2 2\n"
    "rmsg WR type 0x4080 size 2 40\n"
    "field WR s u8 2 range 3 7\n"
    "field WR t i8 3 eq -4\n"
    "field WR u u16 4 oneof 9,10\n"
    "field WR v u32 8\n"
    "field WR w i64 16\n"
    "field WR x f32 24 range 1 2\n"
    "stub WR v $req.a\n"
    "stub WR w $req.b\n"
    "stub WR x 1.5\n"
    "pulse P0 code 0 period_us 1 jitter_us 0\n"
    "pulse PN code -128\n"
    "pulse PX code 127 period_us 4294967295000 jitter_us 4294967295000\n"
    "state initial a\n"
    "trans a W b\n"
    "trans b W a\n"
    "trans b N b\n"
    "end\n"
)

FUZZ_BUNDLES = {
    "demo": (ENGINE / "tests" / "data" / "brake_by_wire.kct").read_text(encoding="utf-8"),
    "edge_crlf": EDGE_KCT.replace("\n", "\r\n"),
    "wide": WIDE_KCT,
    "wide_crlf_tabs": WIDE_KCT.replace(" ", "\t").replace("\n", " \t# trailing\r\n"),
}

_FLOAT_SPECIALS = (math.nan, math.inf, -math.inf, -0.0, 5e-324, 1.7976931348623157e308, 9.81,
                   3.4028234663852886e38, 1e39, 1.401298464324817e-45)
_COMPS = ("fusion", "brake_ctrl", "", "radar", 'k"e\\l\x01é', "x" * 63)
UINT64_MAX = (1 << 64) - 1


class _StreamGen:
    def __init__(self, contracts, seed: int) -> None:
        import random
        self.rng = random.Random(seed)
        self.contracts = contracts
        self.t = 0
        self.next_corr = 0
        self.open: list[int] = []
        self.ctr = 0
        self.items: list = []

    def _time(self) -> int:
        r = self.rng.random()
        if r < 0.004:
            self.t = UINT64_MAX - self.rng.randrange(10**9)          # near the end of time
        elif r < 0.02 and self.t > 0:
            self.t = max(self.t - self.rng.randrange(50_000_000), 0)  # backwards
        elif r < 0.03:
            self.t += self.rng.randrange(10**6) * 10**6             # gap of up to ~17 minutes
        elif self.t < UINT64_MAX - 30_000_000:
            self.t += self.rng.randrange(30_000_000)
        self.t = min(self.t, UINT64_MAX)
        return self.t

    def _endpoint(self) -> Endpoint:
        rng = self.rng
        prio = -1 if rng.random() < 0.1 else rng.randrange(64)
        return Endpoint(rng.choice(_COMPS), rng.randrange(-1, 100000), rng.randrange(-1, 64), prio)

    def _payload(self, m) -> bytes:
        rng = self.rng
        if m is None:
            return rng.randbytes(rng.randrange(24))
        if rng.random() < 0.85:
            size = m.size_min + rng.randrange(min(m.size_max - m.size_min, 300) + 1)
        else:
            size = rng.randrange(300)
        buf = bytearray(rng.randbytes(size))
        if size >= 2:
            struct.pack_into("<H", buf, 0, m.type)
        for fd in m.fields:
            if not fd.fits(size) or rng.random() < 0.3:
                continue
            choice = rng.random()
            if fd.eq is not None and choice < 0.6:
                fd.encode(buf, fd.eq)
            elif fd.range is not None and choice < 0.5:
                fd.encode(buf, rng.choice(fd.range))
            elif fd.oneof and choice < 0.6:
                fd.encode(buf, rng.choice(fd.oneof))
            elif fd.is_float and choice < 0.4:
                fd.write(buf, rng.choice(_FLOAT_SPECIALS))
            elif fd.monotonic and choice < 0.8:
                self.ctr += 1 if rng.random() < 0.8 else -rng.randrange(3)
                fd.write(buf, self.ctr)
        return bytes(buf)

    def build(self, n: int, burst: bool) -> list:
        rng = self.rng
        for _ in range(n):
            svc = rng.choice(self.contracts.services) if rng.random() < 0.88 else None
            name = svc.name if svc else "unknown/svc"
            msgs = list(svc.messages.values()) if svc else []
            r = rng.random()
            if r < 0.40:
                m = rng.choice(msgs) if msgs and rng.random() < 0.9 else None
                if self.open and rng.random() < 0.1:
                    corr = rng.choice(self.open)                        # corr reuse
                elif rng.random() < 0.02:
                    corr = rng.randrange(UINT64_MAX + 1)
                else:
                    self.next_corr += 1
                    corr = self.next_corr
                self.open.append(corr)
                self.items.append(("obs", Observation(OBS_SEND, self._time(), name, self._endpoint(),
                                                      self._endpoint(), corr=corr,
                                                      data=self._payload(m))))
            elif r < 0.75:
                m = rng.choice(msgs) if msgs and rng.random() < 0.9 else None
                kind = OBS_ERROR if rng.random() < 0.08 else OBS_REPLY
                status = -rng.randrange(400) if rng.random() < 0.1 else rng.randrange(16)
                if rng.random() < 0.01:
                    status = -(1 << 31)
                if self.open and rng.random() < 0.9:
                    corr = self.open.pop(rng.randrange(len(self.open)))  # out of order
                else:
                    corr = rng.randrange(UINT64_MAX + 1)
                data = b"" if kind == OBS_ERROR and rng.random() < 0.5 else self._payload(m)
                self.items.append(("obs", Observation(kind, self._time(), name, self._endpoint(),
                                                      self._endpoint(), corr=corr, status=status,
                                                      data=data)))
            elif r < 0.92:
                pulses = svc.pulses if svc else []
                if pulses and rng.random() < 0.85:
                    code = rng.choice(pulses).code
                elif rng.random() < 0.1:
                    code = rng.randrange(-(1 << 31), 1 << 31)
                else:
                    code = rng.randrange(-128, 128)
                self.items.append(("obs", Observation(OBS_PULSE, self._time(), name, self._endpoint(),
                                                      pulse_code=code,
                                                      pulse_value=rng.randrange(-(1 << 31), 1 << 31))))
            elif r < 0.99:
                now = self._time() if rng.random() < 0.9 else rng.randrange(UINT64_MAX + 1)
                self.items.append(("tick", now))
            elif svc is not None and msgs:
                self.items.append(("stub", (svc.name, self._payload(rng.choice(msgs)))))
        if burst:                                     # overflow the 1024-entry pending table
            svc = self.contracts.services[0]
            first = next(m for m in svc.messages.values() if not m.is_reply)
            for i in range(1100):
                self.items.append(("obs", Observation(OBS_SEND, self._time(), svc.name, CLIENT,
                                                      SERVER, corr=(1 << 40) + i,
                                                      data=struct.pack("<H", first.type))))
            for i in range(0, 1100, 3):
                self.items.append(("obs", Observation(OBS_REPLY, self._time(), svc.name, CLIENT,
                                                      SERVER, corr=(1 << 40) + i, data=b"")))
        self.items.append(("tick", self.t))
        return self.items


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("bundle", sorted(FUZZ_BUNDLES))
def test_random_observation_streams_match_the_engine(driver, tmp_path, bundle, seed):
    kct = FUZZ_BUNDLES[bundle]
    items = _StreamGen(parse_kct(kct), seed * 7919 + len(bundle)).build(1500, burst=seed == 3)
    c_events = _run_c(driver, kct, items, tmp_path)
    py_events = _run_py(kct, items)
    _assert_same(c_events, py_events)
    assert sum(1 for e in c_events if e.get("kind") == "violation") > 20


def test_saturating_time_arithmetic_matches_the_engine(driver, tmp_path):
    """Timestamps near UINT64_MAX and differences beyond INT64_MAX: deadlines saturate rather
    than wrap (no timing.no_reply stamped before its request, none fired early), latencies and
    pulse intervals clamp to INT64_MAX instead of turning negative."""
    kct = FUZZ_BUNDLES["demo"]
    init = struct.pack("<HH", 0x2000, 1)
    ack = struct.pack("<HHI", 0x2081, 0, 0)
    items = [
        ("obs", Observation(OBS_SEND, UINT64_MAX - 1000, "trace_demo/brake_ctrl", CLIENT, SERVER,
                            corr=1, data=init)),
        ("tick", 1000),                     # a wrapped deadline would fire here
        ("tick", UINT64_MAX),               # the saturated one fires here
        ("obs", Observation(OBS_SEND, 5, "trace_demo/brake_ctrl", CLIENT, SERVER, corr=2, data=init)),
        ("obs", Observation(OBS_REPLY, UINT64_MAX, "trace_demo/brake_ctrl", CLIENT, SERVER, corr=2,
                            data=ack)),
        ("obs", Observation(OBS_PULSE, 0, "trace_demo/fusion", CLIENT, pulse_code=1)),
        ("obs", Observation(OBS_PULSE, UINT64_MAX, "trace_demo/fusion", CLIENT, pulse_code=1)),
        ("obs", Observation(OBS_PULSE, UINT64_MAX - 5, "trace_demo/fusion", CLIENT, pulse_code=1)),
        ("tick", UINT64_MAX),
    ]
    c_events = _run_c(driver, kct, items, tmp_path)
    _assert_same(c_events, _run_py(kct, items))
    no_reply = [e for e in c_events if e.get("rule") == "timing.no_reply"]
    assert [e["t_ns"] for e in no_reply] == [UINT64_MAX]
    reply = next(e for e in c_events if e.get("kind") == "reply")
    assert reply["latency_ns"] == (1 << 63) - 1
    assert any(e.get("rule") == "timing.reply_within" for e in c_events)
    intervals = [e.get("interval_ns") for e in c_events if e.get("kind") == "pulse"]
    assert intervals == [None, (1 << 63) - 1, 0]
