/* Tune: Trace tries one component at many priorities on the target, checks every contract on every
 * run, and shows which priorities work. Everything on this page is measured; no AI is involved. */
import { useEffect, useMemo, useState } from 'react';
import { Flag, FlaskConical, Play, Repeat, Save, Square, TriangleAlert } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import type { Tune, TuneEdge, TunePoint, TuneSummary } from '../types';
import { runToOpen } from '../lib/experiments';
import { fmtRelative, fmtUs, plural } from '../lib/format';
import { useApi, useInterval } from '../lib/hooks';
import { href, navigate } from '../lib/router';
import { ruleCount, ruleVerb } from '../lib/words';
import { ErrorState, Info, LoadingRows, SimBadge, Spinner, useToast } from '../components/ui';
import { Column, Fact, HeadCard, PageTitle, SideTree, Tag } from '../components/kit';
import { chartedMessages, StatusMark, statusWord, TuneMap, worstAt } from '../viz/TuneMap';
import { TargetPicker } from './Run';

function edgeText(e: TuneEdge, side: 'below' | 'above'): string {
  const b = e.breaks[0];
  const where = `At ${e.value}${e.beyond ? ` and ${side}` : ''}`;
  const shared = e.shared_with.length ? ` That is the priority of ${e.shared_with.join(' and ')}.` : '';
  if (!b) return `${where}, the runs could not be measured.${shared}`;
  return `${where}, ${b.message} ${e.status === 'mixed' ? 'sometimes ' : ''}${ruleVerb(b.rule)}.${shared}`;
}

function bandText(t: TuneSummary): string {
  if (t.band) return `${t.band.lo} to ${t.band.hi} works`;
  return t.state === 'running' ? 'Running' : t.state === 'failed' ? 'Could not run' : 'No priority works';
}

export function TunePage({ id, initialScenario, fresh }: { id?: string; initialScenario?: string; fresh?: boolean }) {
  const list = useApi((api) => api.tunes(), [id]);
  const [query, setQuery] = useState('');
  const setup = !id && (fresh || initialScenario !== undefined || list.data?.length === 0);
  const shown = id ?? (setup ? undefined : list.data?.[0]?.id);
  const q = query.trim().toLowerCase();
  return (
    <div className="page">
      <SideTree query={query} onQuery={setQuery} placeholder="Search..." empty={list.data ? 'Nothing tuned yet.' : 'Loading…'}
        groups={[{ title: 'Tunes', nodes: (list.data ?? []).filter((t) => !q || `${t.component} ${t.scenario}`.toLowerCase().includes(q)).map((t) => ({
          key: t.id, label: `${t.component} in ${t.scenario}`, tone: t.state === 'running' ? 'blue' as const : t.band ? 'green' as const : 'red' as const,
          current: t.id === shown, href: href({ name: 'tune', id: t.id }),
          tip: `${bandText(t)}, ${plural(t.runs_done, 'run')}, ${fmtRelative(Date.parse(t.started_at))}`,
        })) }]}
        action={{ label: 'New tune', href: '#/tune?new' }} />
      {shown ? <TuneResult key={shown} id={shown} onSettled={list.reload} />
        : setup ? <TuneSetup initialScenario={initialScenario} /> : (
          <>
            <PageTitle title="Tune" />
            <section className="card">{list.status === 'error' ? <ErrorState message={list.error} onRetry={list.reload} /> : <LoadingRows rows={6} />}</section>
          </>
        )}
    </div>
  );
}

// ------------------------------------------------------------------ start

const HOW: [string, string][] = [
  ['Try', 'Trace runs the test with the program at several priorities, more than once each.'],
  ['Check', 'Every message of every run is checked against the contracts.'],
  ['Answer', 'You get the range that works, the best value in it, and what breaks outside it.'],
];

