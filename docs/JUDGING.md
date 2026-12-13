# Judging guide: verify Trace's claims in 5 minutes

Each claim below points to the file, function and test that back it. Line numbers are those at
submission time; function names are the stable reference.

## Minute 0–2: see it work (no QNX and no API key needed)

```sh
pip install -e host                                   # Python 3.10+, PyYAML only
trace demo                                            # Studio on 46 real QNX 8.0 runs, opened on an AI fix that failed first
```

Click any run on that page to see **Why it was late**, then open **Tune** for the priority map. To run scenarios yourself on the simulator:

```sh
cd examples/brake-by-wire
trace run priority_inversion --target sim              # exit 1: timing.reply_within + prio.min, with evidence seqs
trace run priority_fixed --target sim                  # exit 0: same load, fusion at priority 32
TRACE_SIM_SPEED=10 trace tune priority_inversion --target sim   # 50 s: safe range 31 to 34
trace serve --open                                     # Studio; SIMULATED banner on every simulated run
```

In PowerShell, set the speed first: `$env:TRACE_SIM_SPEED = "10"`.

The headline results come from QNX, and you can read them without installing anything:

- **The cause:** [`evidence/qnx-why-2026-12-12.txt`](evidence/qnx-why-2026-12-12.txt). Trace reads the kernel trace and names the
  thread that made each reply late. In one run that was `io-sock`'s `pf purge`, a QNX network thread that is not part of our demo.
- **The AI loop:** [`evidence/qnx-fix-2026-12-13.txt`](evidence/qnx-fix-2026-12-13.txt). A model proposes, the QNX kernel tests, the contracts
  decide. In one case its first idea failed and its second one held; in another it said, correctly, that priorities were not the problem.
- **The safe range:** [`evidence/qnx-tune-2026-12-12.txt`](evidence/qnx-tune-2026-12-12.txt). 36 runs find the only range of priorities that
  meets every deadline, and show that our own contract asked for too little.

- **Code we did not write:** [`evidence/qnx-robot-arm-2026-12-12.txt`](evidence/qnx-robot-arm-2026-12-12.txt). We ran Trace on an open-source QNX robot
  arm controller, unmodified, with a contract an OpenAI model drafted from its C header. The controller's log says 0.19 ms; its client waits
  22 ms. Trace names what it waited for. [How to repeat it](../examples/robot-arm/README.md).

Use `python -m trace_qnx` if `trace` is not on `PATH`. `TRACE_SIM_SPEED=10` runs ten times faster.

## Minute 2–3: run the tests

```sh
cd host && python -m pytest -q                        # 438 passed
sh target/engine/host_test.sh                         # needs zig: strict -Werror, UBSan, kct-check
sh .github/scripts/target_checks.sh                   # needs zig: QNX sources vs stubs (-Werror) + agent tests
```

The same steps run in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml), plus a CLI smoke
test that asserts `priority_inversion` fails and `priority_fixed` passes.

## Optional: the same story on a real QNX 8.0 kernel

