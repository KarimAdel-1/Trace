/* Tune: Trace tries one component at many priorities on the target, checks every contract on every
 * run, and shows which priorities work. Everything on this page is measured; no AI is involved. */
import { useEffect, useMemo, useState } from 'react';
import { ArrowDownToLine, ArrowUpToLine, FlaskConical, Play, Save, SlidersHorizontal, Square, TriangleAlert } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import type { Tune, TuneEdge, TunePoint } from '../types';
import { useApp } from '../lib/appContext';
import { defaultTarget } from '../lib/actions';
import { fmtRelative, fmtUs, plural } from '../lib/format';
import { useApi, useInterval } from '../lib/hooks';
import { href, navigate } from '../lib/router';
import { EmptyState, ErrorState, LoadingRows, SimBadge, Spinner, useToast } from '../components/ui';
import { chartedMessages, StatusMark, statusWord, TuneMap, worstAt } from '../viz/TuneMap';

const RULE_WORDS: Record<string, string> = {
  'timing.reply_within': 'replies arrive late',
  'timing.no_reply': 'gets no reply',
  'prio.min': 'is sent below its minimum priority',
  'protocol.order': 'arrives out of order',
};

function edgeText(e: TuneEdge, side: 'below' | 'above'): string {
  const b = e.breaks[0];
  const where = `At ${e.value}${e.beyond ? ` and ${side}` : ''}`;
  if (!b) return `${where}, the runs could not be measured.`;
  const some = e.status === 'mixed' ? 'sometimes ' : '';
  return `${where}, ${b.message} ${some}${RULE_WORDS[b.rule] ?? `breaks ${b.rule}`}.`;
}

/** The run worth opening for a priority: a failing one if there is one, else the latest. */
function runToOpen(p: TunePoint): string {
  const late = (i: number) => Object.values(p.trials[i].latency).reduce((n, l) => n + l.late, 0);
  let best = p.trials.length - 1;
  if (p.status !== 'safe') p.trials.forEach((t, i) => { if (t.violations.length && (!p.trials[best].violations.length || late(i) > late(best))) best = i; });
  return p.trials[best].run_id;
}

