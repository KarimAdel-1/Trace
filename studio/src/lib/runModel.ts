/*
 * RunModel: incremental index over a run's evidence events.
 *
 * Built once for a stored run, or fed event-by-event from the live SSE stream. It derives the
 * structures every visualisation needs (swimlanes, request/reply exchanges, latency series,
 * counters, violation cross-references) in O(1) amortised work per event, so 10k+ event runs stay
 * responsive. Consumers re-render on `version` changes.
 */
import type {
  ComponentEvent, EventKind, FaultEvent, StreamEvent, MarkEvent, MsgEvent, PulseEvent, ReplyEvent,
  RunEndEvent, RunStartEvent, TraceEvent, ViolationEvent,
} from '../types';

export type LaneKind = 'component' | 'stub' | 'service' | 'replay';

export interface Lane {
  name: string;
  kind: LaneKind;
  pid?: number;
  priority?: number;
  exited?: boolean;
  exitStatus?: number;
}

/** One request and (if it arrived) its reply, paired by `corr`. */
export interface Exchange {
  corr: number;
  service: string;
  msgId: string;
  replyId?: string;
  msg?: MsgEvent;
  reply?: ReplyEvent;
  srcLane: string;
  dstLane: string;
  tStart: number;
  tEnd?: number;
  latencyNs?: number;
  /** cited as evidence by at least one violation */
  violated: boolean;
}

export interface LatencyPoint {
  t: number;
  latencyNs: number;
  replySeq: number;
  msgSeq?: number;
  cited: boolean;
}

export interface LatencySeries {
  key: string;
  service: string;
  msgId: string;
  points: LatencyPoint[];
  maxNs: number;
}

export interface PulseMark {
  t: number;
  lane: string;
  seq: number;
  ev: PulseEvent;
  cited: boolean;
}

const KIND_ZERO = (): Record<EventKind, number> => ({
  run_start: 0, component: 0, msg: 0, reply: 0, pulse: 0, violation: 0, fault: 0, stub_reply: 0,
  mark: 0, trace: 0, log: 0, run_end: 0,
});

export function serviceShortName(service: string): string {
  const i = service.lastIndexOf('/');
  return i >= 0 ? service.slice(i + 1) : service;
}

export class RunModel {
  readonly events: StreamEvent[] = [];
  readonly bySeq = new Map<number, StreamEvent>();
  readonly lanes: Lane[] = [];
  readonly exchanges: Exchange[] = [];
  readonly exchangeByCorr = new Map<number, Exchange>();
  readonly pulses: PulseMark[] = [];
  readonly violations: ViolationEvent[] = [];
  readonly faults: FaultEvent[] = [];
  readonly marks: MarkEvent[] = [];
  readonly logs: StreamEvent[] = [];
  readonly latency = new Map<string, LatencySeries>();
  readonly counts = KIND_ZERO();
  /** event seq -> seqs of violations that cite it as evidence */
  readonly citedBy = new Map<number, number[]>();
  readonly services = new Set<string>();
  readonly msgIds = new Set<string>();

  runStart?: RunStartEvent;
  runEnd?: RunEndEvent;
  traces: TraceEvent[] = [];
  simulated = false;
  endNs = 0;
  violationsError = 0;
  violationsWarning = 0;
  version = 0;

  private laneIndex = new Map<string, Lane>();
  private serviceOwner = new Map<string, string>();
  private lastSeq = 0;
  private exchangesSorted = true;

  static from(events: StreamEvent[]): RunModel {
    const m = new RunModel();
    const sorted = [...events].sort((a, b) => a.seq - b.seq);
    for (const ev of sorted) m.add(ev);
    return m;
  }

  /** Add one event. Returns false for duplicates (SSE reconnects may replay). */
  add(ev: StreamEvent): boolean {
    if (typeof ev.seq !== 'number' || this.bySeq.has(ev.seq)) return false;
    this.bySeq.set(ev.seq, ev);
    if (ev.seq > this.lastSeq) {
      this.events.push(ev);
      this.lastSeq = ev.seq;
    } else {
      // rare: out-of-order delivery. Binary insert keeps events sorted by seq.
      let lo = 0;
      let hi = this.events.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (this.events[mid].seq < ev.seq) lo = mid + 1;
        else hi = mid;
      }
      this.events.splice(lo, 0, ev);
    }
    if (ev.simulated) this.simulated = true;
    if (ev.t_ns > this.endNs) this.endNs = ev.t_ns;
    this.counts[ev.kind] = (this.counts[ev.kind] ?? 0) + 1;

