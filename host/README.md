# Trace host tools (`trace`)

The host half of Trace: it compiles YAML contracts and scenarios into the line formats that
`trace-agent` understands (KCT / KST), drives runs on a QNX 8.0 target (or the built-in simulator),
stores every evidence event in SQLite, computes deterministic verdicts, turns failing runs into
regression scenarios and renders standalone HTML evidence reports. It also hosts Trace Studio
(`trace serve`).

Normative formats and protocols: [`docs/PROTOCOL.md`](../docs/PROTOCOL.md). Architecture:
[`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).

## Install

Python 3.10 or newer. The core depends only on PyYAML; the AI assist is optional.

```
cd host
python -m pip install -e .            # provides the `trace` command
python -m pip install -e .[ai,test]   # optional: openai SDK and pytest
```

Without installing, `python -m trace_qnx ...` works from the `host/` directory.

## Five-minute tour (no target needed)

```
cd examples/brake-by-wire
trace check                            # compile every contract and scenario, show diagnostics
trace run nominal                      # simulator by default; exit 0 = pass
trace run priority_inversion           # the story: BRAKE_ACK misses 5 ms -> exit 1
trace show latest                      # verdict, violations grouped by rule, latency table
trace report latest --open             # standalone HTML evidence report
trace regress latest                   # regressions/regress_priority_inversion_<id>.yaml
trace run priority_fixed               # fusion at priority 32 (above the hog, below radar): passes under the same load
trace serve --open                     # Trace Studio on http://127.0.0.1:8787
```

Everything produced by the simulator is labelled SIMULATED (console, Studio, report watermark).
Set `TRACE_SIM_SPEED=10` to run simulated scenarios ten times faster than real time.

On a real target, start `trace-agent` on QNX and pass its address. With Trace's QEMU boot image
([docs/QNX_SETUP.md, section 4](../docs/QNX_SETUP.md#4-recommended-traces-boot-image-on-qemu-for-windows))
the agent is already running and forwarded to `127.0.0.1:7878`:

```
trace doctor --target 127.0.0.1:7878   # reachability + agent/OS/release/arch: trace-agent 0.1.0 on QNX 8.0.0 x86pc
trace run priority_inversion --target 127.0.0.1:7878
```

The component binaries must already exist at the scenario's launch paths on the target
(`/tmp/trace/<name>` in the examples; the QEMU image provides them); deployment is outside the
CLI's scope.

## Commands

| Command | What it does | Exit code |
|---|---|---|
| `trace compile <yaml...> [-o DIR]` | Contract YAML to KCT, scenario YAML to KST (kind detected from the first key). Diagnostics as `file:line: level: message`. A lone scenario is cross-checked against `../contracts/*.yaml`. | 0 ok, 1 errors |
| `trace check` | Compiles every contract and scenario of the workspace. | 0 ok, 1 errors |
| `trace run <scenario> [-t sim\|host:port] [--run-id ID] [-v]` | Runs a scenario with a live console: lifecycle, marks, faults and the first violations of each rule as they happen, plus a progress line. Ctrl-C stops the run cleanly (the agent sends `run_end`). | 0 pass, 1 fail, 2 error |
| `trace runs [-n N]` | Recorded runs, newest first. | 0 |
| `trace show <run> [-n N] [--all]` | Verdict with evidence seqs, violations grouped by rule, reply-latency percentiles vs deadline. `<run>` is an id, a unique prefix or `latest`. | 0 |
| `trace why <run> [seq]` | Names the thread that had the CPU while a reply was late, or the process a blocked server waited for, from the run's kernel trace. Without `seq`, one example per cause. Needs a run on QNX with `trace: true`. | 0, 2 if it cannot answer |
| `trace tune <scenario> [--vary COMPONENT[:FLAG]] [-t sim\|host:port] [--from N] [--to N] [--repeat N] [--save]` | Runs the scenario at different priorities of one component and reports the range that meets every contract. | 0 found, 1 no safe priority, 2 error |
| `trace fix <scenario> [-t sim\|host:port] [--experiments N] [--repeat N] [--save]` | An AI model proposes priority changes; Trace runs each one and the contracts decide. Needs an OpenAI key. | 0 fixed or nothing to fix, 1 not fixed, 2 error |
| `trace demo [-p PORT] [--no-open]` | Opens Studio on QNX runs recorded in the package. Needs no target and no key. | 0 |
| `trace report <run> [-o FILE] [--open]` | Writes the HTML report (default `<ws>/.trace/reports/<run>.html`). | 0 |
| `trace regress <run> [--name NAME]` | Writes `<ws>/regressions/<name>.yaml` from a failing run. | 0, 1 if nothing to regress |
| `trace serve [--port 8787] [--open]` | Trace Studio and the HTTP API (PROTOCOL.md section 6). | |
| `trace sim [--port 7878]` | Standalone simulator speaking the agent protocol. | |
| `trace doctor [-t host:port ...]` | Python, PyYAML, workspace, evidence store, AI key presence (never its value), target reachability. | 0 ok, 1 problems |

Common options: `-w/--workspace DIR` (default `$TRACE_WORKSPACE` or the current directory),
`--no-color`. `TRACE_TARGET` sets the default `--target`. Colours follow `NO_COLOR` / `FORCE_COLOR`
and are enabled on Windows 10+ consoles through virtual-terminal processing.

## Workspace layout

```
<ws>/contracts/*.yaml, <ws>/**/contracts/*.yaml   contracts
<ws>/**/scenarios/*.yaml                          scenarios
<ws>/regressions/<name>.yaml                      generated regressions (also runnable scenarios)
<ws>/.trace/trace.db                                evidence store (SQLite, WAL)
<ws>/.trace/traces/<run_id>.kev                    kernel traces fetched from the agent
<ws>/.trace/reports/<run_id>.html                  reports written by `trace report`
```

## Package layout

| Module | Responsibility |
|---|---|
| `trace_qnx.contracts` | Contract YAML to validated model to KCT v1. YAML is *composed* (not `safe_load`ed) so every diagnostic has a line number and YAML 1.1 quirks (`on:` becoming `True`) cannot corrupt names. All diagnostics of PROTOCOL.md section 1, plus engine limits, duplicate keys, typo hints. Message types are emitted as hex (`0x2001`); floats use the shortest round-trip representation. |
| `trace_qnx.scenario` | Scenario YAML to KST v1. Validates fault kinds, priorities 1..255, rule ids, payload hex and KST token rules; cross-checks contracts, stubbed services, fault targets and corrupt fields against the workspace contracts. |
| `trace_qnx.workspace` | Discovery, compile caching (per file stat, invalidated when contracts change), KCT bundling, regression saving, store access. |
| `trace_qnx.client` | Agent control protocol client: one receive buffer for partial lines and raw trace bodies, ack matching per command, events received before an ack are queued, `stop()` is safe from another thread while `events()` iterates, every wait has a deadline. |
| `trace_qnx.runner` | `execute_run`: compile, connect (or start the simulator on an ephemeral port), LOAD, SCENARIO, RUN, persist each event as it arrives, STOP on request or overrun, fetch the `.kev`, compute and store the verdict. Failed runs are stored with the error in their verdict. |
| `trace_qnx.store` | Thread-safe SQLite store. Evidence events are immutable and idempotent per `(run_id, seq)`; AI output lives in its own table. |
| `trace_qnx.verdict` | PROTOCOL.md section 7. Every expectation result carries the evidence seqs that decided it. A run without `run_end`, or ending with reason `error`, never passes. |
| `trace_qnx.kev` | Reader for QNX kernel trace files: thread states, priorities, names and user events, with no SDP tools needed. |
| `trace_qnx.why` | Finds a late request in the kernel trace and explains where its time went. |
| `trace_qnx.tune` | The priority search and its stored maps (`<ws>/.trace/tunes/`). |
| `trace_qnx.fix` | The propose, run, measure loop behind `trace fix`, its rules and its stored documents (`<ws>/.trace/fixes/`). |
| `trace_qnx.demo` | Makes and opens the recording behind `trace demo`. |
| `trace_qnx.regress` | Failing run to regression YAML (see below). |
| `trace_qnx.report` | Standalone HTML report: inline CSS and SVG, light and print friendly. |
| `trace_qnx.cli` | The `trace` command (argparse, no external CLI libraries). |
| `trace_qnx.server`, `trace_qnx.sim`, `trace_qnx.ai` | Studio/HTTP API, simulator, optional AI assist (separate modules, see their READMEs). |

## Regressions

`trace regress <run>` (or Studio's button) produces a scenario that:

- keeps the original contracts, launch set (paths, args, priorities), stubs, faults, marks and sends;
- keeps the original expectations and adds `no_violation <rule> <message>` for every violated pair
  that the scenario did not deliberately provoke (`expect violation` lines stay as they are), so it
  **fails while the defect is present and passes once it is fixed**;
- starts with a comment naming the source run and the violation seqs;
- offers the recorded inputs of pure sources (components that only send, such as `radar`) as
  commented-out `sends:` with their exact timing and bytes, from run start until every observed kind
  of violation had occurred. Replaying them while the source still runs would double the traffic,
  so this is opt-in: uncomment them and remove the source from `launch`.

## Evidence report

`trace report` writes one HTML file with no external assets: target information and verdict,
expectations with links to their evidence, violations grouped by rule with expected/observed values
and the raw and decoded payload of the offending messages, a reply-latency table (p50/p95/p99/max
against the contract deadline) and an inline SVG latency chart, the run timeline, and the full event
log (collapsed; evidence links open it). Simulated runs carry a SIMULATED banner and watermark. AI
output, when present, sits in its own section titled "AI-generated hypothesis — not evidence".

## Robustness and security notes

- `trace serve` binds 127.0.0.1 and refuses non-loopback `Host` headers (DNS rebinding). Binding
  any other address prints a warning: there is no authentication.
- State-changing requests (POST/PUT/DELETE) carrying a foreign `Origin` are refused (CSRF); the
  Studio itself, the Vite dev server and non-browser clients (no `Origin`) are allowed.
- `GET /api/runs/{id}?since=<seq>&limit=<n>` pages through the events of a big run; the reply
  then carries `next_since` (null on the last page). Without the parameters all events are returned.
- Agent events are shape-checked on ingestion (`trace_qnx/events.py`): a field of the wrong type is
  neutralised and named in the event's `malformed` list; an event without an integer `seq` is
  dropped and the run's verdict fails ("evidence is incomplete"). A disconnect, a non-JSON line or a
  missing `run_end` ends the run with an error verdict; it is never left running.
- YAML is composed with PyYAML's `SafeLoader`; alias expansion is capped (200k values) and deep
  nesting is a diagnostic, so a hostile contract cannot hang the compiler.

## Tests

```
cd host
python -m pytest -q
```

The suite covers compiler diagnostics and line numbers, the KCT golden output against
PROTOCOL.md section 2, scenario validation and KST output, verdict rules, the store, the client
against fake agents (partial lines, out-of-order acks, binary trace bodies, timeouts, dropped
connections), the runner against a fake agent and the simulator, regression generation, report
rendering and every CLI command. `test_event_shapes.py` builds the C engine with `zig cc` when it is
available and checks that the simulator's events have the same shape as the engine's.
