/* Why a reply was late: which thread had the CPU while the client waited, from the QNX kernel trace. */
import { useEffect, useState } from 'react';
import { Cpu } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import type { Why, WhyGroup } from '../types';
import { fmtUs } from '../lib/format';
import { useElementSize } from '../lib/hooks';
import { Spinner } from '../components/ui';

const OWN = ['trace-agent', 'tracelogger'];

function laneColor(process: string, role: string): string {
  if (OWN.includes(process)) return 'var(--text-4)';
  return role === 'other' ? 'var(--series-2)' : 'var(--series-1)';
}

export function WhyLanes({ why }: { why: Why }) {
  const [ref, size] = useElementSize<HTMLDivElement>();
  const [tip, setTip] = useState<{ x: number; text: string } | null>(null);
  const width = Math.max(300, size.width);
  const narrow = width < 560;
  const left = narrow ? 122 : 176;
  const row = narrow ? 21 : 25;
  const bar = narrow ? 13 : 16;
  const { from_us: lo, to_us: hi, end_us: end, threads } = why.lanes;
  const x = (us: number) => left + ((us - lo) / (hi - lo)) * (width - left - 6);
  const bottom = threads.length * row + 6;
  // A deadline close to the start would print over the first label, so the two lean apart.
  const close = why.deadline_us !== null && x(why.deadline_us) - x(0) < 130;
  const marks: { us: number; label: string; anchor: 'start' | 'middle' | 'end' }[] = [
    { us: 0, label: narrow ? 'sent' : `${why.client} sends`, anchor: close ? 'end' : 'middle' },
    ...(why.deadline_us !== null && why.deadline_us < hi ? [{ us: why.deadline_us, label: narrow ? 'deadline' : `deadline ${fmtUs(why.deadline_us)}`, anchor: close ? 'start' as const : 'middle' as const }] : []),
    { us: end, label: narrow ? 'back' : `${why.client} continues, ${fmtUs(end)}`, anchor: narrow ? 'middle' : 'end' },
  ];
  return (
    <div className="why-lanes" ref={ref}>
      <svg width={width} height={bottom + 20} role="img" aria-label={why.sentence} onPointerLeave={() => setTip(null)}>
        {threads.map((t, i) => {
          const y = i * row + 4;
          const n = new Map<number, number>();
          for (const s of t.segments) if (s.state !== 'blocked') n.set(s.priority, (n.get(s.priority) ?? 0) + s.to_us - s.from_us);
          const prio = [...n].sort((a, b) => b[1] - a[1])[0]?.[0];
          const color = laneColor(t.process, t.role);
          return (
            <g key={i}>
              <line x1={left} x2={width - 6} y1={y + bar / 2} y2={y + bar / 2} stroke="var(--grid-strong)" />
              <text x={left - 10} y={y + bar / 2 + 4} textAnchor="end" className="why-name">
                {t.process}<tspan className="why-prio"> {prio ?? ''}</tspan>
              </text>
              {t.segments.map((s, k) => s.state === 'blocked' ? (
                <g key={k} onPointerEnter={() => setTip({ x: x((s.from_us + s.to_us) / 2), text: `${t.process} (${t.thread}) blocked, waiting ${s.what} for ${fmtUs(s.to_us - s.from_us)}` })}>
                  <rect x={x(s.from_us)} width={Math.max(0.8, x(s.to_us) - x(s.from_us))} y={y} height={bar} rx={2} className="why-blocked" />
                  {x(s.to_us) - x(s.from_us) > 60 + 7 * (s.what ?? '').length && (
                    <text x={x((s.from_us + s.to_us) / 2)} y={y + bar / 2 + 4} textAnchor="middle" className="why-mark">waiting {s.what}</text>
                  )}
                </g>
              ) : (
                <rect key={k} x={x(s.from_us)} width={Math.max(0.8, x(s.to_us) - x(s.from_us))}
                  y={s.state === 'running' ? y : y + bar / 2 - 3} height={s.state === 'running' ? bar : 6} rx={1.5}
                  fill={color} opacity={s.state === 'running' ? 1 : 0.42}
                  onPointerEnter={() => setTip({ x: x((s.from_us + s.to_us) / 2), text: `${t.process} (${t.thread}) ${s.state === 'running' ? 'running' : 'ready, waiting for the CPU'} at priority ${s.priority} for ${fmtUs(s.to_us - s.from_us)}` })} />
              ))}
            </g>
          );
        })}
        {marks.map((m) => (
          <g key={m.label}>
            <line x1={x(m.us)} x2={x(m.us)} y1={0} y2={bottom} stroke="var(--text-2)" strokeWidth={m.label.startsWith('deadline') ? 1.5 : 1}
              strokeDasharray={m.label.startsWith('deadline') ? '6 4' : undefined} />
            <text x={m.us === end && m.anchor === 'end' ? Math.min(x(m.us) + 60, width - 6) : x(m.us)} y={bottom + 14} textAnchor={m.anchor} className="why-mark">{m.label}</text>
          </g>
        ))}
      </svg>
      {tip && <div className="why-tip" style={tip.x > width / 2 ? { right: width - tip.x } : { left: tip.x }}>{tip.text}</div>}
      <div className="tune-legend why-legend">
        <span><i style={{ background: 'var(--series-1)' }} />this request</span>
        <span><i style={{ background: 'var(--series-2)' }} />other threads</span>
        <span><i style={{ background: 'var(--text-4)' }} />Trace itself</span>
        <span><i className="thin" />thin: ready, waiting for the CPU</span>
        {threads.some((t) => t.segments.some((s) => s.state === 'blocked')) && <span><i className="dashed" />dashed: blocked, waiting for something else</span>}
      </div>
    </div>
  );
}

