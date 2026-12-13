/*
 * Typed client for the Trace host HTTP API (docs/PROTOCOL.md section 6).
 *
 * The Studio talks only to this module. `?mock=1` in the page URL swaps in an in-browser mock
 * backend (src/mock/) with realistic generated brake-by-wire data, so the UI can be reviewed
 * without `trace serve`. The mock is loaded lazily and is never used unless explicitly requested.
 */
import type {
  AiDraft, AiExplanation, CompileResult, ContractDetail, ContractSummary, Diagnostic, StreamEvent,
  RegressionResult, RunDetail, RunSummary, ScenarioDetail, ScenarioSummary, Status, Target,
  Fix, FixSummary, Tune, TuneRequest, TuneSummary, Verdict, Why, WhyGroup,
} from './types';

export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export interface StreamHandlers {
  onEvent: (ev: StreamEvent) => void;
  /** Called once when the server signals `event: end`. */
  onEnd: () => void;
  /** Connection-level problem. The stream may recover by itself; `fatal` means it will not. */
  onError: (message: string, fatal: boolean) => void;
}

/** Everything the Studio needs from a backend. Implemented by HttpApi and the mock backend. */
export interface TraceApi {
  readonly mock: boolean;
  status(): Promise<Status>;
  targets(): Promise<Target[]>;
  contracts(): Promise<ContractSummary[]>;
  contract(id: string): Promise<ContractDetail>;
  compileContract(yaml: string): Promise<CompileResult>;
  saveContract(id: string, yaml: string): Promise<CompileResult>;
  scenarios(): Promise<ScenarioSummary[]>;
  scenario(name: string): Promise<ScenarioDetail>;
  startRun(scenario: string, target: string): Promise<{ run_id: string }>;
  runs(): Promise<RunSummary[]>;
  run(id: string): Promise<RunDetail>;
  stopRun(id: string): Promise<{ ok: boolean }>;
  streamRun(id: string, handlers: StreamHandlers): () => void;
  createRegression(id: string, name?: string): Promise<RegressionResult>;
  reportUrl(id: string): string;
  traceUrl(id: string): string;
  why(runId: string, violationSeq: number): Promise<Why>;
  whySummary(runId: string): Promise<WhyGroup[]>;
  tunes(): Promise<TuneSummary[]>;
  tune(id: string): Promise<Tune>;
  startTune(req: TuneRequest): Promise<{ tune_id: string }>;
  stopTune(id: string): Promise<{ ok: boolean }>;
  saveTune(id: string): Promise<{ name: string; path: string }>;
  fixes(): Promise<FixSummary[]>;
  fix(id: string): Promise<Fix>;
  startFix(req: { scenario: string; target: string }): Promise<{ fix_id: string }>;
  stopFix(id: string): Promise<{ ok: boolean }>;
  saveFix(id: string): Promise<{ name: string; path: string }>;
  explain(runId: string, violationSeq: number): Promise<AiExplanation>;
  draftContract(requirements: string, header?: string): Promise<AiDraft>;
}

// ------------------------------------------------------------------ normalisation helpers
// The host serialises some values loosely (timestamps as ISO strings or epoch seconds, verdicts
// as booleans or objects). These helpers give the UI one stable shape.

function toEpochMs(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null;
  if (typeof v === 'number') return v < 1e11 ? Math.round(v * 1000) : v; // seconds vs ms
  if (typeof v === 'string') {
    const n = Number(v);
    if (!Number.isNaN(n)) return toEpochMs(n);
    const t = Date.parse(v);
    return Number.isNaN(t) ? null : t;
  }
  return null;
}

function toPassed(r: Record<string, unknown>): boolean | null {
  const v = r.verdict ?? r.verdict_passed ?? r.passed;
  if (typeof v === 'boolean') return v;
  if (typeof v === 'number') return v !== 0;
  if (typeof v === 'string') {
    const s = v.toLowerCase();
    if (s === 'pass' || s === 'passed' || s === 'true') return true;
    if (s === 'fail' || s === 'failed' || s === 'false') return false;
    return null;
  }
  if (v && typeof v === 'object' && 'passed' in v) return Boolean((v as { passed: unknown }).passed);
  return null;
}

