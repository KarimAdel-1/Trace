# Keel demo video script (target length 2:45, hard limit 3:00)

One story, told end to end: a brake request that misses its 5 ms deadline because of QNX
priority inheritance, found by a contract, explained with evidence, locked in by a regression,
fixed, and confirmed in System Profiler.

## Recording modes

| Mode | When | What must be on screen |
|---|---|---|
| **Real QNX (primary)** | The agent runs on QNX 8.0 in QEMU x86_64 or on a Raspberry Pi 5 | The QNX serial console or SSH session with `keel-agent -v` visible at least once; Studio's target picker showing the QNX target; **no** SIMULATED banner |
| **Simulator (fallback)** | No working target at recording time | Studio's **SIMULATED** banner stays visible in every Studio shot; a lower-third caption reads "Simulator: same protocol, not a QNX run"; skip shot 9 (System Profiler) or show it only with a real `.kev` captured earlier, captioned with its date and target |

Never cut the SIMULATED banner out of a frame, and never present simulator numbers as QNX
measurements. The AI shot needs `ANTHROPIC_API_KEY`; Studio's `?mock=1` mode shows canned AI text
and must not be recorded as if it were model output.

## Preparation checklist

- [ ] Target booted, binaries in `/tmp/keel`, `keel-agent -v` running ([QNX_SETUP.md](QNX_SETUP.md))
- [ ] `keel doctor --target <ip>:7878` green
- [ ] Rehearsal: `priority_inversion` fails on this target at least 3 runs out of 3. If not, use a
      copy with `duration_ms: 10000` or `cpu_hog -i 100` and say so in narration
- [ ] `ANTHROPIC_API_KEY` set in the shell that runs `keel serve`
- [ ] `KEEL_TARGETS=<ip>:7878 keel serve --open` from `examples/brake-by-wire`; old runs cleared
      (rename `.keel/`) so the run list is short
- [ ] VS Code open on `examples/brake-by-wire`, with the QNX Toolkit installed
- [ ] Browser at 1920×1080, zoom 110 %, notifications off; terminal font 16 pt or larger
- [ ] Record the 4-second inversion run live; everything else can be re-taken

## Shot list

| Time | Screen | Narration |
|---|---|---|
| **0:00–0:12** | Title card: "Keel: contract-based integration validation for QNX 8.0". Cut to a diagram of radar → fusion → brake_ctrl, with cpu_hog to the side | "QNX systems are separate processes talking through message passing, built by different teams. Each piece passes its own tests. Integration is where things break, late, on a loaded target." |
| **0:12–0:30** | VS Code: `contracts/brake_ctrl.yaml`, highlight `reply_within_us: 5000` and `min_sender_priority: 15`; then Studio **Contracts** view showing the same contract with its byte layout and state machine | "Keel makes the interface explicit. This contract says a brake request is answered within 5 milliseconds and must be sent at priority 15 or higher, because on QNX the server inherits the client's priority. The contract compiles to a format the C engine on the target checks." |
| **0:30–0:42** | Terminal split: left, SSH into the QNX target showing `keel-agent -v` waiting; right, `keel doctor --target <ip>:7878` with OS QNX, release 8.0, arch | "On the target, keel-agent loads that contract. Components run unmodified. A preloaded shim records every MsgSend and MsgReply into shared memory, so the latency we measure is the real one." |
| **0:42–1:05** | Studio **Run**: pick scenario `priority_inversion`, target = the QNX target, press Run. Live swimlane timeline fills; latency bars cross the red 5 ms line; violation counter climbs; agent console scrolls on the left | "Here fusion sends at priority 10, while a priority-30 CPU hog runs in bursts. Watch the reply latency. Every bar past the red line is a brake acknowledgement that came too late. The verdict is computed by deterministic code: this run fails." |
| **1:05–1:25** | Click a `timing.reply_within` violation. **Inspector**: expected 5000 µs, observed (the measured value), raw payload hex with decoded fields, evidence chips; then click the `prio.min` violation | "Every violation carries its evidence: the request, the reply, the timestamps, the raw bytes, decoded against the contract. And a second rule fires: fusion sends below the minimum priority. Those two facts together are the bug." |
| **1:25–1:45** | Press **E** (Explain). Inspector's AI box with the badge "AI hypothesis — not evidence" and the disclaimer; each hypothesis shows a confidence label and its evidence chips; click a chip (e.g. `#100`) to jump to that event | "Optionally, Claude explains it: priority inheritance runs brake_ctrl at 10, so the hog preempts it. Note the label. This is a hypothesis, not a verdict. Every claim cites event numbers, and Keel checks those citations against the evidence before showing them." |
| **1:45–1:58** | Click **Make regression**, confirm the dialog. Toast shows `regressions/regress_priority_inversion_<id>.yaml`; open it briefly in VS Code: header comment with source run and violation seqs, `expect` lines | "One click turns this failure into a regression test: same launch set, same load, and an expectation for each defect. It fails while the bug is present." |
| **1:58–2:12** | VS Code: in the regression file, change fusion's args from `["-p", "10"]` to `["-p", "40"]`, save. Studio: run the regression on the same target | "The fix is one number. Run fusion above the hog, at 40. brake_ctrl inherits 40 and can't be preempted." |
| **2:12–2:25** | Studio: green **PASS**, all expectations ticked, latency bars well under the line (worst-case latency visible). Runs list shows red then green for the same scenario family | "Same target, same load: every brake acknowledgement inside 5 milliseconds. The regression passes, and stays in the repo to keep it that way." |
| **2:25–2:42** | Back on the failing run, click **Trace .kev**. VS Code with the QNX Toolkit opens the `.kev` in System Profiler; zoom to a Keel violation marker: brake_ctrl READY while cpu_hog RUNNING | "Keel doesn't replace QNX's tools; it feeds them. During the run, tracelogger captured a kernel trace, and Keel marked each step and violation in it. Here is the preemption itself, in System Profiler, at the exact moment Keel flagged." |
| **2:42–2:55** | End card: three lines: "Contracts, not guesses. Evidence, not opinions. Regressions, not repeats." Repo URL, "Apache-2.0", "QNX SDP 8.0 · QEMU x86_64 · Raspberry Pi 5" | "Keel: contract-based integration validation for QNX 8.0. Open source, and it runs today on the simulator in three commands." |

Running time with transitions: about 2:55. If over, cut shot 0:30–0:42 to five seconds (doctor
output only).

## Simulator fallback, shot by shot

If recording without a target, keep the same script with these changes:

- 0:30–0:42: show `keel run priority_inversion --target sim` in the terminal instead of the agent;
  narration: "Today we're on Keel's simulator, which speaks the same protocol as the agent and
  labels everything it produces as simulated."
- Every Studio shot: SIMULATED banner visible, caption "Simulator run".
- 2:25–2:42: replace with the HTML evidence report (**Report** button) showing the SIMULATED
  watermark, unless a real `.kev` from an earlier target run exists. The simulator's trace file is
  a placeholder and does not open in System Profiler.
- End card: replace "runs today on" claims with exactly what was shown.

## Commands used (for re-takes)

```sh
cd examples/brake-by-wire
KEEL_TARGETS=<ip>:7878 keel serve --open
keel run priority_inversion --target <ip>:7878      # terminal-only take
keel regress latest
keel run regress_priority_inversion_<id> --target <ip>:7878
keel report latest --open
```
