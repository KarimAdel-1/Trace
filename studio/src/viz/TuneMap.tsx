/* The priority map of a tune: for every tested priority, the slowest reply of each message as a
 * share of its deadline, with the range that met every contract shaded. One axis: 100% is the
 * deadline for every message, whatever its deadline is in microseconds. */
import { useEffect, useMemo, useState } from 'react';
import type { Tune, TunePoint, TunePointStatus } from '../types';
import { fmtUs } from '../lib/format';
import { useElementSize } from '../lib/hooks';

const STATUS: Record<TunePointStatus, { word: string; color: string }> = {
  safe: { word: 'every contract met', color: 'var(--pass)' },
  mixed: { word: 'failed in some runs', color: 'var(--warn)' },
  broken: { word: 'breaks a contract', color: 'var(--fail)' },
  invalid: { word: 'not measured', color: 'var(--text-4)' },
};

export function statusWord(s: TunePointStatus): string {
  return STATUS[s].word;
}

/** Status mark with a distinct shape per state, so it reads without colour. */
export function StatusMark({ status, x = 0, y = 0, r = 7 }: { status: TunePointStatus; x?: number; y?: number; r?: number }) {
  const k = r * 0.42;
  return (
    <g transform={`translate(${x} ${y})`}>
      <circle r={r} fill={STATUS[status].color} />
      <path fill="none" stroke="var(--surface)" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round"
        d={status === 'safe' ? `M${-k} 0.3 L${-k * 0.2} ${k * 0.85} L${k} ${-k * 0.8}`
          : status === 'broken' ? `M${-k * 0.8} ${-k * 0.8} L${k * 0.8} ${k * 0.8} M${k * 0.8} ${-k * 0.8} L${-k * 0.8} ${k * 0.8}`
            : `M${-k} 0 H${k}`} />
    </g>
  );
}

/** Slowest reply across all runs at this priority. */
export function worstAt(p: TunePoint, msg: string): { us: number; pct: number; late: number; n: number } | null {
  let out: { us: number; pct: number; late: number; n: number } | null = null;
  for (const t of p.trials) {
    const l = t.latency[msg];
    if (!l) continue;
    out ??= { us: 0, pct: 0, late: 0, n: 0 };
    out.late += l.late;
    out.n += l.n;
    if (l.worst_us >= out.us) {
      out.us = l.worst_us;
      out.pct = (l.worst_us / l.deadline_us) * 100;
    }
  }
  return out;
}

/** Messages with a deadline that ever came near it; the rest would be a flat line at zero. */
export function chartedMessages(tune: Tune): string[] {
  const peak = new Map<string, number>();
  for (const p of tune.points) {
    for (const t of p.trials) {
      for (const [m, l] of Object.entries(t.latency)) peak.set(m, Math.max(peak.get(m) ?? 0, l.worst_us / l.deadline_us));
    }
  }
  return [...peak].filter(([, v]) => v >= 0.25).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([m]) => m);
}

const SERIES = ['var(--series-1)', 'var(--series-2)'];
const PAD = { l: 54, r: 20, t: 30 };
const PLOT_H = 270;

