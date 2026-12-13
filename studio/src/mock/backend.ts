/*
 * Mock implementation of TraceApi for ?mock=1. Holds an in-memory workspace (brake-by-wire
 * contracts, scenarios, a few historical runs) and plays live runs back in real time over a fake
 * stream. Everything it returns is marked simulated, exactly like the real simulator's output.
 */
import { ApiError, type TraceApi, type StreamHandlers } from '../api';
import type {
  AiDraft, AiExplanation, CompileResult, ContractDetail, ContractSummary, StreamEvent, RegressionResult,
  RunDetail, RunSummary, ScenarioDetail, ScenarioSummary, Status, Target, Fix, FixSummary, Tune, TuneRequest, TuneSummary, Verdict,
  ViolationEvent, Why, WhyGroup,
} from '../types';
import { compileContractYaml } from './compile';
import { MOCK_CONTRACTS, MOCK_SCENARIOS, scenarioKst, scenarioYaml, type MockScenarioSpec } from './fixtures';
import { evaluateVerdict, generateRun, runEndEvent } from './sim';
import { advanceMockTune, newMockTune } from './tune';

interface MockRun {
  summary: RunSummary;
  spec: MockScenarioSpec;
  /** full planned event list (generated up front) */
  planned: StreamEvent[];
  /** events released so far */
  released: StreamEvent[];
  verdict: Verdict | null;
  startedPerf: number;
  listeners: Set<StreamHandlers>;
  timer: number | null;
}

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));
const AI_MODEL = 'gpt-6.2-sol (mock)';
const DISCLAIMER = 'AI hypothesis, not evidence. Verify every claim against the cited events; the verdict is decided by deterministic checks only.';

class MockApi implements TraceApi {
  readonly mock = true;
  private contractsYaml = new Map<string, { path: string; yaml: string }>(Object.entries(MOCK_CONTRACTS));
  private scenariosList: MockScenarioSpec[] = [...MOCK_SCENARIOS];
  private runsById = new Map<string, MockRun>();
  private counter = 0;
  private tunesById = new Map<string, { doc: Tune; startedPerf: number }>();

  constructor() {
    // Seed history: a few completed runs, newest first in listings.
    const now = Date.now();
    const seed: Array<[string, number]> = [
      ['nominal_brake_path', 26 * 3600_000],
      ['skip_init_protocol', 5 * 3600_000],
      ['clamp_bug_close_range', 3 * 3600_000],
      ['soak_60s_under_load', 2.2 * 3600_000],
      ['priority_inversion_under_load', 47 * 60_000],
      ['regress_priority_inversion_fixed', 12 * 60_000],
    ];
    for (const [name, ago] of seed) {
      const spec = this.spec(name);
      const startedAt = now - ago;
      // Seeded runs get stable ids so mock deep links survive a page reload.
      const runId = `${name.slice(0, 26)}-seed${++this.counter}`;
      const events = generateRun(spec, runId);
      const verdict = evaluateVerdict(spec, events);
      this.runsById.set(runId, {
        summary: {
          run_id: runId, scenario: name, target: 'sim', started_at: startedAt,
          finished_at: startedAt + spec.durationMs + 400, passed: verdict.passed,
          violations: events.filter((e) => e.kind === 'violation').length, simulated: true, active: false,
        },
        spec, planned: events, released: events, verdict, startedPerf: 0, listeners: new Set(), timer: null,
      });
    }
    const tune = newMockTune('tune-fusion-seed', 'priority_inversion_under_load', 'fusion', 3, now - 20 * 60_000);
    advanceMockTune(tune, Infinity, this.tuneRun);
    this.tunesById.set(tune.id, { doc: tune, startedPerf: 0 });
  }

  private spec(name: string): MockScenarioSpec {
    const s = this.scenariosList.find((x) => x.name === name);
    if (!s) throw new ApiError(`unknown scenario '${name}'`, 404);
    return s;
  }

  private makeRunId(name: string, t: number): string {
    const d = new Date(t);
    const p = (n: number) => String(n).padStart(2, '0');
    const stamp = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
    return `${name.slice(0, 22)}-${stamp}-${(++this.counter).toString(36)}`.slice(0, 40);
  }

  async status(): Promise<Status> {
    await delay(120);
    return {
      version: '0.1.0', ai_enabled: true, ai_model: AI_MODEL, workspace: 'C:/trace/examples/brake-by-wire (mock)',
      targets: await this.targets(),
    };
  }

