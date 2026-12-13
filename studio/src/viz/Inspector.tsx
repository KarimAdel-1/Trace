/* Event inspector side panel: decoded fields with constraint badges, raw bytes, violation
 * expected-vs-observed with evidence links, and the optional AI explanation (clearly labelled). */
import { useEffect, useMemo, useState } from 'react';
import { ArrowRight, ChevronDown, ChevronRight, Info, Sparkles, X } from 'lucide-react';
import type {
  AiExplanation, ContractField, StreamEvent, MsgEvent, ReplyEvent, ViolationEvent,
} from '../types';
import type { RunModel } from '../lib/runModel';
import { ContractIndex, checkField } from '../lib/contracts';
import { decodeField, fieldSize, hexToBytes } from '../lib/hex';
import { fmtDuration, fmtHex16, fmtValue } from '../lib/format';
import { errorMessage, getApi } from '../api';
import { AiOffNotice, KindTag, Spinner } from '../components/ui';
import { HexDump, type HexField } from './HexDump';
import { eventDetail, eventName } from './EventTable';
import { WhyInline } from './WhyPanel';
import { ruleName } from '../lib/words';

interface Props {
  model: RunModel;
  runId: string;
  seq: number;
  contracts: ContractIndex;
  aiEnabled: boolean;
  aiModel: string | null;
  /** the run is still streaming: explanations need the finished evidence */
  live?: boolean;
  onSelect: (seq: number, zoom?: boolean) => void;
  onClose: () => void;
}

const aiCache = new Map<string, AiExplanation>();

