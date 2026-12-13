# Trace — Architecture

> **Trace**: contract-based integration validation for QNX 8.0 systems.
> Declare how components are supposed to talk. Trace watches them actually talk on a real QNX target,
> proves where they disagree with timestamped evidence, stands in for components that don't exist yet,
> and turns every confirmed failure into a deterministic regression test.

Hackathon category: **Developer Tooling & Host Tools** (QNX Global Hackathon, SDP 8.0).

## 1. Problem

QNX systems are built from independently developed processes that communicate by synchronous
message passing (`MsgSend` / `MsgReceive` / `MsgReply`) and pulses. QNX's own documentation
names the integration problem: components arrive at different times, so full integration testing
is late, and interface assumptions (message layout, value ranges, ordering, reply deadlines,
priorities) live in people's heads and header comments.

QNX already ships excellent *inspection* tools — Momentics debugger/profiler/unit-test/coverage,
System Profiler for `.kev` kernel traces, the VS Code Toolkit. What none of them provide is a
**machine-checkable statement of what the integration is supposed to do**, checked continuously
against the running system, with evidence and regression output. Trace is that layer. It
complements System Profiler (Trace inserts its scenario markers into the kernel trace and hands you
the `.kev`), it does not replace it.

## 2. What Trace does (product surface)

1. **Contracts** — a YAML contract per service: message types, byte layouts, field constraints
   (eq / range / oneof / monotonic), sizes, reply type, reply deadline, minimum sender priority,
   pulse periods and jitter, and a protocol state machine (legal message order).
2. **Observe on target** — `libtrace-shim.so` is `LD_PRELOAD`ed into unmodified component binaries.
   It interposes `name_attach`, `name_open`, `MsgSend*`, `MsgReceive*`, `MsgReply*`, `MsgSendPulse*`
   and records every message with `CLOCK_MONOTONIC` timestamps, pid/tid, priority, and payload into
   a shared-memory ring. No proxy hop, so measured latency is the real latency.
3. **Check deterministically** — `trace-agent` drains the rings and feeds observations into the
   portable C contract engine (`libtrace-engine`), which emits evidence events and violations.
   Pass/fail is pure deterministic code. AI never decides an outcome.
4. **Stub missing components** — if a scenario says `stub brake_ctrl`, the agent `name_attach`es that
   service itself and replies exactly as the contract says, so integration can start before every
   component exists.
5. **Inject faults** — delay, drop, corrupt a field, duplicate — applied inside the shim at precise
   times, to prove that timing and error handling hold up.
6. **Kernel-trace correlation** — the agent can run `tracelogger` during a run and inserts
   `TraceEvent()` user string events for every scenario step and violation, so the `.kev` opened in
   System Profiler lines up with Trace's evidence.
   **Cause of a late reply** (`trace why`): the host reads the `.kev` itself (`kev.py`). The markers tie the
   two clocks together, which locates the late request on the kernel timeline. `why.py` then sums which
   threads were RUNNING while the server or client was READY, and reports the priority each ran
   at, where it was inherited from, and Trace's own share. If the server was blocked instead, the trace's
   send events name the process it waited for.
   **Priority search** (`trace tune`): `tune.py` repeats a scenario with one component at different
   priorities, starting beside the priorities already in use, and bisects to the edges of the range in which
   every contract holds.
   **AI experiments** (`trace fix`): `fix.py` gives a model the measurements and gets back a priority change with a
   prediction. Code checks the proposal (observed components only, 1 to 63, not tried before), runs it, and returns the
   result to the model. Only the contract engine can accept a change.
7. **Evidence & regression** — every run is stored (SQLite) with all events. A failing run becomes a
   regression scenario in one click: same launch set, same faults, same recorded input sequence
   (replayed deterministically by the agent), with `expect` assertions.
8. **Trace Studio** — a polished local web app: contract registry, live swimlane timeline of
   message traffic with latency-vs-deadline bars, violation inspector with raw bytes and decoded
   fields, run history and diffs, regression generator, HTML evidence report export.
