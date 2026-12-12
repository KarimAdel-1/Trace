/*
 * In-browser contract compiler for mock mode only. Mirrors the host compiler's rules from
 * PROTOCOL.md section 1 closely enough to review the editor experience offline. The real
 * compiler is trace_qnx.contracts (Python); with a backend the Studio always uses POST /api/contracts/compile.
 */
import { LineCounter, parseDocument, type Node as YamlNode } from 'yaml';
import type {
  CompileResult, ContractField, ContractMessage, ContractModel, ContractPulse, ContractReply,
  Diagnostic, FieldType,
} from '../types';
import { FIELD_TYPE_SIZE } from '../types';

type Obj = Record<string, unknown>;

export function compileContractYaml(text: string): CompileResult {
  const lc = new LineCounter();
  const doc = parseDocument(text, { lineCounter: lc, prettyErrors: false });
  const diags: Diagnostic[] = [];
  const err = (message: string, line: number | null = null) => diags.push({ level: 'error', line, message });
  const warn = (message: string, line: number | null = null) => diags.push({ level: 'warning', line, message });

  for (const e of doc.errors) err(e.message.split('\n')[0], e.linePos?.[0]?.line ?? null);
  if (doc.errors.length) return { ok: false, kct: '', model: null, diagnostics: diags };

  const root = doc.toJS() as Obj | null;
  if (!root || typeof root !== 'object') {
    err('contract file is empty or not a mapping', 1);
    return { ok: false, kct: '', model: null, diagnostics: diags };
  }

  /** 1-based line of a YAML path like ['messages', 1, 'fields', 0]. */
  const lineAt = (path: (string | number)[]): number | null => {
    const node = doc.getIn(path, true) as YamlNode | undefined;
    const pos = node?.range?.[0];
    if (pos === undefined) return null;
    return lc.linePos(pos).line;
  };

  const id = String(root.contract ?? '');
  if (!/^[a-z0-9_]+$/.test(id)) err(`'contract' must match [a-z0-9_]+ (got '${id}')`, lineAt(['contract']) ?? 1);
  const service = String(root.service ?? '');
  if (!service) err("'service' is required", 1);

  const usedIds = new Map<string, string>();
  const usedTypes = new Map<number, string>();

  const parseSize = (v: unknown): [number, number] => {
    if (typeof v === 'number') return [v, v];
    if (v && typeof v === 'object') {
      const o = v as Obj;
      return [Number(o.min ?? 0), Number(o.max ?? o.min ?? 0)];
    }
    return [0, 0];
  };

  const parseFields = (owner: string, raw: unknown, sizeMax: number, path: (string | number)[]): ContractField[] => {
    if (!Array.isArray(raw)) return [];
    const fields: ContractField[] = [];
    raw.forEach((fr, i) => {
      const f = (fr ?? {}) as Obj;
      const line = lineAt([...path, i]);
      const type = String(f.type ?? '') as FieldType;
      if (!(type in FIELD_TYPE_SIZE)) {
        err(`${owner}.${String(f.name)}: unknown field type '${type}'`, line);
        return;
      }
      const field: ContractField = {
        name: String(f.name ?? ''), offset: Number(f.offset ?? 0), type,
        eq: typeof f.eq === 'number' ? f.eq : null,
        range: Array.isArray(f.range) ? [Number(f.range[0]), Number(f.range[1])] : null,
        oneof: Array.isArray(f.oneof) ? f.oneof.map(Number) : null,
        monotonic: f.monotonic === true ? true : null,
      };
      const end = field.offset + FIELD_TYPE_SIZE[type];
      if (end > sizeMax) err(`${owner}.${field.name}: field ends at byte ${end}, outside message size ${sizeMax}`, line);
      if (field.range && field.range[0] > field.range[1]) err(`${owner}.${field.name}: range lo > hi`, line);
      for (const other of fields) {
        const oEnd = other.offset + FIELD_TYPE_SIZE[other.type];
        if (field.offset < oEnd && other.offset < end) err(`${owner}.${field.name} overlaps ${owner}.${other.name}`, line);
      }
      fields.push(field);
    });
    return fields;
  };

  const checkType = (owner: string, t: unknown, line: number | null): number => {
    const n = Number(t);
    if (!Number.isInteger(n) || n < 0 || n > 0xffff) {
      err(`${owner}: type must be a u16`, line);
      return 0;
    }
    if (n < 0x0200) warn(`${owner}: type 0x${n.toString(16)} is below 0x0200 and collides with QNX _IO_* messages`, line);
    const prev = usedTypes.get(n);
    if (prev) err(`${owner}: duplicate type 0x${n.toString(16)} (also used by ${prev})`, line);
    usedTypes.set(n, owner);
    return n;
  };

  const checkId = (mid: string, line: number | null) => {
    if (!/^[A-Z0-9_]+$/.test(mid)) err(`id '${mid}' must match [A-Z0-9_]+`, line);
    if (usedIds.has(mid)) err(`duplicate id '${mid}'`, line);
    usedIds.set(mid, mid);
  };

  const messages: ContractMessage[] = (Array.isArray(root.messages) ? root.messages : []).map((mr: unknown, i: number) => {
    const m = (mr ?? {}) as Obj;
    const line = lineAt(['messages', i]);
    const mid = String(m.id ?? '');
    checkId(mid, line);
    const [smin, smax] = parseSize(m.size);
    return {
      id: mid, type: checkType(mid, m.type, lineAt(['messages', i, 'type']) ?? line), size_min: smin, size_max: smax,
      reply: m.reply ? String(m.reply) : null,
      reply_within_us: typeof m.reply_within_us === 'number' ? m.reply_within_us : null,
      min_sender_priority: typeof m.min_sender_priority === 'number' ? m.min_sender_priority : null,
      fields: parseFields(mid, m.fields, smax, ['messages', i, 'fields']),
    };
  });

  const replies: ContractReply[] = (Array.isArray(root.replies) ? root.replies : []).map((rr: unknown, i: number) => {
    const r = (rr ?? {}) as Obj;
    const line = lineAt(['replies', i]);
    const rid = String(r.id ?? '');
    checkId(rid, line);
    const [smin, smax] = parseSize(r.size);
    const stub = r.stub && typeof r.stub === 'object' ? (r.stub as Record<string, number | string>) : null;
    return {
      id: rid, type: checkType(rid, r.type, lineAt(['replies', i, 'type']) ?? line), size_min: smin, size_max: smax,
      fields: parseFields(rid, r.fields, smax, ['replies', i, 'fields']), stub,
    };
  });

  messages.forEach((m, i) => {
    const line = lineAt(['messages', i]);
    if (m.reply && !replies.some((r) => r.id === m.reply)) err(`${m.id}: unknown reply id '${m.reply}'`, lineAt(['messages', i, 'reply']) ?? line);
    if (m.reply && m.reply_within_us === null) warn(`${m.id}: has a reply but no reply_within_us deadline`, line);
  });
  replies.forEach((r, i) => {
    for (const [fname, v] of Object.entries(r.stub ?? {})) {
      if (!r.fields.some((f) => f.name === fname)) err(`${r.id}: stub refers to unknown field '${fname}'`, lineAt(['replies', i, 'stub']));
      if (typeof v === 'string') {
        const m = /^\$request\.(\w+)$/.exec(v);
        const reqs = messages.filter((msg) => msg.reply === r.id);
        if (!m) err(`${r.id}: stub value '${v}' must be a number or "$request.<field>"`, lineAt(['replies', i, 'stub']));
        else if (!reqs.some((q) => q.fields.some((f) => f.name === m[1]))) err(`${r.id}: stub refers to unknown request field '${m[1]}'`, lineAt(['replies', i, 'stub']));
      }
    }
  });

  const pulses: ContractPulse[] = (Array.isArray(root.pulses) ? root.pulses : []).map((pr: unknown, i: number) => {
    const p = (pr ?? {}) as Obj;
    const code = Number(p.code ?? 0);
    if (code < 0 || code > 127) warn(`${String(p.id)}: pulse code ${code} outside _PULSE_CODE_MINAVAIL..MAXAVAIL (0..127)`, lineAt(['pulses', i]));
    return {
      id: String(p.id ?? ''), code,
      period_us: typeof p.period_us === 'number' ? p.period_us : null,
      jitter_us: typeof p.jitter_us === 'number' ? p.jitter_us : null,
    };
  });

  let protocol: ContractModel['protocol'] = null;
  const proto = root.protocol as Obj | undefined;
  if (proto && typeof proto === 'object') {
    const transitions = (Array.isArray(proto.transitions) ? proto.transitions : []).map((tr: unknown, i: number) => {
      const t = (tr ?? {}) as Obj;
      const on = String(t.on ?? '');
      if (!messages.some((m) => m.id === on)) err(`transition on unknown message '${on}'`, lineAt(['protocol', 'transitions', i]));
      return { from: String(t.from ?? ''), on, to: String(t.to ?? '') };
    });
    protocol = { initial: String(proto.initial ?? ''), transitions };
    // reachability: messages with no transition from any reachable state
    const reachable = new Set([protocol.initial]);
    let grew = true;
    while (grew) {
      grew = false;
      for (const t of transitions) if (reachable.has(t.from) && !reachable.has(t.to)) { reachable.add(t.to); grew = true; }
    }
    for (const m of messages) {
      if (!transitions.some((t) => t.on === m.id && reachable.has(t.from))) warn(`${m.id}: never reachable in the protocol`, lineAt(['protocol']));
    }
  }

  const model: ContractModel = {
    id, version: typeof root.version === 'number' ? root.version : null, service,
    description: root.description ? String(root.description) : null, messages, replies, pulses, protocol,
  };
  const ok = !diags.some((d) => d.level === 'error');
  return { ok, kct: ok ? toKct(model) : '', model, diagnostics: diags };
}