function TuneSetup({ initialScenario }: { initialScenario?: string }) {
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
    <>
      <PageTitle title="New tune" />
      <HeadCard title="Find the priorities that work"
        facts={<>
          <label className="pick"><span>Test</span>
            <select className="select" value={scenario} onChange={(e) => setScenario(e.target.value)}>{usable.map((s) => <option key={s.name}>{s.name}</option>)}</select>
          </label>
          <label className="pick"><span>Program <Info tip="The program whose priority is in question" /></span>
            <select className="select" value={component} onChange={(e) => setComponent(e.target.value)}>{components.map((c) => <option key={c}>{c}</option>)}</select>
          </label>
          <label className="pick"><span>Repeat <Info tip="How many runs for each priority. More runs give a more certain answer." /></span>
            <select className="select" value={repeat} onChange={(e) => setRepeat(Number(e.target.value))}>
              {[1, 2, 3, 5, 10].map((n) => <option key={n} value={n}>{plural(n, 'run')}</option>)}
            </select>
          </label>
          <TargetPicker value={target} onChange={setTarget} />
        </>}
        actions={<button className="btn btn-primary" onClick={() => void start()} disabled={starting || !component || !scenario}>
          {starting ? <Spinner label="Starting" /> : <Play size={14} fill="currentColor" />} Find the range</button>}>
        Everything here is measured. No AI is involved.
      </HeadCard>
      <div className="board board-3">
        {HOW.map(([title, text], i) => <Column key={title} title={title} count={i + 1}><div className="card run-tile how"><p>{text}</p></div></Column>)}
      </div>
    </>
  );
}

// ------------------------------------------------------------------ result

