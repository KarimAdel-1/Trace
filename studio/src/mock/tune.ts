/* A tune played back in mock mode, with the same shape and search order as `trace tune`.
 * The numbers follow the simulator's model of the demo: late brake replies at or below cpu_hog,
 * late radar replies at or above radar. */
import type { Tune, TunePoint } from '../types';

const KNOWN = [{ priority: 20, components: ['brake_ctrl'] }, { priority: 30, components: ['cpu_hog'] }, { priority: 35, components: ['radar'] }];
const ORDER = [10, 5, 14, 15, 16, 19, 20, 21, 29, 30, 31, 34, 35, 36, 40, 31, 34, 31, 34, 32, 32, 32];

export function newMockTune(id: string, scenario: string, component: string, repeat: number, startedAt: number): Tune {
  return {
    id, scenario, component, knob: '-p', current: 10, target: 'sim', simulated: true, lo: 5, hi: 40, repeat,
    started_at: new Date(startedAt).toISOString(), finished_at: null, state: 'running', error: null, known: KNOWN,
    minimums: [{ message: 'BRAKE_REQ', min_sender_priority: 15 }], points: [], next: 10, runs_done: 0,
    band: null, below: null, above: null, contract_gap: [],
  };
}

/** Rebuild the document as it looks after `n` runs. */
export function advanceMockTune(t: Tune, n: number, runFor: (safe: boolean) => string): void {
  const last = Math.min(n, ORDER.length);
  for (let i = t.runs_done; i < last; i++) {
    const v = ORDER[i];
    const brakeLate = v <= 30 ? 3 : 0;
    const radarLate = v >= 35 ? 247 : 0;
    const violations = [
      ...(v < 15 ? [{ message: 'BRAKE_REQ', rule: 'prio.min', count: 495 }] : []),
      ...(brakeLate ? [{ message: 'BRAKE_REQ', rule: 'timing.reply_within', count: brakeLate }] : []),
      ...(radarLate ? [{ message: 'RADAR_FRAME', rule: 'timing.reply_within', count: radarLate }] : []),
    ];
    const brake = brakeLate ? 10400 + ((v * 977) % 3100) : 3480 + ((v * 37) % 90);
    let p = t.points.find((q) => q.value === v);
    if (!p) t.points.push(p = { value: v, status: 'safe', trials: [] } as TunePoint);
    p.trials.push({
      run_id: runFor(!violations.length), violations, latency: {
        RADAR_FRAME: { n: 248, late: radarLate, deadline_us: 2000, p50_us: radarLate ? 3300 : 30, p99_us: radarLate ? 3500 : 31, worst_us: radarLate ? 3516 : 32 },
        BRAKE_REQ: { n: 495, late: brakeLate, deadline_us: 5000, p50_us: 3324, p99_us: 3841, worst_us: brake },
      },
    });
    p.status = violations.length ? 'broken' : 'safe';
  }
  t.runs_done = last;
  t.points.sort((a, b) => a.value - b.value);
  t.next = ORDER[last] ?? null;
  const safe = t.points.filter((p) => p.status === 'safe').map((p) => p.value);
  if (safe.length) {
    const lo = safe[0];
    const hi = safe[safe.length - 1];
    t.band = { lo, hi, recommended: Math.floor((lo + hi) / 2) };
    t.below = { value: 30, status: 'broken', breaks: [{ message: 'BRAKE_REQ', rule: 'timing.reply_within', count: 3 }], shared_with: ['cpu_hog'], beyond: true };
    t.above = t.points.some((p) => p.value === 35)
      ? { value: 35, status: 'broken', breaks: [{ message: 'RADAR_FRAME', rule: 'timing.reply_within', count: 247 }], shared_with: ['radar'], beyond: true } : null;
    t.contract_gap = t.minimums;
  }
  if (last === ORDER.length) {
    t.state = 'done';
    t.finished_at = new Date().toISOString();
  }
}
