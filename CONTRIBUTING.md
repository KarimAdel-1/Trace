# Contributing to Trace

Thanks for helping. Trace is small on purpose; these rules keep it trustworthy.

## Ground rules

- **Formats are normative.** [`docs/PROTOCOL.md`](docs/PROTOCOL.md) defines the contract YAML,
  KCT, KST, the agent protocol, evidence events and verdict rules. A change to any of them updates
  that file, the host, the engine and the simulator in the same pull request.
- **Verdicts stay deterministic.** Pass/fail comes from code with tests. AI output is never an
  input to a verdict and is always labelled as a hypothesis.
- **Simulated stays labelled.** Anything produced by the simulator or Studio's mock mode must be
  marked as such wherever it is shown.
- **No safety-certification claims** in code, docs or UI.
- **The engine is portable C99** (`target/engine`): no OS calls, no global state, only the headers
  listed in [`target/engine/README.md`](target/engine/README.md). `trc_engine.h` is frozen for v1.
- **`target/compat` is not QNX.** Never add it to a `qcc` include path.

## Before you open a pull request

Run what applies to your change (all of it runs in CI):

```sh
cd host && python -m pip install -e ".[test]" && python -m pytest -q
sh target/engine/host_test.sh                 # or target\engine\host_test.ps1 on Windows
sh .github/scripts/target_checks.sh           # or target\syntax_check.ps1 -Strict and
                                              #    target\agent\tests\run_tests.ps1 on Windows
cd studio && npm ci && npm run build          # rebuilds host/trace_qnx/server/static; commit the result
```

The C checks need [`zig`](https://ziglang.org) (`zig cc`); no QNX SDP is required for them. If you
have SDP 8.0, also run `make -C target` and say in the pull request which architectures you built
and whether you ran anything on a target (QEMU or hardware). Update the Target verification
table in the README only with results you observed.

- Add a test for every bug fix and every new rule or diagnostic.
- Keep the simulator and the C engine in agreement: `host/tests/test_sim_engine_parity.py` must
  pass with zig installed.
- Keep commits focused; describe *why* in the message.

## Licensing

Trace is licensed under the [Apache License 2.0](LICENSE). By submitting a contribution you agree
that it is licensed under the same terms (section 5 of the license). New source files carry
`SPDX-License-Identifier: Apache-2.0`. Do not put personal contact details in source files.