export function Inspector({ model, runId, seq, contracts, aiEnabled, aiModel, live, onSelect, onClose }: Props) {
  const ev = model.bySeq.get(seq);
  const [more, setMore] = useState(false);
  if (!ev) {
    return (
      <aside className="card inspector" aria-label="Details">
        <div className="insp-head"><h2>Details</h2><button className="icon-btn" onClick={onClose} aria-label="Close details"><X size={17} /></button></div>
        <div className="empty"><h3>Event #{seq} is not in this run</h3></div>
      </aside>
    );
  }
  const citedBy = model.citedBy.get(seq) ?? [];
  return (
    <aside className="card inspector" aria-label={`Details of event ${seq}`}>
      <div className="insp-head">
        <div>
          <KindTag kind={ev.kind} />
          <h2>{ev.kind === 'violation' ? ruleName(ev.rule) : eventName(ev) || ev.kind}</h2>
          <p>{ev.kind === 'violation' ? `${ev.msg_id}, at` : 'At'} {fmtDuration(ev.t_ns, 5)}</p>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close details" data-tip="Close" data-tip-key="Esc"><X size={17} /></button>
      </div>
      <div className="inspector-scroll">
        {citedBy.length > 0 && (
          <section className="insp-section">
            <div className="insp-title">This is proof of</div>
            <div className="evidence-list">
              {citedBy.map((s) => {
                const v = model.bySeq.get(s) as ViolationEvent | undefined;
                return <button key={s} className="ev-cite" onClick={() => onSelect(s, true)}><KindTag kind="violation" /><span>{v ? `${ruleName(v.rule)}, ${v.msg_id}` : `Event ${s}`}</span></button>;
              })}
            </div>
          </section>
        )}

        {ev.kind === 'violation' && (
          <ViolationBody v={ev} model={model} runId={runId} aiEnabled={aiEnabled} aiModel={aiModel} live={live} onSelect={onSelect} />
        )}
        {(ev.kind === 'msg' || ev.kind === 'reply') && (
          <MessageBody ev={ev} model={model} contracts={contracts} onSelect={onSelect} />
        )}
        {ev.kind === 'pulse' && <PulseBody ev={ev} contracts={contracts} />}
        {ev.kind !== 'violation' && ev.kind !== 'msg' && ev.kind !== 'reply' && ev.kind !== 'pulse' && (
          <section className="insp-section">
            <p className="insp-text">{eventDetail(ev, model)}</p>
          </section>
        )}

        <section className="insp-section">
          <button className="fold" onClick={() => setMore((o) => !o)} aria-expanded={more}>
            Technical details {more ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          </button>
          {more && (ev.kind === 'msg' || ev.kind === 'reply') && <Payload ev={ev} model={model} contracts={contracts} />}
          {more && <pre className="code raw">{JSON.stringify(ev, null, 2)}</pre>}
        </section>
      </div>
    </aside>
  );
}

// ------------------------------------------------------------------ messages / replies

function MessageBody({ ev, model, contracts, onSelect }: {
  ev: MsgEvent | ReplyEvent; model: RunModel; contracts: ContractIndex; onSelect: (seq: number, zoom?: boolean) => void;
}) {
  const ex = model.exchangeByCorr.get(ev.corr);
  const spec = ev.kind === 'msg' ? contracts.message(ev.service, ev.msg_id) : contracts.reply(ev.service, ev.msg_id);
  const rows = useFields(ev, model, contracts);
  const deadline = ex ? contracts.deadlineUs(ex.service, ex.msgId) : null;
  const deadlineNs = deadline !== null ? deadline * 1000 : null;
  const src = ex?.msg?.src ?? ev.src;
  const dstName = ex?.dstLane ?? ev.dst?.comp ?? ev.service;

  const min = ev.kind === 'msg' && spec && 'min_sender_priority' in spec ? spec.min_sender_priority : null;
  return (
    <>
      <section className="insp-section">
        <div className="flow">
          <div className="ep"><b>{src?.comp ?? '?'}</b><span>{src?.prio !== undefined ? `priority ${src.prio}` : 'sender'}</span></div>
          <ArrowRight size={17} className="arrow" aria-label="to" />
          <div className="ep"><b>{dstName}</b><span>{ev.service}</span></div>
        </div>
        {((min !== null && min !== undefined) || (ev.kind === 'reply' && ev.status !== 0)) && (
          <div className="row wrap">
            {min !== null && min !== undefined && <span className={`chip ${src?.prio !== undefined && src.prio < min ? 'chip-bad' : 'chip-ok'}`}>needs priority {min} or higher</span>}
            {ev.kind === 'reply' && ev.status !== 0 && <span className="chip chip-bad">status {ev.status}</span>}
          </div>
        )}
      </section>

      {ex && (
        <section className="insp-section">
          <div className="insp-title">Reply time</div>
          {ex.latencyNs !== undefined ? <LatencyBar latencyNs={ex.latencyNs} deadlineNs={deadlineNs} />
            : <p className="insp-text">No reply was seen{deadlineNs ? `. The limit is ${fmtDuration(deadlineNs)}` : ''}.</p>}
          {ex.msg && ex.msg.seq !== ev.seq && <button className="link" onClick={() => onSelect(ex.msg!.seq)}>Go to the request, {ex.msgId}</button>}
          {ex.reply && ex.reply.seq !== ev.seq && <button className="link" onClick={() => onSelect(ex.reply!.seq)}>Go to the reply, {ex.replyId}</button>}
        </section>
      )}

      <section className="insp-section">
        <div className="insp-title">Content</div>
        {rows.length ? (
          <table className="fields-table">
            <tbody>
              {rows.map((r) => (
                <tr key={r.name} className={r.bad ? 'bad' : undefined}>
                  <td>{r.name}</td>
                  <td className="fv">{fmtValue(r.value)}</td>
                  <td><div className="fc">{r.badges.map((b) => (
                    <span key={b.label} className={`chip ${b.ok === false || (r.bad && b.ok !== true) ? 'chip-bad' : b.ok ? 'chip-ok' : ''}`}>{b.label}</span>
                  ))}</div></td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="insp-text">This message has no named fields.</p>}
      </section>
    </>
  );
}

/** The fields of a message with their values, checked against the contract. */
function useFields(ev: MsgEvent | ReplyEvent, model: RunModel, contracts: ContractIndex) {
  return useMemo(() => {
    const spec = ev.kind === 'msg' ? contracts.message(ev.service, ev.msg_id) : contracts.reply(ev.service, ev.msg_id);
    const bytes = hexToBytes(ev.payload_hex);
    // violations citing this event that name a field: used to flag the field red
    const badFields = new Set<string>();
    for (const vs of model.citedBy.get(ev.seq) ?? []) {
      const v = model.bySeq.get(vs);
      if (v?.kind === 'violation' && v.field) badFields.add(v.field);
    }
    const fields: ContractField[] = spec?.fields ?? [];
    if (!fields.length) {
      return Object.keys(ev.decoded ?? {}).map((k) => ({ name: k, type: '', offset: -1, value: ev.decoded[k], badges: [] as ReturnType<typeof checkField>, bad: badFields.has(k) }));
    }
    return fields.map((f) => {
      const value = ev.decoded?.[f.name] ?? decodeField(bytes, f);
      const badges = checkField(f, value);
      return { name: f.name, type: f.type as string, offset: f.offset, value, badges, bad: badFields.has(f.name) || badges.some((b) => b.ok === false) };
    });
  }, [ev, model, contracts]);
}

function Payload({ ev, model, contracts }: { ev: MsgEvent | ReplyEvent; model: RunModel; contracts: ContractIndex }) {
  const [hot, setHot] = useState<string | null>(null);
  const rows = useFields(ev, model, contracts);
  const bytes = useMemo(() => hexToBytes(ev.payload_hex), [ev.payload_hex]);
  const hexFields: HexField[] = rows.filter((r) => r.offset >= 0).map((r) => ({ name: r.name, offset: r.offset, size: fieldSize(r.type), bad: r.bad }));
  return (
    <>
      <dl className="tech">
        <div><dt>Type</dt><dd>{fmtHex16(ev.type)}</dd></div>
        <div><dt>Size</dt><dd>{ev.size} bytes</dd></div>
        <div><dt>Sender</dt><dd>process {ev.src?.pid ?? '?'}{ev.src?.tid !== undefined ? `, thread ${ev.src.tid}` : ''}</dd></div>
      </dl>
      <HexDump bytes={bytes} fields={hexFields} hot={hot} onHover={setHot} declaredSize={ev.size} />
    </>
  );
}

function LatencyBar({ latencyNs, deadlineNs }: { latencyNs: number; deadlineNs: number | null }) {
  const max = Math.max(latencyNs, deadlineNs ?? 0) * 1.12 || 1;
  const over = deadlineNs !== null && latencyNs > deadlineNs;
  return (
    <div className="lat-bar">
      <div className="row">
        <b className={over ? 'bad-text' : ''}>{fmtDuration(latencyNs)}</b><span className="grow" />
        {deadlineNs !== null && <span className={`chip ${over ? 'chip-bad' : 'chip-ok'}`}>{over ? `${fmtDuration(latencyNs - deadlineNs)} too late` : 'in time'}</span>}
      </div>
      <svg width="100%" height="14" role="img" aria-label={`latency ${fmtDuration(latencyNs)}${deadlineNs ? ` against deadline ${fmtDuration(deadlineNs)}` : ''}`}>
        <rect x="0" y="4" width="100%" height="6" rx="3" fill="var(--surface-3)" />
        <rect x="0" y="4" width={`${(latencyNs / max) * 100}%`} height="6" rx="3" fill={over ? 'var(--fail)' : 'var(--accent)'} />
        {deadlineNs !== null && <line x1={`${(deadlineNs / max) * 100}%`} x2={`${(deadlineNs / max) * 100}%`} y1="0" y2="14" stroke="var(--text-2)" strokeWidth="2" />}
      </svg>
      {deadlineNs !== null && <small className="muted">The contract allows {fmtDuration(deadlineNs)}</small>}
    </div>
  );
}

function PulseBody({ ev, contracts }: { ev: Extract<StreamEvent, { kind: 'pulse' }>; contracts: ContractIndex }) {
  const spec = contracts.service(ev.service)?.pulses.find((p) => p.id === ev.pulse_id || p.code === ev.code);
  const period = spec?.period_us ? spec.period_us * 1000 : null;
  const jitter = spec?.jitter_us ? spec.jitter_us * 1000 : 0;
  const ok = period !== null && ev.interval_ns !== undefined ? Math.abs(ev.interval_ns - period) <= jitter : null;
  return (
    <section className="insp-section">
      <div className="insp-title">Pulse</div>
      <table className="fields-table"><tbody>
        <tr><td>from</td><td className="fv">{ev.src?.comp ?? '?'}</td></tr>
        <tr><td>code</td><td className="fv">{ev.code}</td></tr>
        <tr><td>value</td><td className="fv">{ev.value}</td></tr>
        <tr><td>since the last one</td><td className="fv">{ev.interval_ns !== undefined ? fmtDuration(ev.interval_ns) : '—'}</td></tr>
        {period !== null && (
          <tr><td>contract</td><td className="fv"><span className={`chip ${ok === false ? 'chip-bad' : ok ? 'chip-ok' : ''}`}>{fmtDuration(period)} ± {fmtDuration(jitter)}</span></td></tr>
        )}
      </tbody></table>
    </section>
  );
}

// ------------------------------------------------------------------ violations

function ViolationBody({ v, model, runId, aiEnabled, aiModel, live, onSelect }: {
  v: ViolationEvent; model: RunModel; runId: string; aiEnabled: boolean; aiModel: string | null; live?: boolean;
  onSelect: (seq: number, zoom?: boolean) => void;
}) {
  return (
    <>
      <section className="insp-section">
        <p className="insp-text">{v.message}</p>
        <div className="exp-obs">
          <div><span>Contract</span><b>{v.expected}</b></div>
          <div className="obs"><span>Measured</span><b>{v.observed}</b></div>
        </div>
      </section>
      <section className="insp-section">
        <div className="insp-title">Proof</div>
        {(v.evidence ?? []).length === 0 && <p className="insp-text">No event was attached.</p>}
        <div className="evidence-list">
          {(v.evidence ?? []).map((s) => {
            const e = model.bySeq.get(s);
            return (
              <button key={s} className="ev-cite" onClick={() => onSelect(s, true)} data-tip="Show this event">
                {e ? <KindTag kind={e.kind} /> : <span className="kind-tag">?</span>}
                <span className="ellipsis">{e ? `${eventName(e)}${e.kind === 'reply' ? `, after ${fmtDuration(e.latency_ns)}` : `, at ${fmtDuration(e.t_ns, 4)}`}` : `Event ${s} is not in this run`}</span>
              </button>
            );
          })}
        </div>
      </section>
      {v.rule === 'timing.reply_within' && !live && !model.runStart?.simulated && <WhyInline runId={runId} seq={v.seq} />}
      <AiExplain v={v} model={model} runId={runId} enabled={aiEnabled} aiModel={aiModel} live={live} onSelect={onSelect} />
    </>
  );
}

function AiExplain({ v, model, runId, enabled, aiModel, live, onSelect }: {
  v: ViolationEvent; model: RunModel; runId: string; enabled: boolean; aiModel: string | null; live?: boolean;
  onSelect: (seq: number, zoom?: boolean) => void;
}) {
  const key = `${runId}#${v.seq}`;
  const [state, setState] = useState<{ status: 'idle' | 'loading' | 'error' | 'ready'; data?: AiExplanation; error?: string }>(
    () => (aiCache.has(key) ? { status: 'ready', data: aiCache.get(key) } : { status: 'idle' }),
  );
  useEffect(() => {
    setState(aiCache.has(key) ? { status: 'ready', data: aiCache.get(key) } : { status: 'idle' });
  }, [key]);

  const run = async () => {
    setState({ status: 'loading' });
    try {
      const api = await getApi();
      const data = await api.explain(runId, v.seq);
      aiCache.set(key, data);
      setState({ status: 'ready', data });
    } catch (e) {
      setState({ status: 'error', error: errorMessage(e) });
    }
  };

  return (
    <section className="insp-section">
      <div className="insp-title"><Sparkles size={14} /> AI</div>
      {!enabled ? (
        <AiOffNotice feature="Explaining a violation from its cited evidence" />
      ) : live && state.status === 'idle' ? (
        <div className="callout"><Info size={15} /><span>Explanations are available once the run ends, so the model sees the complete evidence.</span></div>
      ) : state.status === 'idle' ? (
        <button className="btn btn-ai" onClick={run} data-tip="The AI reads the proof and suggests a cause" data-tip-key="E">
          <Sparkles size={15} /> Explain this problem
        </button>
      ) : state.status === 'loading' ? (
        <div className="ai-box" aria-busy="true"><div className="ai-head"><Spinner label="Generating explanation" /> {aiModel ?? 'The model'} is reading the proof…</div></div>
      ) : state.status === 'error' ? (
        <div className="callout callout-error" role="alert"><Info size={15} /><span>{state.error} <button className="link" onClick={run}>Try again</button></span></div>
      ) : state.data && (
        <div className="ai-box">
          <div className="ai-head"><span className="badge badge-ai">AI hypothesis, not evidence</span><span className="muted">{state.data.model}</span></div>
          <div className="ai-summary">{state.data.summary}</div>
          {state.data.hypotheses.map((h, i) => (
            <div className="hyp" key={i}>
              <div className="row"><span className={`chip chip-${h.confidence}`}>{h.confidence} confidence</span></div>
              <div className="hyp-text">{h.text}</div>
              {h.evidence.length > 0 && (
                <div className="evidence-list">
                  {h.evidence.map((s) => (
                    <button key={s} className="seq-link" onClick={() => onSelect(s, true)} data-tip={model.bySeq.get(s) ? `Show ${eventName(model.bySeq.get(s)!) || 'this event'}` : 'Not in this run'}>#{s}</button>
                  ))}
                </div>
              )}
            </div>
          ))}
          {state.data.next_steps.length > 0 && (
            <div>
              <div className="insp-title">What to try next</div>
              <ol className="ai-steps">{state.data.next_steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
            </div>
          )}
          <div className="ai-disclaimer"><Info size={14} />{state.data.disclaimer}</div>
        </div>
      )}
    </section>
  );
}

/** Imperative trigger for the "E" shortcut: clicks the explain button if present. */
export function triggerExplain(): void {
  const btn = document.querySelector<HTMLButtonElement>('.inspector .btn-ai');
  btn?.click();
}
