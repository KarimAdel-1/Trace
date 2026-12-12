# Running Trace on QNX 8.0: setup from zero on Windows

This guide takes a Windows 11 machine with nothing QNX-related installed to a Trace run against a
real QNX 8.0 system, on QEMU (x86_64) or a Raspberry Pi 5 (aarch64le).

> **Status (2026-12-09).** The recommended route (section 4) has been run end to end on Windows:
> SDP 8.0 `qcc` builds every target program for x86_64 and aarch64le with 0 errors and 0 warnings,
> the boot image boots QNX 8.0.0 in QEMU, and every demo scenario gives its expected verdict
> (results in the [verification log](VERIFICATION.md)). The WSL2 /
> `mkqnximage`, VMware / VirtualBox and Raspberry Pi 5 routes were written from the QNX
> documentation linked in each section and have **not** been run yet; aarch64le is build-only so
> far. When you complete a step on a real system, record it in that table.

Contents

1. [Choose a route](#1-choose-a-route)
2. [QNX account and free non-commercial license](#2-qnx-account-and-free-non-commercial-license)
3. [Install the QNX Software Center and SDP 8.0](#3-install-the-qnx-software-center-and-sdp-80)
4. [Recommended: Trace's boot image on QEMU for Windows](#4-recommended-traces-boot-image-on-qemu-for-windows)
5. [Build the Trace target programs](#5-build-the-trace-target-programs)
6. [Boot QNX 8.0 on QEMU x86_64 with mkqnximage](#6-boot-qnx-80-on-qemu-x86_64-with-mkqnximage)
7. [Networking: reach port 7878 from the host](#7-networking-reach-port-7878-from-the-host)
8. [Deploy to /tmp/trace and start trace-agent](#8-deploy-to-tmptrace-and-start-trace-agent)
9. [Run Trace against the target](#9-run-trace-against-the-target)
10. [Kernel trace and System Profiler](#10-kernel-trace-and-system-profiler)
11. [Raspberry Pi 5 variant](#11-raspberry-pi-5-variant)
12. [Troubleshooting](#12-troubleshooting)
13. [Sources](#13-sources)

---

## 1. Choose a route

| Route | Where SDP runs | QNX target | Use it when |
|---|---|---|---|
| **Q (recommended, verified)** | Windows | Trace's own RAM-only QNX 8.0 boot image (`mkifs`) in QEMU for Windows, booting straight into `trace-agent` | Any Windows PC. No admin rights, no WSL, no SSH, no bridge. Sections 2, 3, 4 |
| A | WSL2 Ubuntu 24.04 | QEMU x86_64, started with `mkqnximage` in WSL2 | You want QNX's standard VM image, with SSH and a shell to deploy into |
| B | Windows | VMware (QNX Toolkit for VS Code) or VirtualBox, via `mkqnximage` | You prefer those hypervisors. Same x86_64 binaries |
| C | WSL2 or Windows | Raspberry Pi 5 with the QNX 8.0 Quick Start Target Image | You have a Pi 5 (section 11) |

QNX documents its own QEMU images for **Ubuntu 22.04 / 24.04 hosts**; `mkqnximage` on Windows
supports VMware and VirtualBox, and QEMU on Ubuntu
([mkqnximage reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/m/mkqnximage.html),
[QSTI for QEMU](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/about.html)).
Route Q sidesteps that: it builds its own image with `mkifs` and runs it with QEMU's Windows
build. The Trace host tools (`trace`, Studio) run on Windows or inside WSL2; both work.

## 2. QNX account and free non-commercial license

1. Create a **myQNX** account and sign in at <https://www.qnx.com/getqnx>.
2. On the same page, request the **free non-commercial QNX SDP 8.0 license**, then accept it and
   deploy it to yourself in the myQNX License Manager
   ([QNX Everywhere introduction](https://www.qnx.com/developers/docs/qnxeverywhere/introduction.html),
   [SDP 8.0 Quickstart: Installation](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.quickstart/topic/install_host.html)).
3. Note your license key; the command-line installer needs it.

The license and SDP setup are one-time steps.

## 3. Install the QNX Software Center and SDP 8.0

### Route A: inside WSL2

In an **administrator PowerShell** on Windows:

```powershell
wsl --install -d Ubuntu-24.04
```

Reboot if asked, open the Ubuntu terminal, and create your Linux user. Then, following QNX's own
guide, [Using QNX SDP with WSL2 on Windows](https://qnx.software/en/blog/2026/using-qnx-sdp-with-wsl2-on-windows):

1. Download the **QNX Software Center for Linux hosts** from your myQNX account (the file is
   `qnx-setup-<version>-linux.run`), then in Ubuntu:

   ```sh
   cp /mnt/c/Users/<windows-user>/Downloads/qnx-setup-<version>-linux.run ~
   chmod +x ~/qnx-setup-<version>-linux.run
   ~/qnx-setup-<version>-linux.run          # accept the license; installs to ~/qnx/qnxsoftwarecenter
   ```

2. Install SDP 8.0 into `~/qnx800`, either with the Software Center GUI (needs
   `sudo apt install -y default-jre libswt-gtk-4-java` under WSLg) or with the command-line tool
   `qnxsoftwarecenter_clt` from the same directory: add your license key with
   `-addLicenseKey`, then install the baseline `com.qnx.qnx800` into `~/qnx800`. The exact
   flags are in the guide above and in `qnxsoftwarecenter_clt -help`.

3. Check the toolchain:

   ```sh
   source ~/qnx800/qnxsdp-env.sh
   qcc                                       # "cc: no files to process" means SDP works
   ```

4. Install QEMU and the bridge tooling that the QNX images use:

   ```sh
   sudo apt install -y qemu-system-x86 bridge-utils net-tools libvirt-clients libvirt-daemon-system make git python3-pip
   sudo usermod -aG kvm "$USER"              # then close and reopen the Ubuntu terminal
   ls -l /dev/kvm                            # must exist: WSL2 on Windows 11 exposes KVM
   ```

### Routes Q and B: native Windows

1. Download and run the QNX Software Center installer for Windows from your myQNX account.
2. In the Software Center, add an installation of **QNX SDP 8.0**. The default location is under
   your user folder, `C:\Users\<you>\qnx800`; route Q's scripts look there unless told otherwise.
3. Open **cmd.exe** (not PowerShell) and set up the environment
   ([mkqnximage reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/m/mkqnximage.html)):

   ```bat
   cd C:\Users\<you>\qnx800
   qnxsdp-env.bat
   qcc
   ```

4. Optional but useful: VS Code with the **QNX Toolkit** extension, and set `qnx.sdpPath` to the SDP
   folder ([SDP 8.0 Quickstart: creating the target](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.quickstart/topic/create_target_system.html)).

## 4. Recommended: Trace's boot image on QEMU for Windows

[`target/qemu/trace-x86_64.build`](../target/qemu/trace-x86_64.build) is an `mkifs` buildfile for a
self-contained, RAM-only QNX 8.0 boot image, modelled on the SDP's own `mkqnximage` QEMU inputs.
It contains:

- the kernel (`procnto-smp-instr`, the instrumented SMP kernel, so kernel tracing works) and
  `startup-x86`, which QEMU boots as a multiboot kernel;
- `slogger2`, a serial console (`devc-ser8250`) with an interactive `ksh`, and `pipe`;
- `random` with `qcrypto` and its OpenSSL 3 provider (io-sock needs `/dev/random`);
- `pci-server`, `io-sock` with the `devs-vtnet_pci` virtio-net driver, and a static address
  `10.0.2.15/24` with gateway `10.0.2.2` (QEMU user-mode networking);
- `tracelogger`, `pidin`, `slog2info` and a few `toybox` tools;
- `trace-agent`, `libtrace-shim.so` and the four demo programs. The scenarios launch components from
  `/tmp/trace/<name>`, so the image symlinks those paths to `/proc/boot/<name>`.

The image boots straight into `trace-agent -d /proc/boot -t /dev/shmem -T /proc/boot/tracelogger`,
listening on TCP 7878. Nothing persists between boots: to change a target program, rebuild the
image.

### 4.1 Install QEMU

```powershell
winget install SoftwareFreedomConservancy.QEMU
```

The scripts expect `C:\Program Files\qemu\qemu-system-x86_64.exe`; pass `-Qemu <path>` or set
`$env:QEMU` if yours is elsewhere.

### 4.2 Build the image

From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1
```

[`build-image.ps1`](../target/qemu/build-image.ps1) calls `qnxsdp-env.bat`, runs
`make -C target build-x86_64` (`qcc -Vgcc_ntox86_64`), then `mkifs` with the SDP's x86_64 target
directories on its search path, and writes `target\qemu\out\trace-x86_64.ifs` (about 16 MB). The
SDP location defaults to `%USERPROFILE%\qnx800`; override it with `-Sdp <path>` or `$env:QNX_SDP`.

### 4.3 Boot it

```powershell
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1             # serial ksh in this terminal
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1 -Headless   # in the background
```

[`run-qemu.ps1`](../target/qemu/run-qemu.ps1) starts a `q35` machine with `-cpu max`, a virtio-net
card and QEMU user-mode networking that forwards host `127.0.0.1:<Port>` to the guest's
`10.0.2.15:7878`. No administrator rights, bridge, WSL or SSH are involved. Options:

| Option | Default | Meaning |
|---|---|---|
| `-HostClock` | off | Let guest time follow the PC's clock instead of counting instructions (see 4.6) |
| `-Cpus` | 1 | Virtual CPUs; 2 with `-HostClock` |
| `-Port` | 7878 | Host port forwarded to the agent |
| `-MemoryMB` | 1024 | Guest RAM. Traces are written to `/dev/shmem` (RAM), about 40 MB per 5 s run |
| `-Headless` | off | Run in the background; the serial console goes to `target\qemu\out\serial.log` and the pid to `out\qemu.pid`. Stop it with the `Stop-Process -Id <pid>` line the script prints |
| `-Qemu` | `C:\Program Files\qemu\qemu-system-x86_64.exe` | QEMU executable (or `$env:QEMU`) |

Interactively, the terminal shows the boot messages ending in `Trace: target ready`, then a QNX
`ksh` prompt (`pidin` and `slog2info` work there). Quit QEMU with `Ctrl+A` then `X`.

### 4.4 Run Trace

In a second terminal:

```powershell
pip install -e host                                # once
cd examples\brake-by-wire
trace doctor --target 127.0.0.1:7878                # trace-agent 0.1.0 on QNX 8.0.0 x86pc
trace run nominal --target 127.0.0.1:7878
trace run priority_inversion --target 127.0.0.1:7878
trace why latest                                  # names the thread that had the CPU
trace run priority_overcorrected --target 127.0.0.1:7878
trace run priority_fixed --target 127.0.0.1:7878
trace tune priority_inversion --target 127.0.0.1:7878   # about 3 minutes: finds the safe range, 31 to 34
$env:TRACE_TARGETS = "127.0.0.1:7878"; trace serve --open
```

Section 9 describes the expected results and section 10 the kernel trace; sections 5 to 8 are only
needed for the other routes.

### 4.5 Test your own programs

Build your programs for x86_64 with `qcc`, then put them in the image:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\target\qemu\build-image.ps1 -Add C:\work\my_server,C:\work\my_client
```

Stop QEMU first: it keeps the image file open. Each program appears in `/proc/boot` under its file name, so a scenario launches it like this:

```yaml
launch:
  - {component: my_server, path: /proc/boot/my_server, args: [], priority: 20}
```

The programs need no changes, but they must be linked dynamically, which is what `qcc` does by default. If your messages start with a
header before their type, set `type_offset` in the contract ([format](PROTOCOL.md)).
[`examples/robot-arm`](../examples/robot-arm/README.md) does all of this with a project we did not write.

### 4.6 Notes on timing under QEMU

- QEMU runs this image in **software emulation (TCG)**. Latencies are emulated: the runs show how
  the real QNX kernel schedules the components, but absolute numbers are not hardware numbers.
- **Guest time counts instructions.** The script starts QEMU with `-icount shift=1,sleep=off`, so each
  instruction takes 2 ns of guest time. If Windows pauses QEMU, QNX does not see a pause, and the
  same scenario gives the same verdict on every run.
- **`-HostClock` turns that off.** Guest time then follows the PC, and a busy PC makes replies late: the fixed
  demo scenario passed only 16 of 20 runs. It needs 2 virtual CPUs, because one is too slow in real time.
- **WHPX acceleration does not work** with this image: QNX startup reports
  `LAPIC Timer not supported` and `No system clock`. The script does not request it.

## 5. Build the Trace target programs

Get the repository into the build environment. In WSL2, clone or copy it into the Linux file
system (`~/trace`), not under `/mnt/c`, so builds are fast and file permissions behave.

```sh
source ~/qnx800/qnxsdp-env.sh             # route B: run qnxsdp-env.bat in cmd instead
cd ~/trace
make -C target                            # both architectures: target/build/x86_64, target/build/aarch64le
make -C target build-x86_64               # QEMU only
make -C target build-aarch64le            # Raspberry Pi 5 only
```

Products per architecture, in `target/build/<arch>/`: `trace-agent`, `libtrace-shim.so`,
`libtrace-probe.a`, `radar`, `fusion`, `brake_ctrl`, `cpu_hog`. The compiler variants are
`qcc -Vgcc_ntox86_64` and `qcc -Vgcc_ntoaarch64le` ([`target/common.mk`](../target/common.mk)).

On Windows, run `make` from cmd after `qnxsdp-env.bat`, which is what route Q's
`build-image.ps1` does. `target/common.mk` calls `mkdir -p` and `rm -rf`; if your shell does not
provide them, run `make` from Git Bash after calling `qnxsdp-env.bat` in the same session, or
build in WSL2. The binaries are identical either way.

On SDP 8.0 the build is clean for both architectures: 0 errors and 0 warnings
(`-Wno-format-truncation` is set deliberately; the reason is in
[`target/common.mk`](../target/common.mk)), and SDP 8.0's `libc.so.6` exports every symbol the shim
interposes (checked with `ntox86_64-nm -D`). If a later SDP release changes a prototype, fix the
call site to match `$QNX_TARGET/usr/include`, keep [`target/compat`](../target/compat/README.md) in
step, and rerun `powershell -File target\syntax_check.ps1 -Strict`.

## 6. Boot QNX 8.0 on QEMU x86_64 with mkqnximage

### Option 1: a VM image built with `mkqnximage`

`mkqnximage` ships with SDP 8.0. Its images include the users `root` and `qnxuser` (password =
user name), and their `sshd` allows root logins. They are deliberately insecure: keep them off
untrusted networks
([mkqnximage reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/m/mkqnximage.html)).

In WSL2:

```sh
source ~/qnx800/qnxsdp-env.sh
mkdir -p ~/trace-vm && cd ~/trace-vm
mkqnximage --type=qemu --arch=x86_64 --run       # builds the image in this directory and boots it
```

The terminal becomes the QNX serial console. In a second WSL terminal, in the same directory:

```sh
mkqnximage --getip          # prints the VM's IP address (waits until it is up)
mkqnximage --stop           # later: shut the VM down
```

`mkqnximage --run=-h` boots headless in the background (console output in `output/qemu.out`).
To exit from the serial console, press `Ctrl+A` then `x`.

### Option 2: the QNX 8.0 Quick Start Target Image for QEMU

The QSTI is a pre-built graphical image
([QSTI for QEMU: Getting started](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/getting_started.html)):

1. Install the package `com.qnx.qnx800.quickstart.qemu` with the Software Center. It lands in
   `~/qnx800/images/qemu`.
2. Run `unpack_qemu_image.sh` there, which creates `~/qnx800/images/qemu/qemu`.
3. `source ~/qnx800/qnxsdp-env.sh`, `cd` into that folder, and run `mkqnximage --run`.
   `mkqnximage --getip` from a second terminal prints the address.

The QSTI documentation recommends building QEMU 10 for its graphics features, and its default
network is a bridge on `virbr0` (`-netdev bridge,br=virbr0`), with `root` / `root` on the console
([QSTI for QEMU: additional specifications](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/additional_specs.html)).
Trace needs none of the graphics, which is why option 1 is simpler.

### Route B: VMware or VirtualBox on Windows

From the QNX Toolkit for VS Code: **QNX TARGETS → + → vm → vmware → x86_64**
([SDP 8.0 Quickstart](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.quickstart/topic/create_target_system.html)).
Or from the SDP command prompt: `mkqnximage --type=vbox --arch=x86_64 --run` (VirtualBox needs a
host-only network interface the first time; see the mkqnximage reference). Use the VM's IP
directly in section 7.

## 7. Networking: reach port 7878 from the host

`trace-agent` listens on **TCP 7878** on the target. The host CLI and Studio connect to it.

| Where `trace` runs | VM network | How to connect |
|---|---|---|
| Windows | route Q (`run-qemu.ps1`) | Already forwarded: `--target 127.0.0.1:7878` |
| Inside WSL2 | bridge (`virbr0`) | Directly: `--target <vm-ip>:7878` |
| Windows | bridge inside WSL2 | SSH tunnel from WSL2 (below), then `--target 127.0.0.1:7878` |
| Windows | QEMU user-mode networking (your own QEMU command) | `hostfwd` (below) |
| Windows | VMware / VirtualBox host-only | Directly: `--target <vm-ip>:7878` |

**SSH tunnel (route A, trace on Windows).** In a WSL2 terminal, leave this running:

```sh
ssh -N -L 7878:127.0.0.1:7878 root@<vm-ip>
```

WSL2 forwards ports bound on its `localhost` to Windows `localhost` by default, so Windows now
reaches the agent at `127.0.0.1:7878`. The tunnel survives VM IP changes as long as you restart it,
and needs no QEMU or firewall changes.

**User-mode networking.** If you launch QEMU yourself with user-mode networking (the address inside
the guest is then typically `10.0.2.15`), add forwarding for the agent and SSH:

```
-netdev user,id=net0,hostfwd=tcp::7878-:7878,hostfwd=tcp::2222-:22 -device virtio-net-pci,netdev=net0
```

and use `--target 127.0.0.1:7878`, `ssh -p 2222 root@127.0.0.1`.

## 8. Deploy to /tmp/trace and start trace-agent

Every scenario in `examples/brake-by-wire` launches components from `/tmp/trace/<name>`, and the
agent finds `libtrace-shim.so` next to its own executable. So everything goes into `/tmp/trace`.

```sh
cd ~/trace
make -C target build-x86_64 install TARGET=root@<vm-ip>:/tmp/trace INSTALL_ARCH=x86_64
# via a forwarded SSH port:
make -C target install TARGET=root@127.0.0.1:/tmp/trace INSTALL_ARCH=x86_64 SSH="ssh -p 2222" SCP="scp -P 2222"
```

Or by hand:

```sh
ssh root@<vm-ip> mkdir -p /tmp/trace
cd target/build/x86_64
scp trace-agent libtrace-shim.so radar fusion brake_ctrl cpu_hog root@<vm-ip>:/tmp/trace/
ssh root@<vm-ip> chmod 755 /tmp/trace/trace-agent /tmp/trace/radar /tmp/trace/fusion /tmp/trace/brake_ctrl /tmp/trace/cpu_hog
```

`/tmp` may not survive a reboot of the image: redeploy after every boot.

Start the agent **as root** (it needs `name_attach`, SCHED_FIFO priorities, `/dev/shmem` and
tracing; non-root abilities are listed in [`target/README.md`](../target/README.md#required-abilities)):

```sh
ssh root@<vm-ip>
/tmp/trace/trace-agent -v
```

Options: `-p port` (7878), `-P drain_prio` (50), `-R replay_prio` (20), `-d shim_dir` (the agent's
own directory), `-t trace_dir` (`/tmp/trace`), `-T tracelogger_path` (`tracelogger` from `PATH`),
`-v` verbose. Stop it with Ctrl-C; a running scenario is stopped cleanly first.

## 9. Run Trace against the target

On the host (Windows PowerShell, or WSL2), from the repository:

```sh
pip install -e host                         # once
cd examples/brake-by-wire
trace doctor --target <ip>:7878              # reachability; HELLO must report os QNX, release 8.0.x
trace run nominal --target <ip>:7878         # baseline: should pass
trace run priority_inversion --target <ip>:7878       # act 1: fusion at 10, BRAKE_ACK late
trace run priority_overcorrected --target <ip>:7878   # act 2: fusion at 40, RADAR_ACK late
trace run priority_fixed --target <ip>:7878           # act 3: fusion at 32, passes
```

`<ip>` is `127.0.0.1` with the tunnel or port forwarding, otherwise the VM's address. Set
`TRACE_TARGET=<ip>:7878` to make it the default for `trace run`.

Studio with the real target in its target picker:

```powershell
$env:TRACE_TARGETS = "127.0.0.1:7878"; trace serve --open      # PowerShell
```
```sh
TRACE_TARGETS=127.0.0.1:7878 trace serve --open                # sh
```

Runs on a real target are **not** marked SIMULATED, and `run_start.target` records the agent's
HELLO information (OS, release, architecture, hostname) as provenance.

Results on route Q (QNX 8.0.0, default settings, 20 runs of each priority scenario): `priority_inversion`
failed every time with 3 or 4 late `BRAKE_ACK`s and `prio.min`; `priority_overcorrected` failed every
time with 236 late `RADAR_ACK`s; `priority_fixed` and `nominal` passed every time.
`stubbed_brake` and `fault_injection` pass.
`clamp_bug` fails with `field.range` and `protocol_skip_init` with `protocol.order`.

The misses depend on scheduling. Under QEMU they appeared in every run; on a faster machine or on
real hardware a 5 s run with `cpu_hog -i 500` may catch fewer. For a dependable live demo there,
raise `duration_ms` to 10000 or change the hog to `-i 100` in a copy of the scenario.

## 10. Kernel trace and System Profiler

Scenarios with `trace: true` (`nominal`, `priority_inversion`, `priority_overcorrected`, `priority_fixed`,
`fault_injection`) make the agent run `tracelogger` for the run and insert a `TraceEvent()` user
string event at every mark and violation. After `run_end`, the host fetches the trace
automatically:

- file: `examples/brake-by-wire/.trace/traces/<run_id>.kev` (about 40 MB for a 5 s run)
- Studio: **Trace .kev** button on the run page
- HTTP: `GET /api/runs/<run_id>/trace`

**Trace reads this file for you.** `trace why <run>` finds each late request in it and names the thread that
had the CPU. Studio shows the same on the run page under **Why it was late**.

**Verified on route Q:** the file is a real QNX kernel trace. The SDP's `traceprinter` decodes it
(from cmd after `qnxsdp-env.bat`), and Trace's markers are on the kernel timeline as `USREVENT`
strings such as `trace mark load phase begins` and `trace violation seq=<n> <rule> ...`:

```bat
traceprinter -f examples\brake-by-wire\.trace\traces\<run_id>.kev | findstr /c:"trace "
```

**Not yet done:** opening a `.kev` in the System Profiler GUI. The documented ways are:

- **QNX Toolkit for VS Code:** open the `.kev` file from the VS Code explorer. That starts the QNX
  Trace Server and opens the System Profiler
  ([Managing traces](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxtoolkit.user_guide/topic/managing_traces.html),
  [Using the System Profiler](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxtoolkit.user_guide/topic/using_the_system_profiler.html)).
- **Momentics IDE:** import the file into a project and open it with the System Profiler editor
  ([Importing and exporting kernel event trace results](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.ide.userguide/topic/exporting_sysprofiler_results.html),
  [System Profiler](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.ide.userguide/topic/sysprofiler_tool.html)).

What to look for (`trace why` finds this in the trace; not yet confirmed in the GUI): in
`priority_inversion`, around a `timing.reply_within` marker, `brake_ctrl`'s receive thread is READY
at priority 10 while a `cpu_hog` thread at priority 30 is RUNNING. In `priority_overcorrected`,
`brake_ctrl` runs at 40 while fusion's radar handler waits at 35. In `priority_fixed`, `brake_ctrl`
runs at 32: the hog cannot preempt it, and the radar path can.

Simulator runs produce a placeholder file, not a `.kev`; it will not open in System Profiler.

## 11. Raspberry Pi 5 variant

Not yet run: the aarch64le binaries build cleanly, but no Pi 5 run has been done. Following
[QSTI for Raspberry Pi](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti/intro.html):

1. Hardware: Raspberry Pi 5 (8 GB recommended), micro SD card of 32 GB or more, Ethernet or Wi-Fi.
2. Install the package `com.qnx.qnx800.quickstart.rpi5` with the Software Center; the `.img` is in
   your SDP installation directory.
3. Flash it with Raspberry Pi Imager: choose the board, **Use custom**, the QNX `.img`, your SD
   card, and decline OS customisation. For Wi-Fi, add your SSID and password to
   `wpa_supplicant.conf` on the boot partition before ejecting
   ([Installing the QSTI](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti/install.html)).
4. Boot. The Pi advertises itself as `qnxpi.local` over mDNS. Users: `qnxuser` / `qnxuser` and
   `root` / `root` (change both with `passwd`). Root SSH login is off by default; log in as
   `qnxuser` and use `su`
   ([Interacting with the system](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti/interacting-with-the-system.html)).
   From the Windows OpenSSH client, add `-m hmac-sha2-256` (or put `MACs hmac-sha2-256` in
   `~/.ssh/config` for `Host qnxpi.local`).
5. Build and deploy as `qnxuser`:

   ```sh
   make -C target build-aarch64le install TARGET=qnxuser@qnxpi.local:/tmp/trace INSTALL_ARCH=aarch64le \
        SSH="ssh -m hmac-sha2-256" SCP="scp -o MACs=hmac-sha2-256"
   ```

6. Start the agent as root:

   ```sh
   ssh -m hmac-sha2-256 qnxuser@qnxpi.local
   su                                  # password: root
   /tmp/trace/trace-agent -v
   ```

7. On the host: `trace doctor --target qnxpi.local:7878`, then the same runs as section 9. If
   mDNS does not resolve on Windows, use the IP address shown on the Pi's welcome screen or by
   `ifconfig`.

The Pi 5 has 4 cores; `cpu_hog` starts one spinning thread per CPU, so the load scenario still
preempts brake_ctrl.

## 12. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `trace: command not found` on Windows | Python's `Scripts` folder is not on `PATH`. Use `python -m trace_qnx ...` |
| `build-image.ps1`: QNX SDP 8.0 not found | Pass `-Sdp <path>` or set `$env:QNX_SDP` to the folder that holds `qnxsdp-env.bat` |
| `run-qemu.ps1`: QEMU not found | `winget install SoftwareFreedomConservancy.QEMU`, or pass `-Qemu <path>` |
| Route Q: `trace doctor` cannot connect | Wait for `Trace: target ready` on the console (or in `out\serial.log`). If another program uses host port 7878, boot with `-Port 7879` and use `--target 127.0.0.1:7879` |
| Route Q: even `nominal` misses deadlines | Booted with `-HostClock`, so a busy PC delays the guest. Leave that option out |
| QNX startup prints `LAPIC Timer not supported` / `No system clock` | QEMU was started with WHPX acceleration. Use TCG, the script's default |
| `trace doctor` cannot connect | Agent not running, wrong IP, or no forwarding. On the target: `pidin \| grep trace-agent`. From WSL2: `nc -vz <vm-ip> 7878`. Restart the SSH tunnel after the VM restarts |
| Agent says `busy` | One host session at a time, and a run is active. Wait for `run_end` or `STOP` it from the CLI with Ctrl-C |
| `component ... exited` right after spawn | Binary missing or not executable in `/tmp/trace`, or built for the wrong architecture (x86_64 for QEMU, aarch64le for the Pi). The agent's `log` events carry the child's stderr |
| `scp` fails with an sftp / subsystem error | Recent OpenSSH clients use the SFTP protocol for `scp`. Add `-O` (legacy protocol): `SCP="scp -O"` |
| Every component runs but no `msg` events | `libtrace-shim.so` not next to `trace-agent` (or pass `-d`), or the shim could not register with `trace/agent`. Run the agent with `-v` |
| Permission errors on start-up | Run the agent as root, or grant the abilities in `target/README.md` |
| Trace fails, run continues with an error event | `tracelogger` missing from the image or not on `PATH` (use `-T /path/to/tracelogger`), or not root. The run is still checked; only the `.kev` is missing |
| `priority_inversion` passes on a fast machine | The miss is probabilistic. Run 10 s, or use `cpu_hog -i 100` |
| `/dev/kvm` missing in WSL2 | Enable virtualization in firmware and the Windows "Virtual Machine Platform" feature; update WSL with `wsl --update` |
| `mkqnximage --run` fails on the bridge | Install `libvirt-daemon-system` so `virbr0` exists (`ip link show virbr0`); for the QSTI, follow its bridge.conf steps |
| VM has an IP but no internet | Not needed by Trace. QNX's fix for the QSTI is in its [troubleshooting page](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/troubleshooting.html) |
| SSH from Windows to the Pi fails with a MAC error | Add `-m hmac-sha2-256` (section 11) |
| `qcc` build fails on a QNX prototype | The build is clean on SDP 8.0; another SDP release may change a header. Fix the call site to match `$QNX_TARGET/usr/include`, then rerun the host syntax check |

## 13. Sources

QNX documentation and guides used for this page (checked December 2026):

- QNX Everywhere documentation index: <https://www.qnx.com/developers/docs/qnxeverywhere/index.html>
- Introduction and license: <https://www.qnx.com/developers/docs/qnxeverywhere/introduction.html>, <https://www.qnx.com/getqnx>
- SDP 8.0 Quickstart, installation: <https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.quickstart/topic/install_host.html>
- SDP 8.0 Quickstart, creating the target: <https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.quickstart/topic/create_target_system.html>
- `mkqnximage` (SDP 8.0): <https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/m/mkqnximage.html>
- `tracelogger` (SDP 8.0): <https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html>
- QSTI for QEMU: <https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/about.html>, [getting started](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/getting_started.html), [additional specifications](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/additional_specs.html), [troubleshooting](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti_qemu/troubleshooting.html)
- QSTI for Raspberry Pi: <https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti/intro.html>, [install](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti/install.html), [interacting with the system](https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.target_images/topic/qsti/interacting-with-the-system.html)
- Using QNX SDP with WSL2 on Windows (QNX blog): <https://qnx.software/en/blog/2026/using-qnx-sdp-with-wsl2-on-windows>
- QNX Toolkit for VS Code, traces: <https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxtoolkit.user_guide/topic/managing_traces.html>
- Momentics System Profiler: <https://www.qnx.com/developers/docs/8.0/com.qnx.doc.ide.userguide/topic/sysprofiler_tool.html>
