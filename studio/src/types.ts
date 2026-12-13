/*
 * Trace protocol types, mirroring docs/PROTOCOL.md exactly.
 *  - Section 5: evidence events (JSON Lines from agent or simulator, relayed by the host over SSE)
 *  - Section 6: host HTTP API payloads
 *  - Section 1: the parsed contract model returned by the host compiler
 */

// ------------------------------------------------------------------ section 5: evidence events

export type EventKind =
  | 'run_start'
  | 'component'
  | 'msg'
  | 'reply'
  | 'pulse'
  | 'violation'
  | 'fault'
  | 'stub_reply'
  | 'mark'
  | 'trace'
  | 'log'
  | 'run_end';

export const EVENT_KINDS: readonly EventKind[] = [
  'run_start', 'component', 'msg', 'reply', 'pulse', 'violation',
  'fault', 'stub_reply', 'mark', 'trace', 'log', 'run_end',
];

/** Closed set of violation rule ids (PROTOCOL.md section 5). */
export type ViolationRule =
  | 'size' | 'unknown_type'
  | 'field.eq' | 'field.range' | 'field.oneof' | 'field.monotonic'
  | 'reply.type' | 'reply.size' | 'reply.field'
  | 'timing.reply_within' | 'timing.no_reply'
  | 'pulse.period' | 'pulse.missing'
  | 'protocol.order' | 'prio.min' | 'transport.error';

export const VIOLATION_RULES: readonly ViolationRule[] = [
  'size', 'unknown_type', 'field.eq', 'field.range', 'field.oneof', 'field.monotonic',
  'reply.type', 'reply.size', 'reply.field', 'timing.reply_within', 'timing.no_reply',
  'pulse.period', 'pulse.missing', 'protocol.order', 'prio.min', 'transport.error',
];

export type DecodedValue = number | string | boolean | null;
export type Decoded = Record<string, DecodedValue>;

/** Sender / receiver endpoint. Optional members may be absent on some producers. */
export interface Endpoint {
  comp?: string;
  pid?: number;
  tid?: number;
  prio?: number;
}

/** HELLO info object (PROTOCOL.md section 4). */
export interface TargetInfo {
  agent?: string;
  version?: string;
  os?: string;
  release?: string;
  arch?: string;
  hostname?: string;
  [key: string]: unknown;
}

interface EventBase {
  seq: number;
  t_ns: number;
  run_id: string;
  simulated?: boolean;
}

export interface RunStartEvent extends EventBase {
  kind: 'run_start';
  scenario: string;
  target: TargetInfo;
  contracts: string[];
}

export interface ComponentEvent extends EventBase {
  kind: 'component';
  comp: string;
  pid: number;
  state: 'spawned' | 'exited' | 'stubbed';
  exit_status?: number;
  /** terminating signal when the component was killed */
  signal?: number;
  priority?: number;
}

export interface MsgEvent extends EventBase {
  kind: 'msg';
  service: string;
  msg_id: string;
  type: number;
  size: number;
  src: Endpoint;
  dst: Endpoint;
  payload_hex: string;
  decoded: Decoded;
  corr: number;
}

export interface ReplyEvent extends EventBase {
  kind: 'reply';
  service: string;
  msg_id: string;
  type: number;
  size: number;
  corr: number;
  /** null when the request was not observed */
  latency_ns: number | null;
  status: number;
  payload_hex: string;
  decoded: Decoded;
  /** the reply travels server -> client: src is the replying server, dst the client */
  src: Endpoint;
  dst: Endpoint;
}

export interface PulseEvent extends EventBase {
  kind: 'pulse';
  service: string;
  pulse_id: string;
  code: number;
  value: number;
  src: Endpoint;
  interval_ns?: number;
}

export interface ViolationEvent extends EventBase {
  kind: 'violation';
  rule: ViolationRule | string;
  severity: 'error' | 'warning';
  service: string;
  msg_id: string;
  field?: string;
  expected: string;
  observed: string;
  message: string;
  evidence: number[];
  /** exchange the violation was raised on, when there is one */
  corr?: number;
}

export interface FaultEvent extends EventBase {
  kind: 'fault';
  fault_kind: 'delay_us' | 'drop' | 'corrupt' | 'duplicate' | string;
  service: string;
  msg_id: string;
  value: number | string | null;
  corr?: number;
  /** corrupt: the contract field that was overwritten */
  field?: string;
}

export interface StubReplyEvent extends EventBase {
  kind: 'stub_reply';
  service: string;
  msg_id: string;
  corr: number;
  payload_hex: string;
}

export interface MarkEvent extends EventBase {
  kind: 'mark';
  label: string;
}

export interface TraceEvent extends EventBase {
  kind: 'trace';
  state: 'started' | 'stopped';
  path: string;
  nbytes?: number;
}

export interface LogEvent extends EventBase {
  kind: 'log';
  level: string;
  text: string;
}

export interface RunStats {
  msgs: number;
  replies: number;
  pulses: number;
  violations: number;
  violations_error?: number;
  violations_warning?: number;
  max_latency_ns: Record<string, number>;
  /** records lost to shared-memory ring overflow on the target (always 0 on the simulator) */
  records_lost?: number;
}

