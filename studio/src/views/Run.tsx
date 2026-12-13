/* New run and live run. Without a run id: pick a test and start it. With one: watch the evidence
 * arrive; when the run ends the page becomes the stored run, with its result. */
import { useEffect, useRef, useState } from 'react';
import { Flag, FlaskConical, Play, Repeat, Square, Timer, TriangleAlert, WifiOff } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import { useApi, useHotkeys } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { defaultTarget, startRunAndOpen } from '../lib/actions';
import { navigate } from '../lib/router';
import { useRunStream } from '../lib/runStream';
import { fmtDuration, fmtNumber, plural } from '../lib/format';
import { GLOSSARY, ruleCount, runTitle } from '../lib/words';
import { EmptyState, ErrorState, Info, LoadingRows, SimBadge, useToast } from '../components/ui';
import { Column, Fact, HeadCard, Level, PageTitle } from '../components/kit';
import { RunView, useRunContracts, type RunTab } from '../viz/RunView';
import { problemsOf } from '../viz/Verdict';
import type { ScenarioSummary } from '../types';
import { RunsTree } from './RunsTree';

export function RunPage({ runId, initialScenario }: { runId?: string; initialScenario?: string }) {
  return (
    <div className="page page-fill">
      <RunsTree current={runId} />
      {runId ? <LiveRun key={runId} runId={runId} /> : <NewRun initial={initialScenario} />}
    </div>
  );
}

// ------------------------------------------------------------------ new run

export function TargetPicker({ value, onChange }: { value: string; onChange: (id: string) => void }) {
  const { status } = useApp();
  useEffect(() => { if (!value && status) onChange(defaultTarget(status)); }, [status, value, onChange]);
  return (
    <label className="pick">
      <span>Run on <Info tip={GLOSSARY.target} /></span>
      <select className="select" value={value} onChange={(e) => onChange(e.target.value)}>
        {(status?.targets ?? []).map((t) => <option key={t.id} value={t.id}>{t.label}{t.connected === false ? ' (offline)' : ''}</option>)}
      </select>
    </label>
  );
}

function NewRun({ initial }: { initial?: string }) {
  const { status } = useApp();
  const toast = useToast();
  const scenarios = useApi((api) => api.scenarios(), []);
  const [picked, setPicked] = useState(initial ?? '');
  const [target, setTarget] = useState('');
  const [starting, setStarting] = useState(false);
  const list = scenarios.data ?? [];
  const name = picked || (list.find((s) => s.name === 'priority_inversion') ?? list[0])?.name || '';
  const spec = list.find((s) => s.name === name);
  const sim = status?.targets.find((t) => t.id === target)?.simulated;

  const start = async () => {
    if (!name || starting) return;
    setStarting(true);
    const err = await startRunAndOpen(name, target || 'sim');
    setStarting(false);
    if (err) toast('error', `Could not start ${name}: ${err}`);
  };
  useHotkeys({ r: () => void start() });

  const tile = (s: ScenarioSummary) => (
    <button key={s.name} type="button" className={`card run-tile pick-tile${s.name === name ? ' on' : ''}`} aria-pressed={s.name === name}
      onClick={() => setPicked(s.name)} onDoubleClick={() => { setPicked(s.name); void start(); }}>
      <h4>{s.name}</h4>
      <p>{s.description || 'No description'}</p>
      <footer><span className="rt-facts"><span><Timer size={14} /> {s.duration_ms ? `${s.duration_ms / 1000} s` : '—'}</span></span></footer>
    </button>
  );
  const own = list.filter((s) => !s.is_regression);
  const reg = list.filter((s) => s.is_regression);
  return (
    <>
      <PageTitle title="New run" />
      <HeadCard title={spec ? spec.name : 'Pick a test'} tools={sim ? <SimBadge /> : undefined}
        facts={<TargetPicker value={target} onChange={setTarget} />}
        actions={<button className="btn btn-primary" onClick={start} disabled={!name || starting || spec?.ok === false}>{starting ? <span className="spinner" /> : <Play size={14} fill="currentColor" />} Start run</button>}>
        {spec?.ok === false ? 'This test has an error. Open it under Tests to see what is wrong.' : spec?.description || 'Choose one of the tests below, then start it.'}
      </HeadCard>
      {scenarios.status === 'error' && !scenarios.data ? <section className="card"><ErrorState message={scenarios.error!} onRetry={scenarios.reload} /></section>
        : !scenarios.data ? <section className="card"><LoadingRows rows={6} /></section>
          : !list.length ? <section className="card"><EmptyState icon={<FlaskConical size={18} />} title="No tests yet">Add a scenario file under scenarios/ in your workspace.</EmptyState></section>
            : (
              <>
                <Column title="Scenarios" count={own.length} action={<Info tip={GLOSSARY.scenario} />}><div className="column-grid wide">{own.map(tile)}</div></Column>
                {reg.length > 0 && <Column title="Regression tests" count={reg.length} action={<Info tip={GLOSSARY.regression} />}><div className="column-grid wide">{reg.map(tile)}</div></Column>}
              </>
            )}
    </>
  );
}

