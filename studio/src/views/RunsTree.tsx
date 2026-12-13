/* The side list of the Runs section: each scenario with its runs, and each experiment with the
 * priorities it tried. */
import { useState } from 'react';
import { SideTree, type TreeNode } from '../components/kit';
import { useExperiments, type Experiment } from '../lib/experiments';
import { useApi, useInterval } from '../lib/hooks';
import { fmtRelative, plural } from '../lib/format';
import { href } from '../lib/router';
import { runTitle } from '../lib/words';
import { isRunActive, type RunSummary } from '../types';

function toneOf(r: RunSummary) {
  return r.passed === false ? 'red' as const : r.passed ? 'green' as const : isRunActive(r) ? 'amber' as const : 'grey' as const;
}

export function RunsTree({ current }: { current?: string }) {
  const runs = useApi((api) => api.runs(), []);
  const experiments = useExperiments();
  const [query, setQuery] = useState('');
  useInterval(() => { runs.reload(); experiments.reload(); }, 8000);
  const q = query.trim().toLowerCase();

  // Runs outside any experiment, by scenario.
  const own = new Map<string, RunSummary[]>();
  for (const r of experiments.ready ? runs.data ?? [] : []) {
    const title = runTitle(r.scenario).title;
    if (experiments.of(r.run_id) || (q && !`${title} ${r.run_id}`.toLowerCase().includes(q))) continue;
    own.set(title, [...(own.get(title) ?? []), r]);
  }
  const ownNodes: TreeNode[] = [...own].map(([title, rs]) => ({
    key: title, label: title, tone: toneOf(rs[0]), end: rs.length > 1 ? rs.length : undefined,
    href: rs.length === 1 ? href({ name: 'runDetail', runId: rs[0].run_id }) : undefined, current: rs.length === 1 && rs[0].run_id === current,
    children: rs.length === 1 ? undefined : rs.map((r, i) => ({
      key: r.run_id, label: `Run ${rs.length - i}, ${fmtRelative(r.started_at)}`, tone: toneOf(r), current: r.run_id === current, href: href({ name: 'runDetail', runId: r.run_id }),
    })),
  }));

  const nodes = (kind: Experiment['kind']): TreeNode[] => experiments.list
    .filter((e) => e.kind === kind && (!q || `${e.label} ${e.steps.map((s) => s.label).join(' ')}`.toLowerCase().includes(q)))
    .map((e) => ({
      key: e.id, label: e.label, end: e.steps.length, children: e.steps.map((s) => ({
        key: s.label + s.open, label: s.label, tone: s.tone, current: current !== undefined && s.runIds.includes(current),
        href: href({ name: 'runDetail', runId: s.open }), tip: s.runIds.length > 1 ? plural(s.runIds.length, 'run') : undefined,
      })),
    }));
  return (
    <SideTree query={query} onQuery={setQuery} placeholder="Search..." empty={runs.data && experiments.ready ? 'No runs yet.' : 'Loading…'} openFirst
      groups={[{ title: 'Scenarios', nodes: ownNodes }, { title: 'Fix with AI', nodes: nodes('fix') }, { title: 'Tune', nodes: nodes('tune') }]}
      action={{ label: 'New run', href: '#/run' }} />
  );
}
