# Robot arm: Trace on code we did not write

This example runs Trace on [agarnung/qnx-robot-arm-control](https://github.com/agarnung/qnx-robot-arm-control),
an open-source QNX project (MIT licence) that sends motion commands to a robot arm. We did not change its code.
None of it is in this folder: only the contracts and scenarios, which are ours.

`bench_client` sends a motion command. `control_core` writes it to the robot over TCP and answers. The robot
is the project's own mock, running on the PC.

## Result

QNX 8.0.0 in QEMU, 10 s per run, 5 runs each on 12 December 2026 (UTC). The 2 ms limit is ours: the project
does not state one.

| Scenario | What it runs | Result | Median reply |
|---|---|---|---|
| `arm_nominal` | No robot, 20 commands per second | Passed 5 of 5 | 0.02 ms |
| `arm_loaded` | No robot, 100 per second, with a CPU load at priority 30 | Passed 4 of 5 | 0.02 ms |
| `arm_telemetry` | Mock robot, and telemetry read for each command | Failed 5 of 5 | 22.0 ms |
| `arm_telemetry_short_wait` | The same, with the telemetry wait cut from 20 ms to 1 ms | Failed 5 of 5 | 4.3 ms |
| `arm_ai_contract` | `arm_telemetry` against a contract drafted by AI | Failed 5 of 5 | 22.0 ms |

- **The program's own log looks fine.** In `arm_telemetry`, `control_core` reports an average of 0.19 ms. That number ends when the
  command is written to the robot. The client waits 22 ms, because `control_core` reads telemetry before it answers.
- **Trace finds where the time goes.** `trace why` reports that `control_core` was blocked, waiting for `io-sock`, the QNX network
  stack. That explains 596 of the 602 late replies. The source agrees: `main.c` calls `recv()` with a 20 ms timeout before it replies.
- **The obvious fix is not enough.** `control_core` has an option for that timeout. Set to 1 ms, the replies still take 4.3 ms. To meet 2 ms,
  the telemetry has to be read outside the reply path.
- **The one failure under load** was the first command of the run, sent while the load process was still starting at priority 10.

The timeout is a documented option, so this is a design trade-off in the project and not a hidden bug. At its rate of 20 commands per
second, 22 ms is affordable. At 100 per second, it is more than the whole period.

Every run is listed in [`qnx-robot-arm-2026-12-12.txt`](../../docs/evidence/qnx-robot-arm-2026-12-12.txt).

## Two contracts

- [`control_core.yaml`](contracts/control_core.yaml) was written by hand from the project's header, `control_core/include/protocol.h`.
- [`ai_draft.yaml`](contracts/ai_draft.yaml) was drafted by an OpenAI model from the same header and one sentence: "Every motion command must be
  answered within 2 ms." It compiled on the first attempt and runs unedited. It finds the same cause.

## Run it yourself

You need QNX SDP 8.0, QEMU, Python and Git. In a QNX SDP command prompt, from a folder of your choice:

```bat
git clone https://github.com/agarnung/qnx-robot-arm-control
cd qnx-robot-arm-control
git checkout 406a317
cd control_core
make qnx QNX_ARCH=x86_64
```

Then, in PowerShell, from the root of the Trace repository, with `$arm` set to that clone:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
$env:QNX_SDP = "C:\path\to\qnx"
$arm = "C:\path\to\qnx-robot-arm-control"
$bin = "$arm\control_core\build\qnx"
.\target\qemu\build-image.ps1 -Add "$bin\control_core.qnx","$bin\bench_client.qnx"
.\target\qemu\run-qemu.ps1 -Headless

# in a second terminal, for the scenarios that use the robot
python "$arm\qnx-emulator\mock_ur_server.py" --host 127.0.0.1

# in the first terminal
cd examples\robot-arm
trace run arm_telemetry --target 127.0.0.1:7878
trace why latest
```
