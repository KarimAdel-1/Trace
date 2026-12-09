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
  // stable order: requests with deadlines first, then by name
  const series = useMemo(() => [...model.latency.values()]
    .filter((s) => s.msgId !== '?')
    .sort((a, b) => Number(deadlineNs(b.service, b.msgId) !== null) - Number(deadlineNs(a.service, a.msgId) !== null) || a.msgId.localeCompare(b.msgId)),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [version, model.latency.size]);

  return (
    <div className="latency-scroll" ref={ref}>
      {series.length === 0 ? (
        <EmptyState icon={<Activity size={18} />} title="No replies yet">
          Latency appears here as soon as the first request is answered.
        </EmptyState>
      ) : series.map((s) => (
        <LatencyCard key={s.key} s={s} width={Math.max(240, size.width - 24)} spanNs={Math.max(spanNs, model.endNs)}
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
  const H = 96;
  const padL = 46;
  const padR = 8;
  const padT = 8;
  const padB = 16;
  const plotW = width - padL - padR;
  const plotH = H - padT - padB;
  const [hover, setHover] = useState<{ i: number; px: number; py: number } | null>(null);

  const stats = useMemo(() => {
    const lat = s.points.map((p) => p.latencyNs).sort((a, b) => a - b);
    const misses = deadline ? s.points.filter((p) => p.latencyNs > deadline).length : 0;
    return { n: lat.length, p50: quantile(lat, 0.5), p99: quantile(lat, 0.99), max: lat[lat.length - 1] ?? 0, misses };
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
      const seg = `M${px} ${py}m-1.6 -1.6h3.2v3.2h-3.2z`;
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
        <span className="id">{s.msgId}</span>
        <span className="svc">{s.service}</span>
        <span className="lat-stats">
          <span>n <b>{stats.n}</b></span>
          <span>p50 <b>{fmtDuration(stats.p50)}</b></span>
          <span>p99 <b>{fmtDuration(stats.p99)}</b></span>
          <span>max <b className={deadline !== null && stats.max > deadline ? 'fail' : ''}>{fmtDuration(stats.max)}</b></span>
          {deadline !== null && <span>miss <b className={stats.misses ? 'fail' : ''}>{stats.misses}</b></span>}
        </span>
      </div>
      <svg width={width} height={H} role="img" style={{ display: 'block', cursor: hp ? 'pointer' : 'default' }}
        aria-label={`${s.msgId} reply latency: max ${fmtDuration(stats.max)}${deadline ? `, deadline ${fmtDuration(deadline)}, ${stats.misses} misses` : ''}`}
        onPointerMove={onMove} onPointerLeave={() => setHover(null)}
        onClick={() => hp && onSelect(hp.replySeq)}>
        <rect x={padL} y={padT} width={plotW} height={plotH} fill="var(--bg-sunken)" rx={3} />
        {yt.ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={padL + plotW} y1={y(t)} y2={y(t)} stroke="var(--grid-strong)" />
            <text x={padL - 6} y={y(t) + 3.5} textAnchor="end" fill="var(--text-4)" fontSize={9.5} fontFamily="var(--mono)">{fmtDuration(t, 2)}</text>
          </g>
        ))}
        {deadline !== null && (
          <g>
            <rect x={padL} y={padT} width={plotW} height={Math.max(0, y(deadline) - padT)} fill="var(--fail-weak)" opacity={0.55} />
            <line x1={padL} x2={padL + plotW} y1={y(deadline)} y2={y(deadline)} stroke="var(--fail)" strokeDasharray="5 3" strokeWidth={1.2} />
            <text x={padL + plotW - 4} y={y(deadline) - 4} textAnchor="end" fill="var(--fail)" fontSize={10} fontFamily="var(--mono)" fontWeight={600}>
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
              <rect width={140} height={24} rx={4} fill="var(--surface-3)" stroke="var(--border-strong)" />
              <text x={8} y={16} fill="var(--text)" fontSize={10.5} fontFamily="var(--mono)">
                #{hp.replySeq} · {fmtDuration(hp.latencyNs)}
              </text>
            </g>
          </g>
        )}
        <text x={padL} y={H - 3} fill="var(--text-4)" fontSize={9.5} fontFamily="var(--mono)">0</text>
        <text x={padL + plotW} y={H - 3} textAnchor="end" fill="var(--text-4)" fontSize={9.5} fontFamily="var(--mono)">{fmtDuration(spanNs, 2)}</text>
      </svg>
    </div>
  );
}
