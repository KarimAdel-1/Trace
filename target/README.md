# Keel target side (QNX SDP 8.0)

Everything here runs on the QNX target. It covers the following:

| Path | Product | Role |
|---|---|---|
| `agent/` | `keel-agent` | TCP server on port 7878 (PROTOCOL.md §4). It loads contracts and scenarios, launches components, drains observations into the engine checker and streams events. |
| `shim/keel_shim.c` | `libkeel-shim.so` | `LD_PRELOAD` interposer for `name_*` and `Msg*`. It records every message into a shared-memory ring and applies faults. |
| `shim/keel_probe.h` | `libkeel-probe.a` | The same code as `keel_probe_*` functions, for statically linked components. |
| `common/keel_ring.h` | (header) | Shared-memory MPSC ring, fault table and registration message. This is the agent/shim ABI. |
| `demo/` | `radar`, `fusion`, `brake_ctrl`, `cpu_hog` | The ARCHITECTURE.md §5 demo system (`demo_msgs.h` is its wire format). |
| `compat/` | (headers) | **NOT QNX headers.** They are syntax-check stubs only. See `compat/README.md`. |
| `engine/` | (engine team) | `keel_engine.h` is the frozen API. Its sources are compiled into `keel-agent`. |

## Architecture

```
   host (keel CLI / UI)                         QNX target
  ---------------------          TCP 7878     ------------------------------------------------
                         <--- JSON lines ---> keel-agent
                                               |- net thread (one session)   prio = agent -P
                                               |- outq writer thread          (never blocks drain)
                                               |- registry server "keel/agent" (name_attach)
                                               |- drain thread  1 ms period   SCHED_FIFO -P
                                               |    rings -> sort by t -> keel_checker_observe/tick
                                               |- stub servers (one per stubbed service)
                                               |- replay thread (KST "send" lines)
                                               |- output thread (child stdout/stderr -> log events)
                                               |- tracelogger child (optional)
                                               |
               /dev/shmem/keel_faults  <-------+  (agent writes, every shim reads)
                                               |
   component (LD_PRELOAD=libkeel-shim.so, KEEL_COMP=<name>)
     MsgSend*/MsgReceive*/MsgReply*/MsgError*/name_* --wrapper--> real libc call
         |                                                      ^
         +-- record --> /dev/shmem/keel_ring_<pid> (agent maps it, then unlinks it)
```

### Data path

1. The shim's constructor runs only if `KEEL_COMP` is set. It creates `/keel_ring_<pid>` (`O_EXCL`, mode 0600) and maps the fault table read-write (shims claim faults by atomically decrementing their `remaining` counters). Then it sends a `keel_reg_msg` to `keel/agent` with a 500 ms timeout. If there is no agent, or registration fails, the shim unmaps everything and becomes a pure pass-through (one predictable branch per call).
2. The agent's registry checks that `msg.pid == info.pid`, maps the ring, **unlinks it immediately** (nothing leaks if either side crashes), and adds the pid to the fault table's observed list. It replies only after that.
3. Each wrapped call reserves a slot (Vyukov bounded MPSC, 512 slots of up to 512 payload bytes; the engine checks fields across the whole captured prefix, while events carry at most the first 256 bytes as `payload_hex`). It fills the record (monotonic ns, both endpoint identities with pid/tid/priority, service, payload) and commits the slot. When the ring is full, the record is counted as lost and never blocks the caller.
4. The drain thread wakes every 1 ms (absolute `clock_nanosleep`) and pops all rings plus the agent's internal ring (stubs and replay). It sorts the batch by timestamp, pairs client REPLY records with the server's REPLYLEN, and feeds `keel_checker_observe`, then `keel_checker_tick`. It turns results and violations into events and pushes them to the outq. The outq writer thread owns the socket, so a slow host can never stall the drain.

### Client and server records

Both sides of a connection may be observed. To avoid double-counting:

* The client side records SEND/REPLY/ERROR/PULSE, which are its own blocking times.
* The server side records only `REPLYLEN`, the exact reply byte count, just before `MsgReply`. It records full records only when the client is *not* observed, using the `observed_pids` list in the fault table. Pulses are deduplicated the same way via `ConnectClientInfo`.
* A client REPLY is held for up to 3 drain periods while waiting for the matching REPLYLEN. After that it is released using the client buffer size.