9. **AI assist (optional, clearly labelled)** — an OpenAI model drafts contracts from requirements text or a
   C header, and writes a failure explanation whose every claim cites evidence event sequence numbers
   and carries a confidence label. Never the source of truth.

## 3. Host / target boundary

```
 HOST (Windows/Linux/macOS)                          TARGET (QNX 8.0: QEMU x86_64 or RPi 5 aarch64)
 ┌───────────────────────────────┐   TCP :7878     ┌─────────────────────────────────────────────┐
 │ trace CLI (Python)             │  line protocol  │ trace-agent                                   │
 │  compile YAML → KCT / KST     │ ─────────────►  │  control thread (TCP)                        │
 │  run / regress / report       │ ◄─────────────  │  ring drain thread (high prio)               │
 │ trace server (HTTP :8787, SSE) │  JSON-lines     │  libtrace-engine (contract checker)           │
 │ Trace Studio (React, static)   │  evidence       │  stub servers (name_attach + MsgReceive)     │
 │ SQLite evidence store         │                 │  scenario executor (posix_spawn + faults)    │
 │ AI assist (OpenAI, optional)  │                 │  tracelogger + TraceEvent markers            │
 │ Simulator (same protocol)     │                 │        ▲ shm rings (/trc_ring_<pid>)         │
 └───────────────────────────────┘                 │  components + LD_PRELOAD=libtrace-shim.so     │
                                                   └─────────────────────────────────────────────┘
```

The **simulator** (`trace sim`) speaks the exact agent protocol so the host and Studio can be
developed and demonstrated without a target. Anything produced by the simulator is labelled
`SIMULATED` everywhere (event field `"simulated": true`, Studio banner, report watermark).

## 4. Repository layout and ownership

```
project/
  README.md  LICENSE (Apache-2.0)  .gitignore
  docs/            ARCHITECTURE.md  PROTOCOL.md  (+ QNX_SETUP.md, DEMO.md, SUBMISSION.md)
  target/
    Makefile  common.mk           # qcc builds for x86_64 and aarch64le; `make host-test` uses zig cc
    engine/include/trc_engine.h  # FROZEN public API (see file)
    engine/src/*.c                # pure C99, no OS calls; host-testable
    engine/tests/*.c              # unit tests, run on host with zig cc
    agent/*.c                     # trace-agent (QNX)
    shim/*.c                      # libtrace-shim.so (QNX, LD_PRELOAD)
    common/trc_ring.h            # shm ring layout shared by shim and agent
    demo/*.c                      # brake-by-wire demo components (QNX)
    compat/                       # minimal QNX API stub headers for host syntax-checking ONLY
  host/
    pyproject.toml
    trace/                          # Python package (>=3.10)
      cli.py  contracts/  scenario/  client.py  store.py  regress.py  report/  server/  sim/  ai/
      server/static/               # built Studio output (committed for zero-setup use)
    tests/
  studio/                          # React + TypeScript + Vite source for Trace Studio
  examples/brake-by-wire/{contracts,scenarios}/*.yaml
```

## 5. Demo system: brake-by-wire (fictional, for demonstration only)

Four QNX processes in `target/demo/`. All message structs are little-endian, packed, and begin
with a `uint16_t type` (QNX convention; user types are ≥ 0x1000 to stay clear of `_IO_*` ranges
below `_IO_MAX` = 0x1FF).

| Service (name_attach) | Process | Role |
|---|---|---|
| `trace_demo/fusion` | `fusion` | receives radar frames + sensor tick pulses, computes braking, sends BRAKE_REQ |
| `trace_demo/brake_ctrl` | `brake_ctrl` | receives BRAKE_INIT then BRAKE_REQ, replies BRAKE_ACK |
| — (client only) | `radar` | sends RADAR_FRAME to fusion at 50 Hz, SENSOR_TICK pulse to fusion at 100 Hz |
| — | `cpu_hog` | optional load: spins at a given priority in bursts (`-p 30 -b 8 -i 500` = 8 ms burst every 500 ms) |