export function normaliseRun(raw: unknown): RunSummary {
  const r = (raw ?? {}) as Record<string, unknown>;
  const target = r.target;
  return {
    run_id: String(r.run_id ?? r.id ?? ''),
    scenario: String(r.scenario ?? ''),
    target: typeof target === 'string' ? target : target ? JSON.stringify(target) : '',
    started_at: toEpochMs(r.started_at),
    finished_at: toEpochMs(r.finished_at),
    passed: toPassed(r),
    violations: Number(r.violations ?? 0) || 0,
    simulated: Boolean(r.simulated),
    active: typeof r.active === 'boolean' ? r.active : null,
  };
}

function normaliseTarget(raw: unknown): Target {
  if (typeof raw === 'string') {
    return { id: raw, label: raw === 'sim' ? 'Simulator' : raw, simulated: raw === 'sim' };
  }
  const t = (raw ?? {}) as Record<string, unknown>;
  const id = String(t.id ?? '');
  return {
    ...t,
    id,
    label: String(t.label ?? (id === 'sim' ? 'Simulator' : id)),
    simulated: Boolean(t.simulated ?? id === 'sim'),
  };
}

function normaliseDiagnostics(raw: unknown): Diagnostic[] {
  if (!Array.isArray(raw)) return [];
  return raw.map((d) => {
    const o = (d ?? {}) as Record<string, unknown>;
    return {
      level: o.level === 'warning' ? 'warning' : 'error',
      line: typeof o.line === 'number' ? o.line : null,
      message: String(o.message ?? ''),
    };
  });
}

function normaliseCompile(raw: unknown): CompileResult {
  const r = (raw ?? {}) as Record<string, unknown>;
  return {
    ok: Boolean(r.ok),
    kct: String(r.kct ?? ''),
    model: (r.model as CompileResult['model']) ?? null,
    diagnostics: normaliseDiagnostics(r.diagnostics),
  };
}

// ------------------------------------------------------------------ HTTP implementation