  async targets(): Promise<Target[]> {
    return [
      { id: 'sim', label: 'Simulator', simulated: true, connected: true, info: { agent: 'trace-sim', os: 'QNX (simulated)', release: '8.0.0', arch: 'x86_64' } },
      { id: '10.0.2.15:7878', label: 'QEMU x86_64 (not reachable in mock mode)', simulated: false, connected: false },
    ];
  }

  async contracts(): Promise<ContractSummary[]> {
    await delay(140);
    return [...this.contractsYaml.entries()].map(([id, c]) => {
      const r = compileContractYaml(c.yaml);
      return { id, service: r.model?.service ?? '', path: c.path, messages: r.model?.messages.length ?? 0, diagnostics: r.diagnostics };
    });
  }

  async contract(id: string): Promise<ContractDetail> {
    await delay(100);
    const c = this.contractsYaml.get(id);
    if (!c) throw new ApiError(`unknown contract '${id}'`, 404);
    const r = compileContractYaml(c.yaml);
    return { id, yaml: c.yaml, kct: r.kct, model: r.model, diagnostics: r.diagnostics };
  }

  async compileContract(yaml: string): Promise<CompileResult> {
    await delay(60);
    return compileContractYaml(yaml);
  }

  async saveContract(id: string, yaml: string): Promise<CompileResult> {
    await delay(150);
    const r = compileContractYaml(yaml);
    const prev = this.contractsYaml.get(id);
    this.contractsYaml.set(id, { path: prev?.path ?? `contracts/${id}.yaml`, yaml });
    return r;
  }

  async scenarios(): Promise<ScenarioSummary[]> {
    await delay(110);
    return this.scenariosList.map((s) => ({ name: s.name, path: s.path, description: s.description, is_regression: s.is_regression }));
  }

  async scenario(name: string): Promise<ScenarioDetail> {
    await delay(80);
    const s = this.spec(name);
    return { name, yaml: scenarioYaml(s), kst: scenarioKst(s), components: ['brake_ctrl', 'fusion', 'radar', ...(s.hog ? ['cpu_hog'] : [])] };
  }

  async startRun(scenario: string, target: string): Promise<{ run_id: string }> {
    await delay(200);
    if (target !== 'sim') throw new ApiError(`target ${target} is not reachable (connection refused)`, 502);
    for (const r of this.runsById.values()) {
      if (r.timer !== null) throw new ApiError('a run is already in progress; stop it first', 409);
    }
    const spec = this.spec(scenario);
    const startedAt = Date.now();
    const runId = this.makeRunId(scenario, startedAt);
    const planned = generateRun(spec, runId);
    const run: MockRun = {
      summary: { run_id: runId, scenario, target, started_at: startedAt, finished_at: null, passed: null, violations: 0, simulated: true, active: true },
      spec, planned, released: [], verdict: null, startedPerf: performance.now(), listeners: new Set(), timer: null,
    };
    this.runsById.set(runId, run);
    run.timer = window.setInterval(() => this.pump(run), 50);
    return { run_id: runId };
  }

  /** Release every planned event whose timestamp has been reached (real-time pacing). */
  private pump(run: MockRun, stopNow = false): void {
    const elapsedNs = (performance.now() - run.startedPerf) * 1_000_000;
    const fresh: StreamEvent[] = [];
    while (run.released.length < run.planned.length) {
      const next = run.planned[run.released.length];
      if (next.t_ns > elapsedNs) break;
      if (stopNow && next.kind === 'run_end') break; // replaced by a 'stopped' run_end below
      run.released.push(next);
      fresh.push(next);
    }
    if (stopNow && run.released[run.released.length - 1]?.kind !== 'run_end') {
      const end = runEndEvent(run.released, run.summary.run_id, Math.round(elapsedNs), 'stopped');
      run.released.push(end);
      fresh.push(end);
    }
    run.summary.violations = run.released.filter((e) => e.kind === 'violation').length;
    for (const l of run.listeners) for (const ev of fresh) l.onEvent(ev);
    if (run.released[run.released.length - 1]?.kind === 'run_end') this.finish(run);
  }

