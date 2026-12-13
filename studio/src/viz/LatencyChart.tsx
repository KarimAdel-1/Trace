/* Reply latency per request type over run time, against the contract's reply_within_us deadline. */
import { useMemo, useState } from 'react';
import type { LatencySeries, RunModel } from '../lib/runModel';
import { fmtDuration, niceTicks } from '../lib/format';
import { useElementSize } from '../lib/hooks';
import { EmptyState } from '../components/ui';
import { Activity } from 'lucide-react';

interface Props {
  model: RunModel;
  version: number;
  spanNs: number;
  deadlineNs: (service: string, msgId: string) => number | null;
  selectedSeq: number | null;
  onSelect: (seq: number) => void;
}

export function LatencyCharts({ model, version, spanNs, deadlineNs, selectedSeq, onSelect }: Props) {
  const [ref, size] = useElementSize<HTMLDivElement>();
  const lateCount = (s: LatencySeries) => { const d = deadlineNs(s.service, s.msgId); return d === null ? 0 : s.points.filter((p) => p.latencyNs > d).length; };
  // most late replies first, then the busiest messages
  const series = useMemo(() => [...model.latency.values()]
    .filter((s) => s.msgId !== '?')
    .sort((a, b) => lateCount(b) - lateCount(a) || b.points.length - a.points.length || a.msgId.localeCompare(b.msgId)),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [version, model.latency.size]);

  return (
    <div className="latency-scroll" ref={ref}>
      {series.length === 0 ? (
        <EmptyState icon={<Activity size={18} />} title="No replies yet">
          Times appear here as soon as the first request is answered.
        </EmptyState>
      ) : series.map((s) => (
        <LatencyCard key={s.key} s={s} width={Math.max(240, size.width)} spanNs={Math.max(spanNs, model.endNs)}
          deadline={deadlineNs(s.service, s.msgId)} selectedSeq={selectedSeq} onSelect={onSelect} version={version} />
      ))}
    </div>
  );
}

function quantile(sorted: number[], q: number): number {
  if (!sorted.length) return 0;
  const i = Math.min(sorted.length - 1, Math.max(0, Math.ceil(q * sorted.length) - 1));
  return sorted[i];
}

