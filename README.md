<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/trace-logo-dark.svg">
    <img src="docs/assets/trace-logo-light.svg" alt="Trace" width="420">
  </picture>
</p>

<p align="center">
  <b>Contract testing for QNX 8.0 message passing.</b><br>
  Trace shows which reply was late, names the thread that made it late,<br>
  and lets an AI propose fixes that have to pass on a real QNX kernel.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache--2.0-006eea"></a>
  <img alt="QNX SDP 8.0" src="https://img.shields.io/badge/QNX%20SDP-8.0-001e47">
  <img alt="Targets: x86_64 and aarch64le" src="https://img.shields.io/badge/targets-x86__64%20%7C%20aarch64le-001e47">
  <img alt="Python 3.10 or newer" src="https://img.shields.io/badge/python-3.10%2B-001e47">
  <a href=".github/workflows/ci.yml"><img alt="CI" src="https://github.com/KarimAdel-1/Trace/actions/workflows/ci.yml/badge.svg"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#the-demo-a-fix-that-breaks-something-else">Demo</a> ·
  <a href="#fix-with-ai-proposed-by-a-model-proved-on-qnx">Fix with AI</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-it-on-qnx">Run it on QNX</a> ·
  <a href="docs/ARCHITECTURE.md">Docs</a>
</p>

![Trace Studio explaining a late brake reply from the QNX kernel trace](docs/assets/studio-why.png)

<p align="center"><sub>A real run on QNX 8.0 in QEMU. The brake reply took 12 ms instead of 5, and Trace names the thread that had the CPU.</sub></p>

## Why Trace

A QNX system is a set of processes that talk through `MsgSend`, `MsgReceive`, `MsgReply` and
pulses. Different teams write them, and the interface between them is usually a struct in a header
plus assumptions nobody wrote down: which messages are legal in which order, how fast a reply must
arrive, and at what priority a client must send. That last one matters because a QNX server thread
inherits the priority of the client it is serving.

When an assumption breaks, every component still passes its own tests. The failure shows up late,
under load, as a timing problem nobody can reproduce. Then someone opens a kernel trace with a hundred
thousand events, looks for the cause, and picks a new priority by experience.

Trace turns that into four commands:

| Question | Command | Answer on the demo system |
|---|---|---|
| What broke? | `trace run` | 4 of 473 brake replies took more than 5 ms |
| Why? | `trace why` | `cpu_hog` had the CPU at priority 30 for 7.1 ms, while `brake_ctrl` was ready at 10 |
| What fixes it? | `trace fix` | An AI proposes a change, Trace tests it on QNX. First experiment: `fusion` at 31, every contract held |
| How much margin is there? | `trace tune` | Every contract holds from 31 to 34, and breaks on both sides. No AI involved |

It starts with a file that states how the processes should talk:

```yaml
- id: BRAKE_REQ
  reply: BRAKE_ACK
  reply_within_us: 5000      # the reply must arrive in 5 ms
  min_sender_priority: 15    # the server inherits this priority
```

## What you get

| | |
|---|---|
| **Contracts** | Message types, byte layouts, value ranges, reply deadlines, sender priority, pulse timing and legal message order, in YAML, with line-numbered errors |
| **No code changes** | A preloaded library records the traffic of unmodified binaries. There is no proxy in the message path |
| **The cause of a late reply** | Trace reads the QNX kernel trace itself and names the thread that had the CPU and its priority, or the process that a blocked server was waiting for |
| **AI that has to prove it** | A model proposes a priority change and predicts the result. Trace runs it, and only the contracts can accept it |
| **A measured priority** | Trace runs the system at different priorities, checks every contract each time, and reports the range that works |
| **Deterministic verdicts** | 16 rules checked by a portable C99 engine on the target. Each violation cites the events that prove it |
| **Stand-ins for missing parts** | Trace can serve a component that does not exist yet, replying as its contract says |
| **Fault injection** | Delay, drop, corrupt or duplicate a chosen message at a chosen time |
| **Regression tests** | A failed run becomes a scenario that fails until the defect is fixed |
| **Kernel-trace markers** | Violations are written into the QNX kernel trace (`.kev`) for System Profiler |
| **Trace Studio** | Live timeline, latency against deadline, raw and decoded bytes, run history and HTML reports |