Needs QNX SDP 8.0 from the QNX Software Center (free non-commercial license) in
`C:\Users\<you>\qnx800`, and QEMU (`winget install SoftwareFreedomConservancy.QEMU`). No admin
rights, no WSL, no SSH. Full steps: [QNX_SETUP.md, section 4](QNX_SETUP.md#4-recommended-traces-boot-image-on-qemu-for-windows).

```powershell
powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1    # qcc + mkifs -> target\qemu\out\trace-x86_64.ifs
powershell -ExecutionPolicy Bypass -File target\qemu\run-qemu.ps1 -Headless
cd examples\brake-by-wire
trace doctor --target 127.0.0.1:7878                       # trace-agent 0.1.0 on QNX 8.0.0 x86pc
trace run priority_inversion --target 127.0.0.1:7878       # act 1: exit 1, timing.reply_within + prio.min on BRAKE_REQ
trace why latest                                           # names the thread that had the CPU during each late reply
trace run priority_overcorrected --target 127.0.0.1:7878   # act 2: exit 1, timing.reply_within on RADAR_FRAME only
trace run priority_fixed --target 127.0.0.1:7878           # act 3: exit 0
trace tune priority_inversion --target 127.0.0.1:7878      # about 3 minutes: the safe priority range
```

What we observed on 2026-12-12 (QEMU x86_64, 1 vCPU, instruction-counted time; timings are emulated):

| Scenario | Verdict | Evidence |
|---|---|---|
| `nominal` | PASS, 20/20 runs | Worst `BRAKE_ACK` 4.6 ms, limit 5 |
| `priority_inversion` | FAIL, 20/20 runs | 3 or 4 late `BRAKE_ACK`s per run, worst 11.1–14.2 ms; `prio.min` on 473–474 `BRAKE_REQ`s |
| `priority_overcorrected` | FAIL, 20/20 runs | 236 `RADAR_ACK`s over 2 ms per run; brake deadline met in every run |
| `priority_fixed` | PASS, 20/20 runs | Worst `BRAKE_ACK` 4.5 ms, limit 5 |
| `clamp_bug` | FAIL, 5/5 runs | 26 `field.range` (decel 12.5 outside [0, 9.81]) |
| `protocol_skip_init` | FAIL, 5/5 runs | 295 `protocol.order` |
| `stubbed_brake` | PASS, 5/5 runs | The agent's stub served `trace_demo/brake_ctrl` |
| `fault_injection` | PASS, 5/5 runs | The injected 7 ms delay was detected |

Traced scenarios also leave a real kernel trace in `.trace\traces\<run_id>.kev` (about 40 MB).
With the SDP environment loaded, `traceprinter -f <file> | findstr /c:"trace mark" /c:"trace violation"` shows Trace's marks
and violations as `USREVENT` strings on the kernel timeline.

## What is and is not verified

| Verified on the host, in CI | Verified on QNX 8.0 (QEMU x86_64), 2026-12-12 | Not verified yet |
|---|---|---|
| Contract/scenario compilers, C engine, simulator/engine parity, verdicts, store, client, runner, server, regressions, report, AI citation validation, Studio build | `qcc` build for x86_64 and aarch64le (0 errors, 0 warnings); SDP 8.0 `libc.so.6` exports every interposed symbol; boot image; `trace doctor`; every demo scenario with its expected verdict (table above); `.kev` capture with Trace markers; two unmodified programs from a third-party project; `trace why` on real kernel traces, with the same thread events as `traceprinter`; `trace tune` | Any run on a Raspberry Pi 5 (aarch64le is build-only); opening a `.kev` in the System Profiler GUI; hardware (non-emulated) latencies. See the [verification log](VERIFICATION.md) |

---

## 1. Technological Implementation

| Claim | Where to look | Proof |
|---|---|---|
| Unmodified binaries are observed through `LD_PRELOAD` | [`target/shim/trc_shim.c`](../target/shim/trc_shim.c): table of the 16 `MsgSend` variants (around line 176), `dlsym(RTLD_NEXT)` resolution; [`target/agent/spawn.c`](../target/agent/spawn.c) sets `LD_PRELOAD` and `TRACE_COMP` (around line 59) | `syntax_check.ps1` / `target_checks.sh syntax` compile the shim in both `LD_PRELOAD` and static-probe modes, and every demo with the probe header force-included |
| Lock-free shared-memory ring between shim and agent; never blocks the caller | [`target/common/trc_ring.h`](../target/common/trc_ring.h): `trc_ring_reserve`, `trc_ring_commit` (Vyukov bounded MPSC) | [`target/agent/tests/test_agent.c`](../target/agent/tests/test_agent.c): `test_ring_mpsc` runs concurrent producers and checks per-producer FIFO order and that delivered + dropped equals sent, with drops counted by the ring (6739 checks in the file) |
| Faults applied in the sender's shim, claimed atomically | `trc_faults_plan` in `trc_ring.h` (around line 317) | `test_agent.c::test_faults` (delay, corrupt, activation time, counts); simulator scenario `fault_injection` (`test_runs_e2e.py::test_sim_scenarios_tell_the_demo_story`) |
| Portable, deterministic C99 checker with 16 rules | [`target/engine/src/checker.c`](../target/engine/src/checker.c), API in [`trc_engine.h`](../target/engine/include/trc_engine.h) (`trc_checker_observe`, `trc_checker_tick`) | [`target/engine/tests/test_checker.c`](../target/engine/tests/test_checker.c): one test per rule (`chk_size` ... `chk_transport_error`), 817 checks under `-Werror` and UBSan |
| Strict contract parser on the target | [`target/engine/src/kct_parse.c`](../target/engine/src/kct_parse.c) | `tests/test_parse.c`; `kct-check` smoke test in `host_test.sh` rejects `bad_field_type.kct` with the exact line |
| Stub servers for missing components | [`target/agent/stub.c`](../target/agent/stub.c) `stub_main`; [`target/engine/src/stub.c`](../target/engine/src/stub.c) `trc_contracts_build_stub_reply` | `test_stub_json.c`; scenario `stubbed_brake` (passes on QNX 8.0) |
| Deterministic replay of recorded inputs | [`target/agent/replay.c`](../target/agent/replay.c) `replay_main`; offered by [`host/trace_qnx/regress.py`](../host/trace_qnx/regress.py) `_replay_candidates` | `test_regress_report.py::test_replay_inputs_are_offered_commented_out` |
| Kernel trace capture and markers | [`target/agent/trace.c`](../target/agent/trace.c) (`tracelogger -w -n 0 -s <s> -f <file>`, `TraceEvent` user string events); host fetch in [`host/trace_qnx/runner.py`](../host/trace_qnx/runner.py) `execute_run` | `test_client.py::test_fetch_trace_binary_body`; `test_runs_e2e.py::test_runner_stores_events_trace_and_verdict_from_a_real_agent_protocol`; on QNX 8.0, `traceprinter` shows the markers in the fetched `.kev` |
| Reads QNX kernel traces itself, with no SDP tools | [`host/trace_qnx/kev.py`](../host/trace_qnx/kev.py) `parse` | `test_why.py::test_reader_decodes_states_names_and_markers`, `test_reader_follows_the_clock_over_its_32_bit_wrap`, `test_reader_survives_a_cut_file`; 120,316 thread events identical to `traceprinter` on a real trace |
| Robust agent protocol client | [`host/trace_qnx/client.py`](../host/trace_qnx/client.py) | `test_client.py`: partial lines, byte-length bodies, events before ack, timeouts, dropped connections, cross-thread stop (18 tests) |
| Simulator holds the same rules as the engine | [`host/trace_qnx/sim/checker.py`](../host/trace_qnx/sim/checker.py) | [`test_sim_engine_parity.py`](../host/tests/test_sim_engine_parity.py): builds the C engine with zig and requires identical evidence for every rule; `test_event_shapes.py` |
| Normative formats | [`docs/PROTOCOL.md`](PROTOCOL.md) | `test_contracts.py::test_kct_rendering_is_exact` (golden KCT from PROTOCOL.md section 2) |

## 2. Design

| Claim | Where to look | Proof |
|---|---|---|
| A real QNX 8.0 target with no admin rights on Windows | [`target/qemu/trace-x86_64.build`](../target/qemu/trace-x86_64.build) (`mkifs`), [`build-image.ps1`](../target/qemu/build-image.ps1), [`run-qemu.ps1`](../target/qemu/run-qemu.ps1) | The section above; [Verification log](VERIFICATION.md) |
| Host/target split with a small, frozen boundary | [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) section 3; [`trc_engine.h`](../target/engine/include/trc_engine.h) | Same engine sources compiled into the agent ([`target/common.mk`](../target/common.mk)) and the host tests |
| Precise diagnostics with line numbers | [`host/trace_qnx/contracts/compiler.py`](../host/trace_qnx/contracts/compiler.py) `compile_yaml` (YAML is composed, not `safe_load`ed, to keep line numbers) | `test_contracts.py::test_errors_are_reported_on_the_right_line`, `test_every_problem_is_reported_in_one_pass`, `test_duplicate_yaml_keys_are_errors` |
| Live timeline, inspector, raw bytes | [`studio/src/viz/Timeline.tsx`](../studio/src/viz/Timeline.tsx), [`Inspector.tsx`](../studio/src/viz/Inspector.tsx), [`ByteLayout.tsx`](../studio/src/viz/ByteLayout.tsx), [`HexDump.tsx`](../studio/src/viz/HexDump.tsx), virtualised [`EventTable.tsx`](../studio/src/viz/EventTable.tsx) | `trace serve --open`, run `priority_inversion`, click a violation. UI without a server: `?mock=1` (canned data, labelled) |
| Simulated output can never pass as real | `"simulated": true` on every simulator event; Studio banner ([`studio/src/App.tsx`](../studio/src/App.tsx)); report watermark ([`host/trace_qnx/report/html.py`](../host/trace_qnx/report/html.py)) | `test_regress_report.py::test_report_marks_simulated_runs` |
| The cause is drawn, not just stated | [`studio/src/viz/WhyPanel.tsx`](../studio/src/viz/WhyPanel.tsx): CPU lanes around the late request. [`TuneMap.tsx`](../studio/src/viz/TuneMap.tsx): reply time against priority, with the safe range | Screenshots in the [README](../README.md) |
| Standalone, shareable evidence report | `render_html` in `report/html.py` | `test_report_structure_and_evidence_links`, `test_report_escapes_untrusted_text`, `test_verdict_store.py::test_report_is_standalone_html` |
| Anyone can inspect real QNX runs in one command | [`host/trace_qnx/demo.py`](../host/trace_qnx/demo.py): events, verdicts, kernel-trace answers, 2.6 MB | `test_demo.py`: every recorded run came from QNX, none is simulated |
| One-command install, no Node for users | Built Studio committed in `host/trace_qnx/server/static`, packaged via [`host/pyproject.toml`](../host/pyproject.toml) | Quickstart above |

## 3. Potential Impact

| Claim | Where to look | Proof |
|---|---|---|
| Finds a real, QNX-specific integration defect (priority inheritance under load) | [`scenarios/priority_inversion.yaml`](../examples/brake-by-wire/scenarios/priority_inversion.yaml), [`contracts/brake_ctrl.yaml`](../examples/brake-by-wire/contracts/brake_ctrl.yaml) (`min_sender_priority`, `reply_within_us`); demo components in [`target/demo/fusion.c`](../target/demo/fusion.c) (`-p`) and `cpu_hog.c` | FAIL in 20/20 runs on QNX 8.0 (table above); `test_runs_e2e.py::test_sim_scenarios_tell_the_demo_story` asserts the simulator outcomes |
| Names the thread that made a reply late | [`host/trace_qnx/why.py`](../host/trace_qnx/why.py) `explain`, `analyze` | `test_why.py::test_names_the_thread_that_took_the_cpu`, `test_names_a_system_thread_the_scenario_never_launched`, `test_slow_work_is_not_blamed_on_scheduling`; [two real runs](evidence/qnx-why-2026-12-12.txt) |
| Works on code we did not write | [`examples/robot-arm`](../examples/robot-arm/README.md): contracts and scenarios for `agarnung/qnx-robot-arm-control`, pinned to a commit | 25 runs on QNX of unmodified binaries ([evidence](evidence/qnx-robot-arm-2026-12-12.txt)); the fixes it forced in Trace are in the [log](VERIFICATION.md#code-we-did-not-write-a-robot-arm-controller) |
| Names what a blocked server waited for | `why.py` `_waits`, from the send events in the kernel trace | `test_why.py::test_names_the_server_that_a_blocked_server_waited_for`, `test_an_interrupted_send_is_not_paired_with_a_later_block`; `io-sock` in 596 of 602 late replies on the robot arm |
| Measures the priority that meets every contract | [`host/trace_qnx/tune.py`](../host/trace_qnx/tune.py) | `test_tune.py::test_sweep_finds_the_band_between_the_hog_and_the_radar`, `test_no_safe_priority_is_reported_as_such`; [36 runs on QNX](evidence/qnx-tune-2026-12-12.txt) |
| Reports its own cost | `why.py` counts `trace-agent` and `tracelogger` separately | `test_why.py::test_traces_own_load_is_reported_as_its_own` |
| Catches a wrong fix: contracts on every interface show that raising the client's priority moves the failure | [`scenarios/priority_overcorrected.yaml`](../examples/brake-by-wire/scenarios/priority_overcorrected.yaml) (fusion 40) vs [`priority_fixed.yaml`](../examples/brake-by-wire/scenarios/priority_fixed.yaml) (fusion 32); [`contracts/radar_fusion.yaml`](../examples/brake-by-wire/contracts/radar_fusion.yaml) (`reply_within_us: 2000`) | Found on the real QNX 8.0 kernel: FAIL on `RADAR_FRAME` in 20/20 runs, while 32 passes in 20/20 |
| Integration can start before every component exists | `stubs:` in [`scenarios/stubbed_brake.yaml`](../examples/brake-by-wire/scenarios/stubbed_brake.yaml) | same test |
| Every failure becomes a regression that fails until fixed | [`host/trace_qnx/regress.py`](../host/trace_qnx/regress.py) `make_regression`; sample output [`regressions/regress_priority_inversion_a3c9.yaml`](../examples/brake-by-wire/regressions/regress_priority_inversion_a3c9.yaml) | `test_regress_report.py::test_regression_round_trip`, `test_deliberately_provoked_violations_are_not_negated`, `test_runs_e2e.py::test_regression_of_a_failing_run_fails_again` |
| Complements QNX tools instead of replacing them | `.kev` with Trace markers for System Profiler / VS Code Toolkit ([`docs/QNX_SETUP.md`](QNX_SETUP.md#10-kernel-trace-and-system-profiler) section 10) | Real `.kev` captured on QNX 8.0 and decoded with `traceprinter`, markers present; not yet opened in the System Profiler GUI |
| Usable in CI | Exit codes 0 pass / 1 fail / 2 error ([`host/README.md`](../host/README.md)); `TRACE_TARGET` | CI smoke test in `ci.yml` relies on these exit codes |

## 4. Innovation & AI Creativity

| Claim | Where to look | Proof |
|---|---|---|
| Contracts as executable integration specs for QNX message passing, including priority | [`docs/PROTOCOL.md`](PROTOCOL.md) section 1; rule `prio.min` in `checker.c` | `test_checker.c::chk_prio_min` |
| AI proposals are tested on a real RTOS, and failures are fed back | [`host/trace_qnx/fix.py`](../host/trace_qnx/fix.py) `execute`, [`ai/propose.py`](../host/trace_qnx/ai/propose.py) | `test_fix.py::test_a_wrong_idea_is_measured_and_fed_back`; [15 of 15 completed attempts on QNX](evidence/qnx-fix-2026-12-13.txt) gave the outcome described there |
| The AI cannot pass by making the test easier, or by saying so | `fix.py` `adjustable`, `check_proposal`, `facts` | `test_fix.py::test_the_load_cannot_be_changed`, `test_an_experiment_changes_priorities_and_nothing_else`, `test_the_model_never_sees_names_or_comments_that_give_the_answer_away`, `test_the_model_saying_it_works_does_not_make_it_work` |
| The AI's predictions are scored | `fix.py` `score`; [`Fix.tsx`](../studio/src/views/Fix.tsx) shows them next to the measurement | same test as above |
| The tool corrects the contract | `contract_gap` in [`tune.py`](../host/trace_qnx/tune.py): compares the declared `min_sender_priority` with the measured one | `test_tune.py::test_conclusion_names_what_breaks_and_whose_priority_it_is`; on QNX, 15 declared and 31 measured |
| AI never decides a verdict | Verdict is [`host/trace_qnx/verdict.py`](../host/trace_qnx/verdict.py) `evaluate` only; AI output stored separately ([`host/trace_qnx/store.py`](../host/trace_qnx/store.py)) | `test_verdict_store.py` (verdict rules); `verdict.py` imports nothing from `trace_qnx.ai`; AI output lives in its own `ai_outputs` table |
| Every AI claim is tied to evidence, and citations are checked by code | [`host/trace_qnx/ai/evidence.py`](../host/trace_qnx/ai/evidence.py) `build_evidence_pack`, `validate_explanation` | `test_ai.py::test_validation_drops_unknown_citations_and_downgrades`, `test_pack_contains_violation_citations_and_partners`, `test_pack_window_is_bounded_and_same_service` |
| The AI reasons over measured scheduling, not over a guess | `_kernel_schedule` in [`ai/explain.py`](../host/trace_qnx/ai/explain.py) | `test_why.py::test_ai_gets_the_measured_schedule`; two live explanations named the true cause ([log](VERIFICATION.md)) |
| AI output is labelled as hypothesis everywhere | `Inspector.tsx` badge "AI hypothesis — not evidence"; report section in `report/html.py` `_ai` | `test_regress_report.py::test_report_ai_section_is_labelled_and_separate` |
| Contract drafting validated by the real compiler, with a repair loop | [`host/trace_qnx/ai/draft.py`](../host/trace_qnx/ai/draft.py) | `test_ai.py::test_draft_repair_loop_feeds_diagnostics_back`, `test_draft_gives_up_after_two_repairs` |
| A drafted contract works on a real system | [`ai_draft.yaml`](../examples/robot-arm/contracts/ai_draft.yaml): an unedited model draft from a third-party C header and one sentence | Compiled on the first attempt; on QNX it finds the same cause as the hand-written contract, 5 of 5 runs |
| Works fully without AI | `is_enabled()` in [`host/trace_qnx/ai/__init__.py`](../host/trace_qnx/ai/__init__.py) | `test_ai.py::test_disabled_without_key` |

Details of the AI design: [`host/trace_qnx/ai/README.md`](../host/trace_qnx/ai/README.md).
