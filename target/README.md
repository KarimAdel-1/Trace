# Trace target side (QNX SDP 8.0)

Everything here runs on the QNX target. It covers the following:

| Path | Product | Role |
|---|---|---|
| `agent/` | `trace-agent` | TCP server on port 7878 (PROTOCOL.md §4). It loads contracts and scenarios, launches components, drains observations into the engine checker and streams events. |
| `shim/trc_shim.c` | `libtrace-shim.so` | `LD_PRELOAD` interposer for `name_*` and `Msg*`. It records every message into a shared-memory ring and applies faults. |
| `shim/trc_probe.h` | `libtrace-probe.a` | The same code as `trc_probe_*` functions, for statically linked components. |
| `common/trc_ring.h` | (header) | Shared-memory MPSC ring, fault table and registration message. This is the agent/shim ABI. |
| `demo/` | `radar`, `fusion`, `brake_ctrl`, `cpu_hog` | The ARCHITECTURE.md §5 demo system (`demo_msgs.h` is its wire format). |
| `compat/` | (headers) | **NOT QNX headers.** They are syntax-check stubs only. See `compat/README.md`. |
| `qemu/` | `trace-x86_64.ifs` | `mkifs` buildfile and PowerShell scripts for a RAM-only QNX 8.0 boot image that runs in QEMU x86_64 and boots straight into `trace-agent`. |
| `engine/` | (engine team) | `trc_engine.h` is the frozen API. Its sources are compiled into `trace-agent`. |

## Architecture

```
   host (trace CLI / UI)                         QNX target
  ---------------------          TCP 7878     ------------------------------------------------
                         <--- JSON lines ---> trace-agent
                                               |- net thread (one session)   prio = agent -P
                                               |- outq writer thread          (never blocks drain)
                                               |- registry server "trace/agent" (name_attach)
                                               |- drain thread  1 ms period   SCHED_FIFO -P
                                               |    rings -> sort by t -> trc_checker_observe/tick
                                               |- stub servers (one per stubbed service)
                                               |- replay thread (KST "send" lines)
                                               |- output thread (child stdout/stderr -> log events)
                                               |- tracelogger child (optional)
                                               |
               /dev/shmem/trc_faults  <-------+  (agent writes, every shim reads)
                                               |
   component (LD_PRELOAD=libtrace-shim.so, TRACE_COMP=<name>)
     MsgSend*/MsgReceive*/MsgReply*/MsgError*/name_* --wrapper--> real libc call
         |                                                      ^
         +-- record --> /dev/shmem/trc_ring_<pid> (agent maps it, then unlinks it)
```

### Data path

1. The shim's constructor runs only if `TRACE_COMP` is set. It creates `/trc_ring_<pid>` (`O_EXCL`, mode 0600) and maps the fault table read-write (shims claim faults by atomically decrementing their `remaining` counters). Then it sends a `trc_reg_msg` to `trace/agent` with a 500 ms timeout. If there is no agent, or registration fails, the shim unmaps everything and becomes a pure pass-through (one predictable branch per call).
2. The agent's registry checks that `msg.pid == info.pid`, maps the ring, **unlinks it immediately** (nothing leaks if either side crashes), and adds the pid to the fault table's observed list. It replies only after that.
3. Each wrapped call reserves a slot (Vyukov bounded MPSC, 512 slots of up to 512 payload bytes; the engine checks fields across the whole captured prefix, while events carry at most the first 256 bytes as `payload_hex`). It fills the record (monotonic ns, both endpoint identities with pid/tid/priority, service, payload) and commits the slot. When the ring is full, the record is counted as lost and never blocks the caller.
4. The drain thread wakes every 1 ms (absolute `clock_nanosleep`) and pops all rings plus the agent's internal ring (stubs and replay). It sorts the batch by timestamp, pairs client REPLY records with the server's REPLYLEN, and feeds `trc_checker_observe`, then `trc_checker_tick`. It turns results and violations into events and pushes them to the outq. The outq writer thread owns the socket, so a slow host can never stall the drain.

### Client and server records

Both sides of a connection may be observed. To avoid double-counting:

* The client side records SEND/REPLY/ERROR/PULSE, which are its own blocking times.
* The server side records only `REPLYLEN`, the exact reply byte count, just before `MsgReply`. It records full records only when the client is *not* observed, using the `observed_pids` list in the fault table. Pulses are deduplicated the same way via `ConnectClientInfo`.
* A client REPLY is held for up to 3 drain periods while waiting for the matching REPLYLEN. After that it is released using the client buffer size.

