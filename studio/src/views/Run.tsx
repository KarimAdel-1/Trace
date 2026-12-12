/* Run console: pick a scenario and a target, start the run and watch the evidence arrive live
 * (swimlane timeline, latency charts, event table, inspector). When the run ends the host's
 * verdict appears on top with report / regression actions. */
import { useEffect, useMemo, useRef, useState } from 'react';
import { FlaskConical, Play, Square, TriangleAlert, WifiOff } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import { useApi, useHotkeys } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { defaultTarget } from '../lib/actions';
import { navigate } from '../lib/router';
import { useRunStream } from '../lib/runStream';
import { fmtDuration, fmtEndReason } from '../lib/format';
import { EmptyState, Kbd, LoadingRows, SimBadge, useToast } from '../components/ui';
import { RunView } from '../viz/RunView';
import { ExpectationList, VerdictBanner } from '../viz/Verdict';
import { isLate, RunActions } from '../viz/RunActions';

export function RunPage({ runId, initialScenario }: { runId?: string; initialScenario?: string }) {
  const { status, setLiveRunId } = useApp();
  const scenarios = useApi((api) => api.scenarios(), []);
  const toast = useToast();
  const stream = useRunStream(runId);
  const { model, version, live, detail } = stream;

  // The picker value is derived, not synced through effects, so it can never disagree with the
  // run on screen: an explicit choice for this run wins, then the run's own scenario, then the
  // first scenario of the workspace.
  const [picked, setPicked] = useState<{ forRun: string | undefined; name: string } | null>(
    initialScenario ? { forRun: runId, name: initialScenario } : null);
  const [target, setTarget] = useState<string>('');
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [selectRequest, setSelectRequest] = useState<{ seq: number; nonce: number } | null>(null);

  useEffect(() => {
    if (!target && status) setTarget(defaultTarget(status));
  }, [status, target]);

  const runScenario = model.runStart?.scenario ?? detail?.run.scenario;
  const scenario = (picked && picked.forRun === runId ? picked.name : undefined)
    ?? runScenario ?? scenarios.data?.[0]?.name ?? '';
  const setScenario = (name: string) => setPicked({ forRun: runId, name });

  // A run of a scenario this page has not listed yet (e.g. a regression created after the
  // list loaded): refresh the list once so the picker can show it.
  const refreshedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!runScenario || !scenarios.data) return;
    if (!scenarios.data.some((s) => s.name === runScenario) && refreshedFor.current !== runScenario) {
      refreshedFor.current = runScenario;
      scenarios.reload();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runScenario, scenarios.data]);

  useEffect(() => {
    if (runId && live) setLiveRunId(runId);
    else setLiveRunId(null);
  }, [runId, live, setLiveRunId]);
  useEffect(() => () => setLiveRunId(null), [setLiveRunId]);

  const spec = scenarios.data?.find((s) => s.name === scenario);
  // Duration of the run on screen (the picker may already name the next scenario to run).
  const runSpec = scenarios.data?.find((s) => s.name === (runScenario ?? scenario));
  const durationMs = runSpec?.duration_ms ?? null;
  const targets = status?.targets ?? [];
  const targetInfo = targets.find((t) => t.id === target);

  const start = async () => {
    if (!scenario || starting || live) return;
    setStarting(true);
    try {
      const api = await getApi();
      const { run_id } = await api.startRun(scenario, target || 'sim');
      navigate({ name: 'run', runId: run_id });
    } catch (e) {
      toast('error', `Could not start ${scenario}: ${errorMessage(e)}`);
    } finally {
      setStarting(false);
    }
  };

  const stop = async () => {
    if (!runId || !live || stopping) return;
    setStopping(true);
    try {
      const api = await getApi();
      const r = await api.stopRun(runId);
      if (!r.ok) toast('info', 'The run had already finished.');
    } catch (e) {
      toast('error', `Stop failed: ${errorMessage(e)}`);
    } finally {
      setStopping(false);
    }
  };

  useHotkeys({ r: () => void start(), s: () => void stop() });

  const ended = Boolean(runId) && !live && !stream.loading;
  const verdict = detail?.verdict ?? null;
  const simulated = model.simulated || Boolean(detail?.run.simulated) || Boolean(targetInfo?.simulated && !runId);
  const viewSelect = (seq: number) => setSelectRequest({ seq, nonce: Date.now() });

  const subtitle = useMemo(() => {
    if (!runId) return null;
    const parts = [runId, model.runEnd ? fmtEndReason(model.runEnd.reason) : live ? 'streaming' : '',
      fmtDuration(model.endNs, 3)];
    return parts.filter(Boolean).join(' · ');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, version, live]);

  return (
    <div className="page-full">
      <div className="run-bar">
        <div className="field">
          <label htmlFor="run-scenario">Scenario</label>
          <select id="run-scenario" className="select mono" value={scenario} onChange={(e) => setScenario(e.target.value)}
            disabled={live || !scenarios.data?.length}>
            {(scenarios.data ?? []).map((s) => (
              <option key={s.name} value={s.name}>{s.is_regression ? '↻ ' : ''}{s.name}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="run-target">Target</label>
          <select id="run-target" className="select mono" value={target} onChange={(e) => setTarget(e.target.value)} disabled={live}>
            {targets.length === 0 && <option value="sim">Simulator</option>}
            {targets.map((t) => <option key={t.id} value={t.id}>{t.label}{t.simulated ? ' (simulated)' : ''}</option>)}
          </select>
        </div>
        {live ? (
          <button className="btn btn-danger" onClick={stop} disabled={stopping}>
            {stopping ? <span className="spinner" /> : <Square size={13} />} Stop <Kbd>S</Kbd>
          </button>
        ) : (
          <button className="btn btn-primary" onClick={start} disabled={starting || !scenario}>
            {starting ? <span className="spinner" /> : <Play size={14} />} {runId ? 'Run again' : 'Start run'} <Kbd>R</Kbd>
          </button>
        )}
        {live && <span className="badge badge-live"><span className="dot" /> live</span>}
        {simulated && <SimBadge />}
        <span className="grow" />
        {spec?.description && <span className="muted ellipsis" style={{ maxWidth: 520 }} title={spec.description}>{spec.description}</span>}
      </div>

      {stream.notice && live && (
        <div className="callout callout-warn" role="status"><WifiOff size={14} /><span>{stream.notice}</span></div>
      )}
      {stream.error && (
        <div className="callout callout-error" role="alert"><TriangleAlert size={14} /><span>{stream.error}</span></div>
      )}
      {detail?.error && (
        <div className="callout callout-error" role="alert"><TriangleAlert size={14} /><span>Run error: {detail.error}</span></div>
      )}

      {runId && stream.loading ? (
        <section className="panel" style={{ flex: 1 }} aria-busy="true"><LoadingRows rows={10} /></section>
      ) : !runId ? (
        <section className="panel" style={{ flex: 1, display: 'grid', placeItems: 'center' }}>
          <EmptyState icon={<FlaskConical size={18} />} title={scenario ? `Ready to run ${scenario}` : 'Pick a scenario'}
            action={<button className="btn btn-primary" onClick={start} disabled={starting || !scenario}><Play size={14} /> Start run</button>}>
            {targetInfo?.simulated !== false
              ? 'The simulator speaks the exact trace-agent protocol; its evidence is labelled SIMULATED.'
              : `Trace will load the contracts and scenario onto ${targetInfo?.label ?? target} and stream evidence live.`}
          </EmptyState>
        </section>
      ) : (
        <>
          {ended && (
            <>
              <VerdictBanner verdict={verdict} simulated={simulated}
                title={<span className="mono">{runScenario ?? scenario}</span>} subtitle={subtitle}
                running={!detail && !stream.error}
                actions={detail ? (
                  <RunActions runId={runId} scenario={detail.run.scenario} target={detail.run.target}
                    failed={verdict?.passed === false} traceAvailable={Boolean(detail.trace_available)} finished simulated={simulated}
                    late={detail.events.some(isLate)} />
                ) : undefined} />
              {verdict && verdict.expectations.length > 0 && (
                <section className="panel" style={{ flex: 'none', maxHeight: 180, overflow: 'auto' }} aria-label="Expectations">
                  <ExpectationList expectations={verdict.expectations} onSelectEvidence={viewSelect} />
                </section>
              )}
            </>
          )}
          <RunView model={model} version={version} runId={runId} live={live} durationMs={durationMs}
            aiEnabled={Boolean(status?.ai_enabled)} aiModel={status?.ai_model ?? null} selectRequest={selectRequest} />
        </>
      )}
    </div>
  );
}
