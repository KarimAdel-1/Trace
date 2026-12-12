/* Scenarios and regression tests in the workspace: the YAML as authored, the compiled KST the
 * agent receives, compile diagnostics, and a one-click run on the chosen target. */
import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, CircleAlert, FlaskConical, Play, Repeat, Search } from 'lucide-react';
import { useApi } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { defaultTarget, startRunAndOpen } from '../lib/actions';
import { href, navigate } from '../lib/router';
import { CodeBlock, EmptyState, ErrorState, LoadingRows, useToast } from '../components/ui';
import type { ScenarioSummary } from '../types';

export function ScenariosPage({ name }: { name?: string }) {
  const list = useApi((api) => api.scenarios(), []);
  const [query, setQuery] = useState('');

  // select the first scenario when none is in the URL
  useEffect(() => {
    if (!name && list.data?.length) navigate({ name: 'scenarios', name2: list.data[0].name }, true);
  }, [name, list.data]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const items = (list.data ?? []).filter((s) => !q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q));
    return {
      scenarios: items.filter((s) => !s.is_regression),
      regressions: items.filter((s) => s.is_regression),
    };
  }, [list.data, query]);

  return (
    <div className="page-full">
      <div className="split">
        <section className="panel list-panel" aria-label="Scenario list">
          <div className="panel-head">
            <div className="input-icon grow">
              <Search size={13} />
              <input className="input" placeholder="Filter scenarios" value={query} onChange={(e) => setQuery(e.target.value)}
                aria-label="Filter scenarios" />
            </div>
          </div>
          <div className="list-scroll" role="listbox" aria-label="Scenarios">
            {list.status === 'error' && !list.data ? <ErrorState message={list.error!} onRetry={list.reload} />
              : !list.data ? <LoadingRows rows={6} />
              : list.data.length === 0 ? (
                <EmptyState icon={<FlaskConical size={18} />} title="No scenarios">
                  Add YAML scenarios under <code>scenarios/</code> in the workspace.
                </EmptyState>
              ) : (
                <>
                  <ScenarioGroup title="Scenarios" items={groups.scenarios} selected={name} />
                  <ScenarioGroup title="Regression tests" items={groups.regressions} selected={name} />
                </>
              )}
          </div>
        </section>
        {name ? <ScenarioDetailPanel name={name} summary={list.data?.find((s) => s.name === name)} />
          : <section className="panel" style={{ display: 'grid', placeItems: 'center' }}><EmptyState title="Select a scenario" /></section>}
      </div>
    </div>
  );
}

function ScenarioGroup({ title, items, selected }: { title: string; items: ScenarioSummary[]; selected?: string }) {
  if (!items.length) return null;
  return (
    <>
      <div className="nav-section">{title} · {items.length}</div>
      {items.map((s) => {
        const errors = (s.diagnostics ?? []).filter((d) => d.level === 'error').length;
        return (
          <a key={s.name} className="list-item" role="option" aria-selected={s.name === selected}
            href={href({ name: 'scenarios', name2: s.name })} style={{ color: 'inherit', textDecoration: 'none' }}>
            <span className="li-title">
              {s.is_regression ? <Repeat size={13} color="var(--accent)" aria-label="regression" /> : <FlaskConical size={13} color="var(--text-3)" />}
              <span className="ellipsis">{s.name}</span>
              {errors > 0 && <CircleAlert size={13} color="var(--fail)" aria-label="does not compile" />}
            </span>
            <span className="li-sub">{s.description || s.path}</span>
          </a>
        );
      })}
    </>
  );
}

function ScenarioDetailPanel({ name, summary }: { name: string; summary?: ScenarioSummary }) {
  const { status } = useApp();
  const detail = useApi((api) => api.scenario(name), [name]);
  const toast = useToast();
  const [target, setTarget] = useState('');
  const [starting, setStarting] = useState(false);
  useEffect(() => {
    if (!target && status) setTarget(defaultTarget(status));
  }, [status, target]);

  const run = async () => {
    setStarting(true);
    const err = await startRunAndOpen(name, target || 'sim');
    setStarting(false);
    if (err) toast('error', `Could not start ${name}: ${err}`);
  };

  const d = detail.data;
  const diagnostics = d?.diagnostics ?? summary?.diagnostics ?? [];
  const compiles = d?.ok ?? summary?.ok ?? true;

  return (
    <section className="panel view-panel" aria-label={`Scenario ${name}`}>
      <div className="panel-head">
        {(d?.is_regression ?? summary?.is_regression) ? <Repeat size={15} color="var(--accent)" /> : <FlaskConical size={15} style={{ color: 'var(--text-3)' }} />}
        <h2 className="panel-title mono" style={{ textTransform: 'none', letterSpacing: 0 }}>{name}</h2>
        {(d?.is_regression ?? summary?.is_regression) && <span className="badge badge-accent">regression</span>}
        <span className="meta mono ellipsis">{d?.path ?? summary?.path}</span>
        <span className="spacer" />
        <select className="select mono" style={{ height: 26, fontSize: 12, minWidth: 150 }} value={target}
          onChange={(e) => setTarget(e.target.value)} aria-label="Target">
          {(status?.targets ?? [{ id: 'sim', label: 'Simulator', simulated: true }]).map((t) => (
            <option key={t.id} value={t.id}>{t.label}</option>
          ))}
        </select>
        <button className="btn btn-primary btn-sm" onClick={run} disabled={starting || !compiles}
          title={compiles ? `Run ${name}` : 'Fix the compile errors first'}>
          {starting ? <span className="spinner" /> : <Play size={13} />} Run
        </button>
      </div>
      <div className="view-scroll">
        {(d?.description ?? summary?.description) && <p style={{ margin: 0, color: 'var(--text-2)' }}>{d?.description ?? summary?.description}</p>}
        {summary && (
          <dl className="kv">
            <dt>Contracts</dt><dd>{(summary.contracts ?? []).join(', ') || '—'}</dd>
            <dt>Duration</dt><dd>{summary.duration_ms != null ? `${summary.duration_ms} ms` : '—'}</dd>
          </dl>
        )}
        {diagnostics.length > 0 && (
          <div className="stack" style={{ gap: 6 }}>
            {diagnostics.map((g, i) => (
              <div key={i} className={`callout ${g.level === 'error' ? 'callout-error' : 'callout-warn'}`}>
                {g.level === 'error' ? <CircleAlert size={14} /> : <AlertTriangle size={14} />}
                <span><span className="mono">{g.line ? `line ${g.line}: ` : ''}</span>{g.message}</span>
              </div>
            ))}
          </div>
        )}
        {detail.status === 'error' && !d ? <ErrorState message={detail.error!} onRetry={detail.reload} />
          : !d ? <LoadingRows rows={10} />
          : (
            <div className="scenario-detail">
              <div className="stack" style={{ gap: 6, minWidth: 0 }}>
                <div className="label">Scenario YAML</div>
                <CodeBlock text={d.yaml} lang="yaml" />
              </div>
              <div className="stack" style={{ gap: 6, minWidth: 0 }}>
                <div className="label">Compiled KST v1 (sent to trace-agent)</div>
                {d.kst ? <CodeBlock text={d.kst} lang="kct" /> : <div className="muted">Not compiled: fix the diagnostics above.</div>}
              </div>
            </div>
          )}
      </div>
    </section>
  );
}