/** Facts under the picture: both clocks, the split of the wait, and Trace's own share. */
export function WhyFacts({ why }: { why: Why }) {
  return (
    <p className="why-facts">
      {why.server} ran for <b>{fmtUs(why.server_ran_us)}</b> and waited for the CPU for <b>{fmtUs(why.ready_us)}</b>
      {why.own_us > 0 && <>, of which Trace's own load was <b>{fmtUs(why.own_us)}</b></>}.
      {why.verdict === 'blocked' && why.waits.length > 0 && <> It waited {why.waits[0].what} for <b>{fmtUs(why.waits[0].us)}</b>.</>}
      {' '}The kernel trace and Trace agree on the delay: <b>{(why.kernel_us / 1000).toFixed(3)} ms</b> and <b>{(why.trace_us / 1000).toFixed(3)} ms</b>.
    </p>
  );
}

export function WhyPanel({ runId, onSelect }: { runId: string; onSelect: (seq: number) => void }) {
  const [groups, setGroups] = useState<WhyGroup[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pick, setPick] = useState(0);
  const [why, setWhy] = useState<Why | null>(null);
  useEffect(() => {
    let alive = true;
    setGroups(null); setError(null); setWhy(null); setPick(0);
    getApi().then((api) => api.whySummary(runId))
      .then((g) => { if (alive) setGroups(g.filter((x) => x.verdict !== 'unexplained')); })
      .catch((e) => { if (alive) setError(errorMessage(e)); });
    return () => { alive = false; };
  }, [runId]);
  const seq = groups?.[pick]?.example_seq;
  useEffect(() => {
    if (seq === undefined) return;
    let alive = true;
    getApi().then((api) => api.why(runId, seq)).then((w) => { if (alive) setWhy(w); }).catch((e) => { if (alive) setError(errorMessage(e)); });
    return () => { alive = false; };
  }, [runId, seq]);

  if (error) return <div className="callout" style={{ flex: 'none' }}><Cpu size={14} /><span>Why it was late: {error}.</span></div>;
  if (groups && groups.length === 0) return null;
  const g = groups?.[pick];
  const need = why?.needs_priority;
  return (
    <section className="panel why-panel" aria-label="Why it was late">
      <div className="panel-head">
        <Cpu size={14} style={{ color: 'var(--text-3)' }} />
        <h2 className="panel-title">Why it was late</h2>
        <span className="meta">from the QNX kernel trace</span>
        <span className="spacer" />
        {groups && groups.length > 1 && (
          <span className="row" role="group" aria-label="Causes">
            {groups.map((x, i) => (
              <button key={x.example_seq} className={`btn btn-sm${i === pick ? ' active' : ''}`} aria-pressed={i === pick} onClick={() => setPick(i)}>
                {x.process ?? x.verdict} ×{x.count}
              </button>
            ))}
          </span>
        )}
      </div>
      <div className="panel-body">
        {!why ? <div className="row muted"><Spinner /> Reading the kernel trace</div> : (
          <>
            <p className="why-sentence">{why.sentence}</p>
            <WhyLanes why={why} />
            <WhyFacts why={why} />
            <p className="why-facts">
              Shown: <button className="seq-link" onClick={() => onSelect(why.violation_seq)}>#{why.violation_seq}</button>
              {g && g.count > 1 ? `, one of ${g.count} late ${g.message} replies with this cause.` : '.'}
              {need && <> To stay ahead of {need.process}, {need.component} has to send above priority {need.above}.</>}
            </p>
          </>
        )}
      </div>
    </section>
  );
}

/** The same picture for one violation, in the inspector. Silent when there is no kernel trace. */
export function WhyInline({ runId, seq }: { runId: string; seq: number }) {
  const [why, setWhy] = useState<Why | null>(null);
  useEffect(() => {
    let alive = true;
    setWhy(null);
    getApi().then((api) => api.why(runId, seq)).then((w) => { if (alive) setWhy(w); }).catch(() => undefined);
    return () => { alive = false; };
  }, [runId, seq]);
  if (!why) return null;
  return (
    <section className="insp-section">
      <div className="insp-title"><Cpu size={12} /> Why it was late</div>
      <p className="why-sentence small">{why.sentence}</p>
      <WhyLanes why={why} />
    </section>
  );
}
