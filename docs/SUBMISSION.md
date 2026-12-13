# Devpost submission text

Copy each section into the matching Devpost field. Before submitting, replace the
`[[placeholder]]` (video URL), and update the verification lines if anything new
has run on QNX by then (a Raspberry Pi 5 run, System Profiler).

---

## Project name

Trace

## Tagline

It names the thread that made your QNX reply late. Then an AI proposes the fix, and has to prove it on a real QNX kernel.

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
Toolkit. They show everything the kernel did, and you look for the problem. Finding one late message among a
hundred thousand kernel events takes time and experience, and so does choosing the new priority. We wanted a tool
that knows what *should* happen between components, goes straight to the request that broke it, and
measures the fix.

## What it does

Trace answers four questions, with one command or one button each:

- **What broke? (`trace run`)** Trace checks every message between your unmodified processes against a contract, on
  the target.
- **Why? (`trace why`)** For a late reply, Trace reads the QNX kernel trace itself and names the thread that had the CPU, at
  what priority, and where that priority came from. If the server was blocked instead, it names the process it waited for. For example: "cpu_hog had the CPU at priority 30 for
  7.10 ms, while brake_ctrl was ready to run at priority 10. brake_ctrl runs at 10 here because it inherits the
  priority of fusion, which sent the request."
- **What fixes it? (`trace fix`)** An OpenAI model reads the measurements, proposes a change and predicts the result. Trace runs that change on
  QNX, and only the contracts can accept it. If it fails, the model sees the new kernel trace and tries again.
- **How much margin is there? (`trace tune`)** Trace runs the system at different priorities, checks every contract each time, and
  reports the range that works. On our demo, 36 runs took under 3 minutes: 31 to 34 is safe, and both sides break.

Underneath:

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
- **A recorded demo.** `trace demo` opens Studio on 46 real QNX runs, so anyone can explore them without QNX or an API key.
- **More AI help, also optional.** An OpenAI model drafts contracts from requirements or C headers, and explains
  violations from the kernel schedule Trace measured. Every claim must cite evidence events, and the citations are checked by code. The
  AI never decides pass or fail.

The demo is a fictional brake-by-wire system, run on a real QNX 8.0 kernel (QEMU x86_64), in
three acts:

1. With `fusion` at priority 10 and a priority-30 CPU hog, `brake_ctrl` inherits priority 10, gets
   preempted, and its acknowledgement misses the 5 ms contract deadline. Trace reports
   `timing.reply_within` and `prio.min` with evidence (20 of 20 runs: 3 or 4 late replies per 5 s
   run, the worst 11.1 to 14.2 ms).
2. The obvious fix, `fusion` at priority 40, meets the brake deadline. But `brake_ctrl` now does its
   work at 40, above radar's 35, starving fusion's radar handler: 236 radar acknowledgements
   per run miss their 2 ms deadline (20 of 20 runs). Trace found this on the real kernel; our own plan
   had assumed 40 was the fix. The failure moved to another interface, and only a contract on every
   interface shows it.
3. `trace tune` searches for the answer instead of guessing it, and recommends 32. At 32, above the hog and
   below radar, 20 of 20 runs pass. It also reports that our contract was wrong: we had asked for 15, and 31 is needed.

**Then we gave the same problems to an AI.** Starting from act 2, the model first raised the priority of `radar` and predicted that every deadline would
be met. The QNX kernel disagreed: 236 replies were late. The model read the new trace, saw that its change had no effect, lowered `fusion` to 34
instead, and every contract held in 3 of 3 runs. From act 1 it found a working priority with its first experiment. Each case gave the
same outcome in 5 of 5 attempts. The model is not told the scenario's name or description, and it can change only the priorities of our own components:
not the contracts and not the load.

One result surprised us. In one run the worst reply was not caused by our CPU hog. Trace named `io-sock`'s
`pf purge`, a thread of the QNX network stack that held the CPU for 9.24 ms at priority 21. We had not known it was there.

We also ran Trace on code we did not write: an open-source QNX robot arm controller, with its binaries unmodified. An
OpenAI model drafted the contract from the project's C header and one sentence, and we ran that draft unedited. The controller's own log
reports 0.19 ms per command. Its client waits 22 ms. Trace read the kernel trace and found the difference: in 601 of 606 late
replies the controller was blocked on `io-sock`, the QNX network stack, reading telemetry before it answered. Cutting that
timeout from 20 ms to 1 ms, which looks like the fix, still left replies at 4.3 ms. Asked to fix it, the AI refused in 5 of 5 attempts: no priority
change would help, because the time goes to network waits, and it suggested moving the I/O out of the reply path. The project documents the timeout, and the 2 ms limit is ours.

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
- **Kernel-trace analysis (Python, no SDP tools):** a reader for QNX `.kev` files, whose thread events match
  `traceprinter`'s output exactly on a real trace. The markers Trace writes into the trace tie its clock to the
  kernel's, which is how it finds the late request on the kernel timeline.
