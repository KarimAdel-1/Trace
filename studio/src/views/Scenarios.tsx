/* Scenarios and regression tests in the workspace: what a test does, a one-click run on the chosen
 * target, the YAML as authored, and the compiled form the agent receives. */
import { useEffect, useState } from 'react';
import { AlertTriangle, CircleAlert, FileText, FlaskConical, Play, Timer } from 'lucide-react';
import { useApi } from '../lib/hooks';
import { startRunAndOpen } from '../lib/actions';
import { fmtRelative, plural } from '../lib/format';
import { href, navigate } from '../lib/router';
import { GLOSSARY } from '../lib/words';
import { CodeBlock, EmptyState, ErrorState, Info, LoadingRows, useToast, VerdictPill } from '../components/ui';
import { Column, Fact, HeadCard, PageTitle, SideTree, Tag, type SubPage } from '../components/kit';
import { isRunActive, isRunInterrupted, type ScenarioSummary } from '../types';
import { TargetPicker } from './Run';

const broken = (s: ScenarioSummary) => (s.diagnostics ?? []).some((d) => d.level === 'error');

export function ScenariosPage({ name }: { name?: string }) {
  const list = useApi((api) => api.scenarios(), []);
  const [query, setQuery] = useState('');

  // select the first scenario when none is in the URL
  useEffect(() => {
    if (!name && list.data?.length) navigate({ name: 'scenarios', name2: list.data[0].name }, true);
  }, [name, list.data]);

  const q = query.trim().toLowerCase();
  const node = (s: ScenarioSummary) => ({
    key: s.name, label: s.name, tone: broken(s) ? 'red' as const : 'grey' as const, current: s.name === name,
    href: href({ name: 'scenarios', name2: s.name }), tip: broken(s) ? 'This file has an error' : undefined,
  });
  const items = (list.data ?? []).filter((s) => !q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q));
  return (
    <div className="page">
      <SideTree query={query} onQuery={setQuery} placeholder="Search..." empty={list.data ? 'No tests yet.' : 'Loading…'}
        groups={[{ title: 'Scenarios', nodes: items.filter((s) => !s.is_regression).map(node) }, { title: 'Regression tests', nodes: items.filter((s) => s.is_regression).map(node) }]}
        action={{ label: 'New run', href: '#/run' }} />
      {name ? <ScenarioDetail key={name} name={name} summary={list.data?.find((s) => s.name === name)} /> : (
        <>
          <PageTitle title="Tests" />
          <section className="card">
            {list.status === 'error' && !list.data ? <ErrorState message={list.error!} onRetry={list.reload} />
              : !list.data ? <LoadingRows rows={6} />
                : <EmptyState icon={<FlaskConical size={18} />} title="No tests yet">Add scenario files under scenarios/ in the workspace.</EmptyState>}
          </section>
        </>
      )}
    </div>
  );
}

type Tab = 'about' | 'file' | 'compiled';

function ScenarioDetail({ name, summary }: { name: string; summary?: ScenarioSummary }) {
  const detail = useApi((api) => api.scenario(name), [name]);
  const runs = useApi((api) => api.runs(), []);
  const toast = useToast();
  const [target, setTarget] = useState('');
  const [starting, setStarting] = useState(false);
  const [tab, setTab] = useState<Tab>('about');

  const run = async () => {
    setStarting(true);
    const err = await startRunAndOpen(name, target || 'sim');
    setStarting(false);
    if (err) toast('error', `Could not start ${name}: ${err}`);
  };

  const d = detail.data;
  const diagnostics = d?.diagnostics ?? summary?.diagnostics ?? [];
  const compiles = d?.ok ?? summary?.ok ?? true;
  const regression = d?.is_regression ?? summary?.is_regression;
  const mine = (runs.data ?? []).filter((r) => r.scenario === name);
  const nav: SubPage[] = [
    { key: 'about', label: 'Overview' }, { key: 'file', label: 'Test file', tip: 'The YAML file that describes this test' },
    { key: 'compiled', label: 'Compiled', tip: GLOSSARY.kst },
  ];
  return (
    <>
      <PageTitle title={name} nav={nav} value={tab} onNav={(t) => setTab(t as Tab)} />
      <HeadCard title={regression ? 'Regression test' : 'Scenario'} icon={<Info tip={regression ? GLOSSARY.regression : GLOSSARY.scenario} />}
        people={d?.components}
        facts={<>
          <Fact icon={<Timer size={17} />} tip="How long one run takes">{summary?.duration_ms != null ? `${summary.duration_ms / 1000} s` : '—'}</Fact>
          <TargetPicker value={target} onChange={setTarget} />
        </>}
        actions={<button className="btn btn-primary" onClick={run} disabled={starting || !compiles} data-tip={compiles ? undefined : 'Fix the errors in the file first'}>
          {starting ? <span className="spinner" /> : <Play size={14} fill="currentColor" />} Run</button>}>
        {d?.description || summary?.description || 'This test has no description.'}
      </HeadCard>
      {diagnostics.map((g, i) => (
        <div key={i} className={`callout ${g.level === 'error' ? 'callout-error' : 'callout-warn'}`}>
          {g.level === 'error' ? <CircleAlert size={15} /> : <AlertTriangle size={15} />}
          <span>{g.line ? `Line ${g.line}: ` : ''}{g.message}</span>
        </div>
      ))}
      {detail.status === 'error' && !d ? <section className="card"><ErrorState message={detail.error!} onRetry={detail.reload} /></section>
        : !d ? <section className="card"><LoadingRows rows={10} /></section>
          : tab === 'file' ? <section className="card pad"><CodeBlock text={d.yaml} lang="yaml" /></section>
            : tab === 'compiled' ? <section className="card pad">{d.kst ? <CodeBlock text={d.kst} lang="kct" /> : <p className="muted">Not compiled. Fix the errors above first.</p>}</section>
              : (
                <div className="board board-3">
                  <Column title="Contracts it checks" count={summary?.contracts?.length ?? 0}>
                    {(summary?.contracts ?? []).map((c) => (
                      <a key={c} className="card run-tile" href={href({ name: 'contracts', id: c })}><div className="rt-tags"><Tag tone="blue">Contract</Tag></div><h4>{c}</h4></a>
                    ))}
                  </Column>
                  <Column title="Programs it starts" count={d.components.length}>
                    {d.components.length ? <div className="card checks"><ul>{d.components.map((c) => <li key={c} className="plain-li"><FileText size={17} /><div><b>{c}</b></div></li>)}</ul></div> : <p className="column-empty">None</p>}
                  </Column>
                  <Column title="Latest runs" count={mine.length}>
                    {mine.slice(0, 5).map((r) => (
                      <a key={r.run_id} className="card run-tile" href={href({ name: 'runDetail', runId: r.run_id })}>
                        <div className="rt-tags"><VerdictPill passed={r.passed} running={isRunActive(r)} interrupted={isRunInterrupted(r)} /></div>
                        <h4>{r.violations ? plural(r.violations, 'problem') : 'No problems'}</h4><footer>{fmtRelative(r.started_at)}</footer>
                      </a>
                    ))}
                    {!mine.length && <p className="column-empty">Not run yet</p>}
                  </Column>
                </div>
              )}
    </>
  );
}