export interface RunEndEvent extends EventBase {
  kind: 'run_end';
  reason: 'duration' | 'stopped' | 'error';
  stats: RunStats;
}

export type StreamEvent =
  | RunStartEvent | ComponentEvent | MsgEvent | ReplyEvent | PulseEvent | ViolationEvent
  | FaultEvent | StubReplyEvent | MarkEvent | TraceEvent | LogEvent | RunEndEvent;

// ------------------------------------------------------------------ section 1: contract model

export type FieldType = 'u8' | 'u16' | 'u32' | 'u64' | 'i8' | 'i16' | 'i32' | 'i64' | 'f32' | 'f64';

export const FIELD_TYPE_SIZE: Record<FieldType, number> = {
  u8: 1, i8: 1, u16: 2, i16: 2, u32: 4, i32: 4, f32: 4, u64: 8, i64: 8, f64: 8,
};

export interface ContractField {
  name: string;
  offset: number;
  type: FieldType;
  eq?: number | null;
  range?: [number, number] | null;
  oneof?: number[] | null;
  monotonic?: boolean | null;
}

export interface ContractMessage {
  id: string;
  type: number;
  size_min: number;
  size_max: number;
  reply?: string | null;
  reply_within_us?: number | null;
  min_sender_priority?: number | null;
  fields: ContractField[];
}

export interface ContractReply {
  id: string;
  type: number;
  size_min: number;
  size_max: number;
  fields: ContractField[];
  stub?: Record<string, number | string> | null;
}

export interface ContractPulse {
  id: string;
  code: number;
  period_us?: number | null;
  jitter_us?: number | null;
}

export interface ProtocolTransition {
  from: string;
  on: string;
  to: string;
}

export interface ContractProtocol {
  initial: string;
  transitions: ProtocolTransition[];
}

export interface ContractModel {
  id: string;
  version?: number | null;
  service: string;
  description?: string | null;
  messages: ContractMessage[];
  replies: ContractReply[];
  pulses: ContractPulse[];
  protocol?: ContractProtocol | null;
}

// ------------------------------------------------------------------ section 6: HTTP API

export interface Diagnostic {
  level: 'error' | 'warning';
  line: number | null;
  message: string;
}

export interface Target {
  id: string;
  label: string;
  simulated: boolean;
  connected?: boolean;
  info?: TargetInfo | null;
  [key: string]: unknown;
}

export interface Status {
  version: string;
  ai_enabled: boolean;
  ai_model: string | null;
  workspace: string;
  targets: Target[];
  /** set when the workspace holds recorded runs (trace demo): where they were recorded */
  recorded?: string | null;
}

export interface ContractSummary {
  id: string;
  service: string;
  path: string;
  messages: number;
  diagnostics: Diagnostic[];
}

export interface ContractDetail {
  id: string;
  yaml: string;
  kct: string;
  model: ContractModel | null;
  diagnostics: Diagnostic[];
}

export interface CompileResult {
  ok: boolean;
  kct: string;
  model: ContractModel | null;
  diagnostics: Diagnostic[];
}

export interface ScenarioSummary {
  name: string;
  path: string;
  description: string;
  is_regression: boolean;
  /** contract ids the scenario loads (host provides it; optional for older hosts) */
  contracts?: string[];
  duration_ms?: number | null;
  ok?: boolean;
  diagnostics?: Diagnostic[];
}

export interface ScenarioDetail {
  name: string;
  yaml: string;
  kst: string;
  path?: string;
  description?: string;
  is_regression?: boolean;
  ok?: boolean;
  diagnostics?: Diagnostic[];
  /** components the scenario launches, in launch order */
  components: string[];
}

// ------------------------------------------------------------------ tune (trace tune)

export interface TuneLatency { n: number; late: number; deadline_us: number; p50_us: number; p99_us: number; worst_us: number }
export interface TuneTrial {
  run_id: string;
  violations: { message: string; rule: string; count: number }[];
  latency: Record<string, TuneLatency>;
  error?: string;
}
/** safe: no run broke a contract. broken: every run did. mixed: some did. invalid: nothing measured. */
export type TunePointStatus = 'safe' | 'mixed' | 'broken' | 'invalid';
export interface TunePoint { value: number; status: TunePointStatus; trials: TuneTrial[] }
export interface TuneEdge {
  value: number;
  status: TunePointStatus;
  breaks: { message: string; rule: string; count: number }[];
  shared_with: string[];
  beyond: boolean;
}
export interface Tune {
  id: string;
  scenario: string;
  component: string;
  knob: string;
  current: number | null;
  target: string;
  simulated: boolean;
  lo: number;
  hi: number;
  repeat: number;
  started_at: string;
  finished_at: string | null;
  state: 'running' | 'done' | 'stopped' | 'failed';
  error: string | null;
  known: { priority: number; components: string[] }[];
  minimums: { message: string; min_sender_priority: number }[];
  points: TunePoint[];
  next: number | null;
  runs_done: number;
  band: { lo: number; hi: number; recommended: number } | null;
  below: TuneEdge | null;
  above: TuneEdge | null;
  contract_gap: { message: string; min_sender_priority: number }[];
}
export type TuneSummary = Pick<Tune, 'id' | 'scenario' | 'component' | 'target' | 'simulated' | 'state' | 'started_at' | 'band' | 'runs_done'>;

