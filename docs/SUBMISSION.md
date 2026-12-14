# Devpost submission text

The text of the Trace entry, one section per Devpost field.

---

## Project name

Trace

## Elevator pitch (limit 200 characters)

Trace finds the late message in a QNX system, names the thread that made it late, and makes AI prove its fix on a real QNX kernel.

## About the project

---

## Inspiration

Cars, robots and medical devices run on QNX. Inside, many small programs work together by sending each other messages, and replies have to arrive on time.

Each program can pass its own tests, and a reply can still come late when they run together. One reason is specific to QNX: a server thread **inherits the priority of the client it is serving**. A low-priority client can therefore slow down an important service, and it only shows when the whole system is under load.

Then someone has to search a kernel trace with over a hundred thousand events to find the cause, and pick a new priority by experience. We wanted a tool that goes straight to the late message, explains it, and measures the fix.

**An example.** Our demo is a fictional braking system made of four QNX programs. A brake command must be answered in 5 ms. This reply took 12.07 ms:

![Where 12.07 ms went: cpu_hog had the CPU for 7.10 ms](https://raw.githubusercontent.com/KarimAdel-1/Trace/main/docs/assets/devpost/late-reply.png)

The brake program needed only 2.21 ms. The rest was waiting:

$$ t_{reply} = t_{work} + t_{wait} = 2.21 + 9.86 = 12.07 \text{ ms} > 5 \text{ ms} $$

For 7.10 ms of that wait, another program had the CPU at priority 30. The brake program was ready, but it had inherited priority 10.

## What it does

You write down how your programs should talk, in a short file called a contract:

```yaml
- id: BRAKE_REQ
  reply: BRAKE_ACK
  reply_within_us: 5000      # the reply must arrive in 5 ms
  min_sender_priority: 15    # the server inherits this priority
```

Trace then answers four questions:

| Question | Command | Answer in the demo |
|---|---|---|
| What broke? | `trace run` | 4 of 473 brake replies were late |
| Why? | `trace why` | `cpu_hog` had the CPU while `brake_ctrl` was waiting for it |
| What fixes it? | `trace fix` | AI suggests a change, and Trace tests it on QNX |
| How safe is the fix? | `trace tune` | Priorities 31 to 34 work. Both sides break |

Your programs run unchanged. You can use the command line or **Trace Studio**, a web app with a live timeline.

![Trace Studio names the program that had the CPU](https://raw.githubusercontent.com/KarimAdel-1/Trace/main/docs/assets/devpost/studio-why.png)

**The obvious fix breaks something else.** Raising the priority to 40 fixes the brake, but then **236 radar replies miss their deadline**. `trace tune` measured the whole range instead of guessing, in 36 runs and under 3 minutes:

![Priority map: only 31 to 34 meets both deadlines](https://raw.githubusercontent.com/KarimAdel-1/Trace/main/docs/assets/devpost/priority-map.png)

**The AI has to prove its fix.** It can suggest a change, but it can never decide that the change passed. It must predict the result first. Then Trace runs the change on QNX, and the contracts decide. Here its first idea sounded right, and the kernel showed it was wrong. It read the new trace, and its second idea held in 3 of 3 runs.

![The AI loop: suggest, check, run on QNX, contracts decide](https://raw.githubusercontent.com/KarimAdel-1/Trace/main/docs/assets/devpost/ai-loop.png)

## How we built it

![Architecture: contracts and tools on the PC, recording and checking on the QNX target](https://raw.githubusercontent.com/KarimAdel-1/Trace/main/docs/assets/devpost/architecture.png)

- **On QNX (C, `qcc`):** a small library is preloaded into each program and records its messages into shared memory. `trace-agent` reads them and checks 16 rules.
- **On the PC (Python):** compiles contracts, stores every run, reads the QNX kernel trace (`.kev`) and runs the AI and tuning loops.
- **Trace Studio (React, TypeScript):** ships inside the Python package, so users do not need Node.
- **AI (OpenAI API):** optional. Code checks every suggestion before it reaches the target.
- **Tests:** 439 Python tests, plus C engine tests. One test gives the same traffic to the C engine and the simulator, and requires the same result.

All our results come from a real QNX 8.0 kernel running in QEMU, not on a physical board. The scheduling is real QNX behaviour, but the milliseconds are emulated. Every number is in the [verification log](https://github.com/KarimAdel-1/Trace/blob/main/docs/VERIFICATION.md).

## Challenges we ran into

- **Measuring without changing the timing.** A proxy between programs would add its own delay. Trace records inside the program and never blocks it. It still uses some CPU, so `trace why` reports Trace's own share: 1.84 ms in the example above.
- **Our own fix was wrong.** We had planned priority 40 as the correct answer. Trace showed on the real kernel that it breaks the radar.
- **Results that changed with the laptop.** When Windows paused QEMU, correct runs failed. QEMU now counts instructions instead of following the PC's clock.
- **Our demo was too easy.** The first project we did not write broke four of Trace's assumptions. All four are fixed.

## Accomplishments that we're proud of

- **Repeatable results on QNX.** Over 20 runs each, priority 10 failed every time, priority 40 failed every time, and priority 32 passed every time.
- **From "late" to the cause, without reading a kernel trace by hand.** Trace has its own `.kev` reader. On one real trace, all 120,316 thread events matched the output of QNX's `traceprinter`.
- **It works on code we did not write.** We ran an [open-source QNX robot arm controller](https://github.com/agarnung/qnx-robot-arm-control) with its programs unmodified. Its own log reports 0.19 ms per command, but its client waits 22 ms. Trace found why: the controller was waiting for the network in 601 of 606 late replies. The project documents the timeout behind that wait, and the 2 ms limit is ours, so this is a trade-off made visible and not a bug report.
- **An AI that can say no.** For the robot arm, it answered that no priority change would help, in 5 of 5 attempts.
- **Anyone can try it.** `trace demo` opens 46 recorded QNX runs, with no QNX installation and no API key.

## What we learned

- Priority inheritance makes timing a property of the whole system. A fix has to be checked against every connection it touches, not only the one that failed.
- AI is most useful here when it has to test its ideas. A good explanation is not proof.
- Trying a tool on someone else's code teaches you more than another demo of your own.

## What's next for Trace

- Run it on a Raspberry Pi 5. The code already builds for it with no warnings.
- Let `trace fix` change more than priorities, such as work budgets and CPU affinity.
- Follow a wait through a chain of servers, to show what the blocking server was doing.
- Run Trace in CI against a QNX target, so a broken contract fails the build.

---

## Built with (18 tags)

qnx, qnx-sdp-8.0, qcc, mkifs, tracelogger, qemu, c, python, sqlite, pyyaml, typescript, react, vite, openai, yaml, powershell, github-actions, zig

## Image gallery (3:2, in this order)

From `docs/assets/devpost/`. The project thumbnail is `logo-light.png`.

| # | File | Caption |
|---|---|---|
| 1 | `thumbnail.png` | Trace finds the late message in a QNX system and shows why it was late. |
| 2 | `architecture.png` | How Trace works: your programs run unchanged, and Trace checks them on the QNX target. |
| 3 | `late-reply.png` | A brake reply took 12.07 ms, limit 5 ms. For 7.10 ms another program had the CPU. |
| 4 | `studio-run.png` | A live run on QNX 8.0: every message is checked as it arrives. |
| 5 | `studio-why.png` | Another run: Trace reads the QNX kernel trace and names the program that had the CPU. |
| 6 | `studio-obvious-fix.png` | The obvious fix, priority 40: the brake is on time, but 236 radar replies are late. |
| 7 | `studio-ai.png` | Fix with AI: the first idea failed on QNX. The second held in 3 of 3 runs. |
| 8 | `ai-loop.png` | The AI suggests and predicts. QNX runs it, and only the contracts decide. |
| 9 | `priority-map.png` | 36 runs on QNX: only priorities 31 to 34 meet both deadlines. |
| 10 | `studio-tune.png` | trace tune recommends priority 32, measured without AI. |
| 11 | `studio-robot-arm.png` | An open-source robot arm controller, unmodified: the AI finds no priority fix. |

## Category

Developer Tooling & Host Tools

## Build and run instructions

**QNX version:** QNX SDP 8.0 (kernel 8.0.0)
**Target:** QEMU 11.1, x86_64, 1 virtual CPU. The code also builds for aarch64le (Raspberry Pi 5), but has not been run on hardware.
**Toolchain:** `qcc` (GCC 12.2.0, `gcc_ntox86_64`) and `mkifs` from SDP 8.0
**Host:** Python 3.10 or newer. The QEMU scripts below are for Windows.

**Fastest way to see it, with no QNX and no API key:**

```sh
git clone https://github.com/KarimAdel-1/Trace.git
cd Trace
pip install -e host
trace demo
```

This opens Trace Studio on 46 runs recorded on QNX 8.0. If your shell cannot find `trace`, use `python -m trace_qnx demo`.

**Run it live on QNX 8.0 (Windows, with SDP 8.0 and QEMU installed):**

```powershell
# The SDP is expected in your user folder (qnx800). If yours is elsewhere, set $env:QNX_SDP first.
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1
```

The first script compiles the target programs and builds a bootable QNX image. The second boots it. Then, in a second terminal:

```powershell
cd examples\brake-by-wire
trace doctor --target 127.0.0.1:7878
trace run priority_inversion --target 127.0.0.1:7878
trace why latest
trace tune priority_inversion --target 127.0.0.1:7878
```

`trace run` fails on purpose: that is the defect. `trace why` names its cause, and `trace tune` finds the safe priorities.

Full guide, including your own target over SSH: https://github.com/KarimAdel-1/Trace/blob/main/docs/QNX_SETUP.md

## How the project meets the main technology requirement

Trace is a host-based tool that supports QNX 8.0 development, and its target side runs on QNX 8.0 in QEMU. The video shows it running live on QNX from 0:41 to 1:37.

| QNX product or feature | What it does in Trace | Where to look |
|---|---|---|
| **Neutrino message passing** (`MsgSend`, `MsgReceive`, `MsgReply`, pulses) | What Trace records and checks. A preloaded library wraps these calls in unmodified programs | `target/shim/trc_shim.c`: `traced_send()`, `shim_receive()`, `before_reply()`, `shim_pulse()` |
| **Priority inheritance and the QNX scheduler** | The cause of the defect in the demo | `target/demo/fusion.c`, `target/demo/brake_ctrl.c`. Video 1:08 to 1:20 |
| **`tracelogger` and `TraceEvent()`** | Capture the kernel trace, and write Trace's markers into it | `target/agent/trace.c`: `trace_start()`, `trace_marker()` |
| **Kernel trace files (`.kev`)** | Show which thread had the CPU during a late reply | `host/trace_qnx/kev.py`: `parse()`. `host/trace_qnx/why.py`: `analyze()`. Output: `docs/evidence/qnx-why-2026-12-12.txt`. Video 1:02 |
| **`traceprinter`** | Used to check Trace's own `.kev` reader against QNX's tool | `docs/VERIFICATION.md`, "Finding the cause" |
| **`name_attach()`** | Registers the agent, and lets it stand in for a service that does not exist yet | `target/agent/registry.c`, `target/agent/stub.c` |
| **`posix_spawn()` with priorities** | Starts each program at the priority under test | `target/agent/spawn.c` |
| **QNX SDP 8.0 `qcc`** | Builds the agent, the library and the demo for x86_64 and aarch64le, with 0 warnings | `target/Makefile`, `target/common.mk` |
| **`mkifs`** | Builds the QNX image that boots straight into `trace-agent` | `target/qemu/trace-x86_64.build`, `target/qemu/build-image.ps1` |
| **`io-sock`** | Network link between the PC and the target | `target/qemu/trace-x86_64.build` |

**Proof of the runs:** `docs/VERIFICATION.md` has the results, and `docs/evidence/` has one entry per run. The key result is that priority 10 failed 20 of 20 runs, priority 40 failed 20 of 20, and priority 32 passed 20 of 20.

## Upstream project URL, pull request URL, codelab link

Not applicable to this category.

## Which AI tools were used

- **Claude Code (Anthropic):** used during development to help write, review and test the code, the documentation and the video.
- **OpenAI API (`gpt-6.2-sol`):** part of the product, and optional. It suggests fixes in `trace fix`, drafts contracts from C headers, and explains violations. It never decides pass or fail: every fix it suggests has to pass on QNX, and code checks the evidence it cites.
- **Chatterbox (Resemble AI, open source):** the voice in the demo video.
