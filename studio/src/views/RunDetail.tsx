/* A stored run. The top says what happened in one sentence; each part of the evidence has its own
 * sub-page: summary, cause, timeline, reply times, events. */
import { useMemo, useState } from 'react';
import { CircleAlert, CircleCheck, Cpu, Flag, Link2, Radio, Timer, TriangleAlert } from 'lucide-react';
import { useApi } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { RunModel } from '../lib/runModel';
import { useExperiments } from '../lib/experiments';
import { fmtDateTime, fmtDuration, fmtEndReason, plural } from '../lib/format';
import { href, navigate } from '../lib/router';
import { ORIGIN, runTitle } from '../lib/words';
import { ErrorState, LoadingRows, SimBadge, useToast } from '../components/ui';
import { Fact, HeadCard, PageTitle, type SubPage } from '../components/kit';
import { RunView, useRunContracts, type RunTab } from '../viz/RunView';
import { headline, problemsOf, RunSummary } from '../viz/Verdict';
import { isLate, useRunActions } from '../viz/RunActions';
import { WhyPanel } from '../viz/WhyPanel';
import type { RunDetail } from '../types';
import { RunsTree } from './RunsTree';

const TABS: RunTab[] = ['summary', 'why', 'timeline', 'times', 'events'];

export function RunDetailPage({ runId, tab }: { runId: string; tab?: string }) {
  const detail = useApi((api) => api.run(runId), [runId]);
  return (
    <div className="page page-fill">
      <RunsTree current={runId} />
      {detail.data ? <Detail d={detail.data} runId={runId} tab={tab} /> : (
        <>
          <PageTitle title="Run" />
          <section className="card">
            {detail.status === 'error' ? <ErrorState title="This run could not be loaded" message={detail.error} onRetry={detail.reload} /> : <LoadingRows rows={8} />}
          </section>
        </>
      )}
    </div>
  );
}

function Detail({ d, runId, tab: wanted }: { d: RunDetail; runId: string; tab?: string }) {
  const { status } = useApp();
  const toast = useToast();
  const scenarios = useApi((api) => api.scenarios(), []);
  const [selectRequest, setSelectRequest] = useState<{ seq: number; nonce: number } | null>(null);
  const model = useMemo(() => RunModel.from(d.events), [d]);
  const contracts = useRunContracts(model.runStart?.contracts);
  const problems = useMemo(() => problemsOf(model), [model]);

  const run = d.run;
  const active = Boolean(d.active);
  const spec = scenarios.data?.find((s) => s.name === run.scenario);
  const late = model.events.some(isLate);
  const hasWhy = !active && !run.simulated && Boolean(d.why_available) && model.events.some((e) => e.kind === 'violation' && e.rule === 'timing.reply_within');
  const experiment = useExperiments().of(runId);
  const actions = useRunActions({ runId, scenario: run.scenario, target: run.target, traceAvailable: Boolean(d.trace_available), finished: run.finished_at !== null, simulated: run.simulated, late, experiment });

  const nav: SubPage[] = [
    { key: 'summary', label: 'Summary' },
    ...(hasWhy ? [{ key: 'why', label: 'Why it was late', tip: 'Which thread had the CPU, from the QNX kernel trace' }] : []),
    { key: 'timeline', label: 'Timeline', tip: 'Who sent what to whom, and when' },
    { key: 'times', label: 'Reply times', tip: 'Every reply against its deadline' },
    { key: 'events', label: 'Events', tip: 'The full record' },
  ];
  const tab = (TABS.includes(wanted as RunTab) && nav.some((n) => n.key === wanted) ? wanted : 'summary') as RunTab;
  const setTab = (t: string) => navigate({ name: 'runDetail', runId, tab: t === 'summary' ? undefined : t }, true);
  const open = (seq: number) => { setSelectRequest({ seq, nonce: Date.now() }); setTab('timeline'); };

  const { title, origin } = runTitle(run.scenario);
  const passed = d.verdict?.passed;
  const t = model.runStart?.target;
  const people = model.lanes.filter((l) => l.kind !== 'service').map((l) => l.name);
  const copy = () => navigator.clipboard.writeText(window.location.href).then(() => toast('ok', 'Link copied'), () => toast('error', 'The link could not be copied'));

  return (
    <>
      <PageTitle title={title} nav={nav} value={tab} onNav={setTab}
        icon={<button className="title-icon" onClick={copy} aria-label="Copy a link to this run" data-tip="Copy a link to this run"><Link2 size={16} /></button>} />
      <HeadCard title={active ? 'Still running' : headline(d.verdict, problems)} tone={passed === undefined ? undefined : passed ? 'good' : 'bad'}
        icon={active ? undefined : passed ? <span className="verdict good"><CircleCheck size={15} /> Passed</span> : passed === false ? <span className="verdict bad"><CircleAlert size={15} /> Failed</span> : undefined}
        tools={active ? undefined : actions.menu} people={people}
        actions={active ? <a className="btn btn-primary" href={href({ name: 'run', runId })}><Radio size={15} /> Watch live</a> : actions.main}
        facts={<>
          <Fact icon={<Timer size={17} />} tip={model.runEnd ? `The run ${fmtEndReason(model.runEnd.reason)}` : 'No end was recorded'}>{fmtDuration(model.endNs, 3)}</Fact>
          {run.started_at && <Fact icon={<Flag size={15} className="flag" fill="currentColor" />} tip={runId}>{fmtDateTime(run.started_at)}</Fact>}
          {run.simulated ? <SimBadge /> : <Fact icon={<Cpu size={16} />} tip={`Target ${run.target}`}>{t ? `${t.os ?? 'QNX'} ${t.release ?? ''}`.trim() : run.target}</Fact>}
        </>}>
        {spec?.description || (origin ? `${ORIGIN[origin]} ran ${experiment?.scenario ?? 'this test'} with ${title === 'Before any change' ? 'the system as it is' : title}.`
          : `${plural(model.events.length, 'event')} recorded.`)}
      </HeadCard>
      {actions.dialog}
      {d.error && <div className="callout callout-error" role="alert"><TriangleAlert size={15} /><span>The run stopped with an error: {d.error}</span></div>}

      {tab === 'summary' && <RunSummary model={model} verdict={active ? null : d.verdict} contracts={contracts} onOpen={open} onWhy={hasWhy ? () => setTab('why') : undefined} />}
      {tab === 'why' && <WhyPanel runId={runId} onSelect={open} />}
      <RunView tab={tab} onTab={setTab} model={model} version={model.version} runId={runId} live={false} durationMs={spec?.duration_ms ?? null}
        contracts={contracts} aiEnabled={Boolean(status?.ai_enabled)} aiModel={status?.ai_model ?? null} selectRequest={selectRequest} />
    </>
  );
}
