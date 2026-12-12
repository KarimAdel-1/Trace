/*
 * Swimlane timeline. One lane per component; time runs left to right.
 *   - request:  vertical accent arrow from sender lane to receiver lane at send time
 *   - service:  band on the receiver lane from send to reply (red when cited by a violation)
 *   - reply:    blue arrow back to the sender lane at reply time
 *   - pulse:    small tick on the receiving lane
 *   - fault / mark: flags in the flag row with a dashed guide line
 *   - violation: red diamond on the lane plus a red flag
 * Rendering is windowed and decimated per pixel column, with all bulk marks batched into a few
 * <path> elements, so runs with tens of thousands of events pan and zoom smoothly.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as RPointerEvent } from 'react';
import { Maximize2, ZoomIn, ZoomOut } from 'lucide-react';
import type { StreamEvent } from '../types';
import type { Exchange, RunModel } from '../lib/runModel';
import { fmtDuration, fmtTick, niceTicks } from '../lib/format';
import { useElementSize } from '../lib/hooks';

export interface FocusRequest { seq: number; nonce: number; zoom?: boolean }

interface Props {
  model: RunModel;
  version: number;
  spanNs: number;
  live: boolean;
  selectedSeq: number | null;
  onSelect: (seq: number) => void;
  focus: FocusRequest | null;
  deadlineNs: (service: string, msgId: string) => number | null;
}

const LABEL_W = 150;
const AXIS_H = 24;
const FLAG_H = 22;
const MINI_H = 30;
const RIGHT_PAD = 14;
const MIN_SPAN = 20_000; // 20 µs

interface Hover { x: number; y: number; t: number; ev?: StreamEvent; extra?: string }

export function Timeline(props: Props) {
  const { model, version, spanNs, live, selectedSeq, onSelect, focus, deadlineNs } = props;
  const [wrapRef, size] = useElementSize<HTMLDivElement>();
  const [view, setView] = useState<{ t0: number; t1: number } | null>(null); // null = fit
  const [hover, setHover] = useState<Hover | null>(null);
  const drag = useRef<{ x: number; t0: number; t1: number; moved: boolean; mini: boolean } | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);

  const W = Math.max(320, size.width);
  const H = Math.max(200, size.height);
  const plotW = W - LABEL_W - RIGHT_PAD;
  const full = { t0: 0, t1: Math.max(spanNs, model.endNs) };
  const v = view ?? full;
  const t0 = v.t0;
  const t1 = v.t1;
  const lanes = model.lanes;
  const lanesTop = AXIS_H + FLAG_H;
  const lanesH = H - lanesTop - MINI_H - 6;
  const laneH = lanes.length ? Math.max(30, Math.min(70, lanesH / lanes.length)) : 40;
  const laneIdx = useMemo(() => new Map(lanes.map((l, i) => [l.name, i])), [lanes, lanes.length]);
  const laneMid = (name: string) => lanesTop + ((laneIdx.get(name) ?? 0) + 0.5) * laneH;

  const x = useCallback((t: number) => LABEL_W + ((t - t0) / (t1 - t0)) * plotW, [t0, t1, plotW]);
  const tAt = useCallback((px: number) => t0 + ((px - LABEL_W) / plotW) * (t1 - t0), [t0, t1, plotW]);

  // ---------------------------------------------------------------- view control
  const clampView = useCallback((a: number, b: number) => {
    const fullSpan = full.t1 - full.t0;
    let span = Math.min(Math.max(b - a, MIN_SPAN), fullSpan * 1.02);
    if (span >= fullSpan) return null; // back to fit
    let s = a;
    if (s < full.t0) s = full.t0;
    if (s + span > full.t1) s = full.t1 - span;
    span = Math.max(span, MIN_SPAN);
    return { t0: s, t1: s + span };
  }, [full.t0, full.t1]);

  const zoomAround = useCallback((factor: number, center?: number) => {
    const c = center ?? (t0 + t1) / 2;
    setView(clampView(c - (c - t0) * factor, c + (t1 - c) * factor));
  }, [t0, t1, clampView]);

  const pan = useCallback((dt: number) => {
    if (!view) return;
    setView(clampView(t0 + dt, t1 + dt));
  }, [view, t0, t1, clampView]);

  // wheel needs a non-passive listener to prevent page scroll
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = el.getBoundingClientRect();
      const px = e.clientX - rect.left;
      if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        const d = (e.shiftKey ? e.deltaY : e.deltaX) || e.deltaY;
        const span = t1 - t0;
        setView((cur) => {
          const c = cur ?? full;
          return clampView(c.t0 + (d / plotW) * span, c.t1 + (d / plotW) * span);
        });
      } else {
        const factor = Math.pow(1.0018, e.deltaY);
        const c = px > LABEL_W ? tAt(px) : (t0 + t1) / 2;
        zoomAround(factor, c);
      }
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [t0, t1, plotW, tAt, zoomAround, clampView, full.t0, full.t1]);

  // A finished run with a broken contract opens on its first failure; `0` shows the whole run.
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current || live || focus || size.width === 0 || model.events.length === 0) return;
    opened.current = true;
    const first = model.events.find((e) => e.kind === 'violation' && e.rule === 'timing.reply_within')
      ?? model.events.find((e) => e.kind === 'violation' && e.severity === 'error');
    const span = 60_000_000;
    if (first && full.t1 - full.t0 > span * 2) setView(clampView(first.t_ns - span * 0.6, first.t_ns + span * 0.4));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, size.width, model.events.length]);

  // focus requests from the table, inspector evidence links, latency chart
  useEffect(() => {
    if (!focus) return;
    const ev = model.bySeq.get(focus.seq);
    if (!ev) return;
    const span = focus.zoom ? Math.min(t1 - t0, Math.max(4_000_000, (full.t1 - full.t0) / 40)) : t1 - t0;
    const inView = ev.t_ns >= t0 + (t1 - t0) * 0.05 && ev.t_ns <= t1 - (t1 - t0) * 0.05;
    if (!inView || focus.zoom) setView(clampView(ev.t_ns - span / 2, ev.t_ns + span / 2));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.nonce]);

  // ---------------------------------------------------------------- geometry (windowed)
  const geo = useMemo(() => {
    const exchanges = model.sortedExchanges();
    const span = t1 - t0;
    const margin = span * 0.02;
    // first exchange that could still be visible: tStart >= t0 - longest service band (cap 50 ms)
    const lookback = 50_000_000;
    let lo = 0;
    let hi = exchanges.length;
    const from = t0 - margin - lookback;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (exchanges[mid].tStart < from) lo = mid + 1;
      else hi = mid;
    }
    let msgLines = '';
    let msgHeads = '';
    let repLines = '';
    let repHeads = '';
    let bands = '';
    let badBands = '';
    let visible = 0;
    const seen = new Set<string>();
    const head = (px: number, py: number, dir: number) =>
      `M${px.toFixed(1)} ${py.toFixed(1)}l-3 ${(-5 * dir).toFixed(1)}h6z`;
    const visibleEx: Exchange[] = [];
    for (let i = lo; i < exchanges.length; i++) {
      const ex = exchanges[i];
      if (ex.tStart > t1 + margin) break;
      const end = ex.tEnd ?? ex.tStart;
      if (end < t0 - margin) continue;
      visible++;
      const xs = x(ex.tStart);
      const xe = x(end);
      const key = `${Math.round(xs)}|${ex.srcLane}|${ex.dstLane}|${ex.violated ? 1 : 0}`;
      if (seen.has(key) && !ex.violated) continue;
      seen.add(key);
      visibleEx.push(ex);
      const ys = laneMid(ex.srcLane);
      const yd = laneMid(ex.dstLane);
      const dir = yd > ys ? 1 : -1;
      const inset = 7;
      if (ex.msg) {
        msgLines += `M${xs.toFixed(1)} ${(ys + dir * 3).toFixed(1)}V${(yd - dir * inset).toFixed(1)}`;
        msgHeads += head(xs, yd - dir * (inset - 5), dir);
      }
      if (ex.tEnd !== undefined) {
        const w = Math.max(1, xe - xs);
        const band = `M${xs.toFixed(1)} ${(yd - 4).toFixed(1)}h${w.toFixed(1)}v8h${(-w).toFixed(1)}z`;
        if (ex.violated) badBands += band;
        else bands += band;
        if (ex.reply) {
          repLines += `M${xe.toFixed(1)} ${(yd - dir * 4).toFixed(1)}V${(ys + dir * inset).toFixed(1)}`;
          repHeads += head(xe, ys + dir * (inset - 5), -dir);
        }
      }
    }
    // pulses: decimated ticks
    let ticks = '';
    let badTicks = '';
    const pseen = new Set<string>();
    for (const p of model.pulses) {
      if (p.t < t0 - margin || p.t > t1 + margin) continue;
      const px = x(p.t);
      const k = `${Math.round(px)}|${p.lane}`;
      if (pseen.has(k) && !p.cited) continue;
      pseen.add(k);
      const top = lanesTop + (laneIdx.get(p.lane) ?? 0) * laneH + 5;
      const seg = `M${px.toFixed(1)} ${top.toFixed(1)}v6`;
      if (p.cited) badTicks += seg;
      else ticks += seg;
    }
    return { msgLines, msgHeads, repLines, repHeads, bands, badBands, ticks, badTicks, visible, visibleEx };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, t0, t1, W, H, laneH, lanes.length, laneIdx]);

  const ticks = useMemo(() => niceTicks(t0, t1, Math.max(2, Math.floor(plotW / 110))), [t0, t1, plotW]);

  // Violations in view, decimated to at most one marker per lane, rule and 3 px bucket so dense
  // runs stay fast without hiding any part of the time range or any rule.
  const visViolations = useMemo(() => {
    const seen = new Set<string>();
    const out: typeof model.violations = [];
    for (const vv of model.violations) {
      if (vv.t_ns < t0 || vv.t_ns > t1) continue;
      const key = `${model.violationLane(vv) ?? ''}|${vv.rule}|${Math.round(x(vv.t_ns) / 3)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(vv);
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, t0, t1, W]);

  const guides = useMemo(() => {
    const seen = new Set<number>();
    let err = '';
    let warn = '';
    for (const vv of visViolations) {
      const px = Math.round(x(vv.t_ns));
      const col = Math.round(px / 3) * (vv.severity === 'warning' ? -1 : 1);
      if (seen.has(col)) continue;
      seen.add(col);
      const seg = `M${px} ${lanesTop}V${H - MINI_H - 4}`;
      if (vv.severity === 'warning') warn += seg; else err += seg;
    }
    return { err, warn, n: seen.size };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visViolations, lanesTop, H]);

  // ---------------------------------------------------------------- selection overlay
  const selected = selectedSeq !== null ? model.bySeq.get(selectedSeq) : undefined;
  const evidenceSet = useMemo(() => {
    if (selected?.kind === 'violation') return new Set(selected.evidence ?? []);
    return new Set<number>();
  }, [selected]);

  const markerFor = (ev: StreamEvent): { px: number; py: number } | null => {
    if (ev.t_ns < t0 || ev.t_ns > t1) return null;
    const px = x(ev.t_ns);
    if (ev.kind === 'msg' || ev.kind === 'reply') {
      const ex = model.exchangeByCorr.get(ev.corr);
      if (!ex) return null;
      return { px, py: laneMid(ev.kind === 'msg' ? ex.dstLane : ex.srcLane) };
    }
    if (ev.kind === 'pulse') return { px, py: laneMid(model.serviceLane(ev.service)) - laneH / 2 + 8 };
    if (ev.kind === 'violation') {
      const lane = model.violationLane(ev);
      return { px, py: lane ? laneMid(lane) : lanesTop + 8 };
    }
    if (ev.kind === 'component') return { px, py: laneMid(ev.comp) };
    return { px, py: AXIS_H + FLAG_H / 2 };
  };

  // ---------------------------------------------------------------- hit testing
  const hitTest = (px: number, py: number): StreamEvent | undefined => {
    const tol = 6;
    // flag row
    if (py >= AXIS_H && py < lanesTop) {
      let best: StreamEvent | undefined;
      let bd = tol + 1;
      for (const list of [model.marks, model.faults, visViolations] as StreamEvent[][]) {
        for (const e of list) {
          const d = Math.abs(x(e.t_ns) - px);
          if (d < bd) { bd = d; best = e; }
        }
      }
      return best;
    }
    const li = Math.floor((py - lanesTop) / laneH);
    const lane = lanes[li];
    if (!lane) return undefined;
    let best: StreamEvent | undefined;
    let bd = tol + 1;
    for (const vv of visViolations) {
      if (model.violationLane(vv) !== lane.name) continue;
      const d = Math.abs(x(vv.t_ns) - px);
      if (d < bd) { bd = d; best = vv; }
    }
    if (best) return best;
    for (const ex of geo.visibleEx) {
      const onSrc = ex.srcLane === lane.name;
      const onDst = ex.dstLane === lane.name;
      if (!onSrc && !onDst) continue;
      const xs = x(ex.tStart);
      const xe = ex.tEnd !== undefined ? x(ex.tEnd) : xs;
      const ds = Math.abs(xs - px);
      const de = Math.abs(xe - px);
      if (ex.msg && ds < bd) { bd = ds; best = ex.msg; }
      if (ex.reply && de < bd) { bd = de; best = ex.reply; }
      if (onDst && px > xs && px < xe && ex.msg && bd > tol) { bd = tol; best = ex.msg; }
    }
    if (best) return best;
    for (const p of model.pulses) {
      if (p.lane !== lane.name || p.t < t0 || p.t > t1) continue;
      const d = Math.abs(x(p.t) - px);
      if (d < bd) { bd = d; best = p.ev; }
    }
    return best;
  };

  const localPoint = (e: { clientX: number; clientY: number }) => {
    const r = svgRef.current!.getBoundingClientRect();
    return { px: e.clientX - r.left, py: e.clientY - r.top };
  };

  const miniTop = H - MINI_H;
  const miniX = (t: number) => LABEL_W + ((t - full.t0) / (full.t1 - full.t0)) * plotW;
  const miniT = (px: number) => full.t0 + ((px - LABEL_W) / plotW) * (full.t1 - full.t0);

  const onPointerDown = (e: RPointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    const { px, py } = localPoint(e);
    const mini = py >= miniTop;
    drag.current = { x: px, t0, t1, moved: false, mini };
    (e.target as Element).setPointerCapture?.(e.pointerId);
    if (mini && px >= LABEL_W) {
      const span = t1 - t0;
      const c = miniT(px);
      setView(clampView(c - span / 2, c + span / 2));
    }
  };

  const onPointerMove = (e: RPointerEvent<SVGSVGElement>) => {
    const { px, py } = localPoint(e);
    const d = drag.current;
    if (d) {
      if (Math.abs(px - d.x) > 3) d.moved = true;
      if (d.mini) {
        const span = d.t1 - d.t0;
        const c = miniT(px);
        setView(clampView(c - span / 2, c + span / 2));
      } else if (d.moved) {
        const dt = ((d.x - px) / plotW) * (d.t1 - d.t0);
        setView(clampView(d.t0 + dt, d.t1 + dt));
      }
      setHover(null);
      return;
    }
    if (px < LABEL_W || py >= miniTop || py < AXIS_H) {
      setHover(null);
      return;
    }
    const ev = hitTest(px, py);
    setHover({ x: px, y: py, t: tAt(px), ev });
  };

  const onPointerUp = (e: RPointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    drag.current = null;
    if (d && !d.moved && !d.mini) {
      const { px, py } = localPoint(e);
      const ev = hitTest(px, py);
      if (ev) onSelect(ev.seq);
    }
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const span = t1 - t0;
    if (e.key === '+' || e.key === '=') zoomAround(0.7);
    else if (e.key === '-' || e.key === '_') zoomAround(1 / 0.7);
    else if (e.key === 'ArrowLeft') pan(-span * 0.15);
    else if (e.key === 'ArrowRight') pan(span * 0.15);
    else if (e.key === '0' || e.key === 'f') setView(null);
    else return;
    e.preventDefault();
    e.stopPropagation();
  };

  // ---------------------------------------------------------------- minimap histogram
  const histogram = useMemo(() => {
    const bins = Math.max(10, Math.floor(plotW / 3));
    const counts = new Array<number>(bins).fill(0);
    const span = full.t1 - full.t0;
    for (const ex of model.exchanges) {
      const b = Math.min(bins - 1, Math.max(0, Math.floor(((ex.tStart - full.t0) / span) * bins)));
      counts[b]++;
    }
    const max = Math.max(1, ...counts);
    let d = '';
    const bw = plotW / bins;
    counts.forEach((c, i) => {
      if (!c) return;
      const h = (c / max) * (MINI_H - 15);
      d += `M${(LABEL_W + i * bw).toFixed(1)} ${(H - 4).toFixed(1)}h${Math.max(1, bw - 0.8).toFixed(1)}v${(-h).toFixed(1)}h${(-Math.max(1, bw - 0.8)).toFixed(1)}z`;
    });
    return d;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, plotW, H, full.t1]);

  const miniMarks = useMemo(() => {
    const top = H - MINI_H + 3;
    const cols = new Set<string>();
    const out = { err: '', warn: '', fault: '' };
    const add = (t: number, k: keyof typeof out) => {
      const px = Math.round(miniX(t));
      const key = `${k}${px}`;
      if (cols.has(key)) return;
      cols.add(key);
      out[k] += `M${px} ${top}v7`;
    };
    for (const vv of model.violations) add(vv.t_ns, vv.severity === 'warning' ? 'warn' : 'err');
    for (const f of model.faults) add(f.t_ns, 'fault');
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, plotW, H, full.t1]);

  const cursorX = hover ? hover.x : null;
  const isFit = view === null;

  return (
    <div className="timeline-body" ref={wrapRef}>
      <svg
        ref={svgRef}
        className={`timeline-svg${drag.current?.moved ? ' grabbing' : ''}`}
        width={W}
        height={H}
        role="img"
        aria-label={`Swimlane timeline, ${lanes.length} lanes, ${geo.visible} exchanges in view from ${fmtDuration(t0)} to ${fmtDuration(t1)}. Use plus and minus to zoom, arrow keys to pan, 0 to fit.`}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={() => { setHover(null); }}
        style={{ cursor: drag.current?.moved ? 'grabbing' : hover?.ev ? 'pointer' : 'crosshair' }}
      >
        <defs>
          <clipPath id="tl-plot"><rect x={LABEL_W} y={0} width={plotW} height={H} /></clipPath>
          <pattern id="tl-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="6" stroke="var(--fail)" strokeWidth="2" opacity="0.35" />
          </pattern>
        </defs>

        {/* lane backgrounds + labels */}
        {lanes.map((l, i) => {
          const top = lanesTop + i * laneH;
          return (
            <g key={l.name}>
              <rect x={0} y={top} width={W} height={laneH} fill={i % 2 ? 'var(--grid)' : 'transparent'} />
              <line x1={0} x2={W} y1={top + laneH} y2={top + laneH} stroke="var(--border)" />
              <line x1={LABEL_W} x2={W - RIGHT_PAD} y1={top + laneH / 2} y2={top + laneH / 2} stroke="var(--grid-strong)" strokeDasharray="2 4" />
              <text x={12} y={top + laneH / 2 - (laneH > 38 ? 3 : -4)} fill="var(--text)" fontFamily="var(--mono)" fontSize={12} fontWeight={600}>
                {l.name.length > 16 ? `${l.name.slice(0, 15)}…` : l.name}
              </text>
              {laneH > 38 && (
                <text x={12} y={top + laneH / 2 + 12} fill="var(--text-3)" fontFamily="var(--mono)" fontSize={10.5}>
                  {l.kind === 'stub' ? 'STUB · agent' : l.kind === 'service' ? 'service' : l.kind === 'replay' ? 'replay' : `pid ${l.pid ?? '?'}`}
                  {l.priority !== undefined ? ` · p${l.priority}` : ''}
                </text>
              )}
              {l.kind === 'stub' && <rect x={LABEL_W - 8} y={top + 6} width={3} height={laneH - 12} rx={1.5} fill="var(--sim)" />}
            </g>
          );
        })}
        <line x1={LABEL_W} x2={LABEL_W} y1={AXIS_H} y2={miniTop - 4} stroke="var(--border-strong)" />

        {/* axis + grid */}
        <rect x={0} y={0} width={W} height={AXIS_H} fill="var(--surface)" />
        <line x1={0} x2={W} y1={AXIS_H} y2={AXIS_H} stroke="var(--border)" />
        <line x1={0} x2={W} y1={lanesTop} y2={lanesTop} stroke="var(--border)" />
        <text x={12} y={16} fill="var(--text-3)" fontSize={10.5} fontFamily="var(--mono)" letterSpacing="0.06em">
          {isFit ? 'FULL RUN' : `SPAN ${fmtDuration(t1 - t0)}`}
        </text>
        <text x={12} y={AXIS_H + 15} fill="var(--text-4)" fontSize={10} fontFamily="var(--mono)" letterSpacing="0.08em">EVENTS</text>
        <g clipPath="url(#tl-plot)">
          {ticks.ticks.map((tk) => (
            <g key={tk}>
              <line x1={x(tk)} x2={x(tk)} y1={AXIS_H - 5} y2={miniTop - 4} stroke="var(--grid-strong)" />
              <text x={x(tk) + 4} y={16} fill="var(--text-3)" fontSize={10.5} fontFamily="var(--mono)">{fmtTick(tk, ticks.step)}</text>
            </g>
          ))}

          {/* marks & faults guide lines */}
          {model.marks.filter((m) => m.t_ns >= t0 && m.t_ns <= t1).map((m) => (
            <line key={`ml${m.seq}`} x1={x(m.t_ns)} x2={x(m.t_ns)} y1={lanesTop} y2={miniTop - 4} stroke="var(--mark)" strokeDasharray="3 4" opacity={0.45} />
          ))}
          {model.faults.filter((f) => f.t_ns >= t0 && f.t_ns <= t1).map((f) => (
            <line key={`fl${f.seq}`} x1={x(f.t_ns)} x2={x(f.t_ns)} y1={lanesTop} y2={miniTop - 4} stroke="var(--fault)" strokeDasharray="4 3" opacity={0.7} />
          ))}
          {/* violation guide lines: one per 3 px column in a single path, fainter when dense so a
              run where every request violates reads as a pattern instead of a red wall */}
          <path d={guides.err} stroke="var(--fail)" opacity={guides.n > 80 ? 0.1 : 0.22} />
          <path d={guides.warn} stroke="var(--warn)" opacity={guides.n > 80 ? 0.1 : 0.22} />

          {/* bulk traffic */}
          <path d={geo.bands} fill="var(--accent)" opacity={0.28} />
          <path d={geo.badBands} fill="url(#tl-hatch)" stroke="var(--fail)" strokeWidth={1} />
          <path d={geo.ticks} stroke="var(--pulse)" strokeWidth={1.2} opacity={0.75} />
          <path d={geo.badTicks} stroke="var(--fail)" strokeWidth={2} />
          <path d={geo.msgLines} stroke="var(--accent)" strokeWidth={1.1} opacity={0.85} />
          <path d={geo.msgHeads} fill="var(--accent)" opacity={0.9} />
          <path d={geo.repLines} stroke="var(--reply)" strokeWidth={1.1} opacity={0.8} strokeDasharray="3 2" />
          <path d={geo.repHeads} fill="var(--reply)" opacity={0.9} />

          {/* violations on lanes */}
          {visViolations.map((vv) => {
            const lane = model.violationLane(vv);
            const py = lane ? laneMid(lane) : lanesTop + 10;
            const px = x(vv.t_ns);
            const c = vv.severity === 'warning' ? 'var(--warn)' : 'var(--fail)';
            return <path key={`vd${vv.seq}`} d={`M${px} ${py - 7}l7 7l-7 7l-7 -7z`} fill={c} stroke="var(--bg)" strokeWidth={1.5} />;
          })}

          {/* evidence rings for a selected violation */}
          {[...evidenceSet].map((s) => {
            const ev = model.bySeq.get(s);
            const m = ev && markerFor(ev);
            return m ? <circle key={`ev${s}`} cx={m.px} cy={m.py} r={8} fill="none" stroke="var(--fail)" strokeWidth={1.5} strokeDasharray="2 2" /> : null;
          })}

          {/* flag row */}
          {(() => {
            // Marks and faults share the flag row. Labels are laid out left to right and a label
            // that would collide with the previous one is dropped (its flag stays, and the full
            // text is in the flag's <title>), so dense phases never print over each other.
            type Flag = { key: string; px: number; label: string; fault: boolean };
            const flags: Flag[] = [
              ...model.marks.filter((m) => m.t_ns >= t0 && m.t_ns <= t1)
                .map((m) => ({ key: `mf${m.seq}`, px: x(m.t_ns), label: m.label, fault: false })),
              ...model.faults.filter((f) => f.t_ns >= t0 && f.t_ns <= t1)
                .map((f) => ({
                  key: `ff${f.seq}`, px: x(f.t_ns), fault: true,
                  label: `${f.fault_kind} ${f.msg_id}${f.value !== null && f.value !== undefined ? ` ${f.value}` : ''}`,
                })),
            ].sort((a, b) => a.px - b.px || Number(b.fault) - Number(a.fault)); // fault label wins a tie
            const CHAR_W = 6.4; // 10.5px monospace advance, slightly generous
            let freeFrom = -Infinity;
            return flags.map((fl) => {
              const textX = fl.px + (fl.fault ? 13 : 12);
              const showLabel = textX >= freeFrom && textX + fl.label.length * CHAR_W <= W - RIGHT_PAD + 40;
              if (showLabel) freeFrom = textX + fl.label.length * CHAR_W + 10;
              return (
                <g key={fl.key}>
                  <title>{fl.fault ? `fault: ${fl.label}` : `mark: ${fl.label}`}</title>
                  {fl.fault
                    ? <path d={`M${fl.px} ${AXIS_H + 3}v15M${fl.px} ${AXIS_H + 3}h9l-2 4l2 4h-9z`} stroke="var(--fault)" fill="var(--fault)" strokeWidth={1.2} />
                    : <path d={`M${fl.px} ${AXIS_H + 3}v15M${fl.px} ${AXIS_H + 3}h8l-2 4l2 4h-8`} stroke="var(--mark)" fill="var(--surface-3)" strokeWidth={1.2} />}
                  {showLabel && (
                    <text x={textX} y={AXIS_H + 14} fill={fl.fault ? 'var(--fault)' : 'var(--text-2)'} fontSize={10.5}
                      fontFamily="var(--mono)" fontWeight={fl.fault ? 600 : undefined}>{fl.label}</text>
                  )}
                </g>
              );
            });
          })()}
          {visViolations.map((vv) => {
            const px = x(vv.t_ns);
            return <path key={`vf${vv.seq}`} d={`M${px - 4} ${AXIS_H + 6}h8l-4 9z`} fill={vv.severity === 'warning' ? 'var(--warn)' : 'var(--fail)'} />;
          })}

          {/* selection */}
          {selected && (() => {
            const m = markerFor(selected);
            if (!m) return null;
            const ex = (selected.kind === 'msg' || selected.kind === 'reply') ? model.exchangeByCorr.get(selected.corr) : undefined;
            return (
              <g pointerEvents="none">
                <line x1={m.px} x2={m.px} y1={AXIS_H} y2={miniTop - 4} stroke="var(--accent)" strokeWidth={1} opacity={0.6} />
                {ex && ex.tEnd !== undefined && (
                  <rect x={x(ex.tStart)} y={laneMid(ex.dstLane) - 7} width={Math.max(2, x(ex.tEnd) - x(ex.tStart))} height={14} fill="none" stroke="var(--accent)" strokeWidth={1.5} rx={2} />
                )}
                {ex && ex.msg && <line x1={x(ex.tStart)} x2={x(ex.tStart)} y1={laneMid(ex.srcLane)} y2={laneMid(ex.dstLane)} stroke="var(--accent)" strokeWidth={2.5} />}
                {ex && ex.reply && ex.tEnd !== undefined && <line x1={x(ex.tEnd)} x2={x(ex.tEnd)} y1={laneMid(ex.dstLane)} y2={laneMid(ex.srcLane)} stroke="var(--reply)" strokeWidth={2.5} />}
                <circle cx={m.px} cy={m.py} r={6} fill="var(--bg)" stroke="var(--accent)" strokeWidth={2} />
              </g>
            );
          })()}

          {/* cursor */}
          {cursorX !== null && cursorX >= LABEL_W && (
            <g pointerEvents="none">
              <line x1={cursorX} x2={cursorX} y1={AXIS_H} y2={miniTop - 4} stroke="var(--text-3)" strokeDasharray="1 3" />
              <rect x={cursorX - 42} y={3} width={84} height={18} rx={4} fill="var(--surface-3)" stroke="var(--border-strong)" />
              <text x={cursorX} y={15.5} textAnchor="middle" fill="var(--text)" fontSize={10.5} fontFamily="var(--mono)">{fmtDuration(hover!.t, 4)}</text>
            </g>
          )}
        </g>

        {/* minimap */}
        <rect x={0} y={miniTop} width={W} height={MINI_H} fill="var(--bg-sunken)" />
        <line x1={0} x2={W} y1={miniTop} y2={miniTop} stroke="var(--border)" />
        <text x={12} y={miniTop + 19} fill="var(--text-4)" fontSize={10} fontFamily="var(--mono)" letterSpacing="0.08em">OVERVIEW</text>
        <path d={histogram} fill="var(--text-4)" opacity={0.6} />
        {/* violations and faults as ticks in a thin strip above the traffic histogram, one per
            pixel column, so the histogram and the view window stay readable on dense runs */}
        <path d={miniMarks.err} stroke="var(--fail)" strokeWidth={1.5} />
        <path d={miniMarks.warn} stroke="var(--warn)" strokeWidth={1.5} />
        <path d={miniMarks.fault} stroke="var(--fault)" strokeWidth={1.5} />
        {live && <line x1={miniX(model.endNs)} x2={miniX(model.endNs)} y1={miniTop} y2={H} stroke="var(--accent)" strokeWidth={1.5} />}
        {!isFit && (
          <>
            <rect x={LABEL_W} y={miniTop + 1} width={Math.max(0, miniX(t0) - LABEL_W)} height={MINI_H - 1} fill="var(--bg)" opacity={0.55} pointerEvents="none" />
            <rect x={miniX(t1)} y={miniTop + 1} width={Math.max(0, LABEL_W + plotW - miniX(t1))} height={MINI_H - 1} fill="var(--bg)" opacity={0.55} pointerEvents="none" />
          </>
        )}
        <rect
          x={miniX(t0)} y={miniTop + 2} width={Math.max(4, miniX(t1) - miniX(t0))} height={MINI_H - 4} rx={3}
          fill="var(--accent-weak)" stroke="var(--accent)" strokeWidth={isFit ? 1 : 1.5} opacity={isFit ? 0.6 : 1}
        />
      </svg>

      {/* Zoom controls sit in the label gutter of the flag row so they never cover plotted events. */}
      <div style={{ position: 'absolute', top: AXIS_H + (FLAG_H - 20) / 2, left: LABEL_W - 72, display: 'flex', gap: 2 }}>
        <button className="icon-btn" style={{ width: 20, height: 20 }} onClick={() => zoomAround(0.6)} aria-label="Zoom in (+)" title="Zoom in (+)"><ZoomIn size={13} /></button>
        <button className="icon-btn" style={{ width: 20, height: 20 }} onClick={() => zoomAround(1 / 0.6)} aria-label="Zoom out (-)" title="Zoom out (-)"><ZoomOut size={13} /></button>
        <button className="icon-btn" style={{ width: 20, height: 20 }} onClick={() => setView(null)} aria-label="Fit whole run (0)" title="Fit whole run (0)" aria-pressed={isFit}><Maximize2 size={12} /></button>
      </div>

      {hover?.ev && <Tooltip hover={hover} width={W} model={model} deadlineNs={deadlineNs} />}
    </div>
  );
}

