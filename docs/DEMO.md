# Trace demo video script (target length 2:54, hard limit 3:00)

One story, recorded on a real QNX 8.0 kernel. A brake reply misses its 5 ms deadline. Trace names the thread that
caused it. The obvious fix breaks the radar instead. Then an AI tries, gets it wrong, learns from the QNX kernel, and gets it right.

The two moments to protect in the edit are the **Why it was late** tab and the red **wrong** next to the AI's first prediction.
Everything else supports them.

## Recording modes

| Mode | When | What must be on screen |
|---|---|---|
| **Real QNX via QEMU (primary)** | The Trace boot image runs in QEMU on the recording PC ([QNX_SETUP.md, section 4](QNX_SETUP.md#4-recommended-traces-boot-image-on-qemu-for-windows)) | The QEMU serial console with the QNX boot messages and `Trace: target ready`, at least once; `trace doctor` reporting `QNX 8.0.0 x86pc`; Studio's **Run on** picker showing `127.0.0.1:7878`; **no** Simulated badge. A lower-third caption, once, during the first run: "QNX 8.0 in QEMU (software emulation): verdicts from the real kernel, timings emulated" |
| Real QNX on a Raspberry Pi 5 | Only if a Pi 5 run has been done and recorded in the verification log (`docs/VERIFICATION.md`) | Same, with the SSH session to the Pi instead of the QEMU console |
| **Simulator (fallback)** | No working target at recording time | Studio's **Simulated** badge visible in every Studio shot; a caption "Simulator: same protocol, not a QNX run"; no kernel-trace shot |

Never cut the Simulated badge out of a frame, and never present simulator numbers as QNX
measurements. Never call QEMU timings hardware measurements. The AI shot needs
`OPENAI_API_KEY` (in `.env`); Studio's `?mock=1` mode shows canned AI text and must not be recorded as if it
were model output. The AI path was called live on 2026-12-12 and named the true cause; an answer takes a while, so
record it once and cut the wait.

## Preparation checklist

- [ ] `powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1` succeeded
- [ ] `powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1` running in a visible
      terminal (interactive, default options), console shows `Trace: target ready`
- [ ] `trace doctor --target 127.0.0.1:7878` prints `trace-agent 0.1.0 on QNX 8.0.0 x86pc`
- [ ] Rehearsal, 3 runs each: `priority_inversion` FAIL, `priority_overcorrected` FAIL (on
      `RADAR_FRAME` only), `priority_fixed` PASS. Over 20 runs each on 2026-12-12 all three gave that result every time
- [ ] One full `trace tune priority_inversion --target 127.0.0.1:7878` done (about 3 minutes); its map is on screen for 10 seconds
- [ ] One `trace fix priority_overcorrected --target 127.0.0.1:7878` rehearsed (about 80 seconds). The wrong idea came first in 5 of 5 attempts, but
      a model can vary. If the live take differs, use the recorded one: `trace demo` opens on it, with "Recorded on QNX 8.0" in the corner
- [ ] At least 5 GB free on the drives that hold the workspace and `%TEMP%` (40 MB per traced run)
- [ ] Old runs cleared (rename `examples/brake-by-wire/.trace/`) so the run list is short; keep one
      `.kev` from a rehearsal `priority_inversion` run for the trace shot
- [ ] `OPENAI_API_KEY` set in `.env` before starting `trace serve` (the AI shot needs it)
- [ ] `$env:TRACE_TARGETS = "127.0.0.1:7878"; trace serve --open` from `examples/brake-by-wire`
- [ ] VS Code open on `examples/brake-by-wire`, with the three priority scenario files in tabs
- [ ] A cmd prompt with `qnxsdp-env.bat` loaded, for `traceprinter`
- [ ] Browser at 1920×1080, zoom 110 %, notifications off; terminal font 16 pt or larger
- [ ] Record the runs and the AI fix live. Speed up the waits in the edit and put "sped up" on screen

## Shot list

| Time | Screen | Narration |
|---|---|---|
| **0:00–0:12** | Studio, run page of `priority_inversion`, **Reply times** tab: **Failed**, red dots far above the deadline line. Title over it: "Trace" | "This brake reply had 5 milliseconds. It took 12. Every process passed its own tests. So which thread made it late, and what do you change?" |
| **0:12–0:28** | VS Code: `contracts/brake_ctrl.yaml`, highlight `reply_within_us: 5000` and `min_sender_priority: 15` | "QNX systems are separate processes that talk by messages. On QNX, a server runs at the priority of whoever sent the request. Trace lets you write down what each side expects." |
| **0:28–0:40** | The QEMU terminal: `Trace: target ready`. Second terminal: `trace doctor --target 127.0.0.1:7878` → `trace-agent 0.1.0 on QNX 8.0.0 x86pc`. Caption: "QNX 8.0 in QEMU: real kernel, emulated timings" | "This is a real QNX 8 kernel, running in an emulator on this laptop. The processes are unmodified." |
| **0:40–0:56** | Studio, **New run**: `priority_inversion`, **Run on** `127.0.0.1:7878`, **Start run**. The timeline fills, the problem count climbs, then **Failed** | "A braking system, with some load on the CPU. A few seconds later Trace has checked every message. Four brake replies were late." Say the number on screen |
| **0:56–1:22** | Open the **Why it was late** tab. Hold on the sentence, then the orange `cpu_hog` bars between "fusion sends" and "fusion continues" | "And this is why. Trace read the QNX kernel trace for us. cpu_hog had the processor at priority 30, while the brake controller was ready and waiting at 10. It was at 10 because it inherited that from fusion, which sent the request." |
| **1:22–1:44** | `priority_overcorrected` (fusion at 40), **Reply times** tab: brake dots under the line, radar dots over it, **Failed**. Then its **Why it was late** sentence | "So raise the priority. That's what we did: 40. The brake is fine now, but the radar is late, more than two hundred times. Now the brake work keeps the radar handler waiting. We moved the bug." |
| **1:44–2:16** | On that run, click **Fix with AI**, then **Find and test a fix**. Cut the waits, with "sped up" on screen. Hold on Experiment 1: **Was the AI right?** AI predicted in time, Trace measured late, **wrong**. Then Experiment 2, green, and **Run fusion at priority 34** | "So let's ask an AI. It reads the kernel trace, proposes a change, and has to predict the result. It says: raise the radar. And it's wrong. QNX says 236 replies are still late. So it reads the new trace, changes its mind, and this time every contract holds, three runs out of three. The AI can't touch the contracts, and it can't mark its own homework." |
| **2:16–2:28** | **Tune** page with the finished priority map. Point at the green band, 31 to 34 | "And without any AI, Trace can map the whole safe range. 31 to 34. The AI's answer is inside it." |
| **2:28–2:46** | The robot arm: the **Fix with AI** page of `arm_ai_contract` (in `trace demo`, in the list on the left): **Priorities cannot fix this**, then the bar at 22 ms and the io-sock sentence | "This is someone else's code: an open-source robot arm, unmodified. Its log says point two milliseconds. Its client waits 22. And here the AI says no: priorities won't fix this, it's blocked on the network. Knowing that saves you a day." |
| **2:46–2:54** | End card: repository URL, `pip install -e host`, `trace demo` | "Trace. Try it on real QNX runs with one command." |

Running time with transitions: about 2:54. Read it aloud with a timer before recording.

**Cut list if over 3:00:** drop 2:16–2:28, then shorten 0:12–0:28 to the two highlighted lines.

**Spare AI shot (10 s):** on the **Summary** tab, click **Show it** on a late reply, then **Explain this problem**. Show the badge "AI hypothesis, not evidence" and one hypothesis with its
event chips. Narration: "An OpenAI model can explain it in words. It gets the measured schedule, and Trace checks every event it cites."

**Read the numbers from your own recording.** Counts and milliseconds vary slightly between runs, so say what is on screen.

## Simulator fallback

If you record without a target, the simulator can show the runs and the tune, but not **Why it was late**, which needs a real
kernel trace. Use [`studio-why.png`](assets/studio-why.png) for that shot, with the caption "Recorded on QNX 8.0 in QEMU". Keep the Simulated badge
visible in every Studio shot, and replace 0:28–0:40 with: "Today we're on Trace's simulator, which labels everything it produces as simulated."

## Commands used (for re-takes)

```powershell
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1
cd examples\brake-by-wire
trace doctor --target 127.0.0.1:7878
$env:TRACE_TARGETS = "127.0.0.1:7878"; trace serve --open
trace run priority_inversion --target 127.0.0.1:7878        # terminal-only takes
trace run priority_overcorrected --target 127.0.0.1:7878
trace why latest                                            # after a traced run with a late reply
trace run priority_fixed --target 127.0.0.1:7878
trace fix priority_overcorrected --target 127.0.0.1:7878
trace tune priority_inversion --target 127.0.0.1:7878
trace regress latest
trace report latest --open
```

```bat
rem cmd, after qnxsdp-env.bat
traceprinter -f examples\brake-by-wire\.trace\traces\<run_id>.kev | findstr /c:"trace mark" /c:"trace violation"
```