    switch (ev.kind) {
      case 'run_start': this.runStart = ev; break;
      case 'run_end': this.runEnd = ev; break;
      case 'component': this.onComponent(ev); break;
      case 'msg': this.onMsg(ev); break;
      case 'reply': this.onReply(ev); break;
      case 'pulse': this.onPulse(ev); break;
      case 'violation': this.onViolation(ev); break;
      case 'fault': this.faults.push(ev); this.services.add(ev.service); break;
      case 'mark': this.marks.push(ev); break;
      case 'trace': this.traces.push(ev); break;
      case 'log': this.logs.push(ev); break;
      case 'stub_reply': this.services.add(ev.service); break;
    }
    this.version++;
    return true;
  }

  /** Stored trace that can be downloaded, if the run captured one. */
  get traceAvailable(): TraceEvent | undefined {
    return this.traces.find((t) => t.state === 'stopped' && (t.nbytes === undefined || t.nbytes > 0));
  }

  get running(): boolean {
    return !this.runEnd;
  }

  /** Exchanges sorted by start time (sorted lazily). */
  sortedExchanges(): Exchange[] {
    if (!this.exchangesSorted) {
      this.exchanges.sort((a, b) => a.tStart - b.tStart);
      this.exchangesSorted = true;
    }
    return this.exchanges;
  }

  laneOf(name: string): Lane | undefined {
    return this.laneIndex.get(name);
  }

  /** Lane that serves `service` (owner learned from traffic, else the service's short name). */
  serviceLane(service: string): string {
    const owner = this.serviceOwner.get(service);
    if (owner) return owner;
    const short = serviceShortName(service);
    this.ensureLane(short, 'service');
    return short;
  }

  // ---------------------------------------------------------------- handlers

  private ensureLane(name: string, kind: LaneKind): Lane {
    let lane = this.laneIndex.get(name);
    if (!lane) {
      lane = { name, kind };
      this.lanes.push(lane);
      this.laneIndex.set(name, lane);
    }
    return lane;
  }

  private onComponent(ev: ComponentEvent): void {
    const lane = this.ensureLane(ev.comp, ev.state === 'stubbed' ? 'stub' : 'component');
    if (ev.state === 'stubbed') lane.kind = 'stub';
    if (ev.state === 'spawned' && lane.kind === 'service') lane.kind = 'component';
    if (ev.pid !== undefined && ev.pid > 0) lane.pid = ev.pid;
    if (ev.priority !== undefined) lane.priority = ev.priority;
    if (ev.state === 'exited') {
      lane.exited = true;
      lane.exitStatus = ev.exit_status;
    }
  }

  private srcLaneName(src: { comp?: string } | undefined): string {
    const comp = src?.comp || 'unknown';
    this.ensureLane(comp, comp === 'trace-replay' ? 'replay' : 'component');
    return comp;
  }

  private onMsg(ev: MsgEvent): void {
    this.services.add(ev.service);
    this.msgIds.add(ev.msg_id);
    const srcLane = this.srcLaneName(ev.src);
    let dstLane: string;
    if (ev.dst?.comp) {
      dstLane = ev.dst.comp;
      this.ensureLane(dstLane, 'component');
      this.serviceOwner.set(ev.service, dstLane);
    } else {
      dstLane = this.serviceLane(ev.service);
    }
    const existing = this.exchangeByCorr.get(ev.corr);
    if (existing) {
      // reply arrived first (should not happen, but be tolerant)
      existing.msg = ev;
      existing.tStart = ev.t_ns;
      existing.srcLane = srcLane;
      existing.dstLane = dstLane;
      this.exchangesSorted = false;
      return;
    }
    const ex: Exchange = {
      corr: ev.corr, service: ev.service, msgId: ev.msg_id, msg: ev, srcLane, dstLane,
      tStart: ev.t_ns, violated: false,
    };
    const last = this.exchanges[this.exchanges.length - 1];
    if (last && last.tStart > ex.tStart) this.exchangesSorted = false;
    this.exchanges.push(ex);
    this.exchangeByCorr.set(ev.corr, ex);
  }

  private onReply(ev: ReplyEvent): void {
    this.services.add(ev.service);
    let ex = this.exchangeByCorr.get(ev.corr);
    if (!ex) {
      const dst = this.serviceLane(ev.service);
      const src = this.srcLaneName(ev.dst?.comp ? ev.dst : ev.src);
      ex = {
        corr: ev.corr, service: ev.service, msgId: '?', srcLane: src, dstLane: dst,
        tStart: ev.t_ns - Math.max(0, ev.latency_ns ?? 0), violated: false,
      };
      this.exchanges.push(ex);
      this.exchangesSorted = false;
      this.exchangeByCorr.set(ev.corr, ex);
    }
    ex.reply = ev;
    ex.replyId = ev.msg_id;
    ex.tEnd = ev.t_ns;
    ex.latencyNs = typeof ev.latency_ns === 'number' ? ev.latency_ns : ev.t_ns - ex.tStart;
    if (this.citedBy.has(ev.seq)) ex.violated = true;

    const key = `${ex.service}\u0000${ex.msgId}`;
    let series = this.latency.get(key);
    if (!series) {
      series = { key, service: ex.service, msgId: ex.msgId, points: [], maxNs: 0 };
      this.latency.set(key, series);
    }
    series.points.push({
      t: ex.tStart, latencyNs: ex.latencyNs, replySeq: ev.seq, msgSeq: ex.msg?.seq,
      cited: this.citedBy.has(ev.seq) || (ex.msg ? this.citedBy.has(ex.msg.seq) : false),
    });
    if (ex.latencyNs > series.maxNs) series.maxNs = ex.latencyNs;
  }

  private onPulse(ev: PulseEvent): void {
    this.services.add(ev.service);
    this.srcLaneName(ev.src);
    const lane = this.serviceLane(ev.service);
    this.pulses.push({ t: ev.t_ns, lane, seq: ev.seq, ev, cited: this.citedBy.has(ev.seq) });
  }

  private onViolation(ev: ViolationEvent): void {
    this.violations.push(ev);
    if (ev.service) this.services.add(ev.service);
    if (ev.severity === 'warning') this.violationsWarning++;
    else this.violationsError++;
    for (const s of ev.evidence ?? []) {
      const list = this.citedBy.get(s);
      if (list) list.push(ev.seq);
      else this.citedBy.set(s, [ev.seq]);
      const cited = this.bySeq.get(s);
      if (cited && (cited.kind === 'msg' || cited.kind === 'reply')) {
        const ex = this.exchangeByCorr.get(cited.corr);
        if (ex) {
          ex.violated = true;
          const series = this.latency.get(`${ex.service}\u0000${ex.msgId}`);
          const p = series?.points.find((pt) => pt.replySeq === ex!.reply?.seq);
          if (p) p.cited = true;
        }
      } else if (cited && cited.kind === 'pulse') {
        const p = this.pulses.find((pm) => pm.seq === s);
        if (p) p.cited = true;
      }
    }
  }

  /** Lane a violation is drawn on: the service owner when known, else the first evidence lane. */
  violationLane(v: ViolationEvent): string | undefined {
    if (v.service) return this.serviceLane(v.service);
    for (const s of v.evidence ?? []) {
      const ev = this.bySeq.get(s);
      if (ev && (ev.kind === 'msg' || ev.kind === 'reply')) return this.exchangeByCorr.get(ev.corr)?.dstLane;
    }
    return this.lanes[0]?.name;
  }

  /** Nominal run duration (from scenario if known via run_end, else observed span). */
  spanNs(durationMs?: number | null): number {
    const declared = durationMs ? durationMs * 1_000_000 : 0;
    return Math.max(this.endNs, declared, 1_000_000);
  }
}