  private finish(run: MockRun): void {
    if (run.timer !== null) window.clearInterval(run.timer);
    run.timer = null;
    run.verdict = evaluateVerdict(run.spec, run.released);
    run.summary.passed = run.verdict.passed;
    run.summary.finished_at = Date.now();
    run.summary.active = false;
    for (const l of run.listeners) l.onEnd();
    run.listeners.clear();
  }

  async runs(): Promise<RunSummary[]> {
    await delay(120);
    return [...this.runsById.values()].map((r) => ({ ...r.summary })).sort((a, b) => (b.started_at ?? 0) - (a.started_at ?? 0));
  }

  private getRun(id: string): MockRun {
    const r = this.runsById.get(id);
    if (!r) throw new ApiError(`unknown run '${id}'`, 404);
    return r;
  }

  async run(id: string): Promise<RunDetail> {
    await delay(160);
    const r = this.getRun(id);
    return { run: { ...r.summary }, events: [...r.released], verdict: r.verdict, active: Boolean(r.summary.active), trace_available: r.verdict !== null };
  }

  async stopRun(id: string): Promise<{ ok: boolean }> {
    await delay(80);
    const r = this.getRun(id);
    if (r.timer !== null) this.pump(r, true);
    return { ok: true };
  }

  streamRun(id: string, h: StreamHandlers): () => void {
    const r = this.runsById.get(id);
    if (!r) {
      setTimeout(() => h.onError(`unknown run '${id}'`, true), 0);
      return () => undefined;
    }
    // like the real server: replay what exists, then follow
    const snapshot = [...r.released];
    const done = r.timer === null;
    setTimeout(() => {
      for (const ev of snapshot) h.onEvent(ev);
      if (done) h.onEnd();
      else r.listeners.add(h);
    }, 30);
    return () => r.listeners.delete(h);
  }

  async createRegression(id: string, name?: string): Promise<RegressionResult> {
    await delay(300);
    const r = this.getRun(id);
    const regName = (name && name.trim()) || `regress_${r.spec.name}`.slice(0, 48);
    const spec: MockScenarioSpec = { ...r.spec, name: regName, is_regression: true, replay: true, path: `regressions/${regName}.yaml`,
      description: `Regression from run ${id}: same launch set, faults and recorded inputs` };
    const sends = r.released.filter((e) => e.kind === 'msg' && e.msg_id === 'RADAR_FRAME').slice(0, 4) as Extract<StreamEvent, { kind: 'msg' }>[];
    const timing = r.released.filter((e): e is ViolationEvent => e.kind === 'violation');
    const rules = [...new Set(timing.map((v) => `${v.rule}|${v.msg_id}`))];
    let yaml = scenarioYaml(spec);
    yaml = yaml.replace(/^sends:.*$/m, 'sends:\n' + sends.map((s) => `  - {at_us: ${Math.round(s.t_ns / 1000)}, service: ${s.service}, payload_hex: "${s.payload_hex}"}`).join('\n')
      + `\n  # ... ${r.released.filter((e) => e.kind === 'msg' && e.msg_id === 'RADAR_FRAME').length - sends.length} more recorded inputs`);
    yaml = yaml.replace(/^expect:[\s\S]*$/m, 'expect:\n' + (rules.length
      ? rules.map((k) => { const [rule, msg] = k.split('|'); return `  - {no_violation: ${rule}, message: ${msg}}`; }).join('\n')
      : '  - {no_violation: "*", message: "*"}') + '\n');
    if (!this.scenariosList.some((s) => s.name === regName)) this.scenariosList.push(spec);
    return { name: regName, path: `regressions/${regName}.yaml`, yaml };
  }

  reportUrl(id: string): string {
    const r = this.runsById.get(id);
    const html = `<!doctype html><meta charset="utf-8"><title>Trace evidence report (mock)</title>
<body style="font:14px system-ui;margin:40px;max-width:760px;color:#1b2330">
<p style="color:#8a5cf6;font-weight:600;letter-spacing:.08em">SIMULATED · MOCK MODE</p>
<h1>Evidence report: ${r?.summary.scenario ?? id}</h1>
<p>Run <code>${id}</code>, verdict <b>${r?.summary.passed === false ? 'FAIL' : r?.summary.passed ? 'PASS' : 'running'}</b>, ${r?.summary.violations ?? 0} violations.</p>
<p>In mock mode the Studio has no host. With <code>trace serve</code> this opens the standalone HTML report rendered by <code>trace_qnx.report</code>.</p></body>`;
    return URL.createObjectURL(new Blob([html], { type: 'text/html' }));
  }