function LatencyCard({ s, width, spanNs, deadline, selectedSeq, onSelect, version }: {
  s: LatencySeries; width: number; spanNs: number; deadline: number | null; selectedSeq: number | null;
  onSelect: (seq: number) => void; version: number;
}) {
  const H = 168;
  const padL = 58;
  const padR = 8;
  const padT = 10;
  const padB = 24;
  const plotW = width - padL - padR;
  const plotH = H - padT - padB;
  const [hover, setHover] = useState<{ i: number; px: number; py: number } | null>(null);

  const stats = useMemo(() => {
    const lat = s.points.map((p) => p.latencyNs).sort((a, b) => a - b);
    const misses = deadline ? s.points.filter((p) => p.latencyNs > deadline).length : 0;
    return { n: lat.length, p50: quantile(lat, 0.5), max: lat[lat.length - 1] ?? 0, misses };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, s.points.length, deadline]);

  const yMax = Math.max(deadline ? deadline * 1.35 : 0, stats.max * 1.1, 1000);
  const x = (t: number) => padL + (t / spanNs) * plotW;
  const y = (v: number) => padT + plotH - (Math.min(v, yMax) / yMax) * plotH;
  const yt = niceTicks(0, yMax, 3);

  const paths = useMemo(() => {
    let ok = '';
    let bad = '';
    for (const p of s.points) {
      const px = x(p.t).toFixed(1);
      const py = y(p.latencyNs).toFixed(1);
      const over = (deadline !== null && p.latencyNs > deadline) || p.cited;
      const seg = `M${px} ${py}m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0z`;
      if (over) bad += seg;
      else ok += seg;
    }
    return { ok, bad };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, s.points.length, width, spanNs, yMax, deadline]);

  const sel = selectedSeq !== null ? s.points.find((p) => p.replySeq === selectedSeq || p.msgSeq === selectedSeq) : undefined;

  const onMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - r.left;
    const my = e.clientY - r.top;
    let best = -1;
    let bd = 64;
    s.points.forEach((p, i) => {
      const dx = x(p.t) - mx;
      const dy = y(p.latencyNs) - my;
      const d = dx * dx + dy * dy;
      if (d < bd) { bd = d; best = i; }
    });
    setHover(best >= 0 ? { i: best, px: x(s.points[best].t), py: y(s.points[best].latencyNs) } : null);
  };

  const hp = hover ? s.points[hover.i] : undefined;

  return (
    <div className="lat-card">
      <div className="lat-head">
        <h3>{s.msgId}</h3>
        <span className="lat-stats">
          <span>Typical <b>{fmtDuration(stats.p50)}</b></span>
          <span>Slowest <b className={deadline !== null && stats.max > deadline ? 'bad-text' : ''}>{fmtDuration(stats.max)}</b></span>
          {deadline !== null && <span>Late <b className={stats.misses ? 'bad-text' : ''}>{stats.misses} of {stats.n}</b></span>}
        </span>
      </div>
      <svg width={width} height={H} role="img" style={{ display: 'block', cursor: hp ? 'pointer' : 'default' }}
        aria-label={`${s.msgId} reply latency: max ${fmtDuration(stats.max)}${deadline ? `, deadline ${fmtDuration(deadline)}, ${stats.misses} misses` : ''}`}
        onPointerMove={onMove} onPointerLeave={() => setHover(null)}
        onClick={() => hp && onSelect(hp.replySeq)}>
        <rect x={padL} y={padT} width={plotW} height={plotH} fill="var(--bg-sunken)" rx={10} />
        {yt.ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={padL + plotW} y1={y(t)} y2={y(t)} stroke="var(--grid-strong)" />
            <text x={padL - 8} y={y(t) + 4} textAnchor="end" fill="var(--text-3)" fontSize={11}>{fmtDuration(t, 2)}</text>
          </g>
        ))}
        {deadline !== null && (
          <g>
            <rect x={padL} y={padT} width={plotW} height={Math.max(0, y(deadline) - padT)} fill="var(--fail-weak)" opacity={0.55} />
            <line x1={padL} x2={padL + plotW} y1={y(deadline)} y2={y(deadline)} stroke="var(--fail)" strokeDasharray="5 4" strokeWidth={1.5} />
            <text x={padL + plotW - 8} y={y(deadline) - 6} textAnchor="end" fill="var(--text-2)" fontSize={11.5} fontWeight={600}>
              deadline {fmtDuration(deadline)}
            </text>
          </g>
        )}
        <path d={paths.ok} fill="var(--accent)" opacity={0.85} />
        <path d={paths.bad} fill="var(--fail)" />
        {sel && <circle cx={x(sel.t)} cy={y(sel.latencyNs)} r={5} fill="none" stroke="var(--text)" strokeWidth={1.5} />}
        {hp && hover && (
          <g pointerEvents="none">
            <circle cx={hover.px} cy={hover.py} r={4.5} fill="none" stroke="var(--accent-strong)" strokeWidth={1.5} />
            <g transform={`translate(${Math.min(hover.px + 8, width - 150)}, ${Math.max(padT, hover.py - 30)})`}>
              <rect width={140} height={26} rx={13} fill="var(--surface-3)" stroke="var(--border-strong)" />
              <text x={70} y={17} textAnchor="middle" fill="var(--text)" fontSize={11.5}>
                {fmtDuration(hp.latencyNs)}
              </text>
            </g>
          </g>
        )}
        <text x={padL} y={H - 6} fill="var(--text-3)" fontSize={11}>start</text>
        <text x={padL + plotW} y={H - 6} textAnchor="end" fill="var(--text-3)" fontSize={11}>{fmtDuration(spanNs, 2)}</text>
      </svg>
    </div>
  );
}
