# Verification log

What has been run, where, and what the numbers mean.

**Where:** QNX 8.0.0 in QEMU 11.1 x86_64 on a Windows 11 laptop (Core i7-1165G7), started with
[`run-qemu.ps1 -Headless`](../target/qemu/run-qemu.ps1). Each run lasts 5 s unless noted.

## Repeatable runs, 2026-12-12 (current setup)

One virtual CPU, with guest time counted in executed instructions (`-icount`) instead of following the PC's
clock. If Windows pauses QEMU, QNX does not see the pause. One line per run is in
[`evidence/qnx-repeatable-runs-2026-12-12.txt`](evidence/qnx-repeatable-runs-2026-12-12.txt).

| Scenario | Expected | Got it | Detail (range over the runs) |
|---|---|---|---|
| `nominal` | PASS | 20 of 20 | Worst `BRAKE_ACK` 3.6 to 4.6 ms (limit 5). See the note below |
| `priority_inversion` | FAIL | 20 of 20 | 3 or 4 late `BRAKE_ACK`s, worst 11.1 to 14.2 ms; `prio.min` on 473 or 474 `BRAKE_REQ`s |
| `priority_overcorrected` | FAIL | 20 of 20 | 236 late `RADAR_ACK`s, worst 3.6 to 3.7 ms (limit 2). No late `BRAKE_ACK` |
| `priority_fixed` | PASS | 20 of 20 | Worst `BRAKE_ACK` 3.6 to 4.5 ms, worst `RADAR_ACK` 0.06 ms |
| `clamp_bug` | FAIL | 5 of 5 | 26 `field.range` |
| `protocol_skip_init` | FAIL | 5 of 5 | 295 `protocol.order` |
| `stubbed_brake` | PASS | 5 of 5 | The agent served `brake_ctrl` |
| `fault_injection` | PASS | 5 of 5 | The injected 7 ms delay was detected, as one late reply |

**A note on `nominal`.** With its earlier settings (`fusion` at 20, no kernel trace) it passed 18 of 20. Each failure
was one reply of about 13.3 ms. A thread of the QNX network stack, `io-sock`'s `pf purge`, runs at priority 21 and
held the CPU for more than 2 ms in 16 of 40 kernel traces, for up to 9.24 ms. We moved `fusion` to 22, above
it, and turned the kernel trace on so that any late reply can be explained. This fits the failures, but we have not
proven that it caused them: neither failure was traced, and 25 traced runs at priority 20 all passed.

### Finding the priority: `trace tune`

`trace tune priority_inversion` on the same target took 36 runs and 2 min 41 s. It reported 31 to 34 as safe and
recommended 32. At 30 and below `BRAKE_REQ` replies were late; at 35 and above `RADAR_FRAME` replies were. The
contract asks for 15. The worst reply at every priority is in
[`evidence/qnx-tune-2026-12-12.txt`](evidence/qnx-tune-2026-12-12.txt).

### Finding the cause: `trace why`

Output for two runs: [`evidence/qnx-why-2026-12-12.txt`](evidence/qnx-why-2026-12-12.txt).

- **Same delay, measured twice.** The kernel trace and Trace's own recording agree within about 6 µs on each late
  reply, for example 12,066 and 12,072 µs.
- **Same events as QNX's tool.** Trace reads the `.kev` file itself. On one trace, its 120,316 thread events match the output
  of `traceprinter` exactly.
- **Trace's own load is part of the wait.** `trace-agent` took 1.0 to 1.9 ms of the late replies in that file, on this
  emulated CPU. All three would still have missed its deadline without it.

### Code we did not write: a robot arm controller

