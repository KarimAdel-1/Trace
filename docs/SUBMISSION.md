# Devpost submission text

Copy each section into the matching Devpost field. Before submitting, replace the
`[[placeholder]]` (video URL), and update the verification lines if anything new
has run on QNX by then (a Raspberry Pi 5 run, System Profiler).

---

## Project name

Trace

## Tagline

Contract-based integration validation for QNX 8.0: declare how components talk, check it on the
target, keep the evidence, and turn every failure into a regression test.

## Category

Developer Tooling & Host Tools

## Inspiration

QNX systems are built from separate processes that communicate through synchronous message
passing. In practice those processes come from different teams and arrive at different times,
and the interface between them is a struct in a header plus assumptions nobody wrote down: legal
message order, value ranges, reply deadlines, and the priority a client must send at.

The last one is specific to QNX and easy to miss. A server thread that receives a message runs
at the client's priority. That is priority inheritance, and it is usually what you want. But it
means a low-priority client can make a high-priority service slow, and the failure shows up only
when the whole system is integrated and loaded.

QNX already gives developers excellent inspection tools: Momentics, System Profiler, the VS Code
Toolkit. They show what happened. We wanted a tool that states what *should* happen at the
integration level, checks it automatically on the target, and keeps the proof.

## What it does

- **Contracts.** One YAML file per service describes its messages: type ids, byte layout, field
  constraints (`eq`, `range`, `oneof`, `monotonic`), sizes, reply type and deadline, minimum
  sender priority, pulse period and jitter, and a protocol state machine. The compiler reports
  errors with line numbers.
- **Observation without code changes.** A shim library is `LD_PRELOAD`ed into unmodified
  component binaries and records every `MsgSend`, `MsgReceive`, `MsgReply` and pulse, with
  timestamps, thread priority and payload, into shared memory.
- **Deterministic checking.** An agent on the target feeds those records to a portable C99 engine
  that applies 16 rules and emits violations, each citing the events that prove it.
- **Stubs and faults.** The agent can stand in for a service that does not exist yet, replying as
  its contract says. Scenarios can inject delays, drops, corrupted fields and duplicates.
- **Kernel-trace correlation.** The agent runs `tracelogger` and writes scenario steps and
  violations into the trace as user events, so the `.kev` opened in System Profiler lines up with
  Trace's evidence.
- **Regressions in one click.** A failing run becomes a scenario that fails while the defect is
  present and passes once it is fixed.
- **Trace Studio.** A local web app with a live swimlane timeline, latency-against-deadline bars,
  a violation inspector with raw and decoded bytes, run history and an HTML evidence report.
- **Optional AI assist.** An OpenAI model drafts contracts from requirements or C headers and explains
  violations. Every claim must cite evidence events, and the citations are checked by code. The
  AI never decides pass or fail.

The demo is a fictional brake-by-wire system, run on a real QNX 8.0 kernel (QEMU x86_64), in
three acts:

1. With `fusion` at priority 10 and a priority-30 CPU hog, `brake_ctrl` inherits priority 10, gets
   preempted, and its acknowledgement misses the 5 ms contract deadline. Trace reports
   `timing.reply_within` and `prio.min` with evidence (20 of 20 runs: 4 to 11 late replies per 5 s
   run, the worst 9.9 to 15.2 ms).
2. The obvious fix, `fusion` at priority 40, meets the brake deadline. But `brake_ctrl` now does its
   work at 40, above radar's 35, starving fusion's radar handler: 64 to 117 radar acknowledgements
   per run miss their 2 ms deadline (20 of 20 runs). Trace found this on the real kernel; our own plan
   had assumed 40 was the fix. The failure moved to another interface, and only a contract on every
   interface shows it.
3. `fusion` at priority 32, above the hog and below radar, passes in 16 of 20 runs. The other
   four each had one brake acknowledgement between 5.07 and 5.31 ms, which we attribute to the emulator.

