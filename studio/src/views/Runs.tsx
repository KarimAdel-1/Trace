/* All runs, as a board (broken, passed, in progress) or as a table. */
import { useMemo, useState } from 'react';
import { CircleAlert, Flag, History, Timer } from 'lucide-react';
import { useExperiments, type Experiment } from '../lib/experiments';
import { useApi, useInterval } from '../lib/hooks';
import { fmtDateTime, fmtDuration, fmtNumber, fmtRelative, plural } from '../lib/format';
import { href, navigate } from '../lib/router';
import { GLOSSARY, ORIGIN, runTitle } from '../lib/words';
import { EmptyState, ErrorState, LoadingRows, PillTabs, SimBadge, VerdictPill } from '../components/ui';
import { Avatars, Column, Fact, HeadCard, PageTitle, PlusLink, Tag } from '../components/kit';
import { isRunActive, isRunInterrupted, type RunSummary } from '../types';
import { RunsTree } from './RunsTree';

type Source = 'all' | 'own' | 'fix' | 'tune';
const sourceOf = (r: RunSummary): Source => runTitle(r.scenario).origin ?? 'own';
const took = (r: RunSummary) => (r.started_at && r.finished_at ? fmtDuration((r.finished_at - r.started_at) * 1e6, 2) : '—');

export function RunsPage() {
  const runs = useApi((api) => api.runs(), []);
  const [source, setSource] = useState<Source>('all');
  const [view, setView] = useState<'board' | 'table'>('board');
  const all = runs.data ?? [];
  const { of } = useExperiments();
  useInterval(runs.reload, all.some(isRunActive) ? 2000 : 10000);
  const list = useMemo(() => all.filter((r) => source === 'all' || sourceOf(r) === source), [all, source]);
  const has = (s: Source) => all.some((r) => sourceOf(r) === s);
  const rest = list.filter((r) => r.passed === null);
  const times = list.map((r) => r.started_at).filter((t): t is number => t !== null);
  const day = (t: number) => new Date(t).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  const from = times.length ? day(Math.min(...times)) : '';
  const to = times.length ? day(Math.max(...times)) : '';

  return (
    <div className="page">
      <RunsTree />
      <PageTitle title="Runs" value={source} onNav={(k) => setSource(k as Source)} nav={[
        { key: 'all', label: 'All runs' },
        ...(has('own') ? [{ key: 'own', label: 'Scenarios', tip: 'Runs you started yourself' }] : []),
        ...(has('fix') ? [{ key: 'fix', label: 'Fix with AI', tip: 'Runs that tested an idea of the AI' }] : []),
        ...(has('tune') ? [{ key: 'tune', label: 'Tune', tip: 'Runs that searched for a good priority' }] : []),
      ]} />
      <HeadCard title="What happened in each test" actions={<a className="btn btn-primary" href="#/run">New run</a>}
        facts={<>
          <Fact icon={<Timer size={17} />}>{plural(list.length, 'run')}</Fact>
          {from && <Fact icon={<Flag size={15} className="flag" fill="currentColor" />}>{from === to ? from : `${from} – ${to}`}</Fact>}
        </>}>
        A run starts your programs and checks every message between them against the contracts. Open one to see what broke and why.
      </HeadCard>
      <PillTabs label="View" value={view} onChange={setView} tabs={[{ key: 'board', label: 'Board' }, { key: 'table', label: 'Table view' }]} />
      {runs.status === 'error' && !runs.data ? <section className="card"><ErrorState message={runs.error!} onRetry={runs.reload} /></section>
        : !runs.data ? <section className="card"><LoadingRows rows={8} /></section>
          : !list.length ? (
            <section className="card">
              <EmptyState icon={<History size={18} />} title="No runs yet" action={<a className="btn btn-primary" href="#/run">Start the first run</a>}>
                Runs you start here, or from the command line, appear on this page.
              </EmptyState>
            </section>
          ) : view === 'board' ? (
            <div className="board">
              <RunColumn title="Broke a contract" of={of} runs={list.filter((r) => r.passed === false)} />
              <RunColumn title="Passed" of={of} runs={list.filter((r) => r.passed === true)} />
              {rest.length > 0 && <RunColumn title="No result" of={of} runs={rest} />}
            </div>
          ) : <RunTable runs={list} of={of} />}
    </div>
  );
}