Correlation ids are `((ring_idx + 1) << 32) | local`, which stay below 2^53 so JSON consumers see exact values. Sequence numbers come from the single checker seq space (`trc_checker_reserve_seq`).

### Faults

`RUN` arms faults from the scenario into `/trc_faults`: kind, match (any/msg type/pulse code), activation time, `remaining` count, and corruption field/offset/type. Every shim and the replay engine evaluate the same `trc_faults_plan()`:

* `delay`: SEND is stamped first, then the caller sleeps, so the latency counts the delay.
* `drop`: the send is not delivered. It returns `-1/ETIMEDOUT`.
* `duplicate`: the message is sent twice.
* `corrupt`: little-endian write into a private copy of the payload.

Claims are atomic decrements of `remaining`. Every application emits a FAULT record, which the agent turns into a `fault` event (PROTOCOL.md section 5).

## Threads and priorities

| Thread | Policy / priority | Notes |
|---|---|---|
| agent main / net / outq writer | inherited (start with `on -p`), default 10 | Network work is never time-critical. |
| registry server | inherited; serves each shim at that component's priority | Its name_attach channel has no `_NTO_CHF_FIXED_PRIORITY`, so priority inheritance applies. Runs briefly at each component start. |
| drain | SCHED_FIFO `-P` (default 50) | 1 ms period. Should outrank every observed component, or observations lag (they are only lost if a ring fills). See *Measurement overhead*. |
| stub servers | per-message priority inheritance | They behave like the real server would. |
| replay | SCHED_RR `-R` (default 20), or per-send `prio=` | |
| tracelogger | its own default | Writes into `-t` (default `/tmp/trace`). |
| demo `radar` | 35 | 100 Hz tick pulses, 50 Hz frames. |
| demo `fusion` control | 20 (`-p`) | The variable in the priority story: 10, 40 and 32 in its three scenarios. |
| demo `brake_ctrl` | inherits the client priority | `-w` µs of CPU work per request: 3 ms by default, 2.5 ms (`-w 2500`) in the priority scenarios. |
| demo `cpu_hog` | SCHED_FIFO 30 (`-p`), one thread per CPU | 8 ms bursts every 500 + 3 ms (`-b`, `-i`, `-s` phase step). |

## Build

Requires QNX SDP 8.0 (`source ~/qnx800/qnxsdp-env.sh`, or `qnxsdp-env.bat` on Windows). On SDP 8.0
both architectures build with 0 errors and 0 warnings (verified 2026-12-09); `-Wno-format-truncation`
is deliberate, see the comment in `common.mk`.

```
cd target
make                       # build/x86_64/ and build/aarch64le/
make build-aarch64le       # one architecture
make install TARGET=root@192.168.7.2:/tmp/trace INSTALL_ARCH=aarch64le
make host-test             # engine/host_test.ps1 (host engine tests)
make syntax-check          # zig-based host compile against compat/ (no SDP needed)
make clean
```

Products per architecture are `trace-agent`, `libtrace-shim.so`, `libtrace-probe.a`, `radar`, `fusion`, `brake_ctrl` and `cpu_hog`. The agent looks for the shim and the demos next to its own executable (`-d` overrides this).

Without SDP, you can still run the host checks:

```
powershell -ExecutionPolicy Bypass -File target\syntax_check.ps1          # every target source (+ probe mode)
powershell -ExecutionPolicy Bypass -File target\agent\tests\run_tests.ps1 # ring/fault/KST/kidx/JSON unit tests
```

## Run

### QEMU x86_64, Trace's boot image (recommended, verified)

On Windows, with SDP 8.0 in `%USERPROFILE%\qnx800` and QEMU installed
(`winget install SoftwareFreedomConservancy.QEMU`), from the repository root:

```
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1   # make build-x86_64 + mkifs -> target\qemu\out\trace-x86_64.ifs (~16 MB)
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1      # serial ksh here; -Headless, -Port, -Cpus (default 2)
trace doctor --target 127.0.0.1:7878                                    # trace-agent 0.1.0 on QNX 8.0.0 x86pc
```

`qemu/trace-x86_64.build` packs `procnto-smp-instr`, `startup-x86` (multiboot), `pci-server`,
`random` with `qcrypto`/OpenSSL 3 (io-sock needs `/dev/random`), `io-sock` with `devs-vtnet_pci` at
the static address 10.0.2.15, `slogger2`, a serial `ksh`, `tracelogger`, and `trace-agent`,
`libtrace-shim.so` and the four demos, symlinked at `/tmp/trace/<name>`. The startup script runs
`trace-agent -d /proc/boot -t /dev/shmem -T /proc/boot/tracelogger`. QEMU user-mode networking
forwards host `127.0.0.1:7878` to the agent: no admin rights, no WSL, no SSH. The image is
RAM-only; rebuild it after changing target code.