Messages:

| ID | type | layout (offset:type name) | size | reply / deadline |
|---|---|---|---|---|
| RADAR_FRAME | 0x1001 | 0:u16 type, 2:u16 pad, 4:u32 seq, 8:f32 range_m, 12:f32 closing_mps | 16 | RADAR_ACK within 2000 µs |
| RADAR_ACK | 0x1081 | 0:u16 type, 2:u16 status, 4:u32 seq | 8 | — |
| SENSOR_TICK | pulse code 1 | value = tick counter | — | period 10000 µs, jitter 2000 µs |
| BRAKE_INIT | 0x2000 | 0:u16 type, 2:u16 version (eq 1) | 4 | BRAKE_ACK within 5000 µs |
| BRAKE_REQ | 0x2001 | 0:u16 type, 2:u16 flags, 4:u32 seq (monotonic), 8:f32 decel_mps2 (range 0..9.81), 12:u32 deadline_us | 16 | BRAKE_ACK within 5000 µs, min sender prio 15 |
| BRAKE_ACK | 0x2081 | 0:u16 type, 2:u16 status (oneof 0,1), 4:u32 seq | 8 | — |

brake_ctrl protocol: `idle --BRAKE_INIT--> armed`, `armed --BRAKE_REQ--> armed`. BRAKE_REQ in `idle` is a protocol violation.

Planted, switchable defects (command-line flags) that make the story:
- `fusion --clamp-bug`: when range_m < 4.0, decel is computed unclamped (≈ 12 m/s²) → `field.range` violation.
- Priority, in three acts (the centrepiece of the demo, and a genuinely QNX-specific real-time
  story). All three run `radar` (priority 35), `cpu_hog -p 30` and `brake_ctrl -w 2200` (2.2 ms of
  work per BRAKE_REQ); only fusion's `-p` changes. QNX priority inheritance runs brake_ctrl's
  receive thread at the sender's priority.
  1. `priority_inversion`, `fusion -p 10`: brake_ctrl works at 10, the hog preempts it, BRAKE_ACK
     arrives after the 5 ms deadline → `timing.reply_within` + `prio.min`.
  2. `priority_overcorrected`, `fusion -p 40`: the brake deadline is met, but brake_ctrl now
     works at 40, above radar's 35, and starves fusion's radar handler → RADAR_ACK misses 2 ms
     (`timing.reply_within` on RADAR_FRAME). The original plan took `-p 40` as the fix; running on
     the real QNX 8.0 kernel showed that it only moves the failure to another interface.
  3. `priority_fixed`, `fusion -p 32`: above the hog (30), below radar (35) → every deadline met.

  Measured on QNX 8.0 under QEMU x86_64 (see the [verification log](VERIFICATION.md)), 20 runs each:
  acts 1 and 2 fail in 20 of 20, act 3 passes in 20 of 20.
- `fusion --skip-init`: sends BRAKE_REQ before BRAKE_INIT → `protocol.order`.

## 6. Engineering principles

- Deterministic core: measurements, assertions, verdicts come from C/Python code with tests.
- Evidence is immutable: raw payload hex + timestamps stored; AI output stored separately and
  always references evidence `seq` numbers.
- No safety-certification claims anywhere. Trace produces engineering evidence, not compliance.
- Portable engine: `target/engine` uses only C99 + `<stdint.h>`, `<stddef.h>`, `<string.h>`,
  `<stdio.h>`, `<stdlib.h>`, `<math.h>`; compiled and tested on the host with `zig cc`.
- QNX code is checked on the host with `zig cc -fsyntax-only -Itarget/compat` until SDP 8.0 is installed,
  then built with `qcc -Vgcc_ntox86_64` / `-Vgcc_ntoaarch64le`.
