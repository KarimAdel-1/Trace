/* What deserves a look: failed tests that were not repaired, contracts with problems, and what the
 * last tune and fix concluded. Shared by the bell and the dashboard. */
import { useMemo } from 'react';
import type { Tone } from '../components/kit';
import { useApi, useInterval } from './hooks';
import { plural } from './format';
import { href } from './router';

export interface Attention { key: string; big: string; unit?: string; text: string; level: string; tone: Tone; href: string }

export function useAttention(): Attention[] {
  const runs = useApi((api) => api.runs(), []);
  const contracts = useApi((api) => api.contracts(), []);
  const fixes = useApi((api) => api.fixes(), []);
  const tune = useApi(async (api) => { const t = (await api.tunes())[0]; return t ? api.tune(t.id) : null; }, []);
  useInterval(runs.reload, 15000);
  return useMemo(() => {
    const out: Attention[] = [];
    const seen = new Set<string>();
    for (const r of runs.data ?? []) {
      if (seen.has(r.scenario) || /^(tune|fix)_/.test(r.scenario)) continue;
      seen.add(r.scenario);
      if (r.passed === false && seen.size <= 6) {
        out.push({ key: r.run_id, big: String(r.violations), unit: r.violations === 1 ? 'problem' : 'problems', text: `Last run of ${r.scenario}`, level: 'High', tone: 'red', href: href({ name: 'runDetail', runId: r.run_id }) });
      }
    }
    for (const g of tune.data?.contract_gap ?? []) {
      out.push({ key: `gap-${g.message}`, big: `${g.min_sender_priority}`, unit: `should be ${tune.data!.band?.lo}`, text: `The contract asks for too low a priority on ${g.message}`, level: 'High', tone: 'red', href: href({ name: 'tune', id: tune.data!.id }) });
    }
    for (const f of fixes.data ?? []) {
      if (f.outcome === 'no_priority_fix' || f.outcome === 'not_found') {
        out.push({ key: f.id, big: 'No fix', text: `A new priority does not repair ${f.scenario}`, level: 'Medium', tone: 'amber', href: href({ name: 'fix', id: f.id }) });
      }
    }
    for (const c of contracts.data ?? []) {
      const errors = c.diagnostics.filter((d) => d.level === 'error').length;
      const n = errors || c.diagnostics.length;
      if (n) out.push({ key: `c-${c.id}`, big: String(n), unit: plural(n, errors ? 'error' : 'warning').split(' ')[1], text: `In the contract ${c.id}`, level: errors ? 'High' : 'Low', tone: errors ? 'red' : 'green', href: href({ name: 'contracts', id: c.id }) });
    }
    return out;
  }, [runs.data, contracts.data, fixes.data, tune.data]);
}