  traceUrl(id: string): string {
    // A mock .kev: header text only; real traces come from tracelogger on the target.
    const blob = new Blob([`TRACE-MOCK-KEV run=${id}\nThis placeholder stands in for a tracelogger .kev in mock mode.\n`], { type: 'application/octet-stream' });
    return URL.createObjectURL(blob);
  }

  /** Mock tunes link to the seeded run that shows the same outcome. */
  private tuneRun = (safe: boolean): string => {
    const want = safe ? 'regress_priority' : 'priority_inversion';
    return [...this.runsById.keys()].find((k) => k.startsWith(want)) ?? '';
  };

  async why(): Promise<Why> {
    throw new ApiError('mock runs are simulated, so there is no kernel trace', 404);
  }

  async whySummary(): Promise<WhyGroup[]> {
    throw new ApiError('mock runs are simulated, so there is no kernel trace', 404);
  }

  async tunes(): Promise<TuneSummary[]> {
    await delay(80);
    return [...this.tunesById.values()].map((t) => structuredClone(t.doc)).sort((a, b) => b.started_at.localeCompare(a.started_at));
  }

  async tune(id: string): Promise<Tune> {
    await delay(60);
    const t = this.tunesById.get(id);
    if (!t) throw new ApiError(`unknown tune '${id}'`, 404);
    if (t.doc.state === 'running') advanceMockTune(t.doc, Math.floor((performance.now() - t.startedPerf) / 600), this.tuneRun);
    return structuredClone(t.doc);
  }

  async startTune(req: TuneRequest): Promise<{ tune_id: string }> {
    await delay(150);
    if (req.target !== 'sim') throw new ApiError(`target ${req.target} is not reachable (connection refused)`, 502);
    const id = `tune-${req.vary}-mock${++this.counter}`;
    this.tunesById.set(id, { doc: newMockTune(id, req.scenario, req.vary, req.repeat, Date.now()), startedPerf: performance.now() });
    return { tune_id: id };
  }

  async stopTune(id: string): Promise<{ ok: boolean }> {
    const t = this.tunesById.get(id);
    if (t?.doc.state === 'running') t.doc.state = 'stopped';
    return { ok: Boolean(t) };
  }

  async saveTune(id: string): Promise<{ name: string; path: string }> {
    const t = (await this.tune(id));
    const name = `tuned_${t.scenario}_${t.component}_${t.band?.recommended}`;
    if (!this.scenariosList.some((s) => s.name === name)) {
      this.scenariosList.push({ ...this.spec(t.scenario), name, is_regression: true, fusionPrio: t.band?.recommended ?? 32,
        path: `regressions/${name}.yaml`, description: `${t.component} at priority ${t.band?.recommended}, chosen by trace tune` });
    }
    return { name, path: `regressions/${name}.yaml` };
  }

  async fixes(): Promise<FixSummary[]> { return []; }

  async fix(id: string): Promise<Fix> { throw new ApiError(`unknown fix '${id}'`, 404); }

  async startFix(): Promise<{ fix_id: string }> {
    throw new ApiError('mock data has no AI model; run "trace demo" to see recorded AI experiments', 503);
  }

  async stopFix(): Promise<{ ok: boolean }> { return { ok: false }; }

  async saveFix(id: string): Promise<{ name: string; path: string }> { throw new ApiError(`unknown fix '${id}'`, 404); }