Correlation ids are `((ring_idx + 1) << 32) | local`, which stay below 2^53 so JSON consumers see exact values. Sequence numbers come from the single checker seq space (`keel_checker_reserve_seq`).

### Faults

`RUN` arms faults from the scenario into `/keel_faults`: kind, match (any/msg type/pulse code), activation time, `remaining` count, and corruption field/offset/type. Every shim and the replay engine evaluate the same `keel_faults_plan()`:

* `delay`: SEND is stamped first, then the caller sleeps, so the latency counts the delay.
* `drop`: the send is not delivered. It returns `-1/ETIMEDOUT`.
* `duplicate`: the message is sent twice.
* `corrupt`: little-endian write into a private copy of the payload.

Claims are atomic decrements of `remaining`. Every application emits a FAULT record, which the agent turns into a `fault` event (PROTOCOL.md section 5).

## Threads and priorities

| Thread | Policy / priority | Notes |
|---|---|---|
| agent main / net / outq writer | inherited (start with `on -p`), default 10 | Network work is never time-critical. |
| registry server | SCHED_FIFO `-P` (default 50) | Runs briefly at each component start. |
| drain | SCHED_FIFO `-P` (default 50) | 1 ms period. Must outrank every observed component, or observations lag (they are never lost, only late). |
| stub servers | per-message priority inheritance | They behave like the real server would. |
| replay | SCHED_FIFO `-R` (default 20), or per-send `prio=` | |
| tracelogger | its own default | Writes into `-t` (default `/tmp/keel`). |
| demo `radar` | 35 | 100 Hz tick pulses, 50 Hz frames. |
| demo `fusion` control | 20 (`-p`) | The priority-inversion victim. |
| demo `brake_ctrl` | inherits the client priority | 3 ms of CPU work per request (`-w`). |
| demo `cpu_hog` | SCHED_FIFO 30 (`-p`), one thread per CPU | 8 ms bursts every 500 ms (`-b`, `-i`). |

## Build

Requires QNX SDP 8.0 (`source ~/qnx800/qnxsdp-env.sh`, or `qnxsdp-env.bat` on Windows).

```
cd target
make                       # build/x86_64/ and build/aarch64le/
make build-aarch64le       # one architecture
make install TARGET=root@192.168.7.2:/tmp/keel INSTALL_ARCH=aarch64le
make host-test             # engine/host_test.ps1 (host engine tests)
make syntax-check          # zig-based host compile against compat/ (no SDP needed)
make clean
```

Products per architecture are `keel-agent`, `libkeel-shim.so`, `libkeel-probe.a`, `radar`, `fusion`, `brake_ctrl` and `cpu_hog`. The agent looks for the shim and the demos next to its own executable (`-d` overrides this).

Without SDP, you can still run the host checks:

```
powershell -ExecutionPolicy Bypass -File target\syntax_check.ps1          # every target source (+ probe mode)
powershell -ExecutionPolicy Bypass -File target\agent\tests\run_tests.ps1 # ring/fault/KST/kidx/JSON unit tests
```

## Run

### QEMU x86_64

1. Build the image with `mkqnximage --type=qemu --arch=x86_64 --ssh-ident=none --ip=10.0.2.15` (the SDP 8.0 quick-start). Boot it and forward port 7878: `-netdev user,id=n0,hostfwd=tcp::7878-:7878,hostfwd=tcp::2222-:22`.
2. Install: `make build-x86_64 install TARGET=root@localhost:/tmp/keel INSTALL_ARCH=x86_64`. For the forwarded port, add `SSH="ssh -p 2222" SCP="scp -P 2222"`.
3. On the target: `/tmp/keel/keel-agent -v`.
4. From the host, point the keel CLI at `localhost:7878`.

### Raspberry Pi 5 (aarch64le)

1. Flash the QNX SDP 8.0 RPi5 BSP image and give it an address on your LAN.
2. Run `make build-aarch64le install TARGET=root@<pi-ip>:/tmp/keel INSTALL_ARCH=aarch64le`.
3. On the Pi: `/tmp/keel/keel-agent -v`. Connect the host to `<pi-ip>:7878`.