## Quickstart

You need Python 3.10 or newer. No QNX installation and no API key are required.

```sh
git clone https://github.com/KarimAdel-1/Trace.git && cd Trace
pip install -e host
trace demo        # opens Trace Studio on 46 runs recorded on a real QNX 8.0 kernel
```

The recording includes the AI experiments, the priority map and the reason behind each late reply. To run scenarios
yourself, use the built-in simulator:

```sh
cd examples/brake-by-wire
trace run priority_inversion --target sim     # fails on purpose: this is the defect
trace tune priority_inversion --target sim    # about 4 minutes: finds the priority that works
trace serve --open                            # opens Trace Studio on http://127.0.0.1:8787
```

Simulated runs are labelled **SIMULATED** everywhere. The simulator has no kernel, so `trace why` needs a QNX target or the
recording. If your shell cannot find `trace`, use `python -m trace_qnx`.

<details>
<summary>More commands</summary>

```sh
trace check                      # compile every contract and scenario
trace show latest                # verdict, violations by rule, latency percentiles
trace report latest --open       # standalone HTML evidence report
trace why latest                 # the thread that made each reply late (runs on QNX)
trace tune nominal --vary fusion # find the safe priority range of one component
trace fix priority_inversion     # let an AI propose a fix and test it (needs an OpenAI key)
trace regress latest             # turn the failed run into a regression test
trace doctor                     # check the installation and the target connection
```

</details>

## The demo: a fix that breaks something else

[`examples/brake-by-wire`](examples/brake-by-wire) is a fictional braking system made of four QNX
processes. `radar` (priority 35) feeds `fusion`, `fusion` sends brake requests to `brake_ctrl`, and
`cpu_hog` (priority 30) supplies load. The brake must be acknowledged within 5 ms and the radar
within 2 ms. Only the priority of `fusion` changes between the three acts.

| `fusion` priority | Result | What happened |
|---|---|---|
| **10** | ❌ Failed 20 of 20 runs | The load preempts `brake_ctrl`, which inherited priority 10. 3 or 4 brake replies per run are late, the worst by 9 ms |
| **40**, the obvious fix | ❌ Failed 20 of 20 runs | The brake recovers, but its work now outranks `radar`. 236 radar replies per run miss their deadline |
| **32**, between load and radar | ✅ Passed 20 of 20 runs | Both deadlines hold. The slowest brake reply took 4.5 ms |

The obvious fix moved the failure to another interface. Trace caught that on a real QNX kernel,
after our own plan had assumed priority 40 was the answer.

### Finding 32 without guessing

![The priority map: safe from 31 to 34](docs/assets/studio-tune.png)

`trace tune` found the range in 36 runs, in 2 minutes 41 seconds. It also found a mistake in our
contract: we had required priority 15 or higher, and the measurement says 31.

### A cause nobody had put in the demo

In one run the worst reply, 14.17 ms, was not caused by our load. Trace named `io-sock`'s `pf purge`
thread, part of the QNX network stack, which held the CPU for 9.24 ms at priority 21. A sender at 15 would have met
our contract and still been preempted by it.

These are QNX 8.0.0 runs in QEMU, 5 seconds each. The scheduling is real QNX behaviour; the
milliseconds are emulated and are not hardware measurements. Full results are in the
[verification log](docs/VERIFICATION.md).

## Fix with AI: proposed by a model, proved on QNX

