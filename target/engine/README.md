# libtrace-engine

The portable contract engine behind Trace. It parses compiled contracts (KCT v1), turns raw
message-passing observations into evidence events, and decides, deterministically, which of
them violate a contract. The same C99 sources run inside `trace-agent` on QNX 8.0 and in the
host unit tests.

- **Public API:** [`include/trc_engine.h`](include/trc_engine.h) (frozen, v1)
- **Formats:** [`docs/PROTOCOL.md`](../../docs/PROTOCOL.md) sections 2 (KCT) and 5 (events)
- **Dependencies:** none. C99 and `<stdint.h> <stddef.h> <string.h> <stdio.h> <stdlib.h>
  <math.h> <limits.h> <ctype.h> <inttypes.h>`. No OS calls and no global state, so separate
  `trc_checker` instances are independent and can be used from different threads.

## Layout

| File | What it does |
|---|---|
| `src/kct_parse.c` | Strict, single-pass KCT v1 parser. It enforces every limit and reports precise `line N: reason` errors |
| `src/checker.c` | The checker. It covers all 16 violation rules, the pending-send table, tick-based timing and statistics |
| `src/decode.c` | Field types, little-endian decode/encode, number parsing, comparison and shortest round-trip formatting |
| `src/stub.c` | `trc_contracts_build_stub_reply`, the replies a stub server sends for a missing component |
| `src/json.c` | JSON Lines serialisation of events and `trc_json_escape` |
| `src/trc_internal.h` | Private data model shared by the translation units |
| `tests/*.c` | Dependency-free test harness and suites (parser, checker, stub, JSON) |
| `tests/kct_check.c` | `kct-check`, a CLI that validates a `.kct` bundle with the real parser |
| `tests/fuzz/fuzz_engine.c` | Seeded fuzz harness: mutated KCT, random observation streams, invariant checks |
| `host_test.ps1`, `host_test.sh` | Build and run everything on the host |

## Building and testing on the host

```powershell
powershell -ExecutionPolicy Bypass -File target\engine\host_test.ps1     # Windows
sh target/engine/host_test.sh                                            # Linux / macOS
make -C target host-test                                                 # same, via make
```

The script runs four steps:

1. A strict build (`zig cc -std=c99 -Wall -Wextra -Werror -pedantic -O2`) that runs the test suite.
2. A UBSan build (`-fsanitize=undefined`, non-recovering) that runs the suite again.
3. A build of `kct-check`, smoke-tested on `tests/data/*.kct`.
4. The fuzz harness, under UBSan, for 20000 iterations (about 15 s).

It exits non-zero on any warning, failed check or sanitizer report. Binaries go to
`<temp>/trc_engine_tests` (`-OutDir` / `OUT_DIR` to change, `-NoSanitize` / `NO_SANITIZE=1`
to skip the sanitizer, `-FuzzIterations` / `FUZZ_ITERATIONS` to change step 4, 0 to skip it).
On QNX the engine is compiled into `trace-agent` by `target/common.mk`.

### Fuzzing

`tests/fuzz/fuzz_engine.c` (`fuzz_engine [iterations] [seed]`) mutates valid bundles (byte
flips, dictionary tokens, CRLF, tabs, BOM, comments, long lines and tokens, line shuffles,
truncation) and parses them, then drives the accepted ones with random observations:
out-of-order, unpaired and reused-`corr` replies, overflow of the pending table, time that goes
backwards, gaps of minutes, timestamps near `UINT64_MAX`, NaN/inf floats, errno `INT32_MIN`,
and names that fill their arrays without a NUL. zig has no AddressSanitizer on Windows, so
every buffer the engine reads (KCT text, payloads, the stub reply buffer) ends exactly at a
no-access guard page, and an overrun crashes the run. Per event it checks seq continuity, closed
rule set and severities, evidence that cites earlier non-reserved base events, tick violations
not stamped before what they cite, NUL-terminated strings, valid UTF-8 JSON with the documented
truncation contract, and statistics. A failure prints the seed, iteration and input. Runs of
300000 iterations (seeds 0x6b65656c, 7 and 8) are clean. The simulator side is fuzzed against
this engine by `host/tests/test_sim_engine_parity.py` (random observation streams) and
`host/tests/test_sim_kct_parity.py` (10000 mutated bundles: same verdict, same error text).

### kct-check

```
kct-check [-v] <bundle.kct | ->
```

Prints one line per service; `-v` also lists every message, field constraint, stub, pulse and
transition as the engine understood them. Exit status: 0 valid, 1 rejected (the engine's
`line N: reason` on stderr), 2 usage/I/O error. Use it to prove that what the host compiler
emits is accepted by the exact code that runs on the target.

## KCT parsing

- The `kct 1` header must come first. Every directive except `kct` must be inside
  `service … end`, and `end` closes the service.
- Lines end at `\n`, and one trailing `\r` is dropped, so CRLF files from Windows hosts parse.
  A UTF-8 byte order mark at the very start is skipped. Tokens are separated by spaces and tabs
  only. Other control characters, NUL bytes, lines over 4095 bytes and more than 32 tokens on a
  line are errors.
- `field` and `stub` lines must follow the `msg`/`rmsg` they belong to. `reply X` and `trans`
  references are resolved at `end`, so the order of `msg` and `rmsg` lines does not matter.
- Message, reply and pulse ids are `[A-Za-z0-9_]+`. Field and state names are C identifiers.
  Names can be up to 63 characters and service names up to 127.
- Limits per bundle and service, all enforced with a clear error: 32 services, 64
  messages+replies, 32 fields, 16 pulses, 32 states, 128 transitions, and 32 values in one
  `oneof`.
