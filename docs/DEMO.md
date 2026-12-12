# Trace demo video script (target length 2:48, hard limit 3:00)

One story in three acts, recorded on a real QNX 8.0 kernel: a brake request misses its 5 ms
deadline because of QNX priority inheritance; the obvious fix (raise the client's priority) meets
that deadline but breaks the radar interface; the right priority, between the CPU hog and radar,
passes. Trace's contracts on every interface are what reveal act 2.

## Recording modes

| Mode | When | What must be on screen |
|---|---|---|
| **Real QNX via QEMU (primary)** | The Trace boot image runs in QEMU on the recording PC ([QNX_SETUP.md, section 4](QNX_SETUP.md#4-recommended-traces-boot-image-on-qemu-for-windows)) | The QEMU serial console with the QNX boot messages and `Trace: target ready`, at least once; `trace doctor` reporting `QNX 8.0.0 x86pc`; Studio's target picker showing `127.0.0.1:7878`; **no** SIMULATED banner. A lower-third caption, once, during the first run: "QNX 8.0 in QEMU (software emulation): verdicts from the real kernel, timings emulated" |
| Real QNX on a Raspberry Pi 5 | Only if a Pi 5 run has been done and recorded in the verification log (`docs/VERIFICATION.md`) | Same, with the SSH session to the Pi instead of the QEMU console |
| **Simulator (fallback)** | No working target at recording time | Studio's **SIMULATED** banner visible in every Studio shot; a caption "Simulator: same protocol, not a QNX run"; no kernel-trace shot |

Never cut the SIMULATED banner out of a frame, and never present simulator numbers as QNX
measurements. Never call QEMU timings hardware measurements. The AI shot needs
`OPENAI_API_KEY` (in `.env`); Studio's `?mock=1` mode shows canned AI text and must not be recorded as if it
were model output. As of 2026-12-09 the AI path has not been called live, so rehearse it first or
drop the shot (see the cut list).

## Preparation checklist

- [ ] `powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1` succeeded
- [ ] `powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1` running in a visible
      terminal (interactive, default 2 vCPUs, no WHPX), console shows `Trace: target ready`
- [ ] `trace doctor --target 127.0.0.1:7878` prints `trace-agent 0.1.0 on QNX 8.0.0 x86pc`
- [ ] Rehearsal, 3 runs each: `priority_inversion` FAIL, `priority_overcorrected` FAIL (on
      `RADAR_FRAME` only), `priority_fixed` PASS. Over 20 runs each on 2026-12-12 the first two
      failed every time and the fix passed 16; if act 3 fails on one late reply, say so and run it again
- [ ] Old runs cleared (rename `examples/brake-by-wire/.trace/`) so the run list is short; keep one
      `.kev` from a rehearsal `priority_inversion` run for the trace shot
- [ ] `OPENAI_API_KEY` set in `.env` before starting `trace serve` (only for the AI shot)
- [ ] `$env:TRACE_TARGETS = "127.0.0.1:7878"; trace serve --open` from `examples/brake-by-wire`
- [ ] VS Code open on `examples/brake-by-wire`, with the three priority scenario files in tabs
- [ ] A cmd prompt with `qnxsdp-env.bat` loaded, for `traceprinter`
- [ ] Browser at 1920×1080, zoom 110 %, notifications off; terminal font 16 pt or larger
- [ ] Record the three 5-second runs live; everything else can be re-taken

## Shot list

| Time | Screen | Narration |
|---|---|---|
| **0:00–0:10** | Title card: "Trace: contract-based integration validation for QNX 8.0". Cut to a diagram of radar (35) → fusion → brake_ctrl, with cpu_hog (30) to the side | "QNX systems are separate processes talking through message passing, built by different teams. Each piece passes its own tests. Integration is where things break, late, on a loaded target." |
| **0:10–0:22** | VS Code: `contracts/brake_ctrl.yaml`, highlight `reply_within_us: 5000` and `min_sender_priority: 15`; flick to `contracts/radar_fusion.yaml`, highlight `reply_within_us: 2000` | "Trace makes each interface explicit. A brake request is answered within 5 milliseconds and sent at priority 15 or higher, because on QNX the server inherits the client's priority. A radar frame is answered within 2 milliseconds." |
| **0:22–0:34** | The QEMU terminal: end of the QNX boot log, `Trace: target ready`, a `pidin` line showing `trace-agent`. Then a second terminal: `trace doctor --target 127.0.0.1:7878` → `trace-agent 0.1.0 on QNX 8.0.0 x86pc` | "This is a real QNX 8.0 kernel, in QEMU on this laptop, booted from an image Trace builds. The components run unmodified; a preloaded shim records every MsgSend and MsgReply into shared memory." |
| **0:34–0:58** | **Act 1.** Studio **Run**: scenario `priority_inversion`, target `127.0.0.1:7878`, Run. Swimlane fills; `BRAKE_ACK` latency bars cross the red 5 ms line; violation counter climbs; red **FAIL**. Caption (once): "QNX 8.0 in QEMU (software emulation): verdicts from the real kernel, timings emulated" | "Act one. Fusion sends at priority 10 while a priority-30 CPU hog runs in bursts. brake_ctrl inherits 10, the hog preempts it, and every bar past the red line is a brake acknowledgement that came too late. Deterministic code decides: fail." |
| **0:58–1:12** | Click a `timing.reply_within` violation. **Inspector**: expected 5000 µs, observed (the measured value, around 10 to 12 ms), raw payload hex with decoded fields; then the `prio.min` violation | "Every violation carries its evidence: request, reply, timestamps, raw bytes decoded against the contract. And a second rule fires on every request: fusion sends below the minimum priority. That's the cause, not just the symptom." |
| **1:12–1:24** | *(optional, see cut list)* Press **E** (Explain). AI box with the badge "AI hypothesis — not evidence"; a hypothesis with its confidence label and evidence chips; click a chip | "Optionally, an OpenAI model explains it. Note the label: a hypothesis, not a verdict, and Trace checks every cited event number against the evidence before showing it." |
| **1:24–1:34** | Click **Make regression**, confirm. Toast shows `regressions/regress_priority_inversion_<id>.yaml`; open it briefly: header with source run, `expect` lines | "One click turns this failure into a regression test: same launch set, same load, an expectation for each defect." |
| **1:34–2:00** | **Act 2.** VS Code: `priority_overcorrected.yaml`, highlight fusion `["-p", "40"]`. Studio: run it. `BRAKE_ACK` bars now under the line; then the radar lane: `RADAR_ACK` bars cross the 2 ms line; red **FAIL**; click one `timing.reply_within` on `RADAR_FRAME` | "Act two: the obvious fix. Raise fusion above the hog, to 40. The brake deadline holds. But now brake_ctrl does its work at 40, above radar's 35, and fusion's radar handler starves: radar acknowledgements miss 2 milliseconds. Trace found this on the real kernel; we had assumed 40 was the fix. The failure just moved to another interface, and only a contract on every interface shows it." |
| **2:00–2:18** | **Act 3.** VS Code: `priority_fixed.yaml`, fusion `["-p", "32"]`. Studio: run it; green **PASS**, all expectations ticked, worst-case latency visible. Runs list: red, red, green | "Act three: priority 32, above the hog, below radar. Same kernel, same load: every brake and every radar deadline met." |
| **2:18–2:36** | Kernel trace. Studio run page of act 1: **Trace .kev**; Explorer showing the file in `.trace/traces` (about 40 MB). cmd: `traceprinter -f <file> \| findstr /c:"trace mark" /c:"trace violation"` scrolling `USREVENT` lines: `trace mark load phase begins`, `trace violation seq=…` | "Trace feeds QNX's own tools rather than replacing them. During each run, tracelogger captured a real kernel trace, and Trace wrote its marks and violations into it. They sit on the kernel timeline, ready for System Profiler." |
| **2:36–2:48** | End card: "Contracts, not guesses. Evidence, not opinions. Regressions, not repeats." Repo URL, "Apache-2.0", "QNX SDP 8.0 · QEMU x86_64 · aarch64le build" | "Trace: contract-based integration validation for QNX 8.0. Open source, and it runs today on QNX 8.0 under QEMU, or on its simulator in three commands." |

Running time with transitions: about 2:48.

**Cut list if over 3:00, or if the AI shot is not ready:** drop 1:12–1:24 (AI) and move everything
after it up 12 s; then trim 0:22–0:34 to six seconds (doctor output only).

**If System Profiler has been opened by recording time** (not done as of 2026-12-09): replace the
`traceprinter` part of 2:18–2:36 with the `.kev` in System Profiler, zoomed to a Trace violation
marker with brake_ctrl READY at 10 while cpu_hog is RUNNING at 30, and narrate "here is the
preemption itself, at the moment Trace flagged it". Only claim what the frame shows.

## Simulator fallback, shot by shot

If recording without a target, keep the same script with these changes:

- 0:22–0:34: show `trace run priority_inversion --target sim` in the terminal instead of the QEMU
  console; narration: "Today we're on Trace's simulator, which speaks the same protocol as the agent
  and labels everything it produces as simulated."
- Every Studio shot: SIMULATED banner visible, caption "Simulator run".
- 1:34–2:00 (act 2): show it only if the simulator reproduces the radar misses; otherwise say in
  narration that act 2 was observed on QNX 8.0 and point to the verification log (`docs/VERIFICATION.md`),
  without showing simulator output as if it were that run.
- 2:18–2:36: replace with the HTML evidence report (**Report** button) showing the SIMULATED
  watermark. The simulator's trace file is a placeholder and is not a `.kev`.
- End card: replace "runs today on QNX 8.0" with exactly what was shown.

## Commands used (for re-takes)

```powershell
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1
cd examples\brake-by-wire
trace doctor --target 127.0.0.1:7878
$env:TRACE_TARGETS = "127.0.0.1:7878"; trace serve --open
trace run priority_inversion --target 127.0.0.1:7878        # terminal-only takes
trace run priority_overcorrected --target 127.0.0.1:7878
trace run priority_fixed --target 127.0.0.1:7878
trace regress latest
trace report latest --open
```

```bat
rem cmd, after qnxsdp-env.bat
traceprinter -f examples\brake-by-wire\.trace\traces\<run_id>.kev | findstr /c:"trace mark" /c:"trace violation"
```