Timings come from QEMU's software emulation, so they are not hardware numbers; the verdicts come
from the real QNX scheduler.

## How we built it

- **Target side (C, QNX SDP 8.0, `qcc`):** `trace-agent` (TCP control, a 1 ms SCHED_FIFO drain
  thread, stub servers, replay, fault table, `tracelogger` control), `libtrace-shim.so` (an
  `LD_PRELOAD` interposer for the 16 `MsgSend` variants, `MsgReceive*`, `MsgReply*`, `MsgError*`,
  `MsgSendPulse*` and `name_*`), and a lock-free multi-producer shared-memory ring as the
  shim/agent ABI. A static probe library covers statically linked components.
- **Engine (portable C99):** `libtrace-engine` parses compiled contracts and checks observations.
  No OS calls, no global state, so the same sources run in the agent and in host unit tests under
  `-Werror` and UBSan.
- **Host (Python 3.10+, PyYAML only):** contract and scenario compilers to compact line formats,
  the agent protocol client, an SQLite evidence store, deterministic verdicts, regression
  generation, standalone HTML reports, an HTTP/SSE server, and a simulator that speaks the exact
  agent protocol.
- **Studio (React + TypeScript + Vite):** built once and shipped inside the Python package, so
  users need no Node.
- **AI (OpenAI, Responses API):** structured JSON output, a bounded evidence pack, and a validation
  pass that drops citations outside the pack and downgrades uncited hypotheses.
- **Verification without hardware:** a parity test runs the same observations through the C
  engine and the Python simulator's checker and requires identical events. CI runs 346 Python
  tests, the engine suite, a strict syntax check of all QNX sources and the Studio build.
- **A real QNX 8.0 target on any Windows PC:** an `mkifs` buildfile for a RAM-only QNX 8.0 boot
  image (kernel, PCI, virtio networking via io-sock, serial shell, `tracelogger`, the agent, shim
  and demo) that boots straight into `trace-agent`. Two PowerShell scripts build it with the SDP and
  run it in QEMU with user-mode port forwarding: no admin rights, no WSL, no SSH.

## Challenges we ran into

- **Measuring latency without distorting it.** A proxy process would add a hop and change the
  scheduling we were trying to observe. Interposing in the client's own address space and writing
  to a non-blocking ring keeps the measured round trip the real one; a full ring counts lost
  records instead of blocking the caller.
- **Not counting a message twice.** When both client and server are observed, both see the same
  exchange. The shim records full records on the client side and only the exact reply length on
  the server side, and the agent pairs them.
- **Building QNX code before having QNX.** We wrote the target code from the SDP 8.0 documentation
  and checked it on the host against minimal stub headers, while keeping the checker itself
  portable so most of the logic could be tested for real. With the real SDP, the `qcc` build
  for x86_64 and aarch64le now has 0 errors and 0 warnings: we fixed the warnings it reported and
  documented the one deliberate suppression (`-Wno-format-truncation`).
- **Getting QNX to boot under QEMU on Windows.** `io-sock` needs `/dev/random`, which needs
  `qcrypto` with its OpenSSL 3 provider in the image. WHPX acceleration does not work (QNX startup
  reports no usable LAPIC timer and no system clock), and `-icount` made timing far worse, so the
  image runs under software emulation. With one vCPU even the nominal scenario missed deadlines,
  because the agent's drain thread competes for the CPU; two vCPUs fixed that.
- **Our own fix was wrong.** The plan said fusion at priority 40 fixes the inversion. On the real
  kernel, Trace showed it breaks the radar deadline instead. The right answer, 32, sits between the
  hog and radar.
- **Keeping AI honest.** A language model will happily cite an event that does not exist. Our
  answer was to validate every citation in code and make the UI say "hypothesis" every time.

## Accomplishments that we're proud of

- The defect in the demo is real QNX behaviour, priority inheritance, not a contrived bug, and a
  one-line contract (`min_sender_priority: 15`) catches its cause, not only its symptom.
