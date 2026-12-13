/* Which experiment a run belongs to. Fix and Tune make many runs; on their own those are only
 * "fusion at 34", so every list shows them under the experiment that made them. */
import { useMemo } from 'react';
import type { TraceApi } from '../api';
import type { Tone } from '../components/kit';
import type { Fix, FixTrial, Tune, TunePoint } from '../types';
import { useApi } from './hooks';
import { href } from './router';

/** One step of an experiment: the same priorities, run once or more. */
export interface Step { label: string; tone: Tone; runIds: string[]; open: string }
export interface Experiment { id: string; kind: 'fix' | 'tune'; scenario: string; label: string; href: string; steps: Step[] }

const done = new Map<string, Fix | Tune>(); // a finished experiment never changes

async function load<T extends Fix | Tune>(ids: string[], get: (id: string) => Promise<T>): Promise<T[]> {
  const all = await Promise.all(ids.map(async (id) => {
    const hit = done.get(id);
    if (hit) return hit as T;
    try {
      const x = await get(id);
      if (x.state !== 'running') done.set(id, x);
      return x;
    } catch { return null; } // one unreadable file must not hide the others
  }));
  return all.filter((x): x is NonNullable<typeof x> => x !== null) as T[];
}

export const loadFixes = async (api: TraceApi) => load((await api.fixes()).map((f) => f.id), (id) => api.fix(id));
export const loadTunes = async (api: TraceApi) => load((await api.tunes()).map((t) => t.id), (id) => api.tune(id));

/** The run worth opening for a priority: a failing one if there is one, else the latest. */
export function runToOpen(p: TunePoint): string {
  const late = (i: number) => Object.values(p.trials[i].latency).reduce((n, l) => n + l.late, 0);
  let best = p.trials.length - 1;
  if (p.status !== 'safe') p.trials.forEach((t, i) => { if (t.violations.length && (!p.trials[best].violations.length || late(i) > late(best))) best = i; });
  return p.trials[best].run_id;
}

const step = (label: string, trials: FixTrial[]): Step => {
  const bad = trials.find((t) => t.violations.length > 0);
  return { label, tone: bad ? 'red' : 'green', runIds: trials.map((t) => t.run_id), open: (bad ?? trials[trials.length - 1]).run_id };
};

function ofFix(f: Fix): Experiment {
  const tried = [...f.experiments, ...(f.pending ? [f.pending] : [])];
  return {
    id: f.id, kind: 'fix', scenario: f.scenario, label: f.scenario, href: href({ name: 'fix', id: f.id }),
    steps: [
      ...(f.baseline.length ? [step('Before any change', f.baseline)] : []),
      ...tried.filter((x) => x.trials.length).map((x) => step(Object.entries(x.changes).map(([c, p]) => `${c} at ${p}`).join(', '), x.trials)),
    ],
  };
}

function ofTune(t: Tune): Experiment {
  return {
    id: t.id, kind: 'tune', scenario: t.scenario, label: `${t.component} in ${t.scenario}`, href: href({ name: 'tune', id: t.id }),
    steps: t.points.filter((p) => p.trials.length).map((p) => ({
      label: `${t.component} at ${p.value}`, tone: p.status === 'safe' ? 'green' : p.status === 'broken' ? 'red' : 'amber',
      runIds: p.trials.map((x) => x.run_id), open: runToOpen(p),
    })),
  };
}

export function useExperiments(): { ready: boolean; list: Experiment[]; of: (runId: string) => Experiment | undefined; reload: () => void } {
  const q = useApi(async (api) => [...(await loadFixes(api)).map(ofFix), ...(await loadTunes(api)).map(ofTune)], []);
  const byRun = useMemo(() => {
    const m = new Map<string, Experiment>();
    for (const e of q.data ?? []) for (const s of e.steps) for (const id of s.runIds) m.set(id, e);
    return m;
  }, [q.data]);
  return { ready: q.data !== undefined || q.status === 'error', list: q.data ?? [], of: (id) => byRun.get(id), reload: q.reload };
}
