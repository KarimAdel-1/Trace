/* Dashboard: one button to run a test, where to start, the key findings, and each experiment as a
 * column of the runs it made. Everything links to the page that explains it. */
import { useMemo, useState } from 'react';
import { ArrowUpRight, Check, ChevronRight, Clock3, Gauge, Pause, Play, Plus, Search, Sparkles, Timer, TriangleAlert, Wrench, X } from 'lucide-react';
import { useApi, useInterval } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { useAttention } from '../lib/attention';
import { defaultTarget, startRunAndOpen } from '../lib/actions';
import { fmtRelative, fmtUs, plural } from '../lib/format';
import { href } from '../lib/router';
import { ruleCount, runTitle } from '../lib/words';
import { ErrorState, LoadingRows, PillTabs, useToast } from '../components/ui';
import { Avatars, Level, PageTitle, SectionHead } from '../components/kit';
import { isRunActive, type Fix, type FixTrial, type RunSummary, type Tune } from '../types';

const DEMO_SCENARIO = 'priority_inversion';

export function OverviewPage() {
  const { status, liveRunId } = useApp();
  const runs = useApi((api) => api.runs(), []);
  const scenarios = useApi((api) => api.scenarios(), []);
  const fixes = useApi(async (api) => Promise.all((await api.fixes()).slice(0, 3).map((f) => api.fix(f.id))), []);
  const tunes = useApi(async (api) => Promise.all((await api.tunes()).slice(0, 1).map((t) => api.tune(t.id))), []);
  useInterval(runs.reload, 8000);
  const toast = useToast();
  const [starting, setStarting] = useState(false);

  const list = runs.data ?? [];
  const fixList = fixes.data ?? [];
  const tune = tunes.data?.[0];
  // The story worth showing first: the repair that needed the most tries.
  const story = [...fixList].filter((f) => f.outcome === 'fixed').sort((a, b) => b.experiments.length - a.experiments.length)[0] ?? fixList[0];
  const broken = story?.baseline[0]?.run_id ?? list.find((r) => r.passed === false)?.run_id;

  const spec = scenarios.data?.find((s) => s.name === DEMO_SCENARIO) ?? scenarios.data?.[0];
  const last = list.find((r) => r.scenario === spec?.name);
  const start = async () => {
    if (!spec) return;
    setStarting(true);
    const err = await startRunAndOpen(spec.name, defaultTarget(status));
    setStarting(false);
    if (err) toast('error', `Could not start ${spec.name}: ${err}`);
  };

  const steps = [
    { label: 'See what broke', sub: story ? `in ${story.scenario}` : 'in a failed run', to: broken ? href({ name: 'runDetail', runId: broken }) : '#/run' },
    { label: 'See which thread caused it', sub: 'from the QNX kernel trace', to: broken ? href({ name: 'runDetail', runId: broken, tab: 'why' }) : '#/run' },
    { label: 'See the AI repair it', sub: 'and QNX check the repair', to: story ? href({ name: 'fix', id: story.id }) : '#/fix?new' },
  ];

  return (
    <div className="dash">
      <PageTitle title="Dashboard" />
      <div className="dash-main">
        <div className="dash-cards">
          <section className="card run-card" aria-label="Run a test">
            <h2>{spec?.name.replace(/_/g, ' ') ?? (scenarios.data ? 'No test yet' : 'Loading')}</h2>
            <p>{liveRunId ? 'running now' : spec ? 'ready to run' : scenarios.data ? 'add one under scenarios/' : 'reading your tests'}</p>
            {liveRunId
              ? <a className="big-round" href={href({ name: 'run', runId: liveRunId })} aria-label="Watch the run" data-tip="Watch the run"><Pause size={30} fill="currentColor" /></a>
              : (
                <button className="big-round" onClick={start} disabled={!spec || starting} aria-label={`Run ${spec?.name ?? 'a test'}`} data-tip="Run this test now">
                  {starting ? <span className="spinner" /> : <Play size={30} fill="currentColor" />}
                </button>
              )}
            <div className="mini-stats">
              <div><span>Takes</span><b>{spec?.duration_ms ? `${spec.duration_ms / 1000} s` : '—'}</b></div>
              <div><span>Last result</span><b>{!last || last.passed === null ? 'None' : last.passed ? 'Passed' : 'Failed'}</b></div>
            </div>
          </section>

          <section className="card" aria-label="Start here">
            <SectionHead title="Start here" count={3} href="#/runs" link="All runs" />
            <div className="tasks">
              {steps.map((s, i) => (
                <a key={s.label} href={s.to} className={i === 0 ? 'task first' : 'task'}>
                  <span className="task-play">{i === 0 ? <Search size={16} strokeWidth={2.6} /> : <Play size={14} fill="currentColor" />}</span>
                  <span className="task-text"><b>{s.label}</b><small>{s.sub}</small></span>
                  <span className="task-n">{i + 1}</span>
                </a>
              ))}
            </div>
          </section>

          <Findings story={story} tune={tune} loading={!fixes.data || !tunes.data} />
        </div>

        <Experiments fixes={fixList} tunes={tunes.data ?? []} runs={list} loading={!runs.data || !fixes.data || !tunes.data}
          error={runs.status === 'error' && !runs.data ? runs.error : undefined} retry={runs.reload} />
      </div>
      <Aside runs={list} fixes={fixList} tunes={tunes.data ?? []} />
    </div>
  );
}