- On a real QNX 8.0 kernel, Trace caught a mistake in our own fix: raising the priority moved the
  failure to the radar interface. Every demo scenario gives its expected verdict on QNX 8.0.
- Pass/fail is fully deterministic and every verdict line carries the event numbers that decided
  it.
- The simulator and the C engine are held to the same output by a test, so simulator demos
  exercise the same rules the target runs.
- Trace complements QNX's own tools: its markers go into the real kernel trace (`.kev`), where
  `traceprinter` shows them on the kernel timeline.
- Zero-setup host install: `pip install -e host` and three commands to see the whole story.

## What we learned

- How QNX message passing, pulses and priority inheritance interact under load, and how much an
  integration failure depends on scheduling rather than on any single component. A priority fix
  has to be checked against every interface it touches, not just the one that failed.
- That a contract format is only useful if its diagnostics are precise: line numbers, warnings
  for the QNX `_IO_*` message range, unreachable protocol states.
- That AI fits developer tooling best as a labelled assistant over deterministic evidence, not as
  a judge.

## What's next

- Run the scenario set on a Raspberry Pi 5 (the aarch64le build is already clean) to get hardware
  latencies, not emulated ones.
- Open the `.kev` traces in System Profiler and document the views that line up with Trace's
  markers.
- Give the AI assist evidence from related services, so it can find causes that cross an interface.
- Contracts generated from existing resource-manager and message headers in bulk.
- A Momentics / VS Code Toolkit integration that opens the `.kev` at the timestamp of a selected
  violation.
- Coverage of `MsgDeliverEvent`, `MsgRead`/`MsgWrite` and resource-manager (`_IO_*`) traffic.
- CI on a QNX target: run regressions on every commit and fail the build on a contract violation.

## Built with

`c` · `qnx-sdp-8.0` · `qcc` · `mkifs` · `qnx-neutrino-message-passing` · `tracelogger` · `traceprinter` ·
`python` · `pyyaml` · `sqlite` · `react` · `typescript` · `vite` · `openai` · `zig`
(host-side C testing) · `qemu` · `raspberry-pi-5` · `github-actions`

## Why "Developer Tooling & Host Tools"

Trace is a tool for QNX developers. Its host side (CLI, Studio, evidence store, reports,
simulator) runs on Windows, Linux and macOS and drives a small agent on the QNX target over TCP.
It targets the integration phase, which existing QNX tools inspect but do not specify or check,
and it is designed to sit next to Momentics, System Profiler and the VS Code Toolkit rather than
replace them.

## Links

- Repository: https://github.com/KarimAdel-1/Trace
- Demo video (under 3 minutes): [[video URL]]
- Setup on QNX 8.0 (zero-setup QEMU route on Windows): `docs/QNX_SETUP.md`
- Evidence map for judges: `docs/JUDGING.md`

## Honesty statement (keep in the description)

Everything on the host is built and tested, and the CI workflow runs the same checks. The target
programs build with QNX SDP 8.0 `qcc` for x86_64 and aarch64le with 0 errors and 0 warnings. On
QNX 8.0.0 under QEMU x86_64 (2 vCPUs, software emulation), every demo scenario ran with its
expected verdict on 2026-12-12: `nominal`, `stubbed_brake`, `fault_injection` and
`priority_fixed` pass; `priority_inversion`, `priority_overcorrected`, `clamp_bug` and
`protocol_skip_init` fail with the expected rules; over 20 runs each, the two
broken configurations failed every time and the fixed one passed 16. Kernel traces were captured and Trace's markers confirmed in them with
`traceprinter`. QEMU timings are emulated, not hardware measurements. Not yet done: a Raspberry
Pi 5 run (aarch64le is build-only), and opening a trace in the System Profiler GUI.
Simulator output is labelled SIMULATED wherever it appears. The brake-by-wire system is fictional;
Trace is an engineering tool and makes no safety-certification claims.
