# Trace — Formats and Protocols (v1, normative)

Every component MUST implement these exactly. When in doubt, this file wins; if something is
missing, choose the simplest compatible behaviour and document it in your module README.

---------------------------------------------------------------------------------------------------
## 1. Contract YAML (host, human-authored) — `examples/**/contracts/*.yaml`

```yaml
contract: brake_ctrl            # unique id, [a-z0-9_]+
version: 1
service: trace_demo/brake_ctrl   # name passed to name_attach()/name_open()
description: Brake controller command interface
type_offset: 0                  # optional, default 0: where the message type is (0..62)
messages:
  - id: BRAKE_INIT              # [A-Z0-9_]+
    type: 0x2000                # u16 at type_offset (little-endian)
    size: 4                     # exact size, or {min: 4, max: 64}
    reply: BRAKE_ACK            # id of a reply message, or omit / null for no reply
    reply_within_us: 5000       # optional deadline from MsgSend start to reply received
    fields:
      - {name: version, offset: 2, type: u16, eq: 1}
  - id: BRAKE_REQ
    type: 0x2001
    size: 16
    reply: BRAKE_ACK
    reply_within_us: 5000
    min_sender_priority: 15     # optional
    fields:
      - {name: seq,        offset: 4,  type: u32, monotonic: true}
      - {name: decel_mps2, offset: 8,  type: f32, range: [0.0, 9.81]}
      - {name: deadline_us, offset: 12, type: u32}
replies:
  - id: BRAKE_ACK
    type: 0x2081
    size: 8
    fields:
      - {name: status, offset: 2, type: u16, oneof: [0, 1]}
      - {name: seq,    offset: 4, type: u32}
    stub: {status: 0, seq: "$request.seq"}   # values a stub server puts in its reply
pulses:
  - {id: SENSOR_TICK, code: 1, period_us: 10000, jitter_us: 2000}
protocol:
  initial: idle
  transitions:
    - {from: idle,  on: BRAKE_INIT, to: armed}
    - {from: armed, on: BRAKE_REQ,  to: armed}
```

Field types: `u8 u16 u32 u64 i8 i16 i32 i64 f32 f64`. Constraints per field (all optional, combinable):
`eq`, `range: [lo, hi]` (inclusive), `oneof: [...]`, `monotonic: true` (strictly increasing across
messages of that id on that service). `stub:` values: a number, or `"$request.<field>"` to copy a field
from the request that is being answered (same name must exist in the request message).
If `protocol` is omitted, any order is legal.

`type_offset` is for messages that start with a header, such as a magic number and a version, before
their type. It applies to every message and reply of the service. A request and a reply may use the
same type number, because the direction tells them apart.

Host compiler diagnostics (errors fail compilation; warnings are reported):
- error: duplicate ids, a type used by two messages or by two replies, field overlapping the type, field outside message size, overlapping fields, unknown reply id,
  range lo>hi, stub refers to unknown field, transition on unknown message, type not u16.
- warning: type < 0x0200 with `type_offset: 0` (collides with QNX `_IO_*` message range), reply without reply_within_us,
  message never reachable in the protocol, pulse code outside `_PULSE_CODE_MINAVAIL..MAXAVAIL` (0..127).

---------------------------------------------------------------------------------------------------
## 2. KCT v1 — compiled contract text (host → target, parsed by libtrace-engine)

Line oriented, UTF-8/ASCII, tokens separated by one or more spaces/tabs, `#` starts a comment,
blank lines ignored. Numbers: decimal, `0x` hex, or floating point (`1.5`, `-2e3`). One file may
contain many services.

```
kct 1
service <service-name> <contract-id> [type_at <0..62>]
msg <ID> type <u16> size <min> <max> [reply <REPLY_ID>] [within_us <n>] [min_prio <n>]
rmsg <REPLY_ID> type <u16> size <min> <max>
field <MSG_OR_REPLY_ID> <name> <ftype> <offset> [eq <v>] [range <lo> <hi>] [oneof <v1,v2,...>] [monotonic]
stub <REPLY_ID> <field-name> <number | $req.<request-field>>
pulse <ID> code <n> [period_us <n> jitter_us <n>]
state initial <STATE>
trans <FROM> <MSG_ID> <TO>
end
```