function Tooltip({ hover, width, model, deadlineNs }: {
  hover: Hover; width: number; model: RunModel; deadlineNs: (service: string, msgId: string) => number | null;
}) {
  const ev = hover.ev!;
  const left = Math.min(hover.x + 14, width - 330);
  const top = hover.y + 14;
  let title = '';
  const rows: string[] = [];
  switch (ev.kind) {
    case 'msg': {
      const ex = model.exchangeByCorr.get(ev.corr);
      title = ev.msg_id;
      rows.push(`${ev.src?.comp ?? '?'} → ${ex?.dstLane ?? ev.service}`);
      if (ev.src?.prio !== undefined) rows.push(`sender prio ${ev.src.prio} · ${ev.size} B`);
      if (ex?.latencyNs !== undefined) {
        const dl = deadlineNs(ev.service, ev.msg_id);
        rows.push(`reply in ${fmtDuration(ex.latencyNs)}${dl ? ` / deadline ${fmtDuration(dl)}` : ''}`);
      } else rows.push('awaiting reply');
      break;
    }
    case 'reply': {
      const ex = model.exchangeByCorr.get(ev.corr);
      title = `${ev.msg_id} ← ${ex?.msgId ?? ''}`;
      rows.push(`latency ${fmtDuration(ev.latency_ns)} · status ${ev.status}`);
      break;
    }
    case 'pulse':
      title = `${ev.pulse_id} pulse`;
      rows.push(`code ${ev.code} · value ${ev.value}`);
      if (ev.interval_ns !== undefined) rows.push(`interval ${fmtDuration(ev.interval_ns)}`);
      break;
    case 'violation':
      title = `${ev.rule} · ${ev.msg_id}`;
      rows.push(ev.message);
      break;
    case 'fault':
      title = `fault ${ev.fault_kind}`;
      rows.push(`${ev.msg_id} on ${ev.service}${ev.value !== null ? ` · value ${ev.value}` : ''}`);
      break;
    case 'mark':
      title = 'mark';
      rows.push(ev.label);
      break;
    default:
      title = ev.kind;
  }
  return (
    <div className="timeline-tip" style={{ left, top }}>
      <div className="tt-head">
        <span className={`kind-tag kind-${ev.kind}`}>{ev.kind === 'violation' ? 'viol' : ev.kind}</span>
        <span>{title}</span>
        <span className="dim" style={{ marginLeft: 'auto' }}>#{ev.seq}</span>
      </div>
      {rows.map((r, i) => <div key={i} className="tt-row">{r}</div>)}
      <div className="tt-row dim">t = {fmtDuration(ev.t_ns, 4)}</div>
    </div>
  );
}