// ------------------------------------------------------------------ fix (trace fix)

export interface FixTrial extends TuneTrial { causes: WhyGroup[] }
export interface FixExperiment {
  changes: Record<string, number>;
  diagnosis: string;
  reason: string;
  /** null: not predicted, or not measured yet */
  predictions: { message: string; predicted: boolean | null; measured: boolean | null }[];
  trials: FixTrial[];
  status: 'running' | 'held' | 'broken';
}
export interface Fix {
  id: string;
  scenario: string;
  target: string;
  simulated: boolean;
  state: 'running' | 'done' | 'stopped' | 'failed';
  phase: 'baseline' | 'thinking' | 'testing' | 'finished';
  error: string | null;
  model: string | null;
  started_at: string;
  runs_done: number;
  original: Record<string, number | null>;
  baseline: FixTrial[];
  experiments: FixExperiment[];
  pending: FixExperiment | null;
  outcome: 'fixed' | 'nothing_to_fix' | 'no_priority_fix' | 'not_found' | null;
  answer: { changes?: Record<string, number>; diagnosis?: string; reason?: string; advice?: string } | null;
}
export type FixSummary = Pick<Fix, 'id' | 'scenario' | 'target' | 'simulated' | 'state' | 'started_at' | 'outcome' | 'runs_done' | 'model'>
  & { experiments: number };

// ------------------------------------------------------------------ why (kernel trace)

export interface WhyGroup {
  message: string; verdict: string; process: string | null; priority: number | null; count: number;
  example_seq: number; sentence: string; median_us: number | null;
}
export interface Why {
  violation_seq: number;
  message: string;
  client: string;
  server: string;
  trace_us: number;
  kernel_us: number;
  deadline_us: number | null;
  server_ran_us: number;
  ready_us: number;
  own_us: number;
  /** What the replying thread was blocked on, longest first. */
  waits: { state: string; process: string | null; us: number; count: number; what: string }[];
  verdict: 'preempted' | 'slow' | 'blocked';
  sentence: string;
  needs_priority: { component: string; above: number; process: string } | null;
  lanes: {
    from_us: number; to_us: number; end_us: number;
    threads: { process: string; thread: string; role: 'client' | 'server' | 'other';
      segments: { from_us: number; to_us: number; state: 'running' | 'ready' | 'blocked'; priority: number;
        what?: string }[] }[];   // what: only on 'blocked', e.g. "for a reply from io-sock"
  };
}

export interface TuneRequest { scenario: string; target: string; vary: string; repeat: number }

/** Row of GET /api/runs, normalised by the API client (see api.ts `normaliseRun`). */
export interface RunSummary {
  run_id: string;
  scenario: string;
  target: string;
  started_at: number | null;   // epoch milliseconds
  finished_at: number | null;  // epoch milliseconds
  /** true = passed, false = failed, null = still running / unknown */
  passed: boolean | null;
  violations: number;
  simulated: boolean;
  /** the host is executing this run right now; null when the server did not say */
  active: boolean | null;
}

/** The run is executing now (for servers that do not report `active`: has not finished). */
export function isRunActive(r: RunSummary): boolean {
  return r.active ?? (r.passed === null && r.finished_at === null);
}

/** The run never finished and is no longer executing (the host stopped or crashed mid-run). */
export function isRunInterrupted(r: RunSummary): boolean {
  return !isRunActive(r) && r.passed === null && r.finished_at === null;
}

export interface ExpectationResult {
  text: string;
  passed: boolean;
  detail: string;
  evidence: number[];
}

export interface Verdict {
  passed: boolean;
  expectations: ExpectationResult[];
}

export interface RunDetail {
  run: RunSummary;
  events: StreamEvent[];
  verdict: Verdict | null;
  /** the run is still executing on the host (verdict, if any, is provisional) */
  active?: boolean;
  /** a kernel trace (.kev) was captured and can be downloaded */
  trace_available?: boolean;
  /** the late replies of this run can be explained from its kernel trace */
  why_available?: boolean;
  /** host-side failure that ended the run (connection refused, agent error, ...) */
  error?: string | null;
  /** one-line verdict summary from the host */
  summary?: string | null;
}

export interface RegressionResult {
  name: string;
  path: string;
  yaml: string;
}

export type Confidence = 'high' | 'medium' | 'low';

export interface AiHypothesis {
  text: string;
  confidence: Confidence;
  evidence: number[];
}

export interface AiExplanation {
  model: string;
  summary: string;
  hypotheses: AiHypothesis[];
  next_steps: string[];
  disclaimer: string;
}

export interface AiDraft {
  model: string;
  yaml: string;
  notes: string[];
  diagnostics: Diagnostic[];
}