- Numbers are decimal, `0x` hex or decimal floats. `inf`, `nan` and hex floats are rejected.
  Integers keep their full 64-bit value in either signedness.
- The parser rejects:
  - duplicate ids, types, fields, stubs, pulse codes and transitions
  - fields that extend past `size max` or overlap another field
  - `size min` < 2, or `min > max`
  - `range lo > hi`
  - stub values that do not fit the field
  - `$req.<f>` where no request answered by that reply has field `f`
  - `within_us` without `reply`
  - `jitter_us` without `period_us`
  - transitions on unknown messages or on replies
  - transitions without `state initial`

## Checker semantics

Each observation produces one base event, followed by zero or more violations:

- a SEND produces `msg`
- a REPLY or ERROR produces `reply`, because a failed MsgSend still ends the round trip
- a PULSE produces `pulse`

Every violation lists in `evidence` the seqs that prove it, and carries the exchange's `corr`.
Observations for services that have no contract are emitted with `msg_id "?"` and are not
checked.

| Rule | When | Evidence |
|---|---|---|
| `unknown_type` | Request type not declared, a reply type sent as a request, a request shorter than 2 bytes, or an undeclared pulse code ≥ 0 | msg/pulse |
| `size` | Request size outside `size min max` | msg |
| `field.eq/range/oneof/monotonic` | Field constraints, checked in that order, only for fields that fit in the payload. `f32` compares at single precision, so `9.81f` passes `range 0 9.81`. NaN fails `range` and `monotonic`. Monotonic is strictly increasing per service, message and field | msg (monotonic: previous msg, msg) |
| `prio.min` | Sender priority known (≥ 0) and below `min_prio` | msg |
| `protocol.order` | A message used in some transition has none from the current state. The state does not change. Messages no transition mentions are legal in every state | the msg that caused the last transition, msg |
| `reply.type` | Reply shorter than 2 bytes, or with a type other than the request's declared reply | msg, reply |
| `reply.size` | Declared reply outside its size bounds | msg, reply |
| `reply.field` | Any field constraint failing on the reply | msg, reply |
| `timing.reply_within` | `latency_ns > within_us × 1000`, measured from MsgSend start to reply received | msg, reply |
| `timing.no_reply` | Raised by `trc_checker_tick` once the request has gone unanswered for `within_us + max(within_us, 100 ms)`. The violation is timestamped at that moment | msg |
| `transport.error` | MsgSend failed: an ERROR observation or a negative status. The text includes the QNX errno name, for example `ETIMEDOUT (errno 260)` | msg (if seen), reply |
| `pulse.period` (warning) | Interval between consecutive pulses outside `period ± jitter` | previous pulse, pulse, `pulse.missing` (if any) |
| `pulse.missing` | Raised by `trc_checker_tick` once per gap, when a periodic pulse that has been seen is not seen within `period + jitter`. Timestamped when it became overdue | last pulse |

Further details:

- **No double reporting for late replies.** The grace period on `timing.no_reply` means a merely late reply is reported once, as
  `timing.reply_within`, with its measured latency. A reply that arrives after `no_reply` was
  raised is still recorded, with its latency and in `max_latency`, but it is not reported again.
- **Unpaired replies.** A reply without an observed request is decoded and identified by its type, but it is not checked:
  there is no request to hold it to.
- **Reply direction.** A reply's `src` is the server, with `tid` and `prio` set to -1, and its `dst` is the client.
- **Pending sends.** Outstanding sends live in a fixed 2048-slot open-addressing hash table holding at most 1024 live
  entries. It uses backward-shift deletion and never calls malloc after `trc_checker_new`. When 1024 sends are
  outstanding, which means replies are being lost, the oldest is evicted. A later reply to it is
  then unpaired.
- **Message text.** Messages are written for engineers, for example `BRAKE_ACK arrived 7.21 ms after BRAKE_REQ; contract
  allows 5.00 ms`. Durations print as `x.xx ms`, or as `x.xx us` below 10 µs. Values print as the shortest
  text that round-trips, at f32 precision for f32 fields.
- **Untrusted timestamps.** Deadlines saturate at `UINT64_MAX` instead of wrapping, and latencies and
  pulse intervals clamp to `INT64_MAX`. A corrupt or far-future `t_ns` can never make
  `timing.no_reply` fire early, or produce a negative latency. Time that goes backwards gives a
  latency or interval of 0.
- **Simulator parity.** These semantics are mirrored by the host simulator (`host/trace_qnx/sim/checker.py`). The host
  test `test_sim_engine_parity.py` compiles this engine and compares every event byte for byte.

## Stub replies

`trc_contracts_build_stub_reply` lays out the request's declared `rmsg` in three passes, each
overriding the one before:

1. Zero bytes, with the reply type at the service's `type_at` offset (0 by default).
2. A contract-valid default for each constrained field: the `eq` value, otherwise the first
   `oneof` value, otherwise the range's lower bound when 0 is out of range.
3. Each `stub` line: a constant, or `$req.<field>` copied from the request, with saturating
   numeric conversion if the types differ.

The reply is `size min` bytes long, grown to cover every stubbed field. The return value is the
length, 0 if the request has no reply, or -1 if the request is unknown or `reply_cap` is too small.

## JSON

`trc_event_to_json` writes one line in the exact key order of PROTOCOL.md section 5, with
`"simulated":false`.

- **Strings.** Escaped per RFC 8259, with control characters as `\u00XX`. Invalid UTF-8 becomes `�`.
- **Numbers.** Floats use the shortest `%.17g`-safe text that round-trips, independent of `LC_NUMERIC`. NaN and ±inf are written as `null`.
- **Buffer size.** Like `snprintf`, it returns the length it needs. On truncation the buffer holds a NUL-terminated prefix.