function TuneResult({ id, onSettled }: { id: string; onSettled: () => void }) {
  const toast = useToast();
  const q = useApi((api) => api.tune(id), [id]);
  const tune = q.data;
  const running = tune?.state === 'running';
  useInterval(q.reload, running ? 700 : null);
  const [view, setView] = useState<'map' | 'table'>('map');
  const [wasRunning, setWasRunning] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  useEffect(() => {
    if (running) setWasRunning(true);
    else if (wasRunning && tune) { setWasRunning(false); onSettled(); }
  }, [running, wasRunning, tune, onSettled]);

  if (!tune) {
    return (
      <>
        <PageTitle title="Tune" />
        <section className="card">{q.status === 'error' ? <ErrorState message={q.error} onRetry={q.reload} /> : <LoadingRows rows={8} />}</section>
      </>
    );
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
  const { band } = tune;
  const gap = tune.contract_gap[0];
  const [title, text] = answer(tune);

  return (
    <>
      <PageTitle title={`${tune.component} in ${tune.scenario}`} value={view} onNav={(k) => setView(k as 'map' | 'table')} nav={[
        { key: 'map', label: 'Priority map' }, { key: 'table', label: 'Measurements', tip: 'Every number, with the runs it came from' },
      ]} />
      <HeadCard title={title} tone={running ? undefined : band ? 'good' : 'bad'} icon={running ? <Spinner label="Measuring" /> : undefined}
        tools={tune.simulated ? <SimBadge /> : undefined}
        facts={<>
          <Fact icon={<Repeat size={16} />}>{plural(tune.runs_done, 'run')} {tune.simulated ? 'in the simulator' : 'on QNX'}</Fact>
          <Fact icon={<Flag size={15} className="flag" fill="currentColor" />}>{fmtRelative(Date.parse(tune.started_at))}</Fact>
        </>}
        actions={running ? <button className="btn btn-stop" onClick={() => void stop()}><Square size={13} fill="currentColor" /> Stop</button>
          : band ? (saved
            ? <a className="btn btn-primary" href={href({ name: 'scenarios', name2: saved })}><FlaskConical size={15} /> Open the test</a>
            : <button className="btn btn-primary" onClick={() => void save()} data-tip="Saves a test that fails if this priority stops working"><Save size={15} /> Keep as a test</button>) : undefined}>
        {text}
      </HeadCard>
      {tune.error && <div className="callout callout-error" role="alert"><TriangleAlert size={15} /><span>{tune.error}</span></div>}

      {view === 'map' ? (
        <>
          <section className="card view-card" aria-label="Priority map">
            <div className="view-head"><h2>Slowest reply at each priority</h2>
              <Info tip="Each dot is the slowest reply measured at one priority, as a share of its deadline. Above 100% is late. Click a priority to open its run." /></div>
            <TuneMap tune={tune} onOpen={(p) => navigate({ name: 'runDetail', runId: runToOpen(p) })} />
          </section>
          {band && (tune.below || tune.above || gap) && (
            <div className="board board-3">
              {tune.below && <Column title="Too low"><div className="card run-tile"><div className="rt-tags"><Tag tone="red">{tune.below.value}{tune.below.beyond ? ' and below' : ''}</Tag></div><p>{edgeText(tune.below, 'below')}</p></div></Column>}
              {tune.above && <Column title="Too high"><div className="card run-tile"><div className="rt-tags"><Tag tone="red">{tune.above.value}{tune.above.beyond ? ' and above' : ''}</Tag></div><p>{edgeText(tune.above, 'above')}</p></div></Column>}
              {gap && <Column title="Improve the contract"><div className="card run-tile"><div className="rt-tags"><Tag tone="amber">Asks for only {gap.min_sender_priority}</Tag></div>
                <p>Raise <b>min_sender_priority</b> on {gap.message} to {band.lo}, so the contract catches this next time.</p></div></Column>}
            </div>
          )}
        </>
      ) : (
        <section className="card table-card" aria-label="Measurements">
          <table className="table tune-table">
            <thead><tr><th className="num">Priority</th><th>Result</th>{messages.map((m) => <th key={m} className="num">{m} slowest</th>)}<th>What broke</th><th>Runs</th></tr></thead>
            <tbody>
              {tune.points.map((p) => (
                <tr key={p.value} className={band?.recommended === p.value ? 'picked' : undefined}>
                  <td className="num"><b>{p.value}</b></td>
                  <td><span className="row"><svg width={16} height={16} aria-hidden><StatusMark status={p.status} x={8} y={8} /></svg>{statusWord(p.status)}</span></td>
                  {messages.map((m) => { const w = worstAt(p, m); return <td key={m} className="num">{w ? <>{fmtUs(w.us)} <span className="muted">{Math.round(w.pct)}%</span></> : '—'}</td>; })}
                  <td className="tune-broke">{broke(p)}</td>
                  <td><span className="row">{p.trials.map((t, i) => (
                    <a key={t.run_id} className="tune-run" data-tip={`Open run ${i + 1} at priority ${p.value}`} href={href({ name: 'runDetail', runId: t.run_id })}>{i + 1}</a>
                  ))}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}

function broke(p: TunePoint): string {
  const n = new Map<string, number>();
  for (const t of p.trials) for (const v of t.violations) n.set(`${v.message}|${v.rule}`, (n.get(`${v.message}|${v.rule}`) ?? 0) + v.count);
  const err = p.trials.find((t) => t.error)?.error;
  return [...n].map(([k, c]) => `${k.split('|')[0]}: ${ruleCount(k.split('|')[1], c)}`).join(', ') || err || '';
}

/** Title and sentence for the top card. */
function answer(tune: Tune): [string, string] {
  const { band } = tune;
  if (tune.state === 'running') {
    return [tune.next !== null ? `Measuring ${tune.component} at priority ${tune.next}` : 'Measuring',
      `${plural(tune.runs_done, 'run')} done.${band ? ` Safe so far from ${band.lo} to ${band.hi}.` : ''}`];
  }
  if (!band) {
    return tune.state === 'failed' ? ['The tune could not run', '']
      : [`No priority for ${tune.component} meets every contract`, `Priority alone does not solve this between ${tune.lo} and ${tune.hi}. See what breaks under Measurements, then change the load, the deadline or the design.`];
  }
  const safeRuns = tune.points.filter((p) => p.value >= band.lo && p.value <= band.hi).reduce((n, p) => n + p.trials.length, 0);
  const outside = tune.current !== null && (tune.current < band.lo || tune.current > band.hi);
  return [`Run ${tune.component} at priority ${band.recommended}`,
    `Every contract was met ${band.lo === band.hi ? `at ${band.lo}` : `from ${band.lo} to ${band.hi}`}, in ${safeRuns === 1 ? '1 run' : `all ${safeRuns} runs`}.${outside ? ` Today it runs at ${tune.current}.` : ''}`];
}