const num = (v: number): string => String(v);

export function toKct(m: ContractModel): string {
  const L: string[] = ['kct 1', `service ${m.service} ${m.id}`];
  const fieldLine = (owner: string, f: ContractField) => {
    let s = `field ${owner} ${f.name} ${f.type} ${f.offset}`;
    if (f.eq !== null && f.eq !== undefined) s += ` eq ${num(f.eq)}`;
    if (f.range) s += ` range ${num(f.range[0])} ${num(f.range[1])}`;
    if (f.oneof && f.oneof.length) s += ` oneof ${f.oneof.map(num).join(',')}`;
    if (f.monotonic) s += ' monotonic';
    return s;
  };
  for (const msg of m.messages) {
    let s = `msg ${msg.id} type 0x${msg.type.toString(16).padStart(4, '0')} size ${msg.size_min} ${msg.size_max}`;
    if (msg.reply) s += ` reply ${msg.reply}`;
    if (msg.reply_within_us !== null && msg.reply_within_us !== undefined) s += ` within_us ${msg.reply_within_us}`;
    if (msg.min_sender_priority !== null && msg.min_sender_priority !== undefined) s += ` min_prio ${msg.min_sender_priority}`;
    L.push(s);
    for (const f of msg.fields) L.push(fieldLine(msg.id, f));
  }
  for (const r of m.replies) {
    L.push(`rmsg ${r.id} type 0x${r.type.toString(16).padStart(4, '0')} size ${r.size_min} ${r.size_max}`);
    for (const f of r.fields) L.push(fieldLine(r.id, f));
    for (const [k, v] of Object.entries(r.stub ?? {})) {
      L.push(`stub ${r.id} ${k} ${typeof v === 'string' ? v.replace('$request.', '$req.') : num(v)}`);
    }
  }
  for (const p of m.pulses) {
    let s = `pulse ${p.id} code ${p.code}`;
    if (p.period_us !== null && p.period_us !== undefined) s += ` period_us ${p.period_us} jitter_us ${p.jitter_us ?? 0}`;
    L.push(s);
  }
  if (m.protocol) {
    L.push(`state initial ${m.protocol.initial}`);
    for (const t of m.protocol.transitions) L.push(`trans ${t.from} ${t.on} ${t.to}`);
  }
  L.push('end');
  return L.join('\n') + '\n';
}
