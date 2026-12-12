/* Run history: every stored run with verdict, target, violations and duration. Filterable by
 * scenario/run id text and by verdict; rows open the run detail view. */
import { useMemo, useState } from 'react';
import { History, Play, RefreshCw, Search } from 'lucide-react';
import { useApi, useInterval } from '../lib/hooks';
import { fmtDateTime, fmtDuration, fmtRelative, plural } from '../lib/format';
import { href, navigate } from '../lib/router';
import { EmptyState, ErrorState, LoadingRows, SimBadge, VerdictPill } from '../components/ui';
import { isRunActive, isRunInterrupted, type RunSummary } from '../types';

type VerdictFilter = 'all' | 'pass' | 'fail' | 'running';

function matchesVerdict(r: RunSummary, f: VerdictFilter): boolean {
  switch (f) {
    case 'all': return true;
    case 'pass': return r.passed === true;
    case 'fail': return r.passed === false;
    case 'running': return isRunActive(r);
  }
}

export function RunsPage() {
  const runs = useApi((api) => api.runs(), []);
  const [query, setQuery] = useState('');
  const [verdict, setVerdict] = useState<VerdictFilter>('all');
  const anyRunning = (runs.data ?? []).some(isRunActive);
  useInterval(runs.reload, anyRunning ? 2000 : 10000);

  const list = runs.data ?? [];
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return list.filter((r) => matchesVerdict(r, verdict)
      && (!q || r.scenario.toLowerCase().includes(q) || r.run_id.toLowerCase().includes(q) || r.target.toLowerCase().includes(q)));
  }, [list, query, verdict]);

  const counts = {
    all: list.length,
    pass: list.filter((r) => r.passed === true).length,
    fail: list.filter((r) => r.passed === false).length,
    running: list.filter(isRunActive).length,
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Run history</h1>
          <p className="page-sub">Every run is stored with all of its evidence events. Open one to inspect, report or turn it into a regression.</p>
        </div>
        <div className="actions">
          <button className="btn btn-ghost" onClick={runs.reload} aria-label="Refresh run list">
            {runs.status === 'loading' && runs.data ? <span className="spinner" /> : <RefreshCw size={14} />} Refresh
          </button>
          <a className="btn btn-primary" href="#/run"><Play size={14} /> New run</a>
        </div>
      </div>

      <section className="panel" aria-label="Runs">
        <div className="panel-head">
          <div className="input-icon" style={{ width: 280 }}>
            <Search size={13} />
            <input className="input" placeholder="Filter by scenario, run id or target" value={query}
              onChange={(e) => setQuery(e.target.value)} aria-label="Filter runs" />
          </div>
          <div className="seg" role="tablist" aria-label="Verdict filter">
            {(['all', 'pass', 'fail', 'running'] as VerdictFilter[]).map((f) => (
              <button key={f} role="tab" aria-selected={verdict === f} onClick={() => setVerdict(f)}>
                {f === 'all' ? 'All' : f === 'pass' ? 'Passed' : f === 'fail' ? 'Failed' : 'Running'}
                <span className="dim mono">{counts[f]}</span>
              </button>
            ))}
          </div>
          <span className="spacer" />
          <span className="meta">{plural(filtered.length, 'run')}</span>
        </div>
        {runs.status === 'error' && !runs.data ? <ErrorState message={runs.error!} onRetry={runs.reload} />
          : !runs.data ? <LoadingRows rows={8} />
          : list.length === 0 ? (
            <EmptyState icon={<History size={18} />} title="No runs recorded yet"
              action={<a className="btn btn-primary btn-sm" href="#/run"><Play size={13} /> Start a run</a>}>
              Runs started from the Studio or with <code>trace run</code> appear here.
            </EmptyState>
          ) : filtered.length === 0 ? (
            <EmptyState icon={<Search size={18} />} title="No runs match the filter" />
          ) : (
            <div style={{ overflow: 'auto' }}>
              <table className="table">
                <thead>
                  <tr>
                    <th>Verdict</th><th>Scenario</th><th className="col-runid">Run id</th><th>Target</th>
                    <th className="num">Violations</th><th className="num">Duration</th><th className="num">Started</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((r) => (
                    <tr key={r.run_id} className="clickable" onClick={() => navigate({ name: 'runDetail', runId: r.run_id })}>
                      <td><VerdictPill passed={r.passed} running={isRunActive(r)} interrupted={isRunInterrupted(r)} /></td>
                      <td>
                        <a className="mono strong" style={{ color: 'var(--text)' }} href={href({ name: 'runDetail', runId: r.run_id })}
                          onClick={(e) => e.stopPropagation()}>{r.scenario}</a>
                      </td>
                      <td className="mono muted col-runid">{r.run_id}</td>
                      <td>{r.simulated ? <SimBadge /> : <span className="mono">{r.target}</span>}</td>
                      <td className="num" style={{ color: r.violations ? 'var(--fail)' : 'var(--text-3)' }}>{r.violations}</td>
                      <td className="num muted">{r.started_at && r.finished_at ? fmtDuration((r.finished_at - r.started_at) * 1e6, 3) : '—'}</td>
                      <td className="num muted" title={fmtDateTime(r.started_at)}>{fmtRelative(r.started_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </section>
    </div>
  );
}