- **AI (OpenAI, Responses API):** a propose, run, measure loop with a hard limit on experiments, where code checks each proposal before it
  reaches the target. For explanations: structured JSON output, a bounded evidence pack, and a validation
  pass that drops citations outside the pack and downgrades uncited hypotheses.
- **Verification without hardware:** a parity test runs the same observations through the C
  engine and the Python simulator's checker and requires identical events. CI runs 439 Python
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
  reports no usable LAPIC timer and no system clock), so the image runs under software emulation.
- **Results that changed with the laptop's load.** When guest time followed the PC's clock, our correct configuration
  failed 4 of 20 runs because Windows had paused QEMU. Guest time now counts executed instructions, and the same configuration
  passes 20 of 20.
- **Being honest about our own cost.** Recording messages takes CPU time too. `trace why` counts Trace's own threads
  separately: on the emulated CPU they took 1 to 2 ms of each late reply we examined.
- **Our own fix was wrong.** The plan said fusion at priority 40 fixes the inversion. On the real
  kernel, Trace showed it breaks the radar deadline instead. The right answer, 32, sits between the
  hog and radar.
- **Our demo was too easy on us.** The first third-party project broke four assumptions. Its messages start with a magic number, so the type
  was not where Trace looked. It reuses type numbers between requests and replies. Its server was blocked rather than preempted, and
  Trace could not say on what. And our compiler accepted a contract that the target refused. All four are fixed.
- **Keeping AI honest.** A language model will happily cite an event that does not exist. Our
  answer was to validate every citation in code and make the UI say "hypothesis" every time.

## Accomplishments that we're proud of

- The defect in the demo is real QNX behaviour, priority inheritance, not a contrived bug, and a
  one-line contract (`min_sender_priority: 15`) catches its cause, not only its symptom.
- Trace goes from "this reply was late" to the thread responsible, with no one reading a kernel trace by hand. Its
  delay and the kernel's agree within about 6 microseconds.
- The AI can be wrong without doing harm. It has to state its prediction before the run, and Studio shows it next to what QNX measured.
- Trace works on a QNX project we had never seen, from its C header to a root cause, with no change to its code and no hand-written contract.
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
- That AI is most useful in developer tooling when it has to test its ideas. Its first answer in act 2 sounded right, and only the
  kernel showed that it was wrong.

## What's next

- Run the scenario set on a Raspberry Pi 5 (the aarch64le build is already clean) to get hardware
  latencies, not emulated ones.
- Open the `.kev` traces in System Profiler and document the views that line up with Trace's
  markers.
- Let `trace fix` change more than priority: work budgets, periods and CPU affinity.
- Follow a wait through a chain of servers: not only that a server waited for `io-sock`, but what `io-sock` was doing.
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
It covers the integration phase: stating how components should talk, checking it, and explaining
what broke it. It is designed to sit next to Momentics, System Profiler and the VS Code Toolkit rather than
replace them.

## Links

- Repository: https://github.com/KarimAdel-1/Trace
- Demo video (under 3 minutes): [[video URL]]
- Setup on QNX 8.0 (zero-setup QEMU route on Windows): `docs/QNX_SETUP.md`
- Evidence map for judges: `docs/JUDGING.md`

## Honesty statement (keep in the description)

Everything on the host is built and tested, and the CI workflow runs the same checks. The target
programs build with QNX SDP 8.0 `qcc` for x86_64 and aarch64le with 0 errors and 0 warnings. On
QNX 8.0.0 under QEMU x86_64 (1 vCPU, software emulation, instruction-counted time), every demo scenario ran with its
expected verdict on 2026-12-12: `nominal`, `stubbed_brake`, `fault_injection` and
`priority_fixed` pass; `priority_inversion`, `priority_overcorrected`, `clamp_bug` and
`protocol_skip_init` fail with the expected rules; over 20 runs each, the two
broken configurations failed every time and the fixed one passed every time. Kernel traces were captured and Trace's markers confirmed in them with
`traceprinter`. Two unmodified programs from a third-party project
also ran, 25 runs in all. `trace fix` was run on three cases, 5 completed attempts each, on 2026-12-13. QEMU timings are emulated, not hardware measurements. Not yet done: a Raspberry
Pi 5 run (aarch64le is build-only), and opening a trace in the System Profiler GUI.
Simulator output is labelled SIMULATED wherever it appears. The brake-by-wire system is fictional;
Trace is an engineering tool and makes no safety-certification claims.