![The AI's first idea failed on the QNX kernel, and its second one held](docs/assets/studio-fix.png)

`trace fix` gives an OpenAI model the measurements, including the kernel's account of each late reply. The model proposes a change
and predicts which deadlines will hold. Trace runs the change on the target, and the model gets the result back.

In the run above, the system had the "obvious fix" from act 2. The model first raised `radar` to 41 and predicted that every deadline would
be met. **The QNX kernel disagreed: 236 replies were late.** From the new trace the model saw that its change had no effect, lowered `fusion` to 34
instead, and that held in 3 of 3 runs.

| Case, 5 attempts each on QNX | Outcome, every time |
|---|---|
| `priority_inversion` | Fixed by the first experiment |
| `priority_overcorrected` | First idea failed, second one held |
| Robot arm (below) | "No priority change will fix this": the server is blocked on the network, not waiting for the CPU |

The model cannot cheat. It can change only the priorities of your own components: not a contract, not the load. It is not given the scenario's
name, description or comments, and it cannot declare success. [Full output](docs/evidence/qnx-fix-2026-12-13.txt).

## On code we did not write

We also ran Trace on an [open-source QNX robot arm controller](https://github.com/agarnung/qnx-robot-arm-control), with its
binaries unmodified. An OpenAI model drafted the contract from the project's C header and one sentence, "Every motion
command must be answered within 2 ms." The draft compiled on the first attempt, and we ran it unedited.

![Trace Studio showing that control_core waited 21.91 ms for io-sock](docs/assets/studio-robot-arm.png)

| | Time per motion command |
|---|---|
| What the controller's own log reports | 0.19 ms |
| How long its client waits for the reply | **22 ms** |

The controller stops its clock before it reads telemetry, and answers after. Trace found the wait in the kernel trace: `control_core`
was blocked on `io-sock`, the QNX network stack, in 601 of 606 late replies. We then cut the project's 20 ms telemetry
timeout to 1 ms. Replies still took 4.3 ms, so a shorter timeout alone does not meet the limit.

The project documents that timeout, and the 2 ms limit is ours, so this is a trade-off made visible and not a bug report.
[Results and steps to repeat it](examples/robot-arm/README.md).

## How it works

```mermaid
flowchart LR
  subgraph HOST["Your PC"]
    Y["Contracts and<br/>scenarios (YAML)"] --> C["trace CLI"]
    C --> DB[("Evidence<br/>store")] --> S["Trace Studio"]
  end
  subgraph TARGET["QNX 8.0 target"]
    P1["client +<br/>libtrace-shim"] -- "MsgSend / MsgReply" --> P2["server +<br/>libtrace-shim"]
    P1 -. "shared memory" .-> A["trace-agent<br/>contract checker"]
    P2 -. "shared memory" .-> A
    A --> TL["kernel trace<br/>(.kev)"]
  end
  C <-- "TCP 7878" --> A
```

1. **Declare.** Write a contract per service. The compiler checks it before anything runs.
2. **Observe.** `libtrace-shim.so` is preloaded into each component and records every message with
   its timestamp, priority and payload.
3. **Check.** `trace-agent` runs the records through the contract checker on the target and streams
   the evidence to your PC.
4. **Explain.** For a late reply, Trace finds the same request in the kernel trace. It adds up which
   threads ran while the server was ready, and what the server waited for while it was blocked.
5. **Fix.** An AI model proposes a priority change. Trace runs it, the contracts judge it, and the model learns from the result.
6. **Tune.** Trace repeats the scenario at other priorities and searches for the edges of the safe range.
7. **Keep.** Every run is stored. A failure can be replayed, reported, or saved as a regression test.

Trace works alongside the QNX tools rather than replacing them. System Profiler shows everything the
kernel did, and you look for the problem. Trace knows what the integration was supposed to do, so it can
go straight to the request that broke it.

## Run it on QNX

Trace ships a build file for a small QNX 8.0 image that boots in QEMU straight into `trace-agent`. On
Windows you need QNX SDP 8.0 and QEMU:

```powershell
# The SDP is expected in your user folder (qnx800). If yours is elsewhere, set $env:QNX_SDP first.
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1

# in a second terminal
cd examples\brake-by-wire
trace doctor --target 127.0.0.1:7878
trace run priority_inversion --target 127.0.0.1:7878
```

To use your own target, build with `make -C target build-x86_64` or `build-aarch64le` and copy the
binaries over SSH. The [setup guide](docs/QNX_SETUP.md) covers both routes from a clean machine.

| | Version |
|---|---|
| QNX | SDP 8.0, with `qcc` and `mkifs` from the SDP |
| Verified target | QEMU x86_64, 1 virtual CPU, instruction-counted time |
| Builds, not yet run | aarch64le (Raspberry Pi 5) |
| Host | Python 3.10 or newer on Windows, Linux or macOS |
| Studio development only | Node 18 or newer. The built UI is included |

To test your own programs, put them in the image with `build-image.ps1 -Add`. [Section 4.5 of the setup
guide](docs/QNX_SETUP.md#45-test-your-own-programs) shows how.

## Optional AI assist

Trace works fully without AI. With an OpenAI key it can also:

- **Fix a failure** (`trace fix`). An agent loop with a hard limit: propose, run on the target, read the measurement, try again. It
  stops after 5 experiments, or when a change has met every contract 3 times in a row.
- **Explain a violation.** The model gets a bounded evidence pack, including the kernel schedule that
  `trace why` measured, and suggests causes and next steps. Code checks every event it cites, and drops
  any that are not in the evidence.
- **Draft a contract** from a C header or a requirement. The normal compiler checks the draft, and you
  decide whether to save it.

AI never decides pass or fail. To turn it on, run
`pip install -e "host[ai]"` and put `OPENAI_API_KEY=...` in a git-ignored `.env` file at the repository
root. Design details are in the [AI notes](host/trace_qnx/ai/README.md).

## Tests

```sh
cd host && python -m pytest -q             # 439 tests
sh target/engine/host_test.sh              # C engine: strict warnings, UBSan, fuzzing
sh .github/scripts/target_checks.sh        # QNX sources and agent unit tests, no SDP needed
cd studio && npm ci && npm run build       # type-check and build Studio
```

Set `TRACE_SIM_SPEED=10` to run simulated scenarios ten times faster. A parity test feeds the same
traffic to the C engine and to the simulator and requires the same result from both.

## Project layout

| Path | Contents |
|---|---|
| [`target/`](target) | QNX side in C: agent, recording library, contract engine, demo components, QEMU image |
| [`host/`](host) | Python package `trace_qnx`: CLI, compilers, evidence store, server, simulator |
| [`studio/`](studio) | Trace Studio source (React, TypeScript) |
| [`examples/brake-by-wire/`](examples/brake-by-wire) | Demo contracts, scenarios and a regression |
| [`examples/robot-arm/`](examples/robot-arm) | Contracts and scenarios for a third-party project |
| [`docs/`](docs) | [Architecture](docs/ARCHITECTURE.md) · [Formats and protocol](docs/PROTOCOL.md) · [QNX setup](docs/QNX_SETUP.md) · [Verification](docs/VERIFICATION.md) · [Judging guide](docs/JUDGING.md) |

## Limits

- No run on physical hardware yet. All QNX results come from QEMU.
- Recording costs CPU time. On the emulated target, Trace's own agent took 1 to 2 ms of each late reply.
  `trace why` reports that share, so you can see whether it changed the outcome.
- `trace fix` changes priorities only, and was measured on three cases. "No priority change will fix this" is the model's conclusion, not a
  measurement, and is labelled that way.
- `trace tune` varies one component at a time, and its answer holds for the load in that scenario.
- `trace why` explains late replies. It does not explain other violations. For a blocked server it names the process it
  waited for, not what that process was doing.
- A contract names one reply type per request, so it cannot yet describe a service that answers with a separate error message.
- Kernel traces were checked with `traceprinter`, not yet in the System Profiler window.
- Trace is an engineering tool. It is not safety-certified, and its output is not evidence of
  compliance with ISO 26262, IEC 61508 or any other standard.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under [Apache 2.0](LICENSE). Studio's typeface, Manrope, is under the
[SIL Open Font License](studio/src/manrope-LICENSE.txt). Built for the QNX Global
Hackathon, category Developer Tooling & Host Tools.

QNX, Momentics and Neutrino are trademarks of BlackBerry Limited. Trace is an independent project, not
affiliated with or endorsed by BlackBerry or QNX.