`type_at` is the offset of the u16 message type, 0 when absent. `end` closes the current `service`. Lines between `service` and `end` belong to it. Limits (engine
MUST reject beyond these with a clear error): 32 services, 64 messages+replies per service, 32 fields
per message, 16 pulses per service, 32 states, 128 transitions, names ≤ 63 chars, service names ≤ 127.

Example (compiled from the YAML above):
```
kct 1
service trace_demo/brake_ctrl brake_ctrl
msg BRAKE_INIT type 0x2000 size 4 4 reply BRAKE_ACK within_us 5000
field BRAKE_INIT version u16 2 eq 1
msg BRAKE_REQ type 0x2001 size 16 16 reply BRAKE_ACK within_us 5000 min_prio 15
field BRAKE_REQ seq u32 4 monotonic
field BRAKE_REQ decel_mps2 f32 8 range 0 9.81
field BRAKE_REQ deadline_us u32 12
rmsg BRAKE_ACK type 0x2081 size 8 8
field BRAKE_ACK status u16 2 oneof 0,1
field BRAKE_ACK seq u32 4
stub BRAKE_ACK status 0
stub BRAKE_ACK seq $req.seq
pulse SENSOR_TICK code 1 period_us 10000 jitter_us 2000
state initial idle
trans idle BRAKE_INIT armed
trans armed BRAKE_REQ armed
end
```

---------------------------------------------------------------------------------------------------
## 3. Scenario YAML (host) and KST v1 (compiled, host → target)

```yaml
scenario: priority_inversion_under_load
description: fusion at prio 10 with a prio-30 CPU hog; BRAKE_ACK must still meet 5 ms
contracts: [radar_fusion, brake_ctrl]       # contract ids to load
duration_ms: 5000
trace: true                                  # capture a kernel trace (.kev) with tracelogger
launch:
  - {component: brake_ctrl, path: /tmp/trace/brake_ctrl, args: [], priority: 20}
  - {component: fusion,     path: /tmp/trace/fusion, args: ["-p", "10"]}
  - {component: radar,      path: /tmp/trace/radar}
  - {component: cpu_hog,    path: /tmp/trace/cpu_hog, args: ["-p","30","-b","8","-i","500"], observe: false}
stubs: []                                    # service names the agent should serve itself
faults:
  - {at_ms: 2000, kind: delay_us, service: trace_demo/brake_ctrl, message: BRAKE_REQ, value: 7000, count: 1}
marks:
  - {at_ms: 1000, label: "load phase begins"}
sends: []                                    # replay inputs, see below
expect:
  - {no_violation: timing.reply_within, message: BRAKE_REQ}
  - {max_latency_us: 5000, message: BRAKE_REQ}
```

Fault kinds: `delay_us` (value = µs added before the call proceeds), `drop` (request never delivered;
client gets error ETIMEDOUT-like failure), `corrupt` (needs `field` and `value`: overwrite field in the
outgoing payload), `duplicate` (message sent twice). `count` = how many matching messages are affected
(default 1; 0 = all until end of run). Faults are applied in the **sender's** shim.

KST v1 (line oriented, same lexical rules as KCT):
```
kst 1
name <scenario-name>
duration_ms <n>
trace on|off
launch <component> <priority|-> <observe:1|0> <path> [args...]
stub <service-name>
fault <at_ms> <kind> <service> <MSG_ID|*> <value|-> <count> [<field>]
mark <at_ms> <label words...>
send <at_us> <service> <hexpayload>            # agent MsgSends this payload to service (replay)
expect no_violation <rule|*> <MSG_ID|*>
expect violation <rule> <MSG_ID|*>
expect max_latency_us <MSG_ID> <n>
end
```
`expect` lines are evaluated by the **host** after the run (the agent ignores them except to echo).
`send` lines are executed by the agent: it `name_open()`s the service and `MsgSend()`s the payload at
the given offset from run start, observing the round trip like any other client (comp = `trace-replay`).

---------------------------------------------------------------------------------------------------
## 4. Agent control protocol — TCP port 7878 (target listens)

Host → agent: ASCII command lines terminated by `\n`. Commands with a body give its byte length; the
body follows immediately after the newline.