export function TunePage({ id, initialScenario }: { id?: string; initialScenario?: string }) {
  const list = useApi((api) => api.tunes(), [id]);
  const latest = list.data?.[0]?.id;
  const shown = id ?? (initialScenario ? undefined : latest);

  return (
    <div className="page tune-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Tune a priority</h1>
          <p className="page-sub">Trace runs the scenario at different priorities, checks every contract each time, and finds the range that works.</p>
        </div>
      </div>
      <TuneForm initialScenario={initialScenario} />
      {shown ? <TuneResult key={shown} id={shown} onSettled={list.reload} />
        : list.status === 'error' ? <section className="panel"><ErrorState message={list.error} onRetry={list.reload} /></section>
          : !list.data ? <section className="panel"><LoadingRows rows={5} /></section>
            : (
              <section className="panel">
                <EmptyState icon={<SlidersHorizontal size={18} />} title={initialScenario ? 'Ready to tune' : 'Nothing tuned yet'}>
                  Pick a scenario and the component whose priority is in question, then start. Each priority takes about one scenario run.
                </EmptyState>
              </section>
            )}
      {(list.data?.length ?? 0) > 1 && (
        <section className="panel" aria-label="Earlier tunes">
          <div className="panel-head"><h2 className="panel-title">Earlier tunes</h2></div>
          <div className="tune-history">
            {list.data!.map((t) => (
              <a key={t.id} href={href({ name: 'tune', id: t.id })} aria-current={t.id === shown ? 'true' : undefined}>
                <b className="mono">{t.component}</b>
                <span className="muted mono ellipsis">{t.scenario}</span>
                <span>{t.band ? `safe ${t.band.lo} to ${t.band.hi}` : t.state === 'running' ? 'running' : t.state === 'failed' ? 'failed' : 'no safe priority'}</span>
                <span className="muted">{t.simulated ? 'simulator' : t.target}</span>
                <span className="muted">{plural(t.runs_done, 'run')}</span>
                <span className="muted">{fmtRelative(Date.parse(t.started_at))}</span>
              </a>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

function TuneForm({ initialScenario }: { initialScenario?: string }) {
  const { status } = useApp();
  const toast = useToast();
  const scenarios = useApi((api) => api.scenarios(), []);
  const [scenario, setScenario] = useState(initialScenario ?? '');
  const [component, setComponent] = useState('');
  const [target, setTarget] = useState('');
  const [repeat, setRepeat] = useState(3);
  const [starting, setStarting] = useState(false);

  const usable = useMemo(() => (scenarios.data ?? []).filter((s) => s.ok !== false), [scenarios.data]);
  useEffect(() => {
    if (!scenario && usable.length) setScenario((usable.find((s) => s.name.startsWith('priority_inversion')) ?? usable[0]).name);
  }, [scenario, usable]);
  useEffect(() => {
    if (!target && status) setTarget(defaultTarget(status));
  }, [status, target]);
  const detail = useApi(async (api) => (scenario ? api.scenario(scenario) : null), [scenario]);
  const components = detail.data?.name === scenario ? detail.data.components : [];
  useEffect(() => {
    if (components.length && !components.includes(component)) setComponent(components.includes('fusion') ? 'fusion' : components[0]);
  }, [components, component]);

  const start = async () => {
    setStarting(true);
    try {
      const { tune_id } = await (await getApi()).startTune({ scenario, target: target || 'sim', vary: component, repeat });
      navigate({ name: 'tune', id: tune_id });
    } catch (e) {
      toast('error', `Could not start: ${errorMessage(e)}`);
    }
    setStarting(false);
  };

  return (
    <form className="panel tune-form" onSubmit={(e) => { e.preventDefault(); void start(); }}>
      <div className="field">
        <label htmlFor="tn-sc">Scenario</label>
        <select id="tn-sc" className="select mono" value={scenario} onChange={(e) => setScenario(e.target.value)}>
          {usable.map((s) => <option key={s.name}>{s.name}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="tn-co">Component to vary</label>
        <select id="tn-co" className="select mono" value={component} onChange={(e) => setComponent(e.target.value)}>
          {components.map((c) => <option key={c}>{c}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="tn-ta">Target</label>
        <select id="tn-ta" className="select mono" value={target} onChange={(e) => setTarget(e.target.value)}>
          {(status?.targets ?? []).map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="tn-re">Runs per priority</label>
        <select id="tn-re" className="select mono" value={repeat} onChange={(e) => setRepeat(Number(e.target.value))}>
          {[1, 2, 3, 5, 10].map((n) => <option key={n}>{n}</option>)}
        </select>
      </div>
      <button className="btn btn-primary" type="submit" disabled={starting || !component || !scenario}>
        {starting ? <Spinner label="Starting" /> : <Play size={14} />} Find the safe range
      </button>
    </form>
  );
}

function TuneResult({ id, onSettled }: { id: string; onSettled: () => void }) {
  const toast = useToast();
  const q = useApi((api) => api.tune(id), [id]);
  const tune = q.data;
  const running = tune?.state === 'running';
  useInterval(q.reload, running ? 700 : null);
  const [wasRunning, setWasRunning] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  useEffect(() => {
    if (running) setWasRunning(true);
    else if (wasRunning && tune) { setWasRunning(false); onSettled(); }
  }, [running, wasRunning, tune, onSettled]);

  if (!tune) {
    return <section className="panel">{q.status === 'error' ? <ErrorState message={q.error} onRetry={q.reload} /> : <LoadingRows rows={8} />}</section>;
  }

  const stop = async () => {
    try { await (await getApi()).stopTune(id); } catch (e) { toast('error', errorMessage(e)); }
    q.reload();
  };
  const save = async () => {
    try {
      const r = await (await getApi()).saveTune(id);
      setSaved(r.name);
      toast('ok', `Saved ${r.path}`);
    } catch (e) { toast('error', errorMessage(e)); }
  };
  const messages = chartedMessages(tune);

  return (
    <>
      <section className={`panel tune-hero ${running ? 'running' : tune.band ? 'found' : 'none'}`} aria-live="polite">
        <Answer tune={tune} />
        <div className="tune-actions">
          {tune.simulated && <SimBadge />}
          {running && <button className="btn btn-danger" onClick={() => void stop()}><Square size={13} /> Stop</button>}
          {!running && tune.band && (saved
            ? <a className="btn" href={href({ name: 'scenarios', name2: saved })}><FlaskConical size={14} /> Open the regression test</a>
            : <button className="btn" onClick={() => void save()}><Save size={14} /> Keep as a regression test</button>)}
        </div>
      </section>

      {tune.error && <div className="callout callout-error" role="alert"><TriangleAlert size={14} /><span>{tune.error}</span></div>}

      <section className="panel" aria-label="Priority map">
        <div className="panel-head">
          <h2 className="panel-title">Priority map</h2>
          <span className="meta">{plural(tune.runs_done, 'run')} of <span className="mono">{tune.scenario}</span> on {tune.simulated ? 'the simulator' : <span className="mono">{tune.target}</span>}</span>
        </div>
        <div className="panel-body"><TuneMap tune={tune} onOpen={(p) => navigate({ name: 'runDetail', runId: runToOpen(p) })} /></div>
      </section>

      {tune.points.length > 0 && (
        <section className="panel" aria-label="Measurements">
          <div className="panel-head"><h2 className="panel-title">Measurements</h2><span className="meta">Every number links to the run it came from</span></div>
          <div style={{ overflowX: 'auto' }}>
            <table className="table tune-table">
              <thead><tr><th className="num">Priority</th><th>Result</th>{messages.map((m) => <th key={m} className="num">{m} slowest</th>)}<th>What broke</th><th>Runs</th></tr></thead>
              <tbody>
                {tune.points.map((p) => (
                  <tr key={p.value} className={tune.band?.recommended === p.value ? 'picked' : undefined}>
                    <td className="num"><b>{p.value}</b></td>
                    <td><span className="row"><svg width={16} height={16} aria-hidden><StatusMark status={p.status} x={8} y={8} /></svg>{statusWord(p.status)}</span></td>
                    {messages.map((m) => { const w = worstAt(p, m); return <td key={m} className="num">{w ? <>{fmtUs(w.us)} <span className="muted">{Math.round(w.pct)}%</span></> : '—'}</td>; })}
                    <td className="mono tune-broke">{broke(p)}</td>
                    <td><span className="row" style={{ flexWrap: 'wrap' }}>{p.trials.map((t, i) => (
                      <a key={t.run_id} className="tune-run" title={t.run_id} href={href({ name: 'runDetail', runId: t.run_id })}>{i + 1}</a>
                    ))}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}

function broke(p: TunePoint): string {
  const n = new Map<string, number>();
  for (const t of p.trials) for (const v of t.violations) n.set(`${v.message} ${v.rule}`, (n.get(`${v.message} ${v.rule}`) ?? 0) + v.count);
  const err = p.trials.find((t) => t.error)?.error;
  return [...n].map(([k, c]) => `${k} ×${c}`).join(', ') || err || '';
}

function Answer({ tune }: { tune: Tune }) {
  const { band } = tune;
  if (tune.state === 'running') {
    return (
      <div className="tune-answer">
        <div className="big"><Spinner label="Measuring" /> {tune.next !== null ? <>Measuring {tune.component} at priority {tune.next}</> : 'Measuring'}</div>
        <p>{plural(tune.runs_done, 'run')} done.{band ? ` Safe so far from ${band.lo} to ${band.hi}.` : ''}</p>
      </div>
    );
  }
  if (!band) {
    return (
      <div className="tune-answer">
        <div className="big">{tune.state === 'failed' ? 'The tune could not run' : `No priority for ${tune.component} meets every contract`}</div>
        {tune.state !== 'failed' && <p>Priority alone does not solve this between {tune.lo} and {tune.hi}. Look at what breaks in the table, then change the load, the deadline or the design.</p>}
      </div>
    );
  }
  const safeRuns = tune.points.filter((p) => p.value >= band.lo && p.value <= band.hi).reduce((n, p) => n + p.trials.length, 0);
  const gap = tune.contract_gap[0];
  return (
    <div className="tune-answer">
      <div className="big">Run {tune.component} at priority <em>{band.recommended}</em></div>
      <p>
        {band.lo === band.hi ? `Every contract was met at ${band.lo}` : `Every contract was met from ${band.lo} to ${band.hi}`}, in {safeRuns === 1 ? '1 run' : `all ${safeRuns} runs`}.
        {tune.current !== null && (tune.current < band.lo || tune.current > band.hi) ? ` Today it runs at ${tune.current}.` : ''}
      </p>
      <ul>
        {tune.above && <li><ArrowUpToLine size={14} aria-hidden /><span>{edgeText(tune.above, 'above')}{shared(tune.above)}</span></li>}
        {tune.below && <li><ArrowDownToLine size={14} aria-hidden /><span>{edgeText(tune.below, 'below')}{shared(tune.below)}</span></li>}
        {gap && <li className="gap"><TriangleAlert size={14} aria-hidden /><span>The contract only asks for {gap.min_sender_priority}. Raise <code>min_sender_priority</code> on {gap.message} to {band.lo}.</span></li>}
      </ul>
    </div>
  );
}

function shared(e: TuneEdge): string {
  return e.shared_with.length ? ` That is the priority of ${e.shared_with.join(' and ')}.` : '';
}
