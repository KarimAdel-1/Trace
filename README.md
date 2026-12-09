# Keel

**Contract-based integration validation for QNX 8.0.** Write down how your components are supposed
to talk to each other. Keel watches them actually talk on a QNX target, shows where they disagree
with timestamped evidence, stands in for components that don't exist yet, and turns every
confirmed failure into a regression test you can rerun.

License: Apache-2.0 &nbsp;·&nbsp; QNX SDP 8.0 &nbsp;·&nbsp; x86_64 and aarch64le &nbsp;·&nbsp;
QNX Global Hackathon, category **Developer Tooling & Host Tools**

> **Status, stated plainly:** the host tools, the simulator, Keel Studio and the portable C engine
> are built and tested on the host, and the CI workflow runs the same checks. The QNX-side programs
> (agent, shim, demo) build with SDP 8.0 `qcc` for x86_64 and aarch64le with 0 errors and 0
> warnings, and **every demo scenario has run on a real QNX 8.0 kernel** under QEMU x86_64 (2 vCPU,
> software emulation, so absolute timings are emulated, not hardware numbers). Not yet done: a run
> on a Raspberry Pi 5, opening a `.kev` in the System Profiler GUI, and a live AI call. See
> [Target verification](#target-verification) and
> [Honesty](#honesty-what-is-simulated-and-what-is-verified).

---

## The problem

A QNX system is a set of separate processes that talk through synchronous message passing
(`MsgSend` / `MsgReceive` / `MsgReply`) and pulses. Those processes are usually written by
different teams and delivered at different times. The interface between them is a struct in a
header, plus a set of assumptions that are rarely written down anywhere:

- which message types are legal, and in what order (`BRAKE_INIT` before `BRAKE_REQ`);
- which value ranges are acceptable (deceleration at most 9.81 m/s²);
- how fast a reply must arrive (5 ms);
- **at what priority the client must send**, because a QNX server thread inherits the priority
  of the client it is serving.

When one of these assumptions breaks, the symptom shows up late, on a loaded target, as an
intermittent timing failure that nobody can reproduce.

QNX already ships strong inspection tools, and Keel builds on them rather than replacing them:

| Tool | What it gives you | What Keel adds |
|---|---|---|
| **Momentics IDE** (debugger, profilers, unit-test and coverage tooling) | Insight into one program at a time | A statement of what the *integration* must do, checked across processes |
| **System Profiler** (`.kev` kernel traces) | Every kernel event: scheduling, IPC, interrupts | Keel writes its scenario steps and violations into the trace as user events, then gives you the `.kev`, so the profiler timeline lines up with Keel's evidence |
| **QNX Toolkit for VS Code** | Targets, builds, launches, trace viewing | A pass/fail verdict per run, an evidence store, and regression tests from failures |

The gap is a **machine-checkable contract** for the message traffic between components, checked
continuously against the running system, with evidence you can cite and a test you can rerun.
That is Keel.

## How it works (30 seconds)

```mermaid
flowchart LR
  subgraph HOST["Host: Windows, Linux or macOS"]
    Y["Contract + scenario YAML"] --> C["keel CLI<br/>compile to KCT / KST"]
    C --> S["Keel Studio<br/>keel serve :8787"]
    DB[("SQLite evidence store")]
    AI["AI assist (optional)<br/>hypotheses only"]
    SIM["Simulator<br/>same protocol, labelled SIMULATED"]
  end
  subgraph TARGET["QNX 8.0 target: QEMU x86_64 or Raspberry Pi 5"]
    A["keel-agent<br/>libkeel-engine checker<br/>stubs, faults, replay"]
    P1["fusion + libkeel-shim.so"]
    P2["brake_ctrl + libkeel-shim.so"]
    TL["tracelogger → .kev"]
    P1 -- "MsgSend / MsgReply" --> P2
    P1 -. "shm ring" .-> A
    P2 -. "shm ring" .-> A
    A --> TL
  end
  C <-->|"TCP 7878: commands in, JSON-lines evidence out"| A
  C <-.->|"or"| SIM
  C --> DB --> S
  DB --> AI
```

1. **Declare.** A YAML contract per service: message types, byte layouts, field constraints
   (`eq`, `range`, `oneof`, `monotonic`), sizes, reply type and deadline, minimum sender
   priority, pulse period and jitter, and a protocol state machine.
2. **Observe.** `libkeel-shim.so` is `LD_PRELOAD`ed into **unmodified** component binaries. It
   wraps `name_open`, `name_attach`, `MsgSend*`, `MsgReceive*`, `MsgReply*` and `MsgSendPulse*` and
   records each call with `CLOCK_MONOTONIC` timestamps, pid/tid, priority and payload into a
   shared-memory ring. There is no proxy process in the path, so the measured latency is the real one.
3. **Check.** `keel-agent` drains the rings into `libkeel-engine`, a portable C99 checker, and
   streams evidence events and violations to the host. **The verdict is computed by deterministic
   code. AI never decides an outcome.**
4. **Keep.** Every event is stored. A failing run becomes a regression scenario in one click,
   and the kernel trace (`.kev`, with Keel's markers) is fetched for System Profiler.

## Features

- **Contracts with real diagnostics.** The YAML compiler reports errors with line numbers
  (overlapping fields, unknown reply ids, `range` lo > hi, message types inside the QNX `_IO_*`
  range, unreachable protocol states, ...). The C engine re-validates the compiled bundle on
  the target.
- **16 violation rules:** size, unknown type, field eq / range / oneof / monotonic, reply type /
  size / field, reply deadline, missing reply, pulse period and missing pulse, protocol order,
  minimum sender priority, transport error.
- **Zero-modification observation** through `LD_PRELOAD`, plus a static probe library
  (`libkeel-probe.a`) for statically linked components.
- **Stubs for missing components.** `stubs: [keel_demo/brake_ctrl]` makes the agent
  `name_attach` the service and reply exactly as the contract says, so integration can start
  before every component exists.
- **Fault injection** inside the sender's shim: `delay_us`, `drop`, `corrupt` (a named field),
  `duplicate`, at a precise time and count.
- **Kernel-trace correlation.** With `trace: true` the agent runs `tracelogger` and inserts a
  `TraceEvent()` user string event for every scenario mark and violation. The host fetches the
  `.kev` for System Profiler or the VS Code QNX Toolkit.
- **One-click regressions** that keep the launch set, priorities, faults and marks, add a
  `no_violation` expectation for each observed defect, and offer the recorded inputs of pure
  sources for exact replay.
- **Keel Studio:** contract registry and editor, live swimlane timeline with latency-vs-deadline
  bars, violation inspector with raw bytes and decoded fields, run history, regression
  generator, standalone HTML evidence report.
- **Simulator** that speaks the exact agent protocol, so the whole host side can be developed
  and demonstrated without a target. Its output is labelled `SIMULATED` everywhere.
- **Optional AI assist** (Claude) that drafts contracts and explains violations, with every claim
  tied to evidence event numbers that are checked by code.

## Quickstart (simulator, about 2 minutes)

Needs Python 3.10 or newer. No QNX installation, no target, no Node.

```sh
pip install -e host
cd examples/brake-by-wire && keel run priority_inversion --target sim
keel serve --open
```

The second command exits with status 1: under CPU load, `BRAKE_ACK` arrives after the 5 ms
deadline and `fusion` sends below the contract's minimum priority. Studio opens at
<http://127.0.0.1:8787>. Every run in this mode is marked **SIMULATED**.

If your shell cannot find `keel` after installing (common on Windows when the Python
`Scripts` directory is not on `PATH`), use `python -m keel` in its place. Set `KEEL_SIM_SPEED=10`
to run simulated scenarios ten times faster.

A few more commands from the same directory:

```sh
keel check                      # compile every contract and scenario, show diagnostics
keel show latest                # verdict, violations grouped by rule, latency percentiles
keel report latest --open       # standalone HTML evidence report
keel regress latest             # write regressions/regress_priority_inversion_<id>.yaml
keel run priority_overcorrected # act 2: fusion at priority 40, the "obvious" fix
keel run priority_fixed         # act 3: fusion at priority 32, same load, passes
```

The three priority scenarios are the story below. The outcomes quoted there were measured on
QNX 8.0; the simulator uses a simplified scheduling model, and its numbers are labelled
SIMULATED.

## The story: priority inheritance meets a 5 ms deadline, in three acts

The example in [`examples/brake-by-wire`](examples/brake-by-wire) is a fictional brake-by-wire
system of four QNX processes ([`target/demo`](target/demo)):

| Process | Role |
|---|---|
| `radar` | priority 35; sends `RADAR_FRAME` to fusion at 50 Hz and a `SENSOR_TICK` pulse at 100 Hz |
| `fusion` | computes a braking command and sends `BRAKE_REQ` to brake_ctrl; its priority is the `-p` under test |
| `brake_ctrl` | serves `BRAKE_INIT` and `BRAKE_REQ` with `-w` µs of CPU work per request (2.5 ms in the priority scenarios), replies `BRAKE_ACK` |
| `cpu_hog` | background load: SCHED_FIFO priority 30, 8 ms bursts every 500 ms |

The contracts say `BRAKE_REQ` must be answered within **5000 µs** and sent at priority **15 or
higher** ([`brake_ctrl.yaml`](examples/brake-by-wire/contracts/brake_ctrl.yaml)), and
`RADAR_FRAME` must be answered within **2000 µs**
([`radar_fusion.yaml`](examples/brake-by-wire/contracts/radar_fusion.yaml)). On QNX, a server
thread that receives a message runs at the **client's** priority (priority inheritance). Each
component works on its own and passes its unit tests; every defect below exists only in the
integration. All three acts run the same load. Numbers are from QNX 8.0.0 under QEMU x86_64
(2 vCPU, software emulation), 4 runs of 5 s each.

**Act 1, [`priority_inversion`](examples/brake-by-wire/scenarios/priority_inversion.yaml):
fusion at priority 10. FAIL in 4 of 4 runs.** brake_ctrl serves the brake request at the
inherited priority 10, the priority-30 hog preempts it, and the reply is late. Keel reports:

- `prio.min` on every `BRAKE_REQ` (about 472 per run): *fusion sent BRAKE_REQ at priority 10;
  contract requires at least 15*
- `timing.reply_within`: 4 to 9 late `BRAKE_ACK`s per run, the worst 10.4 to 12.0 ms against a
  5.00 ms limit

**Act 2, [`priority_overcorrected`](examples/brake-by-wire/scenarios/priority_overcorrected.yaml):
fusion at priority 40, the obvious fix. FAIL in 4 of 4 runs.** The brake deadline is now met.
But brake_ctrl inherits 40 and does its 2.5 ms of work above radar's 35, which starves fusion's
radar handler: 22 to 28 `RADAR_ACK`s per run miss their 2 ms deadline. Keel found this on the
real kernel; the original plan assumed `-p 40` was the fix. The obvious fix moved the failure to
another interface, and only a contract on every interface shows it.

**Act 3, [`priority_fixed`](examples/brake-by-wire/scenarios/priority_fixed.yaml): fusion at
priority 32, above the hog (30) and below radar (35). PASS in 4 of 4 runs**, worst `BRAKE_ACK`
4.3 to 4.8 ms. The hog can no longer preempt brake work, and the radar path still can.

In Studio, act 1 becomes a regression in one click (**Make regression**), which keeps the launch
set and load and fails while the defect is present. With `trace: true` each run also returns the
kernel trace (`.kev`), with Keel's marks and violations inserted as user events on the kernel
timeline.

The other scenarios cover each remaining capability: `nominal`, `clamp_bug` (`field.range`),
`protocol_skip_init` (`protocol.order`), `stubbed_brake` (agent stands in for brake_ctrl),
`fault_injection` (a 7 ms injected delay that must be detected).

## Running on a real QNX 8.0 target

Full walkthrough from zero on Windows, including the QNX license and SDP 8.0:
**[docs/QNX_SETUP.md](docs/QNX_SETUP.md)**. The recommended route needs no admin rights, no WSL
and no SSH: Keel ships an `mkifs` buildfile ([`target/qemu`](target/qemu)) for a RAM-only QNX 8.0
boot image that boots straight into `keel-agent`, and QEMU's user networking forwards
`127.0.0.1:7878` to it.

```powershell
# once: QNX SDP 8.0 from the QNX Software Center (default C:\Users\<you>\qnx800), then
winget install SoftwareFreedomConservancy.QEMU

powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1   # qcc + mkifs -> target\qemu\out\keel-x86_64.ifs (~16 MB)
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1      # serial ksh in this terminal; -Headless for background

# second terminal
cd examples\brake-by-wire
keel doctor --target 127.0.0.1:7878        # keel-agent 0.1.0 on QNX 8.0.0 x86pc
keel run priority_inversion --target 127.0.0.1:7878
```

QEMU runs in software emulation (TCG) with 2 vCPUs: timings are emulated and are not hardware
numbers. Keep 2 vCPUs (with 1, even `nominal` misses deadlines because the agent's drain thread
competes for the only CPU); WHPX acceleration does not work with this image. Other routes, a
`mkqnximage` VM in WSL2 and a Raspberry Pi 5, deploy the same binaries over SSH:

```sh
# in a QNX SDP 8.0 environment (qnxsdp-env.sh / qnxsdp-env.bat)
make -C target build-x86_64 install TARGET=root@<target>:/tmp/keel INSTALL_ARCH=x86_64
                                                  # aarch64le for Raspberry Pi 5
ssh root@<target> /tmp/keel/keel-agent -v         # listens on TCP 7878
keel run priority_inversion --target <target-ip>:7878
KEEL_TARGETS=<target-ip>:7878 keel serve --open   # the target appears in Studio's target list
```

### Build and run requirements (hackathon)

| Item | Value |
|---|---|
| QNX version | **QNX SDP 8.0** (QNX OS 8.0) |
| Targets | **QEMU x86_64**: Keel's own `mkifs` boot image ([`target/qemu`](target/qemu), verified), or a `mkqnximage` / Quick Start Target Image VM. **Raspberry Pi 5, aarch64le** (QNX 8.0 Quick Start Target Image; build verified, not yet run) |
| Target toolchain | `qcc` (gcc-based) from SDP 8.0: `-Vgcc_ntox86_64`, `-Vgcc_ntoaarch64le`; GNU make and `mkifs` from the SDP |
| Host tools | Python **3.10+**, PyYAML. Optional: `anthropic` for AI assist |
| Studio rebuild | Node **18+** (CI uses 20). Only needed to change Studio; the built UI is committed in `host/keel/server/static` |
| Host-side C checks | `zig cc` (engine unit tests, target syntax check), no SDP needed |
| Host OS | Windows 10/11, Linux, macOS for the host tools. Keel's boot image runs in QEMU for Windows directly; QNX's `mkqnximage` QEMU images run on an Ubuntu host (WSL2 on Windows) |

### Target verification

Recorded from real runs. The QEMU column is QNX 8.0.0 (`x86pc`) in QEMU x86_64 with 2 vCPUs in
software emulation (TCG): verdicts are real kernel behaviour, but **absolute timings are
emulated**, not hardware measurements. Counts are per 5 s run.

| Check | QEMU x86_64 (SDP 8.0) | Raspberry Pi 5 (SDP 8.0) |
|---|---|---|
| `make` with `qcc` builds all products without warnings | ✅ 2026-12-09, `-Vgcc_ntox86_64`, 0 errors / 0 warnings | ✅ 2026-12-09 (build only), `-Vgcc_ntoaarch64le`, 0 errors / 0 warnings |
| SDP 8.0 `libc.so.6` exports every symbol the shim interposes (`MsgSend*`, `MsgReceive*`, `MsgReply*`, `MsgError*`, `MsgSendPulse*`, `name_attach`, `name_open`, `ConnectDetach`) | ✅ 2026-12-09, checked with `ntox86_64-nm -D` | — (same libc API) |
| Boot image (`target/qemu/keel-x86_64.build`) builds with `mkifs` and boots into `keel-agent` | ✅ 2026-12-09, ~16 MB image | — (QEMU only) |
| `keel doctor` reaches the agent (HELLO reports QNX 8.0) | ✅ 2026-12-09, `keel-agent 0.1.0 on QNX 8.0.0 x86pc` | _not yet run_ |
| `nominal` passes | ✅ 2026-12-09, 490 `BRAKE_REQ` / 246 `RADAR_FRAME` observed via the shim; worst `BRAKE_ACK` 4.07 ms (limit 5), worst `RADAR_ACK` 0.66 ms (limit 2) | _not yet run_ |
| Act 1: `priority_inversion` fails with `timing.reply_within` + `prio.min` | ✅ 2026-12-09, FAIL 4/4 runs: 4–9 late `BRAKE_ACK`s, worst 10.4–12.0 ms; `prio.min` on all ~472 `BRAKE_REQ`s | _not yet run_ |
| Act 2: `priority_overcorrected` meets the brake deadline but fails on `RADAR_FRAME` | ✅ 2026-12-09, FAIL 4/4 runs: 22–28 `RADAR_ACK`s over 2 ms | _not yet run_ |
| Act 3: `priority_fixed` passes under the same load | ✅ 2026-12-09, PASS 4/4 runs, worst `BRAKE_ACK` 4.3–4.8 ms | _not yet run_ |
| `clamp_bug`, `protocol_skip_init` fail with the expected rule | ✅ 2026-12-09, 26 `field.range` (decel 12.5 outside [0, 9.81]); 293 `protocol.order` | _not yet run_ |
| `stubbed_brake` passes (agent stub serves brake_ctrl) | ✅ 2026-12-09, stub served `keel_demo/brake_ctrl` | _not yet run_ |
| `fault_injection` detects the injected 7 ms delay | ✅ 2026-12-09, PASS (the delay was detected) | _not yet run_ |
| `.kev` fetched, Keel markers in the kernel timeline | ✅ 2026-12-09, ~40 MB per run in `.keel/traces`; decoded with `traceprinter`, marks and violations present as `USREVENT` strings | _not yet run_ |
| `.kev` opened in the System Profiler GUI | _not yet done_ | _not yet done_ |
| Worst `BRAKE_ACK`, inversion vs fixed | 10.4–12.0 ms vs 4.3–4.8 ms (emulated timing) | _not yet run_ |

Before the priority scenarios used `brake_ctrl -w 2500`, the 3 ms default work left so little
slack that `priority_fixed` passed only 2 of 3 runs, failing once on a single 5.23 ms reply:
emulator jitter, not a priority effect.

## Repository layout

```
docs/                     ARCHITECTURE, PROTOCOL (normative formats), QNX_SETUP, DEMO, SUBMISSION, JUDGING
target/                   QNX side (C)
  engine/                 libkeel-engine: portable C99 contract checker, unit tests (host-testable)
  agent/                  keel-agent: TCP control, ring drain, stubs, faults, replay, tracelogger
  shim/                   libkeel-shim.so (LD_PRELOAD) and libkeel-probe.a (static)
  common/keel_ring.h      shared-memory ring ABI between shim and agent
  demo/                   radar, fusion, brake_ctrl, cpu_hog
  compat/                 syntax-check stubs for the host. NOT QNX headers
  qemu/                   mkifs buildfile + PowerShell scripts: QNX 8.0 boot image for QEMU x86_64
  Makefile, common.mk     qcc build for x86_64 and aarch64le
host/                     Python package `keel` (CLI, compilers, client, store, verdicts,
                          regressions, report, HTTP server, simulator, AI assist) and tests
studio/                   Keel Studio source (React + TypeScript + Vite)
examples/brake-by-wire/   contracts, scenarios and a generated regression
.github/workflows/ci.yml  CI: pytest, engine tests, target syntax check, Studio build
```

Deeper reading: [architecture](docs/ARCHITECTURE.md), [formats and protocols](docs/PROTOCOL.md),
[host tools](host/README.md), [target side](target/README.md),
[engine](target/engine/README.md), [AI assist](host/keel/ai/README.md).

## Testing

Everything below runs without QNX and runs in CI ([`ci.yml`](.github/workflows/ci.yml)).

```sh
cd host && python -m pytest -q                       # 333 tests: compilers, verdicts, store, client,
                                                     # runner, simulator, server, regressions, AI validation
sh target/engine/host_test.sh                        # engine: strict -Werror build, UBSan build, kct-check
sh .github/scripts/target_checks.sh                  # target sources vs compat stubs (-Werror) + agent unit tests
cd studio && npm ci && npm run build                 # Studio typecheck + build into host/keel/server/static
```

On Windows, the PowerShell equivalents are `target\engine\host_test.ps1`,
`target\syntax_check.ps1 -Strict` and `target\agent\tests\run_tests.ps1`.

Two tests deserve a mention. `test_sim_engine_parity.py` and `test_event_shapes.py` build the C
engine with `zig cc` and check that the Python simulator's checker and the C engine produce the
same events and violations for the same observations, so simulator demos exercise the same rules
the target runs.

## AI assist: what it does and what it never does

Optional. Set `ANTHROPIC_API_KEY` and `pip install -e "host[ai]"`; without a key every AI
control is disabled and everything else works the same. As of 2026-12-09 it has not yet been
called against the live API: its tests use a fake client.

**What it does**

- **Explain a violation.** Keel builds a bounded evidence pack (the violation, the events it
  cites, their request/reply partners, nearby traffic on the same service, faults, marks,
  component priorities, latency statistics and the contract excerpt) and asks Claude for a
  summary, hypotheses with a confidence label, and next steps.
- **Draft a contract** from requirements text and/or a C header. The draft is compiled by the
  normal contract compiler and repaired up to two times from its diagnostics.

**What it never does**

- It does not decide pass or fail. Verdicts come from [`host/keel/verdict.py`](host/keel/verdict.py)
  and the C engine. AI output is stored in its own table, never mixed with evidence.
- It does not change contracts or scenarios on its own. A drafted contract is a proposal you
  review and save.

**How citations are validated** ([`validate_explanation`](host/keel/ai/evidence.py)): every
cited event number must be in the evidence pack, or it is dropped. A hypothesis left without a
valid citation is downgraded to `low` and flagged `uncited`. Inline `[#n]` references to events
outside the pack are rewritten to `[#n not in evidence]`. Every explanation carries the
disclaimer *AI-generated hypothesis. Verify against the cited evidence.*, and Studio and the
HTML report show AI output in a separate box labelled "AI hypothesis — not evidence".

## Honesty: what is simulated and what is verified

- **Verified on the host:** the contract and scenario compilers, the C engine (unit tests under
  `-Werror` and UBSan), simulator/engine parity, verdicts, store, client, server, regressions,
  report, AI citation validation, Studio build.
- **Verified on QNX 8.0 (QEMU x86_64, 2 vCPU, software emulation), 2026-12-09:** the `qcc`
  build for x86_64 and aarch64le (0 errors, 0 warnings), the boot image, `keel doctor`, and every
  demo scenario with the expected verdict, including the three priority acts in 4 of 4 runs each,
  and kernel-trace capture with Keel's markers in the `.kev` (decoded with `traceprinter`). Details
  in [Target verification](#target-verification).
- **Emulated timing.** QEMU without hardware acceleration emulates the CPU, so latencies such as
  "worst `BRAKE_ACK` 4.07 ms" describe that emulator, not a real ECU. The verdicts come from the
  real QNX scheduler and kernel, but hardware numbers need hardware.
- **Not yet done:** any run on a Raspberry Pi 5 (aarch64le is build-only), opening a `.kev` in the
  System Profiler GUI, and any live AI call (no API key was available; the AI path is tested only
  against a fake client). Limitations are listed in [`target/README.md`](target/README.md).
- **Simulated output is labelled.** Events carry `"simulated": true`; Studio shows a banner;
  reports carry a SIMULATED watermark. The simulator's "trace" is a placeholder, not a `.kev`.
  Studio's `?mock=1` mode (UI review without a server) shows canned data and canned AI text, and
  is labelled as such.
- **No safety claims.** The brake-by-wire system is fictional and exists only to tell the story.
  Keel produces engineering evidence for integration testing. It is not a safety-certified tool,
  and its output is not evidence of compliance with ISO 26262, IEC 61508 or any other standard.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE). Copyright 2026 The Keel authors. QNX, Momentics and Neutrino are
trademarks of BlackBerry Limited; Keel is an independent project and is not affiliated with or
endorsed by BlackBerry or QNX.
