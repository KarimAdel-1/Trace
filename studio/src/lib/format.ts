/* Formatting helpers. All durations inside the Studio are nanoseconds unless suffixed. */

/** Human duration with an adaptive unit: 830 ns, 412.5 µs, 5.21 ms, 2.004 s. */
export function fmtDuration(ns: number | null | undefined, digits = 3): string {
  if (ns === null || ns === undefined || !Number.isFinite(ns)) return '—';
  const a = Math.abs(ns);
  if (a < 1_000) return `${Math.round(ns)} ns`;
  if (a < 1_000_000) return `${trim(ns / 1_000, digits)} µs`;
  if (a < 1_000_000_000) return `${trim(ns / 1_000_000, digits)} ms`;
  return `${trim(ns / 1_000_000_000, digits)} s`;
}

/** Microseconds as the deadline unit used by contracts. */
export function fmtUs(us: number): string {
  return fmtDuration(us * 1000);
}

function trim(v: number, digits: number): string {
  // significant-figure style trimming, never exponent notation
  const abs = Math.abs(v);
  const decimals = abs >= 100 ? Math.max(0, digits - 3) : abs >= 10 ? Math.max(0, digits - 2) : Math.max(0, digits - 1);
  return v.toFixed(decimals);
}

/** Run timestamp, e.g. "+2.004 512 s" with fixed ms precision for tables. */
export function fmtRunTime(ns: number): string {
  const ms = ns / 1_000_000;
  return `${ms.toFixed(3)}`;
}

export function fmtHex16(v: number): string {
  return `0x${(v >>> 0).toString(16).padStart(4, '0')}`;
}

export function fmtNumber(v: number): string {
  return v.toLocaleString('en-US');
}

export function fmtValue(v: unknown): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'number') {
    if (Number.isInteger(v)) return String(v);
    return Number(v.toPrecision(7)).toString();
  }
  return String(v);
}

export function fmtDateTime(ms: number | null): string {
  if (ms === null) return '—';
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtRelative(ms: number | null, now = Date.now()): string {
  if (ms === null) return '—';
  const s = Math.round((now - ms) / 1000);
  if (s < 5) return 'just now';
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.round(h / 24);
  return `${d} d ago`;
}

export function plural(n: number, word: string, pluralWord = `${word}s`): string {
  return `${fmtNumber(n)} ${n === 1 ? word : pluralWord}`;
}

/**
 * "Nice" axis ticks for a time range in ns. Returns tick positions and a step, using
 * 1/2/5 multiples of a power of ten.
 */
export function niceTicks(start: number, end: number, maxTicks: number): { ticks: number[]; step: number } {
  const span = Math.max(1, end - start);
  const raw = span / Math.max(1, maxTicks);
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const mult = raw / pow;
  const step = (mult <= 1 ? 1 : mult <= 2 ? 2 : mult <= 5 ? 5 : 10) * pow;
  const first = Math.ceil(start / step) * step;
  const ticks: number[] = [];
  for (let t = first; t <= end + step * 1e-9; t += step) ticks.push(t);
  return { ticks, step };
}

/** Axis label for a tick: uses the step's unit so labels align (0 ms, 500 ms, 1.000 s ...). */
export function fmtTick(ns: number, step: number): string {
  if (step >= 1_000_000_000) return `${(ns / 1e9).toFixed(0)} s`;
  if (step >= 100_000_000) return `${(ns / 1e9).toFixed(1)} s`;
  if (step >= 1_000_000) return `${(ns / 1e6).toFixed(0)} ms`;
  if (step >= 100_000) return `${(ns / 1e6).toFixed(1)} ms`;
  if (step >= 10_000) return `${(ns / 1e6).toFixed(2)} ms`;
  if (step >= 1_000) return `${(ns / 1e3).toFixed(0)} µs`;
  return `${ns.toFixed(0)} ns`;
}

/** Plain-language end-of-run reason (run_end.reason is duration | stopped | error). */
export function fmtEndReason(reason: string): string {
  switch (reason) {
    case 'duration': return 'ran full duration';
    case 'stopped': return 'stopped early';
    case 'error': return 'ended with an error';
    default: return `ended (${reason})`;
  }
}