```
HELLO trace/1
LOAD <nbytes>\n<KCT text>
SCENARIO <nbytes>\n<KST text>
RUN <run_id>                 # run_id: [A-Za-z0-9_-]{1,40}
STOP
STATUS
FETCH_TRACE <run_id>         # agent replies {"kind":"trace_blob","run_id":..,"nbytes":N}\n then N raw bytes of the .kev
BYE
```

Agent → host: one JSON object per line (JSON Lines), UTF-8, no embedded newlines. Every command gets
exactly one `ack` (plus whatever events follow):
```json
{"kind":"ack","cmd":"LOAD","ok":true,"detail":"2 services"}
{"kind":"ack","cmd":"LOAD","ok":false,"error":"line 7: unknown field type 'u24'"}
```
`HELLO` ack detail contains `{"agent":"trace-agent","version":"0.1.0","os":"QNX","release":"8.0.0","arch":"x86_64","hostname":"..."}`
as an object under `"info"`.

`FETCH_TRACE` serves the most recent traced run. The agent deletes a run's `.kev` when the next traced run
starts, because the trace directory may be RAM.

Run lifecycle: `LOAD` → `SCENARIO` → `RUN` → events stream → agent sends `run_end` automatically after
`duration_ms` (or on `STOP`). Only one run at a time.

---------------------------------------------------------------------------------------------------
## 5. Evidence events (JSON Lines from agent or simulator)

Common fields on every event:
```
seq        integer, strictly increasing within a run, starting at 1
t_ns       integer, nanoseconds since run start (CLOCK_MONOTONIC)
kind       see below
run_id     string
simulated  boolean (true only from the simulator)
```

Kinds and their extra fields:

| kind | extra fields |
|---|---|
| `run_start` | `scenario`, `target` (HELLO info object), `contracts` [ids] |
| `component` | `comp`, `pid`, `state`: `spawned`/`exited`/`stubbed`, `priority`?, `exit_status`?, `signal`? (terminating signal, exited only) |
| `msg` | `service`, `msg_id` (or `"?"`), `type`, `size`, `src` {comp,pid,tid,prio}, `dst` {comp,pid}, `payload_hex` (≤ 256 bytes), `decoded` {field: value} , `corr` (integer pairing msg↔reply) |
| `reply` | `service`, `msg_id` (reply id), `type`, `size`, `corr`, `latency_ns` (integer, or `null` when the request was not observed), `status` (MsgReply status / errno), `payload_hex`, `decoded`, `src`, `dst`. A reply travels server to client: `src` is the server (`tid`/`prio` = -1), `dst` is the client of the paired `msg` |
| `pulse` | `service`, `pulse_id`, `code`, `value`, `src`, `interval_ns`? |
| `violation` | `rule`, `severity` (`error`/`warning`), `service`, `msg_id`, `field`?, `expected` (string), `observed` (string), `message` (one human sentence), `evidence` [seq,...] (events that prove it), `corr`? (present when non-zero) |
| `fault` | `fault_kind`, `service`, `msg_id`, `value` (integral values are JSON integers), `corr`?, `field`? |
| `stub_reply` | `service`, `msg_id`, `corr`, `payload_hex` |
| `mark` | `label` |
| `trace` | `state`: `started`/`stopped`, `path`, `nbytes`? |
| `log` | `level`, `text` |
| `run_end` | `reason` (`duration`/`stopped`/`error`), `stats` {msgs,replies,pulses,violations,violations_error,violations_warning,max_latency_ns:{msg_id:n},records_lost} (keys in this order; the simulator reports records_lost 0) |

Violation rule ids (closed set): `size`, `unknown_type`, `field.eq`, `field.range`, `field.oneof`,
`field.monotonic`, `reply.type`, `reply.size`, `reply.field`, `timing.reply_within`, `timing.no_reply`,
`pulse.period`, `pulse.missing`, `protocol.order`, `prio.min`, `transport.error`.

---------------------------------------------------------------------------------------------------
## 6. Host HTTP API — `trace serve` on 127.0.0.1:8787 (JSON unless noted)

