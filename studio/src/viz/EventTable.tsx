/* Virtualised evidence event table: fixed row height, only visible rows are mounted, so 10k+ event
 * runs scroll at full frame rate. Follows the tail while live unless the user scrolls up. */
import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Search } from 'lucide-react';
import type { EventKind, StreamEvent } from '../types';
import type { RunModel } from '../lib/runModel';
import { fmtDuration, fmtNumber, fmtRunTime, fmtValue } from '../lib/format';
import { KindTag } from '../components/ui';

const ROW_H = 26;
const HEAD_H = 28;

type KindFilter = 'msg' | 'reply' | 'pulse' | 'violation' | 'fault' | 'mark' | 'other';
const KIND_FILTERS: KindFilter[] = ['msg', 'reply', 'pulse', 'violation', 'fault', 'mark', 'other'];
const OTHER: EventKind[] = ['run_start', 'run_end', 'component', 'stub_reply', 'trace', 'log'];

function kindBucket(k: EventKind): KindFilter {
  return (OTHER as string[]).includes(k) ? 'other' : (k as KindFilter);
}

export function eventService(ev: StreamEvent): string {
  switch (ev.kind) {
    case 'msg': case 'reply': case 'pulse': case 'violation': case 'fault': case 'stub_reply': return ev.service ?? '';
    case 'component': return ev.comp;
    default: return '';
  }
}

export function eventName(ev: StreamEvent): string {
  switch (ev.kind) {
    case 'msg': case 'reply': case 'fault': case 'stub_reply': return ev.msg_id;
    case 'violation': return ev.msg_id;
    case 'pulse': return ev.pulse_id;
    case 'component': return ev.state;
    case 'trace': return ev.state;
    case 'run_start': return ev.scenario;
    case 'run_end': return ev.reason;
    case 'log': return ev.level;
    case 'mark': return '';
  }
}

export function eventDetail(ev: StreamEvent, model: RunModel): string {
  switch (ev.kind) {
    case 'msg': {
      const d = Object.entries(ev.decoded ?? {}).slice(0, 4).map(([k, v]) => `${k}=${fmtValue(v)}`).join(' ');
      return `${ev.src?.comp ?? '?'}→${model.exchangeByCorr.get(ev.corr)?.dstLane ?? '?'} p${ev.src?.prio ?? '?'} ${d}`;
    }
    case 'reply': return `status=${ev.status} ${Object.entries(ev.decoded ?? {}).map(([k, v]) => `${k}=${fmtValue(v)}`).join(' ')}`;
    case 'pulse': return `code=${ev.code} value=${ev.value}${ev.interval_ns !== undefined ? ` Δ${fmtDuration(ev.interval_ns)}` : ''}`;
    case 'violation': return `${ev.rule}: ${ev.message}`;
    case 'fault': return `${ev.fault_kind} value=${fmtValue(ev.value)}`;
    case 'mark': return ev.label;
    case 'component': return `pid ${ev.pid}${ev.priority !== undefined ? ` prio ${ev.priority}` : ''}${ev.exit_status !== undefined ? ` exit ${ev.exit_status}` : ''}`;
    case 'trace': return `${ev.path}${ev.nbytes !== undefined ? ` (${fmtNumber(ev.nbytes)} B)` : ''}`;
    case 'log': return ev.text;
    case 'run_start': return `contracts ${(ev.contracts ?? []).join(', ')} on ${ev.target?.hostname ?? ev.target?.os ?? '?'}`;
    case 'run_end': return `msgs ${ev.stats?.msgs ?? 0} · replies ${ev.stats?.replies ?? 0} · violations ${ev.stats?.violations ?? 0}`;
    case 'stub_reply': return `stub served by agent · ${ev.payload_hex?.slice(0, 24)}`;
  }
}

export interface EventTableHandle {
  focusSearch: () => void;
  step: (dir: 1 | -1) => void;
}

interface Props {
  model: RunModel;
  version: number;
  live: boolean;
  selectedSeq: number | null;
  onSelect: (seq: number) => void;
  deadlineNs: (service: string, msgId: string) => number | null;
}