export function TuneMap({ tune, onOpen }: { tune: Tune; onOpen: (p: TunePoint) => void }) {
  const [ref, size] = useElementSize<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const width = Math.max(460, size.width);
  const plotW = width - PAD.l - PAD.r;
  const lo = Math.min(tune.lo, ...tune.points.map((p) => p.value));
  const hi = Math.max(tune.hi, ...tune.points.map((p) => p.value));
  const x = (v: number) => PAD.l + ((v - lo + 0.75) / (hi - lo + 1.5)) * plotW;
  const messages = useMemo(() => chartedMessages(tune), [tune]);

  const peak = Math.max(100, ...tune.points.flatMap((p) => messages.map((m) => worstAt(p, m)?.pct ?? 0)));
  const step = peak > 800 ? 500 : peak > 400 ? 200 : 100;
  const yMax = Math.min(2000, Math.max(200, Math.ceil((peak * 1.06) / step) * step));
  const y = (pct: number) => PAD.t + PLOT_H - (Math.min(pct, yMax) / yMax) * PLOT_H;
  const ticks = Array.from({ length: Math.floor(yMax / step) + 1 }, (_, i) => i * step);
  const bottom = PAD.t + PLOT_H;
  const statusY = bottom + 18;
  const axisY = statusY + 26;
  const railY = axisY + 16;

  // Who else runs where, and what the contract asks for: the landscape the component moves through.
  const markers = [
    ...tune.known.map((k) => ({ v: k.priority, text: k.components.join(', '), kind: 'comp' as const })),
    ...tune.minimums.map((m) => ({ v: m.min_sender_priority, text: 'contract minimum', kind: 'min' as const })),
    ...(tune.current !== null ? [{ v: tune.current, text: `${tune.component} today`, kind: 'now' as const }] : []),
  ].filter((m) => m.v >= lo && m.v <= hi).sort((a, b) => a.v - b.v);
  const rowEnd: number[] = [];
  const placed = markers.map((m) => {
    const w = m.text.length * 6.9 + 10;
    const cx = Math.min(Math.max(x(m.v), PAD.l + w / 2 - 20), width - w / 2);
    let row = rowEnd.findIndex((e) => e < cx - w / 2);
    if (row < 0) row = rowEnd.length;
    rowEnd[row] = cx + w / 2;
    return { ...m, cx, row };
  });
  const height = railY + 14 + rowEnd.length * 16 + 4;

  const byValue = tune.points;
  const hp = hover === null ? undefined : byValue.find((p) => p.value === hover);
  const nearest = (clientX: number, el: Element): number | null => {
    const mx = clientX - el.getBoundingClientRect().left;
    let best: TunePoint | null = null;
    for (const p of byValue) if (!best || Math.abs(x(p.value) - mx) < Math.abs(x(best.value) - mx)) best = p;
    return best ? best.value : null;
  };
  const onKey = (e: React.KeyboardEvent) => {
    const i = byValue.findIndex((p) => p.value === hover);
    if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
      e.preventDefault();
      const n = e.key === 'ArrowRight' ? i + 1 : (i < 0 ? byValue.length : i) - 1;
      setHover(byValue[Math.min(byValue.length - 1, Math.max(0, n))]?.value ?? null);
    } else if (e.key === 'Enter' && hp) onOpen(hp);
  };

  const band = tune.band;
  // The band reaches halfway to the failing neighbours: the boundary itself lies in between.
  const bx0 = band ? (x(band.lo) + x(tune.below ? Math.max(tune.below.value, band.lo - 1) : band.lo - 1)) / 2 : 0;
  const bx1 = band ? (x(band.hi) + x(tune.above ? Math.min(tune.above.value, band.hi + 1) : band.hi + 1)) / 2 : 0;
  const endLabel = messages.map((m) => {
    const pts = byValue.map((p) => ({ p, w: worstAt(p, m) })).filter((q) => q.w);
    const top = pts.reduce<{ p: TunePoint; w: NonNullable<ReturnType<typeof worstAt>> } | null>(
      (a, q) => (!a || q.w!.pct > a.w.pct ? { p: q.p, w: q.w! } : a), null);
    return { m, top };
  });

  // Narrow screens show part of the map: start at the part that answers the question.
  const middle = band ? (bx0 + bx1) / 2 : 0;
  useEffect(() => {
    if (ref.current && middle) ref.current.scrollLeft = middle - ref.current.clientWidth * 0.6;
  }, [middle, size.width, ref]);

  const describe = `Slowest reply as a share of its deadline against the priority of ${tune.component}. `
    + (band ? `Every contract was met from ${band.lo} to ${band.hi}.` : 'No priority met every contract.');

  return (
    <div className="tune-map" ref={ref}>
      <div className="tune-legend">
        {messages.map((m, i) => (
          <span key={m}><svg width={18} height={10} aria-hidden><line x1={1} x2={17} y1={5} y2={5} stroke={SERIES[i]} strokeWidth={2} /><circle cx={9} cy={5} r={4} fill={SERIES[i]} /></svg>{m}, slowest reply</span>
        ))}
        {(['safe', 'mixed', 'broken'] as const).filter((s) => s !== 'mixed' || byValue.some((p) => p.status === 'mixed')).map((s) => (
          <span key={s}><svg width={14} height={14} aria-hidden><StatusMark status={s} x={7} y={7} r={6.5} /></svg>{statusWord(s)}</span>
        ))}
      </div>
      <svg width={width} height={height} role="img" aria-label={describe} tabIndex={0}
        style={{ display: 'block', cursor: hp ? 'pointer' : 'default' }}
        onPointerMove={(e) => setHover(nearest(e.clientX, e.currentTarget))} onPointerLeave={() => setHover(null)}
        onBlur={() => setHover(null)} onKeyDown={onKey} onClick={() => hp && onOpen(hp)}>
        {band && (
          <g>
            <rect x={bx0} y={PAD.t} width={bx1 - bx0} height={PLOT_H} fill="var(--pass)" opacity={0.13} />
            <text x={(bx0 + bx1) / 2} y={PAD.t - 11} textAnchor="middle" className="tm-band">
              {band.lo === band.hi ? `safe at ${band.lo}` : `safe ${band.lo} to ${band.hi}`}
            </text>
          </g>
        )}
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.l} x2={width - PAD.r} y1={y(t)} y2={y(t)} stroke="var(--grid-strong)" />
            <text x={PAD.l - 8} y={y(t) + 4} textAnchor="end" className="tm-tick">{t}%</text>
          </g>
        ))}
        {placed.map((m) => (
          <line key={`g${m.kind}${m.v}${m.text}`} x1={x(m.v)} x2={x(m.v)} y1={PAD.t} y2={bottom}
            stroke={m.kind === 'comp' ? 'var(--border-strong)' : 'transparent'} />
        ))}
        <line x1={PAD.l} x2={width - PAD.r} y1={y(100)} y2={y(100)} stroke="var(--text-2)" strokeWidth={1.5} strokeDasharray="6 4" />
        <text x={width - PAD.r} y={y(100) - 7} textAnchor="end" className="tm-ref">deadline, 100%</text>
        {hp && <line x1={x(hp.value)} x2={x(hp.value)} y1={PAD.t} y2={bottom} stroke="var(--text-3)" />}
        {messages.map((m, i) => {
          const pts = byValue.map((p) => ({ v: p.value, w: worstAt(p, m) })).filter((q) => q.w !== null);
          return (
            <g key={m}>
              <polyline fill="none" stroke={SERIES[i]} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round"
                points={pts.map((q) => `${x(q.v)},${y(q.w!.pct)}`).join(' ')} />
              {pts.map((q) => (
                <circle key={q.v} cx={x(q.v)} cy={y(q.w!.pct)} r={q.v === hover ? 6 : 4.5} fill={SERIES[i]} stroke="var(--surface)" strokeWidth={2} />
              ))}
            </g>
          );
        })}
        {endLabel.map(({ m, top }) => top && (
          <text key={m} x={x(top.p.value)} y={y(top.w.pct) - 11} className="tm-direct"
            textAnchor={x(top.p.value) > width - 130 ? 'end' : x(top.p.value) < PAD.l + 90 ? 'start' : 'middle'}>{m}</text>
        ))}
        {byValue.map((p) => <StatusMark key={p.value} status={p.status} x={x(p.value)} y={statusY} r={p.value === hover ? 8 : 7} />)}
        {tune.state === 'running' && tune.next !== null && (
          <circle className="tm-next" cx={x(tune.next)} cy={statusY} r={9} fill="none" stroke="var(--accent)" strokeWidth={2} />
        )}
        {byValue.length === 0 && (
          <text x={PAD.l + plotW / 2} y={PAD.t + PLOT_H / 2 + 34} textAnchor="middle" className="tm-ref">
            {tune.state === 'running' ? 'The first run is in progress' : 'No priority was measured'}
          </text>
        )}
        {Array.from({ length: Math.floor(hi / 5) - Math.ceil(lo / 5) + 1 }, (_, i) => (Math.ceil(lo / 5) + i) * 5).map((v) => (
          <text key={v} x={x(v)} y={axisY} textAnchor="middle" className="tm-tick">{v}</text>
        ))}
        {placed.map((m) => (
          <g key={`${m.kind}${m.v}${m.text}`}>
            <path d={`M${x(m.v)} ${railY - 10} l4 6 h-8 z`} fill={m.kind === 'now' ? 'var(--accent)' : m.kind === 'min' ? 'var(--text-2)' : 'var(--text-4)'} />
            <text x={m.cx} y={railY + 9 + m.row * 16} textAnchor="middle" className={`tm-mark ${m.kind}`}>{m.text}</text>
          </g>
        ))}
      </svg>
      {hp && (
        <div className="tm-tip" role="status"
          style={x(hp.value) > width * 0.6 ? { right: width - x(hp.value) + 14 } : { left: x(hp.value) + 14 }}>
          <div className="h"><b>Priority {hp.value}</b><span>{statusWord(hp.status)}</span></div>
          {messages.map((m, i) => {
            const w = worstAt(hp, m);
            return w && (
              <div className="r" key={m}>
                <svg width={14} height={4} aria-hidden><line x1={0} x2={14} y1={2} y2={2} stroke={SERIES[i]} strokeWidth={2} /></svg>
                <b>{fmtUs(w.us)}</b><span>{m}, {Math.round(w.pct)}% of its deadline</span>
              </div>
            );
          })}
          <div className="f">{hp.trials.length === 1 ? '1 run' : `${hp.trials.length} runs`}. Click to open {hp.status === 'safe' ? 'the latest' : 'a failing one'}.</div>
        </div>
      )}
      <div className="tm-axis">Priority of {tune.component}, against the other threads in the system</div>
    </div>
  );
}