### Agent options

```
keel-agent [-p port=7878] [-P drain_prio=50] [-R replay_prio=20]
           [-d bin_dir=<exe dir>] [-t trace_dir=/tmp/keel] [-T] [-v]
```

On startup the agent creates `/dev/shmem/keel_faults` (mode 0666, so components running as other users can read it). It also removes stale `/dev/shmem/keel_ring_*` files from a crashed earlier agent. `SIGINT`/`SIGTERM` stop any run cleanly: children get SIGTERM, then SIGKILL after a 1 s grace period, followed by a final drain and `run_end`.

### Demo story

`radar` sends frames to `fusion`. Fusion's control thread (prio 20) sends `BRAKE_REQ` to `brake_ctrl`, which has 3 ms of real CPU work per request. `cpu_hog` (prio 30) periodically preempts it, and the brake request then misses its latency budget. That is priority inversion against the contract's deadline. `fusion --clamp-bug` skips the distance clamp below 4 m, so the payload range rule fires. `fusion --skip-init` violates the protocol state machine.

The inversion is probabilistic: with the default `-i 500` a miss is likely but not guaranteed in a short run. For a reliable live demo, use `cpu_hog -i 100` or run for 10 s or more.

## Required abilities

Run the agent as root on a dev target. To run it as a non-root user, grant at least these abilities:

* `PROCMGR_AID_PATHSPACE`: `name_attach("keel/agent")` and stubbed service names.
* `PROCMGR_AID_PRIORITY`: SCHED_FIFO drain/replay priorities and per-component priorities via `posix_spawn`.
* `PROCMGR_AID_TRACE`: tracelogger and `TraceEvent` markers (`-T` / scenario `trace on`).
* `PROCMGR_AID_PUBLIC_CHANNEL`: public channels for the registry and stubs.
* `PROCMGR_AID_SPAWN_SETUID`/`SETGID`: only if components must run as other users.
* Write access to `/dev/shmem` (fault table and rings) and to the trace directory.

The agent warns at startup when it is not root.

## Statically linked components (probe path)

`LD_PRELOAD` cannot interpose a static binary. For those, use the probe:

```
qcc -Vgcc_ntoaarch64le -static -include keel_probe.h -I target/shim -I target/common \
    -I target/engine/include my_comp.c build/aarch64le/libkeel-probe.a -o my_comp
```

`keel_probe.h` maps `MsgSend(...)` and the other wrapped calls to `keel_probe_MsgSend(...)` and so on using function-like macros. `libkeel-probe.a` is `keel_shim.c` built with `-DKEEL_PROBE_STATIC`, which calls the real functions directly instead of using `dlsym(RTLD_NEXT)`. Registration, rings and faults are identical to the shim, and it stays inactive unless the agent launches the binary. The host syntax check compiles all demos with the probe header force-included.

## Limitations

* **Headers are unverified.** Every QNX prototype was written from the SDP 8.0 documentation without an SDP install. The `compat/` stubs only prove the code is self-consistent. The first real `make` may need small signature fixes.
* **The Makefile is untested.** There is no GNU make on the dev machine. `syntax_check.ps1` covers the same sources.
* **Tracelogger flags come from memory.** They are `-w -n 0 -s <size> -f <file>`, and SIGINT stops it. If they are wrong, the trace fails cleanly: the agent emits an error event and the run continues.
* Payload capture is limited to 512 bytes per message (`size` still reports the true length). Longer messages are marked truncated.
* When the server side is not observed, the reply size is the client's receive buffer size, not the bytes actually replied.
* Only calls made through the wrapped symbols are seen. Direct kernel calls (`MsgSend_r` via inline asm), `resmgr`/`dispatch` framework internals and `io_*` messages are not recorded: `_IO_*` types are skipped deliberately. `MsgDeliverEvent`, `MsgRead`/`MsgWrite` and `MsgKeyData` are not interposed.
* `fork()` children go pass-through (`pthread_atfork`). Only processes launched by the agent are observed.
* One host session at a time. A second connection takes over an idle session but is refused (`busy`) during a run. If the host disconnects mid-run, the run stops.
* Ring overflow under extreme rates loses records. Losses are counted and reported (`records_lost`, warning events), but they can hide violations.