Use 2 vCPUs: with 1, TCG is too slow and even `nominal` misses deadlines because the drain thread
competes for the only CPU. WHPX acceleration does not work (QNX startup reports
`LAPIC Timer not supported ... No system clock`), and `-icount` makes timing far worse. Timing
under TCG is emulated, so absolute latencies are not hardware numbers. Details:
[docs/QNX_SETUP.md, section 4](../docs/QNX_SETUP.md#4-recommended-traces-boot-image-on-qemu-for-windows).

### QEMU x86_64, mkqnximage VM (not yet run)

1. Build and boot the image with `mkqnximage --type=qemu --arch=x86_64 --run` (SDP 8.0; QNX documents this for Ubuntu hosts, so use WSL2 on Windows) and get its address with `mkqnximage --getip`. If you boot QEMU yourself with user-mode networking instead of QNX's default bridge, forward the ports: `-netdev user,id=n0,hostfwd=tcp::7878-:7878,hostfwd=tcp::2222-:22`. Full walkthrough: [docs/QNX_SETUP.md](../docs/QNX_SETUP.md).
2. Install: `make build-x86_64 install TARGET=root@localhost:/tmp/trace INSTALL_ARCH=x86_64`. For the forwarded port, add `SSH="ssh -p 2222" SCP="scp -P 2222"`.
3. On the target: `/tmp/trace/trace-agent -v`.
4. From the host, point the trace CLI at `localhost:7878`.

### Raspberry Pi 5 (aarch64le, build-only so far)

1. Flash the QNX SDP 8.0 RPi5 BSP image and give it an address on your LAN.
2. Run `make build-aarch64le install TARGET=root@<pi-ip>:/tmp/trace INSTALL_ARCH=aarch64le`.
3. On the Pi: `/tmp/trace/trace-agent -v`. Connect the host to `<pi-ip>:7878`.

### Agent options

```
trace-agent [-p port=7878] [-P drain_prio=50] [-R replay_prio=20]
           [-d bin_dir=<exe dir>] [-t trace_dir=/tmp/trace] [-T tracelogger_path] [-v]
```

On startup the agent creates `/dev/shmem/trc_faults` (mode 0666, so components running as other users can read it). It also removes stale `/dev/shmem/trc_ring_*` files from a crashed earlier agent. `SIGINT`/`SIGTERM` stop any run cleanly: children get SIGTERM, then SIGKILL after a 1 s grace period, followed by a final drain and `run_end`.

### Demo story

`radar` (prio 35) sends frames to `fusion`. Fusion's control thread sends `BRAKE_REQ` to `brake_ctrl`, which burns `-w` µs of real CPU per request and serves it at the inherited client priority. `cpu_hog` (prio 30) bursts periodically. The three priority scenarios change only fusion's `-p`:

1. `priority_inversion`, fusion at 10: the hog preempts brake_ctrl's work, and `BRAKE_ACK` misses its 5 ms budget (`timing.reply_within`), while every request breaks `prio.min`.
2. `priority_overcorrected`, fusion at 40: brake_ctrl works at 40, above radar's 35, starving fusion's radar handler, so `RADAR_ACK` misses its 2 ms budget. The brake deadline is met. This was found on the real QNX 8.0 kernel; `-p 40` had been planned as the fix.
3. `priority_fixed`, fusion at 32: above the hog, below radar. Every deadline is met.

On QNX 8.0 under QEMU (2 vCPU TCG) the first two fail in 20 of 20 runs and the third passes in 16 of 20; numbers are in [the verification log](../docs/VERIFICATION.md). `fusion --clamp-bug` skips the distance clamp below 4 m, so the payload range rule fires. `fusion --skip-init` violates the protocol state machine.

A miss needs a hog burst to start while brake_ctrl is serving a request, which is roughly the work time out of every 10 ms tick. During a burst fusion's control thread cannot run either, so only requests already in flight are hit. Radar and cpu_hog both wake on absolute schedules of the same clock. If the hog period were an exact multiple of 10 ms, every burst would land at the same offset after a tick, and launch timing alone would decide the whole run. Most runs would never show the miss. `cpu_hog` therefore adds a phase step (`-s`, default 3 ms) to every period. The burst start then visits every millisecond offset of the tick period once per 10 bursts, so the 5 s `priority_inversion` scenario (9 bursts at `-i 500`) always has bursts that preempt an in-flight BRAKE_REQ. `-s 0` restores the exact interval.

The priority scenarios use `brake_ctrl -w 2500`, leaving 2.5 ms of slack to the 5 ms deadline. With the 3 ms default, emulator jitter under QEMU occasionally pushed one reply in `priority_fixed` just over 5 ms (5.23 ms once in 3 runs).

## Required abilities

Run the agent as root on a dev target. To run it as a non-root user, grant at least these abilities:

* `PROCMGR_AID_PATHSPACE`: `name_attach("trace/agent")` and stubbed service names.
* `PROCMGR_AID_PRIORITY`: SCHED_FIFO drain/replay priorities and per-component priorities via `posix_spawn`.
* `PROCMGR_AID_TRACE`: tracelogger (scenario `trace on`). Inserting `TraceEvent()` user-string markers does not need it.
* `PROCMGR_AID_PUBLIC_CHANNEL`: public channels for the registry and stubs.
* `PROCMGR_AID_SPAWN_SETUID`/`SETGID`: only if components must run as other users.
* Write access to `/dev/shmem` (fault table and rings) and to the trace directory.

The agent warns at startup when it is not root.

## Statically linked components (probe path)

`LD_PRELOAD` cannot interpose a static binary. For those, use the probe:

```
qcc -Vgcc_ntoaarch64le -static -include trc_probe.h -I target/shim -I target/common \
    -I target/engine/include my_comp.c build/aarch64le/libtrace-probe.a -o my_comp
```

`trc_probe.h` maps `MsgSend(...)` and the other wrapped calls to `trc_probe_MsgSend(...)` and so on using function-like macros. `libtrace-probe.a` is `trc_shim.c` built with `-DTRC_PROBE_STATIC`, which calls the real functions directly instead of using `dlsym(RTLD_NEXT)`. Registration, rings and faults are identical to the shim, and it stays inactive unless the agent launches the binary. The host syntax check compiles all demos with the probe header force-included.

## Measurement overhead

Trace tries not to perturb the timing it measures.

* **Observed client, inside the measured latency.** Between the SEND stamp and the real `MsgSend` there is one ring-slot copy of up to 512 bytes. The SEND stamp is taken after the shim's priority query (`pthread_getschedparam`, a kernel call), after fault evaluation and after any corrupt copy, so none of those count against the server. The REPLY stamp is the first thing taken after `MsgSend` returns. Expect a bias well under a few microseconds. That is negligible against millisecond deadlines, but not zero for contracts under 10 us.
* **Observed server.** Each receive adds a table insert under a process-local mutex, plus one `ConnectClientInfo()` per pulse. Each reply adds one REPLYLEN record first. This time counts toward the client's latency, because the client is still REPLY-blocked.
* **System-wide.** The drain thread wakes every 1 ms at SCHED_FIFO `-P`. Each wake scans the ring heads, sorts and checks the records that arrived, and queues JSON for the writer thread. That CPU time is taken from every lower-priority thread on that core, including observed components. At the demo's rate of about 250 messages/s, most wakes find zero or one record. Timestamps are taken in the shim, so the drain priority never changes the *measured* latencies. Lowering `-P` below a component under test only delays when its records are checked. Choose the lowest priority that still keeps up with the ring (512 slots per process).
* **Registration.** Each observed process pays one `name_open` and one `MsgSend` to `trace/agent` in its constructor. The send and reply are bounded by a 500 ms timeout.

## Limitations

* **Real builds, real runs on QEMU only.** `make` with SDP 8.0 `qcc` builds both architectures cleanly, and SDP 8.0's `libc.so.6` exports every interposed symbol (`ntox86_64-nm -D`). Everything has run on QNX 8.0 under QEMU x86_64 (software emulation, so timings are emulated). Nothing has run on a Raspberry Pi 5 yet. `compat/` still mirrors the documented prototypes for the host syntax check, and must be kept in step with the real headers.
* **Tracelogger stop.** The flags `-w -n 0 -s <seconds> -f <file>` match the 8.0 utilities reference. That page only names SIGINT as the stop signal for ring mode (`-r`). For the linear mode used here, the agent sends SIGINT, waits 3 s, then sends SIGKILL, and `-s` bounds the trace anyway. If tracelogger fails, the agent emits an error event and the run continues.
* Payload capture is limited to 512 bytes per message (`size` still reports the true length). Longer messages are marked truncated.
* When the server side is not observed, the reply size is the client's receive buffer size, not the bytes actually replied.
* Only calls made through the wrapped symbols are seen. Direct kernel calls (`MsgSend_r` via inline asm), `resmgr`/`dispatch` framework internals and `io_*` messages are not recorded: `_IO_*` types are skipped deliberately. `MsgDeliverEvent`, `MsgRead`/`MsgWrite` and `MsgKeyData` are not interposed.
* `fork()` children go pass-through (`pthread_atfork`). Only processes launched by the agent are observed.
* One host session at a time. A second connection takes over an idle session but is refused (`busy`) during a run. If the host disconnects mid-run, the run stops.
* Ring overflow under extreme rates loses records. Losses are counted and reported (`records_lost`, warning events), but they can hide violations.

## API verification

Each QNX call Trace makes was checked against the official QNX SDP 8.0 documentation (December 2026), before an SDP install was available. Rows marked **fixed** changed code. The sources have since compiled cleanly against the real SDP 8.0 headers for x86_64 and aarch64le.

| API | What the 8.0 docs say | Page |
|---|---|---|
| `MsgSend`, `MsgSend_r` | `long (int, const void *, size_t, void *, size_t)`. Errors include EBADF, EINTR, ESRCH, ESRVRFAULT and ETIMEDOUT. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsend.html |
| `MsgSendnc`, `MsgSendnc_r` | Same as `MsgSend`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendnc.html |
| `MsgSendv`, `MsgSendv_r` | `long (int, const iov_t *, size_t, const iov_t *, size_t)`. The parts counts are `size_t`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendv.html |
| `MsgSendvnc`, `MsgSendvnc_r` | Same as `MsgSendv`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendvnc.html |
| `MsgSendsv`, `MsgSendsv_r` | `long (int, const void *, size_t, const iov_t *, size_t)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendsv.html |
| `MsgSendsvnc`, `MsgSendsvnc_r` | Same as `MsgSendsv`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendsvnc.html |
| `MsgSendvs`, `MsgSendvs_r` | `long (int, const iov_t *, size_t, void *, size_t)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendvs.html |
| `MsgSendvsnc`, `MsgSendvsnc_r` | Same as `MsgSendvs`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendvsnc.html |
| `MsgSendPulse`, `MsgSendPulse_r` | **Fixed.** `int (int coid, int priority, int code, long value)`. The value is `long` in 8.0. The shim, the probe header and compat used `int`, which would not compile against the real header. A priority of -1 means the caller's priority. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendpulse.html |
| `MsgReceive`, `MsgReceive_r` | `rcvid_t (int, void *, size_t, struct _msg_info *)`. Returns 0 for a pulse, and a pulse does not update `info`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreceive.html |
| `MsgReceivev`, `MsgReceivev_r` | `rcvid_t (int, const iov_t *, size_t, struct _msg_info *)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreceivev.html |
| `MsgReceivePulse`, `MsgReceivePulse_r` | `int (int, void *, size_t, struct _msg_info *)`. Returns 0 (EOK) on success and does not update `info`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreceivepulse.html |
| `MsgReply`, `MsgReply_r` | `int (rcvid_t, long status, const void *, size_t)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreply.html |
| `MsgReplyv`, `MsgReplyv_r` | `int (rcvid_t, long, const iov_t *, size_t)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreplyv.html |
| `MsgError`, `MsgError_r` | `int (rcvid_t, int)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgerror.html |
| `MsgInfo` | `int (rcvid_t, struct _msg_info *)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msginfo.html |
| `struct _msg_info` | **Fixed in compat.** On 64-bit targets this is `_msg_info64`: `reserved[2]`, `pid`, `tid`, `chid`, `scoid`, `coid`, `int16_t priority`, `int16_t flags`, `msglen`, `srcmsglen`, `dstmsglen`, `type_id`. There is no `nd` or `srcnd`. Trace uses only `pid`, `tid`, `priority` and `msglen`. `_server_info` is an alias of the same struct. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/_msg_info.html |
| `struct _pulse` | `type`, `subtype`, `int8_t code`, `zero[3]`, `union sigval value`, `int32_t scoid`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/p/_pulse.html |
| `ConnectAttach` | **Fixed.** The first argument is `uint32_t reserved`, "set to zero". Trace now passes 0 and no longer includes `<sys/netmgr.h>` for `ND_LOCAL_NODE`, because Qnet is not part of 8.0. `_NTO_SIDE_CHANNEL` is ORed into `index`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/connectattach.html |
| `ConnectDetach` | `int (int coid)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/connectdetach.html |
| `ConnectServerInfo` | `int (pid_t, int coid, struct _server_info *)`. When there is no exact match it returns the next higher coid, so Trace compares the result with the coid it asked for. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/connectserverinfo.html |
| `ConnectClientInfo` | `int (int scoid, struct _client_info *, int ngroups)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/connectclientinfo.html |
| `name_attach`, `name_detach` | `name_attach_t *(dispatch_t *, const char *, unsigned)`. The flags are "currently not used". With a NULL `dpp`, the channel gets `_NTO_CHF_DISCONNECT`, `_NTO_CHF_COID_DISCONNECT` and `_NTO_CHF_UNBLOCK`, but **not** `_NTO_CHF_FIXED_PRIORITY`. Priority inheritance therefore applies, and the demo depends on it. Message types up to `_IO_MAX` (511) are reserved. Needs `PROCMGR_AID_PUBLIC_CHANNEL`, plus `PROCMGR_AID_PATHSPACE` when a policy protects the path. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_attach.html |
| `name_open` | `int (const char *, int flags)`. Returns a **side-channel** coid, which lets the shim's `close()` wrapper skip every ordinary fd. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_open.html |
| `name_close` | `int (int coid)`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_close.html |
| `TimerTimeout` | `int (clockid_t, uint32_t flags, const struct sigevent *, const uint64_t *, uint64_t *)`. It applies only to the next blocking kernel call. If the server channel has `_NTO_CHF_UNBLOCK`, as every `name_attach` channel does, the timeout does not release a REPLY-blocked client until the server replies. That is why the registry and stubs always reply at once. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/t/timertimeout.html |
| `TraceEvent` | **Fixed.** `int TraceEvent(int cmd, ...)`, declared through `<sys/neutrino.h>` plus `<sys/trace.h>`; trace.c now includes both. The insert form is `_NTO_TRACE_INSERTUSRSTREVENT, int event, const char *str`, with `event` from `_NTO_TRACE_USERFIRST` to `_NTO_TRACE_USERLAST`. Inserting events does not need `PROCMGR_AID_TRACE`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/t/traceevent.html |
| `tracelogger` | `-w` wide events, `-n 0` unlimited iterations (the default is 32), `-s` a duration in **seconds** (not a size), `-f` the output file. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html |
| `struct sched_param` | `sched_curpriority` is the priority the thread runs at right now, including inheritance. The shim and the replay sender (**fixed**) report it. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/s/sched_param.html |
| `posix_spawnattr_setschedparam` | Used with `POSIX_SPAWN_SETSCHEDPARAM`. Priorities above the unprivileged maximum need `PROCMGR_AID_PRIORITY`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/p/posix_spawnattr_setschedparam.html |
| `dlsym(RTLD_NEXT)` | Supported. It searches the objects loaded after the caller. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/d/dlsym.html |
| `LD_PRELOAD` | Searched first. Ignored for setuid binaries. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/dll_SYMBOLNAME.html |
| Thread-local storage | Supported. The guide recommends C11 `thread_local` over `__thread`. **Fixed:** the shim now uses `_Thread_local`. | https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/thread_local_storage.html |
| errno values | ETIMEDOUT 260, ECONNREFUSED 261, ESRVRFAULT 312, ENOSYS 89, ENOTCONN 257, EPROTO 71, EBADMSG 77. These match `host/trace_qnx/sim`. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/e/errno.html |
| `qcc -V` | `gcc_ntox86_64` and `gcc_ntoaarch64le`. `-Wp,` and `-Wl,` pass options through, and `-f*` goes to the compiler. | https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/q/qcc.html |
| `-l socket` | io-sock applications link the shared `libsocket.so`; io-sock has no `libsocket.a`. So `AGENT_LIBS = -lsocket -lm` is correct. | https://qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.migration/topic/migrate_app.html |

Not confirmed yet. (The `ntox86_64-ar` / `ntoaarch64-ar` names used for `libtrace-probe.a` were confirmed by the SDP 8.0 build; override them with `AR_PREFIX_<arch>=` if a future SDP differs.)

* Whether libc's internal calls go through the PLT, for example the `_IO_CONNECT` that `name_open()` sends. If they do, the shim's per-thread guard passes them through. If they do not, they are invisible, which is also fine.
* `MsgSendPulsePtr()` is not interposed, so pulses sent with it are not recorded.