// ------------------------------------------------------------------ key findings

function worst(trials: FixTrial[]): { message: string; us: number; limit: number } | null {
  let out: { message: string; us: number; limit: number } | null = null;
  for (const t of trials) {
    for (const [message, l] of Object.entries(t.latency)) {
      if (!out || l.worst_us / l.deadline_us > out.us / out.limit) out = { message, us: l.worst_us, limit: l.deadline_us };
    }
  }
  return out;
}

function Findings({ story, tune, loading }: { story?: Fix; tune?: Tune; loading: boolean }) {
  const late = story ? worst(story.baseline) : null;
  return (
    <section className="card" aria-label="Findings">
      <SectionHead title="Findings" count={[late, tune, story].filter(Boolean).length} href="#/fix" link="View all" />
      {loading ? <LoadingRows rows={5} /> : (
        <div className="tiles">
          <a className={`tile${late && late.us > late.limit ? ' red' : ''}`} href={story?.baseline[0] ? href({ name: 'runDetail', runId: story.baseline[0].run_id, tab: 'times' }) : '#/runs'}>
            <span className="tile-icon"><Timer size={17} /></span>
            <small>Slowest reply</small><b>{late ? fmtUs(late.us) : '—'}</b>
            <p>{late ? `The limit for ${late.message} is ${fmtUs(late.limit)}` : 'Run a test to measure it'}</p>
          </a>
          <a className="tile" href={tune ? href({ name: 'tune', id: tune.id }) : '#/tune?new'}>
            <span className="tile-icon"><Gauge size={17} /></span>
            <small>Best priority</small><b>{tune?.band ? tune.band.recommended : '—'}</b>
            <p>{tune?.band ? `${tune.component} works from ${tune.band.lo} to ${tune.band.hi}` : 'Tune finds the range that works'}</p>
          </a>
          <a className="tile" href={story ? href({ name: 'fix', id: story.id }) : '#/fix?new'}>
            <span className="tile-icon"><Sparkles size={17} /></span>
            <small>AI ideas tested</small><b>{story ? story.experiments.length : '—'}</b>
            <p>{!story ? 'The AI proposes, QNX decides' : story.outcome === 'fixed' ? (story.experiments.length > 1 ? 'First failed, last one held' : 'The first one held') : 'None of them held'}</p>
          </a>
          <a className="tile blue" href="#/run"><span className="tile-plus"><Plus size={20} /></span><b>New run</b></a>
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ experiments board

type Filter = 'all' | 'fail' | 'pass';
interface Cell { key: string; kind: 'bad' | 'good' | 'plain' | 'hatch'; level: string; title: string; text?: string; href?: string; runs?: number; people?: string[] }
interface Col { key: string; kind: string; name: string; href: string; cells: Cell[]; hot?: boolean }

const ruleText = (trials: FixTrial[]) => {
  const t = trials.find((x) => x.violations.length);
  return t ? t.violations.map((v) => `${v.message}: ${ruleCount(v.rule, v.count)}`).join('. ') : 'Every contract held';
};

function fixColumn(f: Fix): Col {
  const bad = (t: FixTrial[]) => t.some((x) => x.violations.length > 0);
  const link = href({ name: 'fix', id: f.id });
  const cells: Cell[] = [{
    key: 'before', kind: bad(f.baseline) ? 'bad' : 'good', level: bad(f.baseline) ? 'Failed' : 'Passed', title: 'Before any change',
    text: ruleText(f.baseline), runs: f.baseline.length, people: Object.keys(f.original), href: f.baseline[0] && href({ name: 'runDetail', runId: f.baseline[0].run_id }),
  }];
  f.experiments.forEach((x, i) => cells.push({
    key: `x${i}`, kind: bad(x.trials) ? 'bad' : 'good', level: bad(x.trials) ? 'Failed' : 'Passed',
    title: `AI idea ${i + 1}: ${Object.entries(x.changes).map(([c, p]) => `${c} at ${p}`).join(', ')}`,
    text: ruleText(x.trials), runs: x.trials.length, people: Object.keys(x.changes), href: link,
  }));
  if (f.outcome === 'no_priority_fix') cells.push({ key: 'end', kind: 'hatch', level: 'Stopped', title: 'The AI proposed no change', text: 'It says priorities are not the cause', href: link });
  if (f.state === 'running') cells.push({ key: 'run', kind: 'hatch', level: 'Running', title: 'Working on it', href: link });
  return { key: f.id, kind: 'Fix', name: f.scenario, href: link, cells, hot: f.outcome === 'fixed' && f.experiments.length > 1 };
}

function tuneColumn(t: Tune): Col {
  const runs = (a: number, b: number) => t.points.filter((p) => p.value >= a && p.value <= b).reduce((n, p) => n + p.trials.length, 0);
  const link = href({ name: 'tune', id: t.id });
  const why = (e: Tune['below']) => (e?.breaks[0] ? `${e.breaks[0].message}: ${ruleCount(e.breaks[0].rule, 2).replace(/^2 /, '')}` : undefined);
  const b = t.band;
  const cells: Cell[] = b ? [
    { key: 'lo', kind: 'bad', level: 'Failed', title: `Up to ${b.lo - 1}: too low`, text: why(t.below), runs: runs(0, b.lo - 1), people: [t.component], href: link },
    { key: 'ok', kind: 'good', level: 'Passed', title: `${b.lo} to ${b.hi}: works`, text: `Use ${b.recommended}. Every contract held`, runs: runs(b.lo, b.hi), people: [t.component], href: link },
    { key: 'hi', kind: 'bad', level: 'Failed', title: `${b.hi + 1} and up: too high`, text: why(t.above), runs: runs(b.hi + 1, 999), people: [t.component], href: link },
  ] : [{ key: 'none', kind: 'bad', level: t.state === 'running' ? 'Running' : 'Failed', title: 'No priority works yet', runs: t.runs_done, href: link }];
  return { key: t.id, kind: 'Tune', name: t.scenario, href: link, cells: cells.filter((c) => c.runs) };
}

function Experiments({ fixes, tunes, runs, loading, error, retry }: {
  fixes: Fix[]; tunes: Tune[]; runs: RunSummary[]; loading: boolean; error?: string; retry: () => void;
}) {
  const [filter, setFilter] = useState<Filter>('all');
  const cols = useMemo(() => {
    const out: Col[] = [...fixes.map(fixColumn), ...tunes.map(tuneColumn)].reverse();
    const plain = runs.filter((r) => !runTitle(r.scenario).origin).slice(0, 4);
    if (plain.length) {
      out.unshift({ key: 'runs', kind: 'Latest', name: 'runs', href: '#/runs', cells: plain.map((r) => ({
        key: r.run_id, kind: r.passed === false ? 'bad' as const : r.passed ? 'good' as const : 'plain' as const,
        level: isRunActive(r) ? 'Running' : r.passed === false ? 'Failed' : r.passed ? 'Passed' : 'No result', title: r.scenario,
        text: `${r.violations ? plural(r.violations, 'problem') : 'No problems'}, ${fmtRelative(r.started_at)}${r.simulated ? ', simulated' : ''}`,
        href: href({ name: 'runDetail', runId: r.run_id }),
      })) });
    }
    return out.map((c) => ({ ...c, cells: c.cells.filter((x) => filter === 'all' || x.kind === (filter === 'fail' ? 'bad' : 'good')) }));
  }, [fixes, tunes, runs, filter]);

  return (
    <section className="exp" aria-label="Experiments">
      <div className="exp-head">
        <h2>Experiments</h2>
        <a className="pill-btn" href="#/fix?new"><Wrench size={15} /> New fix</a>
        <span className="grow" />
        <PillTabs label="Show" value={filter} onChange={setFilter} tabs={[{ key: 'all', label: 'All' }, { key: 'fail', label: 'Failed' }, { key: 'pass', label: 'Passed' }]} />
      </div>
      {error ? <ErrorState message={error} onRetry={retry} /> : loading ? <LoadingRows rows={6} /> : !cols.length ? (
        <div className="exp-empty"><p>Each experiment you run becomes a column here.</p><a className="btn btn-primary" href="#/run">Run the first test</a></div>
      ) : (
        <div className="exp-board" style={{ ['--n' as string]: cols.length }}>
          {cols.map((c) => (
            <div key={c.key} className={`exp-col${c.hot ? ' hot' : ''}`}>
              <a className="exp-col-head" href={c.href}>{c.kind} <b className="ellipsis">{c.name}</b></a>
              {c.cells.map((x) => (
                <a key={x.key} className={`exp-cell ${x.kind}`} href={x.href}>
                  <Level tone={x.kind === 'bad' ? 'red' : x.kind === 'good' ? 'green' : x.kind === 'hatch' ? 'grey' : 'amber'}>{x.level}</Level>
                  <b>{x.title}</b>
                  {x.text && <p>{x.text}</p>}
                  {(x.people || x.runs) && <footer>{x.people && <Avatars names={x.people} />}{x.runs ? <span><Clock3 size={14} /> {plural(x.runs, 'run')}</span> : null}</footer>}
                </a>
              ))}
              {!c.cells.length && <div className="exp-cell hatch"><Level tone="grey">None</Level></div>}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ right column

const RING = ['var(--c-amber)', 'var(--c-green)', 'var(--c-red)', 'var(--c-blue)'];
const RING_TONE = ['amber', 'green', 'red', 'blue'];

function Aside({ runs, fixes, tunes }: { runs: RunSummary[]; fixes: Fix[]; tunes: Tune[] }) {
  const attention = useAttention();
  const done = runs.filter((r) => r.passed !== null);
  const passed = done.filter((r) => r.passed).length;
  const pct = done.length ? Math.round((passed / done.length) * 100) : 0;

  const bars = useMemo(() => {
    const rows = [
      ...tunes.map((t) => ({ label: 'Tune', name: t.scenario, trials: t.points.flatMap((p) => p.trials) })),
      ...[...fixes].reverse().map((f, i) => ({ label: `Fix ${i + 1}`, name: f.scenario, trials: [...f.baseline, ...f.experiments.flatMap((x) => x.trials)] })),
    ];
    return rows.slice(-5).map((r) => ({
      ...r, n: r.trials.length, pct: r.trials.length ? Math.round((r.trials.filter((t) => !t.violations.length).length / r.trials.length) * 100) : 0,
    }));
  }, [fixes, tunes]);

  // How many runs met each kind of problem; a run with 400 bad messages counts once.
  const causes = useMemo(() => {
    const n = new Map<string, number>();
    const trials = [...tunes.flatMap((t) => t.points.flatMap((p) => p.trials)), ...fixes.flatMap((f) => [...f.baseline, ...f.experiments.flatMap((x) => x.trials)])];
    for (const t of trials) for (const k of new Set(t.violations.map((v) => `${v.message}|${v.rule}`))) n.set(k, (n.get(k) ?? 0) + 1);
    const rows = [...n].sort((a, b) => b[1] - a[1]).slice(0, 4);
    const sum = rows.reduce((s, [, c]) => s + c, 0);
    return { sum, rows: rows.map(([k, c]) => {
      const [m, r] = k.split('|');
      const what = r === 'timing.reply_within' ? 'late' : r === 'prio.min' ? 'low priority' : ruleCount(r, 1).slice(2);
      return { label: m, what, n: c, pct: Math.round((c / sum) * 100) };
    }) };
  }, [fixes, tunes]);

  return (
    <aside className="dash-side" aria-label="At a glance">
      <section>
        <div className="side-title"><h2>Runs passed</h2>
          {done.length > 0 && <span className={`delta ${pct >= 50 ? 'up' : 'down'}`} tabIndex={0} data-tip="Runs where every contract held, out of all finished runs">{passed} of {done.length} {pct >= 50 ? <Check size={13} /> : <X size={13} />}</span>}
        </div>
        {done.length > 0 ? <div className="huge">{pct}<span>%</span></div> : <p className="muted">No finished run yet.</p>}
        {bars.length > 0 && (
          <div className="bars">
            {bars.map((b, i) => (
              <div key={i} className={`bar${i === bars.length - 1 ? ' now' : ''}`} tabIndex={0} data-tip={`${b.name}: ${b.pct}% of ${plural(b.n, 'run')} passed`}>
                <i style={{ height: `${b.pct}%` }} /><span>{b.label}</span><b className={b.pct === 0 ? 'zero' : ''}>{b.pct}%</b>
              </div>
            ))}
          </div>
        )}
      </section>
      {causes.sum > 0 && (
        <section>
          <div className="side-title"><h2>What broke</h2><span className="delta down" tabIndex={0} data-tip="How often each kind of problem appeared in the runs of these experiments"><TriangleAlert size={13} /> by run</span></div>
          <div className="donut-row">
            <Ring parts={causes.rows.map((r) => r.n)} total={causes.sum} label={String(causes.rows.length)} sub={causes.rows.length === 1 ? 'kind' : 'kinds'} />
            <ul>{causes.rows.map((r, i) => (
              <li key={`${r.label} ${r.what}`} data-tip={`${r.label}, ${r.what}: in ${plural(r.n, 'run')}`}><i className={`ring ring-${RING_TONE[i]}`} /><span><span className="ellipsis">{r.label}</span><small>{r.what}</small></span><b>{r.pct}%</b></li>
            ))}</ul>
          </div>
        </section>
      )}
      <section>
        <div className="side-title"><h2>Needs attention</h2><a href="#/runs">Runs <ChevronRight size={15} /></a></div>
        <div className="reminders">
          {attention.length === 0 && <p className="muted">Nothing right now.</p>}
          {attention.slice(0, 4).map((a) => (
            <a key={a.key} href={a.href} className="reminder">
              <Level tone={a.tone}>{a.level}</Level>
              <div className="big">{a.big}{a.unit && <small> {a.unit}</small>}</div>
              <p>{a.text}</p><ArrowUpRight size={15} className="go" aria-hidden />
            </a>
          ))}
        </div>
      </section>
    </aside>
  );
}

function Ring({ parts, total, label, sub }: { parts: number[]; total: number; label: string; sub: string }) {
  const R = 46;
  const C = 2 * Math.PI * R;
  const gap = parts.length > 1 ? 15 : 0;
  let at = 0;
  return (
    <svg className="donut" viewBox="0 0 120 120" role="img" aria-label={`${label} ${sub} of problem`}>
      {parts.map((n, i) => {
        const len = (n / total) * C;
        const dash = Math.max(0.1, len - gap);
        const el = (
          <circle key={i} cx={60} cy={60} r={R} fill="none" stroke={RING[i]} strokeWidth={9} strokeLinecap={parts.length > 1 ? 'round' : 'butt'}
            strokeDasharray={`${dash} ${C - dash}`} strokeDashoffset={-(at + gap / 2)} transform="rotate(-90 60 60)" />
        );
        at += len;
        return el;
      })}
      <text x={60} y={62} textAnchor="middle" className="donut-n">{label}</text>
      <text x={60} y={79} textAnchor="middle" className="donut-l">{sub}</text>
    </svg>
  );
}