```
GET  /api/status                         {version, ai_enabled, ai_model, workspace, targets:[...]}
GET  /api/contracts                      [{id, service, path, messages:n, diagnostics:[...]}]
GET  /api/contracts/{id}                 {id, yaml, kct, model:{...parsed...}, diagnostics}
POST /api/contracts/compile              body {yaml} → {ok, kct, model, diagnostics:[{level,line,message}]}
PUT  /api/contracts/{id}                 body {yaml} → saves file, returns compile result
GET  /api/scenarios                      [{name, path, description, is_regression}]
GET  /api/scenarios/{name}               {name, yaml, kst}
GET  /api/targets                        [{id:"sim", label:"Simulator", simulated:true}, {id:"10.0.2.15:7878", ...}]
POST /api/runs                           body {scenario, target} → {run_id}
GET  /api/runs                           [{run_id, scenario, target, started_at, verdict, violations, simulated}]
GET  /api/runs/{id}                      {run, events:[...], verdict:{passed, expectations:[{text, passed, detail, evidence:[seq]}]}}
GET  /api/runs/{id}/stream               text/event-stream; each SSE `data:` is one event JSON; final `event: end`
POST /api/runs/{id}/stop                 {ok}
POST /api/runs/{id}/regression           body {name?} → {name, path, yaml}
GET  /api/runs/{id}/report               text/html standalone evidence report
GET  /api/runs/{id}/trace                application/octet-stream .kev (if captured)
GET  /api/runs/{id}/why                  causes of the late replies, grouped, from the kernel trace
GET  /api/runs/{id}/why/{seq}            cause of one late reply (`seq` of a timing.reply_within violation)
POST /api/tunes                          body {scenario, target, vary?:"component[:flag]", repeat?, lo?, hi?} → {tune_id}
GET  /api/tunes                          stored priority maps, newest first
GET  /api/tunes/{id}                     the map: points with their runs, the safe range, what breaks on each side
POST /api/tunes/{id}/stop                {ok}; the finished part is kept
POST /api/tunes/{id}/save                saves the recommended priority as a regression scenario
POST /api/fixes                          body {scenario, target, experiments?, repeat?} → {fix_id}; 503 when AI is off
GET  /api/fixes                          stored AI fixes, newest first
GET  /api/fixes/{id}                     baseline, experiments with predictions and runs, outcome
POST /api/fixes/{id}/stop                {ok}
POST /api/fixes/{id}/save                saves a change that held as a regression scenario
POST /api/ai/explain                     body {run_id, violation_seq} → {model, summary, hypotheses:[{text, confidence:"high|medium|low", evidence:[seq]}], next_steps:[...], disclaimer}
POST /api/ai/draft-contract              body {requirements, header?} → {model, yaml, notes:[...], diagnostics}
```
Errors: HTTP 4xx/5xx with `{"error": "..."}`. Static Studio files served from `/` (SPA fallback to index.html).

Workspace: the directory given by `--workspace` (default: current dir). Contracts are discovered at
`<ws>/contracts/*.yaml` and `<ws>/**/contracts/*.yaml`; scenarios at `<ws>/**/scenarios/*.yaml`;
regressions saved to `<ws>/regressions/<name>.yaml`; database at `<ws>/.trace/trace.db`; traces at
`<ws>/.trace/traces/<run_id>.kev`.

---------------------------------------------------------------------------------------------------
## 7. Verdict rules (host)

A run passes iff: every `expect` line holds, AND (if the scenario has no `expect` lines) there are zero
`error`-severity violations. `expect no_violation <rule> <msg>` fails if any violation matches (`*`
wildcards). `expect violation` fails if none matches. `expect max_latency_us <msg> <n>` fails if any
reply to `<msg>` has `latency_ns > n*1000`. Each expectation result carries the evidence `seq`s that
decided it.

Absence of evidence is never a pass. A run also fails when:
- an expectation names a message that was never observed (`*`: nothing at all was observed), or a
  deadline expectation (`timing.reply_within`, `max_latency_us`) saw no reply;
- a request under a deadline expectation got no reply at all (`timing.no_reply`), unless the scenario
  expects that violation;
- the run did not complete (`run_end` missing, or its reason is not `duration`);
- a launched component exited with a non-zero status or a signal before `duration_ms`;
- `run_end.stats.records_lost` is not zero.
