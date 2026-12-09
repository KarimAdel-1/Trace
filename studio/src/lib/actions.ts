import { errorMessage, getApi } from '../api';
import type { Status } from '../types';
import { navigate } from './router';

/** Default target for quick runs: a connected real target if any, else the simulator. */
export function defaultTarget(status: Status | null): string {
  const real = status?.targets.find((t) => !t.simulated && t.connected !== false);
  return real?.id ?? status?.targets.find((t) => t.simulated)?.id ?? 'sim';
}

/** Start a run and open it in the live console. Returns an error message on failure. */
export async function startRunAndOpen(scenario: string, target: string): Promise<string | null> {
  try {
    const api = await getApi();
    const { run_id } = await api.startRun(scenario, target);
    navigate({ name: 'run', runId: run_id });
    return null;
  } catch (e) {
    return errorMessage(e);
  }
}