Two unmodified programs from [agarnung/qnx-robot-arm-control](https://github.com/agarnung/qnx-robot-arm-control) at commit `406a317`, 5 runs of
10 s per scenario. One entry per run: [`evidence/qnx-robot-arm-2026-12-12.txt`](evidence/qnx-robot-arm-2026-12-12.txt). What each
scenario does is in the [example's README](../examples/robot-arm/README.md).

| Scenario | Passed | Late replies (limit 2 ms, ours) | Cause found by `trace why` |
|---|---|---|---|
| `arm_nominal` | 5 of 5 | 0 of 960 | |
| `arm_loaded` | 4 of 5 | 1 of 4,333 | The load process, still starting at priority 10 |
| `arm_telemetry` | 0 of 5 | 602 of 726 | `control_core` blocked on `io-sock` in 596 |
| `arm_telemetry_short_wait` | 0 of 5 | 678 of 905 | `control_core` blocked on `io-sock` in 671 |
| `arm_ai_contract` | 0 of 5 | 606 of 733 | `control_core` blocked on `io-sock` in 601 |

Getting there needed four fixes in Trace, because our own demo had never exercised them:

- The message type was assumed to be the first two bytes. This project puts a magic number and a version first, so contracts now
  have `type_offset`.
- A request and a reply could not share a type number. Now they can.
- `trace why` said only that a blocked server was "waiting for something else". It now names the process.
- The host accepted a contract that the target rejected, when an unused reply had stub values. The compiler now leaves those out.

## Earlier repeated runs, 2026-12-12 (PC clock)

These runs used 2 virtual CPUs and guest time that follows the PC's clock, which is what `run-qemu.ps1 -HostClock` does now.
They are the reason for the change above.

All 92 ran in one boot of the target. One line per run is in
[`evidence/qnx-runs-2026-12-12.txt`](evidence/qnx-runs-2026-12-12.txt).

| Scenario | Expected | Got it | Detail (range over the runs) |
|---|---|---|---|
| `nominal` | PASS | 13 of 20 | Worst `BRAKE_ACK` 3.9 to 7.3 ms (limit 5). Failing runs had 1 to 3 late replies out of about 740 |
| `priority_inversion` | FAIL | 20 of 20 | 4 to 11 late `BRAKE_ACK`s, worst 9.9 to 15.2 ms; `prio.min` on 469 to 471 `BRAKE_REQ`s |
| `priority_overcorrected` | FAIL | 20 of 20 | 64 to 117 late `RADAR_ACK`s, worst 3.2 to 5.0 ms (limit 2). One late `BRAKE_ACK` in 2 of the runs |
| `priority_fixed` | PASS | 16 of 20 | Worst `BRAKE_ACK` 3.3 to 5.3 ms, worst `RADAR_ACK` 0.6 to 1.6 ms. Each failing run had one late `BRAKE_ACK`, 5.07 to 5.31 ms |
| `clamp_bug` | FAIL | 3 of 3 | 26 `field.range` |
| `protocol_skip_init` | FAIL | 3 of 3 | 294 `protocol.order` |
| `stubbed_brake` | PASS | 3 of 3 | The agent served `brake_ctrl` |
| `fault_injection` | PASS | 3 of 3 | The injected delay was detected |

**Reading the 16 of 20.** The broken configurations fail every time, by a wide margin. The configurations
that should pass sometimes miss a deadline by one reply, because a software-emulated CPU shares a laptop with
everything else running on it. With instruction-counted time, the same `priority_fixed` configuration passes 20 of 20.

**Two problems these runs exposed, both fixed:**

- Windows 11 slows the timers of a process whose window is hidden. `run-qemu.ps1 -Headless` hid QEMU's
  window, and `nominal` then failed every time. It now starts minimized at high
  priority. One later boot was still throttled, so the script also turns the throttling off explicitly.
- The agent never deleted old kernel traces. On the QEMU image they live in RAM, so after about 25 traced
  runs the target ran out of memory. It now keeps only the latest one.

## AI-proposed fixes, 2026-12-13

`trace fix` with `gpt-6.2-sol` on QNX 8.0.0 in QEMU, 5 completed attempts per case. Accepting a change took 3 runs in a row that met every contract.
[Full output](evidence/qnx-fix-2026-12-13.txt).

| Case | Outcome | Experiments |
|---|---|---|
| `priority_inversion` | Fixed, 5 of 5 | `fusion` 31 held |
| `priority_overcorrected` | Fixed, 5 of 5 | `radar` 41 failed (the model had predicted success), then `fusion` 34 held |
| `arm_ai_contract` | "No priority change will fix this", 5 of 5 | None proposed. This is the model's conclusion, and it agrees with the kernel trace: 122 of 123 late replies were blocked on `io-sock` in the attempt we recorded |

The `radar` change had no effect because the demo's `radar` sets its own priority when it starts. The scenario does not say so, and the model
found it out from the measurement. Both answers lie inside the 31 to 34 range that `trace tune` had measured without AI.

Four more attempts did not complete and are not counted: one robot arm run without its mock robot, and three that stopped when the PC's disk was full.
Three cases show that the loop works. They do not show how often it would succeed on other systems.

## First pass, 2026-12-09

This table is the earlier log. The repeated runs above replace its 4-run counts.

Recorded from real runs. The QEMU column is QNX 8.0.0 (`x86pc`) in QEMU x86_64 with 2 vCPUs in
software emulation (TCG): verdicts are real kernel behaviour, but **absolute timings are
emulated**, not hardware measurements. Counts are per 5 s run.

| Check | QEMU x86_64 (SDP 8.0) | Raspberry Pi 5 (SDP 8.0) |
|---|---|---|
| `make` with `qcc` builds all products without warnings | ✅ 2026-12-09, `-Vgcc_ntox86_64`, 0 errors / 0 warnings | ✅ 2026-12-09 (build only), `-Vgcc_ntoaarch64le`, 0 errors / 0 warnings |
| SDP 8.0 `libc.so.6` exports every symbol the shim interposes (`MsgSend*`, `MsgReceive*`, `MsgReply*`, `MsgError*`, `MsgSendPulse*`, `name_attach`, `name_open`, `ConnectDetach`) | ✅ 2026-12-09, checked with `ntox86_64-nm -D` | — (same libc API) |
| Boot image (`target/qemu/trace-x86_64.build`) builds with `mkifs` and boots into `trace-agent` | ✅ 2026-12-09, ~16 MB image | — (QEMU only) |
| `trace doctor` reaches the agent (HELLO reports QNX 8.0) | ✅ 2026-12-09, `trace-agent 0.1.0 on QNX 8.0.0 x86pc` | _not yet run_ |
| `nominal` passes | ✅ 2026-12-09, 490 `BRAKE_REQ` / 246 `RADAR_FRAME` observed via the shim; worst `BRAKE_ACK` 4.07 ms (limit 5), worst `RADAR_ACK` 0.66 ms (limit 2) | _not yet run_ |
| Act 1: `priority_inversion` fails with `timing.reply_within` + `prio.min` | ✅ 2026-12-09, FAIL 4/4 runs: 4–9 late `BRAKE_ACK`s, worst 10.4–12.0 ms; `prio.min` on all ~472 `BRAKE_REQ`s | _not yet run_ |
| Act 2: `priority_overcorrected` meets the brake deadline but fails on `RADAR_FRAME` | ✅ 2026-12-09, FAIL 4/4 runs: 22–28 `RADAR_ACK`s over 2 ms | _not yet run_ |
| Act 3: `priority_fixed` passes under the same load | ✅ 2026-12-09, PASS 4/4 runs, worst `BRAKE_ACK` 4.3–4.8 ms | _not yet run_ |
| `clamp_bug`, `protocol_skip_init` fail with the expected rule | ✅ 2026-12-09, 26 `field.range` (decel 12.5 outside [0, 9.81]); 293 `protocol.order` | _not yet run_ |
| `stubbed_brake` passes (agent stub serves brake_ctrl) | ✅ 2026-12-09, stub served `trace_demo/brake_ctrl` | _not yet run_ |
| `fault_injection` detects the injected 7 ms delay | ✅ 2026-12-09, PASS (the delay was detected) | _not yet run_ |
| `.kev` fetched, Trace markers in the kernel timeline | ✅ 2026-12-09, ~40 MB per run in `.trace/traces`; decoded with `traceprinter`, marks and violations present as `USREVENT` strings | _not yet run_ |
| `.kev` opened in the System Profiler GUI | _not yet done_ | _not yet done_ |
| Worst `BRAKE_ACK`, inversion vs fixed | 10.4–12.0 ms vs 4.3–4.8 ms (emulated timing) | _not yet run_ |

Before the priority scenarios used `brake_ctrl -w 2500` (now 2200), the 3 ms default work left so little
slack that `priority_fixed` passed only 2 of 3 runs, failing once on a single 5.23 ms reply:
emulator jitter, not a priority effect.

## What is simulated and what is verified

- **Verified on the host:** the contract and scenario compilers, the C engine (unit tests under
  `-Werror` and UBSan), simulator/engine parity, verdicts, store, client, server, regressions,
  report, AI citation validation, Studio build.
- **Verified on QNX 8.0 (QEMU x86_64, 2 vCPU, software emulation), 2026-12-09:** the `qcc`
  build for x86_64 and aarch64le (0 errors, 0 warnings), the boot image, `trace doctor`, and every
  demo scenario with the expected verdict, and kernel-trace capture with Trace's markers in the `.kev` (decoded with `traceprinter`). Details
  in the table above.
- **Emulated timing.** QEMU without hardware acceleration emulates the CPU, so latencies such as
  "worst `BRAKE_ACK` 4.07 ms" describe that emulator, not a real ECU. The verdicts come from the
  real QNX scheduler and kernel, but hardware numbers need hardware.
- **AI assist, live, 2026-12-12:** three explanations and one contract draft against the OpenAI API. The first
  explanation cited only real events but did not name the root cause, because its evidence covered one service.
  We then added the kernel schedule and the other components' priorities. The next two explanations, one for the inversion and
  one for the over-correction, both named the true cause, and no citation had to be dropped. The draft
  compiled on the first attempt with one warning, but placed the message type at offset 0 when the header
  has it at offset 6. We then added `type_offset` to the contract format and to the instructions. On 2026-12-13 a new draft from the
  robot arm project's header put the type at offset 6, compiled on the first attempt with three warnings, and ran unedited on QNX
  (`arm_ai_contract` above). The automated tests use a fake client.
- **Not yet done:** any run on a Raspberry Pi 5 (aarch64le is build-only), and opening a `.kev` in the
  System Profiler GUI. Limitations are listed in [`target/README.md`](../target/README.md).
- **Simulated output is labelled.** Events carry `"simulated": true`; Studio shows a banner;
  reports carry a SIMULATED watermark. The simulator's "trace" is a placeholder, not a `.kev`.
  Studio's `?mock=1` mode (UI review without a server) shows canned data and canned AI text, and
  is labelled as such.
- **No safety claims.** The brake-by-wire system is fictional and exists only to tell the story.
  Trace produces engineering evidence for integration testing. It is not a safety-certified tool,
  and its output is not evidence of compliance with ISO 26262, IEC 61508 or any other standard.