export const EventTable = forwardRef<EventTableHandle, Props>(function EventTable(
  { model, version, live, selectedSeq, onSelect, deadlineNs }, ref,
) {
  const [kinds, setKinds] = useState<Set<KindFilter>>(new Set());
  const [service, setService] = useState('');
  const [query, setQuery] = useState('');
  const scrollRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewH, setViewH] = useState(300);
  const tail = useRef(true);
  /** scrollTop the table itself last set while following the tail */
  const autoTop = useRef(0);

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return model.events.filter((ev) => {
      if (kinds.size && !kinds.has(kindBucket(ev.kind))) return false;
      if (service && eventService(ev) !== service) return false;
      if (q) {
        const hay = `${ev.seq} ${ev.kind} ${eventName(ev)} ${eventService(ev)} ${eventDetail(ev, model)}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, kinds, service, query]);

  const services = useMemo(() => [...model.services].sort(),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [model.services.size]);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setViewH(el.clientHeight));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Follow the tail during live runs. A layout effect scrolls before paint, and the render below
  // already windows the rows at the bottom, so fast streams never flash an empty table.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (live && tail.current && el) {
      el.scrollTop = el.scrollHeight;
      autoTop.current = el.scrollTop;
    }
  }, [rows.length, live]);

  // keep the selected row visible when selection changes from elsewhere
  useEffect(() => {
    if (selectedSeq === null) return;
    const idx = rows.findIndex((r) => r.seq === selectedSeq);
    const el = scrollRef.current;
    if (idx < 0 || !el) return;
    const top = idx * ROW_H;
    if (top < el.scrollTop || top + ROW_H > el.scrollTop + el.clientHeight - HEAD_H) {
      tail.current = false;
      el.scrollTop = Math.max(0, top - el.clientHeight / 2);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedSeq]);

  const step = (dir: 1 | -1) => {
    if (!rows.length) return;
    const idx = selectedSeq === null ? -1 : rows.findIndex((r) => r.seq === selectedSeq);
    const next = rows[Math.min(rows.length - 1, Math.max(0, idx < 0 ? (dir > 0 ? 0 : rows.length - 1) : idx + dir))];
    if (next) onSelect(next.seq);
  };

  useImperativeHandle(ref, () => ({ focusSearch: () => searchRef.current?.focus(), step }));

  const following = live && tail.current;
  const top = following ? Math.max(0, rows.length * ROW_H + HEAD_H - viewH) : scrollTop;
  const first = Math.max(0, Math.floor(top / ROW_H) - 8);
  const last = Math.min(rows.length, Math.ceil((top + viewH) / ROW_H) + 8);
  const visible = rows.slice(first, last);

  const toggleKind = (k: KindFilter) => setKinds((s) => {
    const n = new Set(s);
    if (n.has(k)) n.delete(k);
    else n.add(k);
    return n;
  });

  return (
    <>
      <div className="events-filters" role="toolbar" aria-label="Event filters">
        <div className="input-icon">
          <Search size={13} />
          <input ref={searchRef} className="input" placeholder="Filter  ( / )" value={query} onChange={(e) => setQuery(e.target.value)}
            aria-label="Filter events by text" onKeyDown={(e) => { if (e.key === 'Escape') { setQuery(''); (e.target as HTMLInputElement).blur(); } }} />
        </div>
        <select className="select" value={service} onChange={(e) => setService(e.target.value)} aria-label="Filter by service">
          <option value="">All services</option>
          {services.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        {KIND_FILTERS.map((k) => (
          <button key={k} className="chip" aria-pressed={kinds.has(k)} onClick={() => toggleKind(k)}>
            {k}{k === 'violation' && model.violations.length ? ` ${model.violations.length}` : ''}
          </button>
        ))}
        <span className="grow" />
        <span className="muted mono" style={{ fontSize: 11 }}>{fmtNumber(rows.length)} / {fmtNumber(model.events.length)}</span>
      </div>
      <div
        className="vt" ref={scrollRef} tabIndex={0} role="grid" aria-label="Evidence events" aria-rowcount={rows.length}
        onScroll={(e) => {
          const el = e.currentTarget;
          setScrollTop(el.scrollTop);
          const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - ROW_H * 1.5;
          // Rows may arrive between our own scroll and its event: only a move up is the user leaving the tail.
          if (atBottom) tail.current = true;
          else if (el.scrollTop < autoTop.current - 2) tail.current = false;
        }}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'j') { e.preventDefault(); step(1); }
          else if (e.key === 'ArrowUp' || e.key === 'k') { e.preventDefault(); step(-1); }
        }}
      >
        <div className="vt-head" role="row">
          <div style={{ textAlign: 'right' }}>seq</div>
          <div style={{ textAlign: 'right' }}>t (ms)</div>
          <div>kind</div>
          <div>service</div>
          <div>id</div>
          <div style={{ textAlign: 'right' }}>latency</div>
          <div>detail</div>
        </div>
        {rows.length === 0 ? (
          <div className="empty" style={{ padding: 28 }}>
            <h3>{model.events.length ? 'No events match these filters' : live ? 'Waiting for the first event…' : 'This run has no events'}</h3>
          </div>
        ) : (
          <div style={{ height: rows.length * ROW_H, position: 'relative' }}>
            {visible.map((ev, i) => {
              const idx = first + i;
              let latency = '';
              let over = false;
              if (ev.kind === 'reply') {
                latency = fmtDuration(ev.latency_ns);
                const ex = model.exchangeByCorr.get(ev.corr);
                const dl = ex ? deadlineNs(ex.service, ex.msgId) : null;
                over = dl !== null && ev.latency_ns !== null && ev.latency_ns > dl;
              }
              const cited = model.citedBy.has(ev.seq);
              return (
                <div key={ev.seq} role="row" aria-selected={ev.seq === selectedSeq}
                  className={`vt-row${ev.kind === 'violation' ? ' viol' : ''}`}
                  style={{ top: idx * ROW_H }} onClick={() => onSelect(ev.seq)}>
                  <div className="r-seq">{ev.seq}</div>
                  <div className="r-t tnum">{fmtRunTime(ev.t_ns)}</div>
                  <div><KindTag kind={ev.kind} /></div>
                  <div title={eventService(ev)}>{eventService(ev)}</div>
                  <div style={{ color: 'var(--text)', fontWeight: 600 }}>
                    {eventName(ev)}{cited && <span title="Cited as evidence by a violation" style={{ color: 'var(--fail)', marginLeft: 6 }}>●</span>}
                  </div>
                  <div style={{ textAlign: 'right' }} className={over ? 'lat-over' : ''}>{latency}</div>
                  <div title={eventDetail(ev, model)} style={{ color: ev.kind === 'violation' ? 'var(--text)' : undefined }}>{eventDetail(ev, model)}</div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </>
  );
});