class HttpApi implements TraceApi {
  readonly mock = false;

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    let res: Response;
    try {
      res = await fetch(path, {
        method,
        headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiError('Cannot reach trace serve. Is it running on this host?', 0);
    }
    const text = await res.text();
    let data: unknown = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        if (!res.ok) throw new ApiError(text.slice(0, 300) || res.statusText, res.status);
        throw new ApiError(`Unexpected non-JSON response from ${path}`, res.status);
      }
    }
    if (!res.ok) {
      const msg = data && typeof data === 'object' && 'error' in data
        ? String((data as { error: unknown }).error)
        : `${res.status} ${res.statusText}`;
      throw new ApiError(msg, res.status);
    }
    return data as T;
  }

  async status(): Promise<Status> {
    const s = await this.request<Record<string, unknown>>('GET', '/api/status');
    return {
      version: String(s.version ?? ''),
      ai_enabled: Boolean(s.ai_enabled),
      ai_model: s.ai_model ? String(s.ai_model) : null,
      workspace: String(s.workspace ?? ''),
      targets: Array.isArray(s.targets) ? s.targets.map(normaliseTarget) : [],
      recorded: s.recorded ? String(s.recorded) : null,
    };
  }

  async targets(): Promise<Target[]> {
    const t = await this.request<unknown[]>('GET', '/api/targets');
    return Array.isArray(t) ? t.map(normaliseTarget) : [];
  }

  async contracts(): Promise<ContractSummary[]> {
    const list = await this.request<Record<string, unknown>[]>('GET', '/api/contracts');
    return list.map((c) => ({
      id: String(c.id),
      service: String(c.service ?? ''),
      path: String(c.path ?? ''),
      messages: Number(c.messages ?? 0),
      diagnostics: normaliseDiagnostics(c.diagnostics),
    }));
  }

  async contract(id: string): Promise<ContractDetail> {
    const c = await this.request<Record<string, unknown>>('GET', `/api/contracts/${encodeURIComponent(id)}`);
    return {
      id: String(c.id ?? id),
      yaml: String(c.yaml ?? ''),
      kct: String(c.kct ?? ''),
      model: (c.model as ContractDetail['model']) ?? null,
      diagnostics: normaliseDiagnostics(c.diagnostics),
    };
  }

  async compileContract(yaml: string): Promise<CompileResult> {
    return normaliseCompile(await this.request('POST', '/api/contracts/compile', { yaml }));
  }

  async saveContract(id: string, yaml: string): Promise<CompileResult> {
    return normaliseCompile(await this.request('PUT', `/api/contracts/${encodeURIComponent(id)}`, { yaml }));
  }

  async scenarios(): Promise<ScenarioSummary[]> {
    const list = await this.request<Record<string, unknown>[]>('GET', '/api/scenarios');
    return list.map((s) => ({
      name: String(s.name),
      path: String(s.path ?? ''),
      description: String(s.description ?? ''),
      is_regression: Boolean(s.is_regression),
      contracts: Array.isArray(s.contracts) ? s.contracts.map(String) : undefined,
      duration_ms: typeof s.duration_ms === 'number' ? s.duration_ms : null,
      ok: s.ok === undefined ? undefined : Boolean(s.ok),
      diagnostics: normaliseDiagnostics(s.diagnostics),
    }));
  }

  async scenario(name: string): Promise<ScenarioDetail> {
    const s = await this.request<Record<string, unknown>>('GET', `/api/scenarios/${encodeURIComponent(name)}`);
    return {
      name: String(s.name ?? name),
      yaml: String(s.yaml ?? ''),
      kst: String(s.kst ?? ''),
      path: s.path ? String(s.path) : undefined,
      description: s.description ? String(s.description) : undefined,
      is_regression: Boolean(s.is_regression),
      ok: s.ok === undefined ? undefined : Boolean(s.ok),
      diagnostics: normaliseDiagnostics(s.diagnostics),
      components: ((s.model as { launch?: { component: string }[] } | null)?.launch ?? []).map((l) => String(l.component)),
    };
  }

  startRun(scenario: string, target: string): Promise<{ run_id: string }> {
    return this.request('POST', '/api/runs', { scenario, target });
  }

  async runs(): Promise<RunSummary[]> {
    const list = await this.request<unknown[]>('GET', '/api/runs');
    return list.map(normaliseRun);
  }

  async run(id: string): Promise<RunDetail> {
    const d = await this.request<Record<string, unknown>>('GET', `/api/runs/${encodeURIComponent(id)}`);
    const rawRun = (d.run ?? {}) as Record<string, unknown>;
    const verdict = d.verdict && typeof d.verdict === 'object' ? (d.verdict as Verdict & Record<string, unknown>) : null;
    const active = Boolean(rawRun.active);
    // A provisional verdict of a run that is still going must not read as a final PASS/FAIL.
    const run = normaliseRun({ ...rawRun, ...(verdict && !active ? { verdict } : active ? { verdict: 'running' } : {}) });
    return {
      run,
      events: Array.isArray(d.events) ? (d.events as StreamEvent[]) : [],
      verdict: verdict ? { passed: Boolean(verdict.passed), expectations: verdict.expectations ?? [] } : null,
      active,
      trace_available: Boolean(rawRun.trace_available),
      why_available: Boolean(rawRun.why_available),
      error: verdict && typeof verdict.error === 'string' ? verdict.error : null,
      summary: verdict && typeof verdict.summary === 'string' ? verdict.summary : null,
    };
  }

  stopRun(id: string): Promise<{ ok: boolean }> {
    return this.request('POST', `/api/runs/${encodeURIComponent(id)}/stop`, {});
  }

  streamRun(id: string, h: StreamHandlers): () => void {
    const es = new EventSource(`/api/runs/${encodeURIComponent(id)}/stream`);
    let closed = false;
    const close = () => {
      if (!closed) {
        closed = true;
        es.close();
      }
    };
    es.onmessage = (m) => {
      try {
        h.onEvent(JSON.parse(m.data) as StreamEvent);
      } catch {
        h.onError('Malformed event in stream', false);
      }
    };
    es.addEventListener('end', () => {
      close();
      h.onEnd();
    });
    es.onerror = () => {
      if (closed) return;
      // CLOSED means the browser gave up; CONNECTING means it is retrying by itself.
      const fatal = es.readyState === EventSource.CLOSED;
      h.onError(fatal ? 'Event stream closed by server' : 'Event stream interrupted, reconnecting', fatal);
      if (fatal) close();
    };
    return close;
  }

  createRegression(id: string, name?: string): Promise<RegressionResult> {
    return this.request('POST', `/api/runs/${encodeURIComponent(id)}/regression`, name ? { name } : {});
  }

  reportUrl(id: string): string {
    return `/api/runs/${encodeURIComponent(id)}/report`;
  }

  traceUrl(id: string): string {
    return `/api/runs/${encodeURIComponent(id)}/trace`;
  }

  why(runId: string, violationSeq: number): Promise<Why> {
    return this.request('GET', `/api/runs/${encodeURIComponent(runId)}/why/${violationSeq}`);
  }

  whySummary(runId: string): Promise<WhyGroup[]> {
    return this.request('GET', `/api/runs/${encodeURIComponent(runId)}/why`);
  }

  tunes(): Promise<TuneSummary[]> {
    return this.request('GET', '/api/tunes');
  }

  tune(id: string): Promise<Tune> {
    return this.request('GET', `/api/tunes/${encodeURIComponent(id)}`);
  }

  fixes(): Promise<FixSummary[]> {
    return this.request('GET', '/api/fixes');
  }

  fix(id: string): Promise<Fix> {
    return this.request('GET', `/api/fixes/${encodeURIComponent(id)}`);
  }

  startFix(req: { scenario: string; target: string }): Promise<{ fix_id: string }> {
    return this.request('POST', '/api/fixes', req);
  }

  stopFix(id: string): Promise<{ ok: boolean }> {
    return this.request('POST', `/api/fixes/${encodeURIComponent(id)}/stop`, {});
  }

  saveFix(id: string): Promise<{ name: string; path: string }> {
    return this.request('POST', `/api/fixes/${encodeURIComponent(id)}/save`, {});
  }

  startTune(req: TuneRequest): Promise<{ tune_id: string }> {
    return this.request('POST', '/api/tunes', req);
  }

  stopTune(id: string): Promise<{ ok: boolean }> {
    return this.request('POST', `/api/tunes/${encodeURIComponent(id)}/stop`, {});
  }

  saveTune(id: string): Promise<{ name: string; path: string }> {
    return this.request('POST', `/api/tunes/${encodeURIComponent(id)}/save`, {});
  }

  explain(runId: string, violationSeq: number): Promise<AiExplanation> {
    return this.request('POST', '/api/ai/explain', { run_id: runId, violation_seq: violationSeq });
  }

  async draftContract(requirements: string, header?: string): Promise<AiDraft> {
    const d = await this.request<Record<string, unknown>>('POST', '/api/ai/draft-contract', header ? { requirements, header } : { requirements });
    return {
      model: String(d.model ?? ''),
      yaml: String(d.yaml ?? ''),
      notes: Array.isArray(d.notes) ? d.notes.map(String) : [],
      diagnostics: normaliseDiagnostics(d.diagnostics),
    };
  }
}

// ------------------------------------------------------------------ selection

export const MOCK_MODE: boolean = (() => {
  try {
    const v = new URLSearchParams(window.location.search).get('mock');
    return v === '1' || v === 'true';
  } catch {
    return false;
  }
})();

let instance: Promise<TraceApi> | null = null;

/** Resolve the active backend. The mock module is only fetched when `?mock=1` is present. */
export function getApi(): Promise<TraceApi> {
  if (!instance) {
    instance = MOCK_MODE
      ? import('./mock/backend').then((m) => m.createMockApi())
      : Promise.resolve(new HttpApi());
  }
  return instance;
}

export function errorMessage(e: unknown): string {
  if (e instanceof Error) return e.message;
  return String(e);
}
