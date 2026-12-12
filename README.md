<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/trace-logo-dark.svg">
    <img src="docs/assets/trace-logo-light.svg" alt="Trace" width="420">
  </picture>
</p>

<p align="center">
  <b>Contract testing for QNX 8.0 message passing.</b><br>
  Declare how your processes should talk. Trace checks it on the running target, proves what broke,<br>
  and turns every failure into a regression test.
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
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-it-on-qnx">Run it on QNX</a> ·
  <a href="docs/ARCHITECTURE.md">Docs</a>
</p>

![Trace Studio showing a failed run on QNX 8.0](docs/assets/studio-run.png)

## Why Trace

A QNX system is a set of processes that talk through `MsgSend`, `MsgReceive`, `MsgReply` and
pulses. Different teams write them, and the interface between them is usually a struct in a header
plus assumptions nobody wrote down: which messages are legal in which order, how fast a reply must
arrive, and at what priority a client must send. That last one matters because a QNX server thread
inherits the priority of the client it is serving.

When an assumption breaks, every component still passes its own tests. The failure shows up late,
under load, as a timing problem nobody can reproduce.

Trace makes those assumptions a file you can check:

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
| **Deterministic verdicts** | 16 rules checked by a portable C99 engine on the target. Each violation cites the events that prove it |
| **Stand-ins for missing parts** | Trace can serve a component that does not exist yet, replying as its contract says |
| **Fault injection** | Delay, drop, corrupt or duplicate a chosen message at a chosen time |
| **Regression tests** | A failed run becomes a scenario that fails until the defect is fixed |
| **Kernel-trace markers** | Violations are written into the QNX kernel trace (`.kev`) for System Profiler |
| **Trace Studio** | Live timeline, latency against deadline, raw and decoded bytes, run history and HTML reports |

## Quickstart

You need Python 3.10 or newer. This uses the built-in simulator, so no QNX installation is required.

```sh
git clone https://github.com/KarimAdel-1/Trace.git && cd Trace
pip install -e host
cd examples/brake-by-wire
trace run priority_inversion --target sim     # fails on purpose: this is the defect
trace serve --open                            # opens Trace Studio on http://127.0.0.1:8787
```

Simulated runs are labelled **SIMULATED** everywhere. If your shell cannot find `trace`, use
`python -m trace_qnx`.

<details>
<summary>More commands</summary>

```sh
trace check                      # compile every contract and scenario
trace show latest                # verdict, violations by rule, latency percentiles
trace report latest --open       # standalone HTML evidence report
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
| **10** | ❌ Failed 20 of 20 runs | The load preempts `brake_ctrl`, which inherited priority 10. 4 to 11 brake replies per run were late, the worst by 10 ms |
| **40**, the obvious fix | ❌ Failed 20 of 20 runs | The brake recovers, but its work now outranks `radar`. 64 to 117 radar replies per run miss their deadline |
| **32**, between load and radar | ✅ Passed 16 of 20 runs | Both deadlines hold. The 4 failures were one brake reply each, at most 0.31 ms over the limit |

The obvious fix moved the failure to another interface. Trace caught that on a real QNX kernel,
after our own plan had assumed priority 40 was the answer.

These are 60 runs of 5 seconds each on QNX 8.0.0 in QEMU. The scheduling is real QNX behaviour; the
milliseconds are emulated and are not hardware measurements. Full results are in the
[verification log](docs/VERIFICATION.md).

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
4. **Keep.** Every run is stored. A failure can be replayed, reported, or saved as a regression test.

Trace works alongside the QNX tools rather than replacing them. System Profiler shows everything the
kernel did. Trace says what the integration was supposed to do, and whether it did.

## Run it on QNX

Trace ships a build file for a small QNX 8.0 image that boots in QEMU straight into `trace-agent`. On
Windows you need QNX SDP 8.0 and QEMU:

```powershell
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1 -Sdp C:\path\to\qnx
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
| Verified target | QEMU x86_64, 2 virtual CPUs |
| Builds, not yet run | aarch64le (Raspberry Pi 5) |
| Host | Python 3.10 or newer on Windows, Linux or macOS |
| Studio development only | Node 18 or newer. The built UI is included |

## Optional AI assist

Trace has no autonomous AI agents. It has two optional helpers that call an OpenAI model when you ask:

- **Explain a violation.** The model gets a bounded evidence pack and suggests likely causes. Code
  checks every event it cites, and drops any that are not in the evidence.
- **Draft a contract** from a C header or a requirement. The normal compiler checks the draft, and you
  decide whether to save it.

AI never decides pass or fail, and Trace works fully without it. To turn it on, run
`pip install -e "host[ai]"` and put `OPENAI_API_KEY=...` in a git-ignored `.env` file at the repository
root. Design details are in the [AI notes](host/trace_qnx/ai/README.md).

## Tests

```sh
cd host && python -m pytest -q             # 346 tests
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
| [`docs/`](docs) | [Architecture](docs/ARCHITECTURE.md) · [Formats and protocol](docs/PROTOCOL.md) · [QNX setup](docs/QNX_SETUP.md) · [Verification](docs/VERIFICATION.md) · [Judging guide](docs/JUDGING.md) |

## Limits

- No run on physical hardware yet. All QNX results come from QEMU.
- Kernel traces were checked with `traceprinter`, not yet in the System Profiler window.
- Trace is an engineering tool. It is not safety-certified, and its output is not evidence of
  compliance with ISO 26262, IEC 61508 or any other standard.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under [Apache 2.0](LICENSE). Built for the QNX Global
Hackathon, category Developer Tooling & Host Tools.

QNX, Momentics and Neutrino are trademarks of BlackBerry Limited. Trace is an independent project, not
affiliated with or endorsed by BlackBerry or QNX.