  async explain(runId: string, violationSeq: number): Promise<AiExplanation> {
    await delay(1400);
    const r = this.getRun(runId);
    const v = r.released.find((e): e is ViolationEvent => e.kind === 'violation' && e.seq === violationSeq);
    if (!v) throw new ApiError(`event ${violationSeq} is not a violation in run ${runId}`, 404);
    const ev = v.evidence;
    const fault = r.released.find((e) => e.kind === 'fault');
    const hogSpawn = r.released.find((e) => e.kind === 'component' && e.comp === 'cpu_hog');
    const prio = r.released.find((e) => e.kind === 'violation' && e.rule === 'prio.min');
    switch (v.rule) {
      case 'timing.reply_within': {
        const injected = fault && Math.abs(fault.t_ns - v.t_ns) < 12_000_000;
        return {
          model: AI_MODEL,
          summary: injected
            ? `The late BRAKE_ACK coincides with the injected 7000 µs delay fault on BRAKE_REQ (event ${fault!.seq}); the deadline miss is the expected effect of the fault, not a new defect.`
            : `BRAKE_ACK missed its 5 ms deadline while cpu_hog (prio 30) was in a burst. fusion sends BRAKE_REQ at priority ${r.spec.fusionPrio}, so brake_ctrl's receive thread inherits priority ${r.spec.fusionPrio} and is preempted by the hog until the burst ends.`,
          hypotheses: injected
            ? [
              { text: 'The 7 ms delay injected by the scenario fault directly explains the latency.', confidence: 'high', evidence: [fault!.seq, ...ev] },
              { text: 'Residual latency beyond the injected delay is ordinary service time (~0.3 to 0.7 ms).', confidence: 'medium', evidence: ev.slice(-1) },
            ]
            : [
              { text: `Priority inheritance: brake_ctrl runs the request at the sender's priority (${r.spec.fusionPrio}) which is below cpu_hog's 30, so it cannot run until the 8 ms burst completes.`, confidence: 'high', evidence: [...ev, ...(prio ? [prio.seq] : []), ...(hogSpawn ? [hogSpawn.seq] : [])] },
              { text: 'The miss repeats with the hog period (every 500 ms), consistent with load-induced preemption rather than a logic fault in brake_ctrl.', confidence: 'medium', evidence: ev },
              { text: 'A slow path inside brake_ctrl is unlikely: replies outside bursts stay below 0.8 ms.', confidence: 'low', evidence: ev.slice(0, 1) },
            ],
          next_steps: injected
            ? ['Keep the fault in the scenario but add `expect violation timing.reply_within BRAKE_REQ` so it is asserted.', 'Open the .kev in System Profiler around this timestamp to confirm the delay is inside the shim.']
            : ['Run fusion at priority >= 31 (e.g. `fusion -p 40`) so inherited priority exceeds the hog.', 'Create a regression test from this run and confirm it passes after the fix.', 'Open the kernel trace in System Profiler at this timestamp to see brake_ctrl READY while cpu_hog RUNNING.'],
          disclaimer: DISCLAIMER,
        };
      }
      case 'field.range':
        return {
          model: AI_MODEL,
          summary: 'fusion commanded a deceleration above the 9.81 m/s² contract limit when the obstacle was closer than 4 m; the clamp is skipped on the close-range branch.',
          hypotheses: [
            { text: 'The close-range branch (range_m < 4.0) computes decel without applying the clamp; preceding RADAR_FRAME shows range below 4 m.', confidence: 'high', evidence: ev },
            { text: 'Unit mix-up (g vs m/s²) is unlikely: values are about 1.2 g, not 9.81x larger.', confidence: 'low', evidence: ev },
          ],
          next_steps: ['Apply the clamp on every branch of the decel computation in fusion.', 'Add a scenario expectation `no_violation field.range BRAKE_REQ` as a regression.'],
          disclaimer: DISCLAIMER,
        };
      case 'protocol.order':
        return {
          model: AI_MODEL,
          summary: 'fusion sent BRAKE_REQ while brake_ctrl was still idle; no BRAKE_INIT preceded it in this run.',
          hypotheses: [
            { text: 'fusion skipped its initialisation handshake (consistent with the --skip-init flag in the launch line).', confidence: 'high', evidence: ev },
            { text: 'brake_ctrl restarted and lost its armed state. No exited/spawned events support this.', confidence: 'low', evidence: [] },
          ],
          next_steps: ['Ensure fusion sends BRAKE_INIT and waits for BRAKE_ACK before the first BRAKE_REQ.'],
          disclaimer: DISCLAIMER,
        };
      default:
        return {
          model: AI_MODEL,
          summary: `${v.rule} on ${v.msg_id}: ${v.message}`,
          hypotheses: [{ text: `The sender does not satisfy "${v.expected}" (observed ${v.observed}).`, confidence: 'medium', evidence: ev }],
          next_steps: ['Inspect the cited events and the sender configuration.'],
          disclaimer: DISCLAIMER,
        };
    }
  }

  async draftContract(requirements: string, header?: string): Promise<AiDraft> {
    await delay(1600);
    const draft = draftFromHeader(requirements, header ?? '');
    const r = compileContractYaml(draft.yaml);
    return { model: AI_MODEL, yaml: draft.yaml, notes: draft.notes, diagnostics: r.diagnostics };
  }
}

