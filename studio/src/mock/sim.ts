/*
 * Mock evidence generator for ?mock=1. Models the brake-by-wire demo with plausible QNX timing:
 * radar at 50 Hz, SENSOR_TICK pulses at 100 Hz, fusion -> brake_ctrl requests, a prio-30 CPU hog
 * that preempts brake_ctrl's receive thread when fusion sends at prio 10 (priority inheritance),
 * plus the planted --clamp-bug / --skip-init defects. Output follows PROTOCOL.md section 5 and is
 * deterministic per run id.
 */
import type {
  Endpoint, ExpectationResult, StreamEvent, ReplyEvent, Verdict, ViolationEvent,
} from '../types';
import { bytesToHex } from '../lib/hex';
import type { MockScenarioSpec } from './fixtures';

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function hashString(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

class Payload {
  private bytes: Uint8Array;
  private dv: DataView;
  constructor(size: number) {
    this.bytes = new Uint8Array(size);
    this.dv = new DataView(this.bytes.buffer);
  }
  u16(o: number, v: number): this { this.dv.setUint16(o, v, true); return this; }
  u32(o: number, v: number): this { this.dv.setUint32(o, v >>> 0, true); return this; }
  f32(o: number, v: number): this { this.dv.setFloat32(o, v, true); return this; }
  hex(): string { return bytesToHex(this.bytes); }
}

type Draft = Omit<StreamEvent, 'seq'> & { _id: number; _evidence?: number[] };

export const MOCK_TARGET_INFO = {
  agent: 'trace-sim', version: '0.1.0', os: 'QNX (simulated)', release: '8.0.0', arch: 'x86_64',
  hostname: 'trace-simulator',
};

const BRAKE_SVC = 'trace_demo/brake_ctrl';
const FUSION_SVC = 'trace_demo/fusion';
const MS = 1_000_000;
const US = 1_000;

/** Generate the complete, seq-ordered event list for one run of `spec`. */
export function generateRun(spec: MockScenarioSpec, runId: string): StreamEvent[] {
  const rnd = mulberry32(hashString(runId + spec.name));
  const jitter = (lo: number, hi: number) => lo + (hi - lo) * rnd();
  const drafts: Draft[] = [];
  let nextId = 1;
  const push = (d: Record<string, unknown>): number => {
    const id = nextId++;
    drafts.push({ ...(d as object), _id: id, run_id: runId, simulated: true } as Draft);
    return id;
  };
  const durNs = spec.durationMs * MS;

  const pids = { brake_ctrl: 401_420, fusion: 401_421, radar: 401_422, cpu_hog: 401_423 };
  const fusionEp = (tid = 2): Endpoint => ({ comp: 'fusion', pid: pids.fusion, tid, prio: spec.fusionPrio });
  const radarEp: Endpoint = { comp: 'radar', pid: pids.radar, tid: 1, prio: 35 };
  const brakeEp: Endpoint = spec.stubBrake
    ? { comp: 'brake_ctrl', pid: 8_196 }
    : { comp: 'brake_ctrl', pid: pids.brake_ctrl };

  push({ kind: 'run_start', t_ns: 0, scenario: spec.name, target: MOCK_TARGET_INFO, contracts: ['radar_fusion', 'brake_ctrl'] });
  if (spec.trace) push({ kind: 'trace', t_ns: 180 * US, state: 'started', path: `/tmp/trace/${runId}.kev` });
  if (spec.stubBrake) push({ kind: 'component', t_ns: 420 * US, comp: 'brake_ctrl', pid: 8_196, state: 'stubbed' });
  else push({ kind: 'component', t_ns: 520 * US, comp: 'brake_ctrl', pid: pids.brake_ctrl, state: 'spawned', priority: 20 });
  push({ kind: 'component', t_ns: 910 * US, comp: 'fusion', pid: pids.fusion, state: 'spawned', priority: spec.fusionPrio });
  push({ kind: 'component', t_ns: 1_240 * US, comp: 'radar', pid: pids.radar, state: 'spawned', priority: 35 });
  if (spec.hog) push({ kind: 'component', t_ns: 1_610 * US, comp: 'cpu_hog', pid: pids.cpu_hog, state: 'spawned', priority: 30 });
  push({ kind: 'log', t_ns: 1_900 * US, level: 'info', text: `agent: ${spec.stubBrake ? 3 : 4} components up, shm rings attached, 0 drops` });
  push({ kind: 'mark', t_ns: 1_000 * MS, label: 'load phase begins' });
  if (spec.durationMs >= 3000) push({ kind: 'mark', t_ns: Math.round(durNs * 0.8), label: 'cool-down' });

  // CPU hog bursts: 8 ms every 500 ms starting at 1 s (only matters when fusion sends below prio 30)
  const hogBursts: Array<[number, number]> = [];
  if (spec.hog) for (let t = 1000 * MS; t < durNs; t += 500 * MS) hogBursts.push([t + 3 * MS, t + 11 * MS]);
  const preemptedUntil = (t: number): number => {
    for (const [a, b] of hogBursts) if (t >= a && t < b) return b;
    return 0;
  };

  let corr = 1;
  let brakeSeq = 0;
  let state: 'idle' | 'armed' = 'idle';
  let delayPending = spec.delayFaultAtMs !== null;
  let prioReported = false;

  /** Reply latency for a brake request: service time, injected delay, and hog preemption. */
  const brakeAck = (tSend: number, extraNs: number, status = 0) => {
    const base = spec.stubBrake ? jitter(28, 65) * US : jitter(240, 720) * US;
    let lat = base + extraNs;
    const until = spec.fusionPrio < 30 ? preemptedUntil(tSend) : 0;
    if (until) lat += until - tSend;
    lat = Math.round(lat);
    return { lat, status };
  };

  const emitBrakeExchange = (tSend: number, msgId: 'BRAKE_INIT' | 'BRAKE_REQ', decel: number, extraNs: number) => {
    const c = corr;
    let msgDraft: number;
    const src = fusionEp();
    if (msgId === 'BRAKE_INIT') {
      msgDraft = push({
        kind: 'msg', t_ns: tSend, service: BRAKE_SVC, msg_id: 'BRAKE_INIT', type: 0x2000, size: 4, src, dst: brakeEp,
        payload_hex: new Payload(4).u16(0, 0x2000).u16(2, 1).hex(), decoded: { version: 1 }, corr: c,
      });
    } else {
      brakeSeq++;
      const d = Math.fround(decel);
      msgDraft = push({
        kind: 'msg', t_ns: tSend, service: BRAKE_SVC, msg_id: 'BRAKE_REQ', type: 0x2001, size: 16, src, dst: brakeEp,
        payload_hex: new Payload(16).u16(0, 0x2001).u16(2, 0).u32(4, brakeSeq).f32(8, d).u32(12, 5000).hex(),
        decoded: { flags: 0, seq: brakeSeq, decel_mps2: d, deadline_us: 5000 }, corr: c,
      });
    }
    const rejected = msgId === 'BRAKE_REQ' && state === 'idle';
    const ack = brakeAck(tSend, extraNs, rejected ? 1 : 0);
    const tReply = tSend + ack.lat;
    if (spec.stubBrake) {
      push({
        kind: 'stub_reply', t_ns: tSend + Math.round(ack.lat * 0.7), service: BRAKE_SVC, msg_id: 'BRAKE_ACK', corr: c,
        payload_hex: new Payload(8).u16(0, 0x2081).u16(2, 0).u32(4, brakeSeq).hex(),
      });
    }
    const replyDraft = push({
      kind: 'reply', t_ns: tReply, service: BRAKE_SVC, msg_id: 'BRAKE_ACK', type: 0x2081, size: 8, corr: c,
      latency_ns: ack.lat, status: 0,
      payload_hex: new Payload(8).u16(0, 0x2081).u16(2, ack.status).u32(4, msgId === 'BRAKE_INIT' ? 0 : brakeSeq).hex(),
      // replies travel server -> client, as libtrace-engine reports them
      decoded: { status: ack.status, seq: msgId === 'BRAKE_INIT' ? 0 : brakeSeq },
      src: { comp: brakeEp.comp, pid: brakeEp.pid, tid: -1, prio: -1 }, dst: { comp: src.comp, pid: src.pid },
    } satisfies Omit<ReplyEvent, 'seq' | 'run_id'>);
    corr++;

    if (rejected) {
      push({
        kind: 'violation', t_ns: tSend + 2 * US, rule: 'protocol.order', severity: 'error', service: BRAKE_SVC,
        msg_id: 'BRAKE_REQ', expected: 'BRAKE_INIT before BRAKE_REQ (state idle accepts BRAKE_INIT)',
        observed: 'BRAKE_REQ received in state idle',
        message: 'BRAKE_REQ arrived before BRAKE_INIT; brake_ctrl was still in state idle.',
        _evidence: [msgDraft],
      });
    }
    if (msgId === 'BRAKE_INIT') state = 'armed';
    if (msgId === 'BRAKE_REQ' && decel > 9.81) {
      push({
        kind: 'violation', t_ns: tSend + 1 * US, rule: 'field.range', severity: 'error', service: BRAKE_SVC,
        msg_id: 'BRAKE_REQ', field: 'decel_mps2', expected: '0 <= decel_mps2 <= 9.81', observed: `decel_mps2 = ${Math.fround(decel).toFixed(2)}`,
        message: `BRAKE_REQ seq ${brakeSeq} commanded ${decel.toFixed(2)} m/s², above the 9.81 m/s² contract limit.`,
        _evidence: [msgDraft],
      });
    }
    if (msgId === 'BRAKE_REQ' && spec.fusionPrio < 15 && !prioReported) {
      prioReported = true;
      push({
        kind: 'violation', t_ns: tSend + 1 * US, rule: 'prio.min', severity: 'warning', service: BRAKE_SVC,
        msg_id: 'BRAKE_REQ', expected: 'sender priority >= 15', observed: `fusion sent at priority ${spec.fusionPrio}`,
        message: `fusion sends BRAKE_REQ at priority ${spec.fusionPrio}; the contract requires at least 15 (reported once per sender).`,
        _evidence: [msgDraft],
      });
    }
    if (ack.lat > 5000 * US) {
      push({
        kind: 'violation', t_ns: tReply + 1 * US, rule: 'timing.reply_within', severity: 'error', service: BRAKE_SVC,
        msg_id: msgId, expected: 'reply within 5000 µs', observed: `${(ack.lat / 1000).toFixed(0)} µs`,
        message: `BRAKE_ACK for ${msgId}${msgId === 'BRAKE_REQ' ? ` seq ${brakeSeq}` : ''} arrived after ${(ack.lat / 1000).toFixed(0)} µs, deadline 5000 µs.`,
        _evidence: [msgDraft, replyDraft],
      });
    }
  };

  // BRAKE_INIT unless the planted --skip-init defect is on
  if (!spec.skipInit) emitBrakeExchange(4 * MS + Math.round(jitter(0, 400)) * US, 'BRAKE_INIT', 0, 0);

  // Sensor tick pulses, 100 Hz, small jitter
  let tick = 0;
  let lastTick = 0;
  for (let t = 5 * MS; t < durNs - 2 * MS; t += 10 * MS) {
    tick++;
    const at = Math.round(t + jitter(-180, 180) * US);
    push({
      kind: 'pulse', t_ns: at, service: FUSION_SVC, pulse_id: 'SENSOR_TICK', code: 1, value: tick, src: radarEp,
      ...(lastTick ? { interval_ns: at - lastTick } : {}),
    });
    lastTick = at;
  }

  // Radar frames at 50 Hz, each triggering a fusion -> brake_ctrl request
  let frame = 0;
  for (let t = 8 * MS; t < durNs - 12 * MS; t += 20 * MS) {
    frame++;
    const tFrame = Math.round(t + jitter(-60, 60) * US);
    // obstacle approach cycle: from 48 m down to ~2.5 m every 3 s, then resets
    const phase = (tFrame % (3000 * MS)) / (3000 * MS);
    const range = Math.fround(Math.max(2.4, 48 - 46 * phase + jitter(-0.3, 0.3)));
    const closing = Math.fround(9.5 + jitter(-0.6, 0.6));
    const c = corr++;
    push({
      kind: 'msg', t_ns: tFrame, service: FUSION_SVC, msg_id: 'RADAR_FRAME', type: 0x1001, size: 16, src: radarEp,
      dst: { comp: 'fusion', pid: pids.fusion },
      payload_hex: new Payload(16).u16(0, 0x1001).u16(2, 0).u32(4, frame).f32(8, range).f32(12, closing).hex(),
      decoded: { seq: frame, range_m: range, closing_mps: closing }, corr: c,
    });
    const rlat = Math.round(jitter(70, 210) * US);
    push({
      kind: 'reply', t_ns: tFrame + rlat, service: FUSION_SVC, msg_id: 'RADAR_ACK', type: 0x1081, size: 8, corr: c,
      latency_ns: rlat, status: 0, payload_hex: new Payload(8).u16(0, 0x1081).u16(2, 0).u32(4, frame).hex(),
      decoded: { status: 0, seq: frame },
      src: { comp: 'fusion', pid: pids.fusion, tid: -1, prio: -1 }, dst: { comp: radarEp.comp, pid: radarEp.pid },
    });

    // fusion computes a deceleration request ~250 µs after the frame
    const stopDist = Math.max(0.5, range - 1.0);
    let decel = (closing * closing) / (2 * stopDist) * 0.55;
    if (!spec.clampBug || range >= 4.0) decel = Math.min(decel, 9.81);
    else decel = Math.max(decel, 11.4 + jitter(0, 1.6));
    const tReq = tFrame + rlat + Math.round(jitter(180, 320) * US);
    let extra = 0;
    if (delayPending && spec.delayFaultAtMs !== null && tReq >= spec.delayFaultAtMs * MS) {
      delayPending = false;
      push({ kind: 'fault', t_ns: tReq - 1 * US, fault_kind: 'delay_us', service: BRAKE_SVC, msg_id: 'BRAKE_REQ', value: 7000, corr });
      extra = 7000 * US;
    }
    emitBrakeExchange(tReq, 'BRAKE_REQ', decel, extra);
  }

  if (spec.durationMs >= 10_000) {
    for (let t = 10_000 * MS; t < durNs; t += 10_000 * MS) {
      push({ kind: 'log', t_ns: t, level: 'info', text: `agent: drained ${Math.round(jitter(1400, 1700))} observations, ring high-water 3%` });
    }
  }

  // components exit at the end of the run
  const tEnd = durNs + 900 * US;
  for (const comp of ['radar', 'fusion', ...(spec.stubBrake ? [] : ['brake_ctrl']), ...(spec.hog ? ['cpu_hog'] : [])]) {
    push({ kind: 'component', t_ns: durNs + Math.round(jitter(100, 600)) * US, comp, pid: pids[comp as keyof typeof pids], state: 'exited', exit_status: 0 });
  }
  if (spec.trace) {
    push({ kind: 'trace', t_ns: tEnd - 100 * US, state: 'stopped', path: `/tmp/trace/${runId}.kev`, nbytes: Math.round(spec.durationMs * 2_300 + jitter(0, 40_000)) });
  }

  // order by time, assign seqs, resolve evidence references
  drafts.sort((a, b) => a.t_ns - b.t_ns || a._id - b._id);
  const seqOf = new Map<number, number>();
  drafts.forEach((d, i) => seqOf.set(d._id, i + 1));
  const events: StreamEvent[] = drafts.map((d, i) => {
    const { _id, _evidence, ...rest } = d;
    void _id;
    const ev = { ...rest, seq: i + 1 } as StreamEvent;
    if (ev.kind === 'violation') (ev as ViolationEvent).evidence = (_evidence ?? []).map((id) => seqOf.get(id) ?? 0).filter(Boolean);
    return ev;
  });
  events.push(runEndEvent(events, runId, tEnd, 'duration'));
  return events;
}

export function runEndEvent(events: StreamEvent[], runId: string, t: number, reason: 'duration' | 'stopped' | 'error'): StreamEvent {
  const stats = { msgs: 0, replies: 0, pulses: 0, violations: 0, max_latency_ns: {} as Record<string, number> };
  const reqOf = new Map<number, string>();
  let last = 0;
  for (const e of events) {
    last = Math.max(last, e.seq);
    if (e.kind === 'msg') { stats.msgs++; reqOf.set(e.corr, e.msg_id); }
    else if (e.kind === 'reply') {
      stats.replies++;
      const id = reqOf.get(e.corr) ?? e.msg_id;
      stats.max_latency_ns[id] = Math.max(stats.max_latency_ns[id] ?? 0, e.latency_ns ?? 0);
    } else if (e.kind === 'pulse') stats.pulses++;
    else if (e.kind === 'violation') stats.violations++;
  }
  return { kind: 'run_end', seq: last + 1, t_ns: t, run_id: runId, simulated: true, reason, stats };
}

/** PROTOCOL.md section 7 verdict rules, mirrored for the mock backend. */
export function evaluateVerdict(spec: MockScenarioSpec, events: StreamEvent[]): Verdict {
  const violations = events.filter((e): e is ViolationEvent => e.kind === 'violation');
  const match = (v: ViolationEvent, rule?: string, msg?: string) =>
    (!rule || rule === '*' || v.rule === rule) && (!msg || msg === '*' || v.msg_id === msg);
  const expectations: ExpectationResult[] = spec.expect.map((x) => {
    if (x.kind === 'no_violation') {
      const hits = violations.filter((v) => match(v, x.rule, x.message));
      return {
        text: `no_violation ${x.rule} ${x.message}`, passed: hits.length === 0,
        detail: hits.length ? `${hits.length} matching violation${hits.length === 1 ? '' : 's'}` : 'no matching violation',
        evidence: hits.slice(0, 20).map((v) => v.seq),
      };
    }
    if (x.kind === 'violation') {
      const hits = violations.filter((v) => match(v, x.rule, x.message));
      return {
        text: `violation ${x.rule} ${x.message}`, passed: hits.length > 0,
        detail: hits.length ? `${hits.length} matching violation${hits.length === 1 ? '' : 's'} observed as expected` : 'expected violation was not observed',
        evidence: hits.slice(0, 20).map((v) => v.seq),
      };
    }
    const reqOf = new Map<number, string>();
    for (const e of events) if (e.kind === 'msg') reqOf.set(e.corr, e.msg_id);
    const limit = (x.value ?? 0) * 1000;
    const replies = events.filter((e): e is ReplyEvent => e.kind === 'reply' && reqOf.get(e.corr) === x.message);
    const over = replies.filter((r) => r.latency_ns !== null && r.latency_ns > limit);
    const max = replies.reduce((m, r) => Math.max(m, r.latency_ns ?? 0), 0);
    return {
      text: `max_latency_us ${x.message} ${x.value}`, passed: over.length === 0,
      detail: `max observed ${(max / 1000).toFixed(0)} µs over ${replies.length} replies${over.length ? `, ${over.length} over limit` : ''}`,
      evidence: (over.length ? over : replies.filter((r) => r.latency_ns === max)).slice(0, 20).map((r) => r.seq),
    };
  });
  const passed = spec.expect.length
    ? expectations.every((e) => e.passed)
    : violations.every((v) => v.severity !== 'error');
  return { passed, expectations };
}