type Of = (runId: string) => Experiment | undefined;

function RunColumn({ title, runs, of }: { title: string; runs: RunSummary[]; of: Of }) {
  const [max, setMax] = useState(12);
  return (
    <Column title={title} count={runs.length} action={<PlusLink href="#/run" label="New run" />}>
      <div className="column-grid">{runs.slice(0, max).map((r) => <RunCard key={r.run_id} r={r} from={of(r.run_id)} />)}</div>
      {runs.length > max && <button className="more-btn" onClick={() => setMax((m) => m + 24)}>Show {Math.min(24, runs.length - max)} more</button>}
      {!runs.length && <p className="column-empty">None</p>}
    </Column>
  );
}

function RunCard({ r, from }: { r: RunSummary; from?: Experiment }) {
  const { title, origin } = runTitle(r.scenario);
  const parts = origin ? [...title.matchAll(/([^\s,]+) at \d+/g)].map((m) => m[1]) : [];
  return (
    <a className="card run-tile" href={href({ name: 'runDetail', runId: r.run_id })}>
      <div className="rt-tags">
        <Tag tone={origin === 'tune' ? 'amber' : origin === 'fix' ? 'blue' : 'grey'}>{origin ? ORIGIN[origin] : 'Scenario'}</Tag>
        {r.simulated && <SimBadge />}
        {r.passed === null && <VerdictPill passed={null} running={isRunActive(r)} interrupted={isRunInterrupted(r)} />}
      </div>
      <h4>{title}</h4>
      {from && <p>{from.scenario}</p>}
      <footer>
        {parts.length > 0 && <Avatars names={parts} />}
        <span data-tip={fmtDateTime(r.started_at)}>{fmtRelative(r.started_at)}</span>
        <span className="rt-facts">
          {r.violations > 0 && <span data-tip={`${plural(r.violations, 'problem')}. ${GLOSSARY.violation}`}><CircleAlert size={14} /> {fmtNumber(r.violations)}</span>}
          <span data-tip="How long the run took"><Timer size={14} /> {took(r)}</span>
        </span>
      </footer>
    </a>
  );
}

function RunTable({ runs, of }: { runs: RunSummary[]; of: Of }) {
  return (
    <section className="card table-card">
      <table className="table">
        <thead><tr><th>Result</th><th>Run</th><th className="col-opt">Made by</th><th className="num">Problems</th><th className="num col-opt">Took</th><th className="num">Started</th></tr></thead>
        <tbody>
          {runs.map((r) => {
            const { title, origin } = runTitle(r.scenario);
            return (
              <tr key={r.run_id} className="clickable" onClick={() => navigate({ name: 'runDetail', runId: r.run_id })}>
                <td><VerdictPill passed={r.passed} running={isRunActive(r)} interrupted={isRunInterrupted(r)} /></td>
                <td><a className="plain strong" href={href({ name: 'runDetail', runId: r.run_id })} data-tip={r.run_id} onClick={(e) => e.stopPropagation()}>{title}</a> {r.simulated && <SimBadge />}</td>
                <td className="col-opt muted">{origin ? ORIGIN[origin] : 'You'}{of(r.run_id) ? `, ${of(r.run_id)!.scenario}` : ''}</td>
                <td className={`num${r.violations ? ' bad-text' : ' muted'}`}>{fmtNumber(r.violations)}</td>
                <td className="num muted col-opt">{took(r)}</td>
                <td className="num muted"><span data-tip={fmtDateTime(r.started_at)}>{fmtRelative(r.started_at)}</span></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