// ------------------------------------------------------------------ live run

function LiveRun({ runId }: { runId: string }) {
  const { status, setLiveRunId } = useApp();
  const scenarios = useApi((api) => api.scenarios(), []);
  const toast = useToast();
  const stream = useRunStream(runId);
  const { model, version, live, detail } = stream;
  const [tab, setTab] = useState<RunTab>('timeline');
  const [stopping, setStopping] = useState(false);
  const contracts = useRunContracts(model.runStart?.contracts);
  const left = useRef(false);

  useEffect(() => {
    setLiveRunId(live ? runId : null);
    return () => setLiveRunId(null);
  }, [runId, live, setLiveRunId]);

  // The run is over and stored: its own page has the result.
  useEffect(() => {
    if (!live && !stream.loading && detail && !detail.active && !left.current) {
      left.current = true;
      navigate({ name: 'runDetail', runId }, true);
    }
  }, [live, stream.loading, detail, runId]);

  const stop = async () => {
    if (!live || stopping) return;
    setStopping(true);
    try {
      const r = await (await getApi()).stopRun(runId);
      if (!r.ok) toast('info', 'The run had already finished.');
    } catch (e) {
      toast('error', `Stop failed: ${errorMessage(e)}`);
    }
    setStopping(false);
  };
  useHotkeys({ s: () => void stop() });

  const scenario = model.runStart?.scenario ?? detail?.run.scenario ?? '';
  const spec = scenarios.data?.find((s) => s.name === scenario);
  const total = spec?.duration_ms ? spec.duration_ms * 1e6 : null;
  const progress = total ? Math.min(1, model.endNs / total) : 0;
  const problems = problemsOf(model);
  const simulated = model.simulated || Boolean(detail?.run.simulated);

  return (
    <>
      <PageTitle title={scenario ? runTitle(scenario).title : 'Starting…'} value={tab} onNav={(t) => setTab(t as RunTab)} nav={[
        { key: 'timeline', label: 'Timeline' }, { key: 'times', label: 'Reply times' }, { key: 'events', label: 'Events' },
      ]} />
      <HeadCard title={live ? 'Running now' : stream.error ? 'The run has ended' : 'Collecting the result'}
        icon={live ? <span className="verdict live"><i /> Live</span> : <span className="spinner" />}
        tools={simulated ? <SimBadge /> : undefined} people={model.lanes.map((l) => l.name)}
        actions={live ? <button className="btn btn-stop" onClick={stop} disabled={stopping}>{stopping ? <span className="spinner" /> : <Square size={13} fill="currentColor" />} Stop</button> : undefined}
        facts={<>
          <Fact icon={<Timer size={17} />}>{fmtDuration(model.endNs, 3)}{total ? ` of ${fmtDuration(total, 2)}` : ''}</Fact>
          <Fact icon={<Repeat size={16} />} tip="Messages sent so far">{fmtNumber(model.counts.msg)}</Fact>
          <Fact icon={<Flag size={15} className={model.violationsError ? 'flag' : ''} fill="currentColor" />}>{plural(model.violationsError, 'problem')}</Fact>
        </>}>
        <div className="progress-track" role="progressbar" aria-valuenow={Math.round(progress * 100)} aria-label="Progress"><i style={{ width: `${(live ? progress : 1) * 100}%` }} /></div>
        {problems.length > 0 && <div className="row wrap">{problems.slice(0, 3).map((p) => <Level key={p.key} tone="red">{ruleCount(p.rule, p.count)} on {p.message}</Level>)}</div>}
      </HeadCard>
      {stream.notice && live && <div className="callout callout-warn" role="status"><WifiOff size={15} /><span>{stream.notice}</span></div>}
      {stream.error && <div className="callout callout-error" role="alert"><TriangleAlert size={15} /><span>{stream.error}</span></div>}
      {stream.loading ? <section className="card"><LoadingRows rows={8} /></section> : (
        <RunView tab={tab} onTab={setTab} model={model} version={version} runId={runId} live={live} durationMs={spec?.duration_ms ?? null}
          contracts={contracts} aiEnabled={Boolean(status?.ai_enabled)} aiModel={status?.ai_model ?? null} />
      )}
    </>
  );
}