/** Mock "AI": derive a contract skeleton from packed C structs, else return a worked example. */
function draftFromHeader(requirements: string, header: string): { yaml: string; notes: string[] } {
  const sizes: Record<string, [string, number]> = {
    uint8_t: ['u8', 1], int8_t: ['i8', 1], uint16_t: ['u16', 2], int16_t: ['i16', 2], uint32_t: ['u32', 4],
    int32_t: ['i32', 4], uint64_t: ['u64', 8], int64_t: ['i64', 8], float: ['f32', 4], double: ['f64', 8],
  };
  const defines = new Map<string, number>();
  for (const m of header.matchAll(/#define\s+(\w+)\s+(0x[0-9a-fA-F]+|\d+)/g)) defines.set(m[1], Number(m[2]));
  const structs = [...header.matchAll(/typedef\s+struct\s*\w*\s*\{([^}]*)\}\s*(\w+)\s*;/g)];
  const notes: string[] = [];
  const deadline = /(\d+)\s*(ms|µs|us)\b/i.exec(requirements);
  const withinUs = deadline ? Number(deadline[1]) * (deadline[2].toLowerCase() === 'ms' ? 1000 : 1) : 5000;
  if (deadline) notes.push(`Reply deadline ${withinUs} µs taken from requirement text "${deadline[0]}".`);
  else notes.push('No deadline found in the requirements; assumed reply_within_us: 5000. Please confirm.');

  if (!structs.length) {
    notes.push('No C structs found; returned a template based on the requirements text. Fill in layouts.');
    return {
      notes,
      yaml: `contract: new_service
version: 1
service: my_project/new_service
description: ${requirements.split('\n')[0].slice(0, 80) || 'Drafted contract'}
messages:
  - id: CMD_REQ
    type: 0x3001
    size: 8
    reply: CMD_ACK
    reply_within_us: ${withinUs}
    fields:
      - {name: seq, offset: 4, type: u32, monotonic: true}
replies:
  - id: CMD_ACK
    type: 0x3081
    size: 8
    fields:
      - {name: status, offset: 2, type: u16, oneof: [0, 1]}
      - {name: seq,    offset: 4, type: u32}
    stub: {status: 0, seq: "$request.seq"}
`,
    };
  }
  const msgs: string[] = [];
  const reps: string[] = [];
  let nextType = 0x3001;
  for (const s of structs) {
    const name = s[2].replace(/_t$/, '').toUpperCase();
    let off = 0;
    const fields: string[] = [];
    for (const line of s[1].split(/;/)) {
      const fm = /(\w+)\s+(\w+)\s*$/.exec(line.trim());
      if (!fm || !sizes[fm[1]]) continue;
      const [ft, sz] = sizes[fm[1]];
      if (off > 0) fields.push(`      - {name: ${fm[2]}, offset: ${off}, type: ${ft}${/seq/.test(fm[2]) ? ', monotonic: true' : ''}}`);
      off += sz;
    }
    const typeDef = [...defines.entries()].find(([k]) => k.toUpperCase().includes(name));
    const type = typeDef ? typeDef[1] : nextType++;
    const isReply = /ACK|REPLY|RESP/.test(name);
    const block = `  - id: ${name}\n    type: 0x${type.toString(16).padStart(4, '0')}\n    size: ${off}\n${isReply ? '' : `    reply: REPLACE_ME\n    reply_within_us: ${withinUs}\n`}    fields:\n${fields.join('\n') || '      []'}`;
    (isReply ? reps : msgs).push(block);
  }
  const firstReply = /id: (\w+)/.exec(reps[0] ?? '')?.[1];
  const yaml = `contract: drafted_service
version: 1
service: my_project/drafted_service
description: Drafted from C header (${structs.length} struct${structs.length === 1 ? '' : 's'})
messages:
${msgs.join('\n').replace(/REPLACE_ME/g, firstReply ?? 'NONE')}
replies:
${reps.join('\n') || '  []'}
`;
  notes.push(`Laid out ${structs.length} struct(s) as packed little-endian; offset 0 is the u16 type header.`);
  if (!firstReply) notes.push('No reply struct (…_ACK / …_REPLY) found; the reply id must be filled in.');
  notes.push('Constraints (eq / range / oneof) are not inferable from a header alone; add them from the requirements.');
  return { yaml, notes };
}

export function createMockApi(): TraceApi {
  return new MockApi();
}
