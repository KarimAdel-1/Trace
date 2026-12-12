/* Stored run: verdict with expectation evidence, then the same timeline / latency / event /
 * inspector views as the live console. A run that is still executing links to the live console. */
import { useMemo, useState } from 'react';
import { Radio, TriangleAlert } from 'lucide-react';
import { useApi } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { RunModel } from '../lib/runModel';
import { fmtDateTime, fmtDuration, fmtEndReason, plural } from '../lib/format';
import { href } from '../lib/router';
import { ErrorState, LoadingRows } from '../components/ui';
import { RunView } from '../viz/RunView';
import { ExpectationList, VerdictBanner } from '../viz/Verdict';
import { isLate, RunActions } from '../viz/RunActions';
import { WhyPanel } from '../viz/WhyPanel';

export function RunDetailPage({ runId }: { runId: string }) {
  const { status } = useApp();
  const detail = useApi((api) => api.run(runId), [runId]);
  const scenarios = useApi((api) => api.scenarios(), []);
  const [selectRequest, setSelectRequest] = useState<{ seq: number; nonce: number } | null>(null);

  const model = useMemo(() => RunModel.from(detail.data?.events ?? []), [detail.data]);

  if (detail.status === 'error' && !detail.data) {
    return <div className="page"><ErrorState title={`Run ${runId} could not be loaded`} message={detail.error!} onRetry={detail.reload} /></div>;
  }
  if (!detail.data) return <div className="page"><LoadingRows rows={8} /></div>;

  const d = detail.data;
  const run = d.run;
  const active = Boolean(d.active);
  const spec = scenarios.data?.find((s) => s.name === run.scenario);
  const targetInfo = model.runStart?.target;
  const subtitle = [
    run.run_id,
    run.started_at ? fmtDateTime(run.started_at) : null,
    model.runEnd ? `${fmtDuration(model.endNs, 3)} · ${fmtEndReason(model.runEnd.reason)}` : active ? 'in progress' : 'no run_end recorded',
    targetInfo ? `${targetInfo.os ?? ''} ${targetInfo.release ?? ''} ${targetInfo.arch ?? ''}`.trim() : run.target,
    plural(model.events.length, 'event'),
  ].filter(Boolean).join(' · ');

  return (
    <div className="page-full">
      <VerdictBanner verdict={active ? null : d.verdict} running={active} simulated={run.simulated}
        title={<span className="mono">{run.scenario}</span>} subtitle={subtitle}
        actions={active ? (
          <a className="btn btn-sm btn-primary" href={href({ name: 'run', runId })}><Radio size={13} /> Watch live</a>
        ) : (
          <RunActions runId={runId} scenario={run.scenario} target={run.target} failed={d.verdict?.passed === false}
            traceAvailable={Boolean(d.trace_available)} finished={run.finished_at !== null} simulated={run.simulated} late={model.events.some(isLate)} />
        )} />

      {d.error && (
        <div className="callout callout-error" role="alert"><TriangleAlert size={14} /><span>Run error: {d.error}</span></div>
      )}

      {!active && !run.simulated && d.trace_available && model.events.some((e) => e.kind === 'violation' && e.rule === 'timing.reply_within') && (
        <WhyPanel runId={runId} onSelect={(seq) => setSelectRequest({ seq, nonce: Date.now() })} />
      )}

      {d.verdict && !active && (
        <section className="panel" style={{ flex: 'none', maxHeight: 200, overflow: 'auto' }} aria-label="Expectations">
          <ExpectationList expectations={d.verdict.expectations}
            onSelectEvidence={(seq) => setSelectRequest({ seq, nonce: Date.now() })} />
        </section>
      )}

      <RunView model={model} version={model.version} runId={runId} live={false} durationMs={spec?.duration_ms ?? null}
        aiEnabled={Boolean(status?.ai_enabled)} aiModel={status?.ai_model ?? null} selectRequest={selectRequest} />
    </div>
  );
}
