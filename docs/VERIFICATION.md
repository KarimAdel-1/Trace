# Verification log

What has been run, where, and what the numbers mean.

## Repeated runs, 2026-12-12

QNX 8.0.0 in QEMU 11.1 x86_64, 2 vCPUs, software emulation, on a Windows 11 laptop (Core i7-1165G7).
The host was running [`run-qemu.ps1 -Headless`](../target/qemu/run-qemu.ps1). Each run lasts 5 s, and all 92 ran
in one boot of the target. One line per run is in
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
that should pass sometimes miss a deadline by one reply. We attribute that to the emulator: a software-emulated
CPU shares a laptop with everything else running on it. That has not been confirmed on hardware.

**Two problems these runs exposed, both fixed:**

- Windows 11 slows the timers of a process whose window is hidden. `run-qemu.ps1 -Headless` hid QEMU's
  window, and `nominal` then failed every time. It now starts minimized at high
  priority. One later boot was still throttled, so the script also turns the throttling off explicitly.
- The agent never deleted old kernel traces. On the QEMU image they live in RAM, so after about 25 traced
  runs the target ran out of memory. It now keeps only the latest one.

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

Before the priority scenarios used `brake_ctrl -w 2500`, the 3 ms default work left so little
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
- **AI assist, live, 2026-12-12:** one explanation and one contract draft against the OpenAI API. The
  explanation cited only events in its evidence pack but did not name the root cause. The draft
  compiled on the first attempt with one warning, but placed the message type at offset 0 when the header
  has it at offset 6. The automated tests use a fake client.
- **Not yet done:** any run on a Raspberry Pi 5 (aarch64le is build-only), and opening a `.kev` in the
  System Profiler GUI. Limitations are listed in [`target/README.md`](../target/README.md).
- **Simulated output is labelled.** Events carry `"simulated": true`; Studio shows a banner;
  reports carry a SIMULATED watermark. The simulator's "trace" is a placeholder, not a `.kev`.
  Studio's `?mock=1` mode (UI review without a server) shows canned data and canned AI text, and
  is labelled as such.
- **No safety claims.** The brake-by-wire system is fictional and exists only to tell the story.
  Trace produces engineering evidence for integration testing. It is not a safety-certified tool,
  and its output is not evidence of compliance with ISO 26262, IEC 61508 or any other standard.

