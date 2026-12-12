/* Event inspector side panel: decoded fields with constraint badges, raw bytes, violation
 * expected-vs-observed with evidence links, and the optional AI explanation (clearly labelled). */
import { useEffect, useMemo, useState } from 'react';
import { ArrowRight, Braces, ChevronDown, ChevronRight, Info, Sparkles, X } from 'lucide-react';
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
  const [rawOpen, setRawOpen] = useState(false);
  if (!ev) {
    return (
      <aside className="panel inspector" aria-label="Event inspector">
        <div className="panel-head"><h2 className="panel-title">Inspector</h2><span className="spacer" />
          <button className="icon-btn" onClick={onClose} aria-label="Close inspector"><X size={15} /></button></div>
        <div className="empty"><h3>Event #{seq} is not in this run</h3></div>
      </aside>
    );
  }
  const citedBy = model.citedBy.get(seq) ?? [];
  return (
    <aside className="panel inspector" aria-label={`Inspector for event ${seq}`}>
      <div className="panel-head">
        <h2 className="panel-title">Inspector</h2>
        <span className="meta mono">#{ev.seq}</span>
        <span className="spacer" />
        <button className="icon-btn" onClick={onClose} aria-label="Close inspector (Esc)" title="Close (Esc)"><X size={15} /></button>
      </div>
      <div className="inspector-scroll">
        <section className="insp-section insp-hero">
          <div className="h-id">
            <KindTag kind={ev.kind} />
            <span>{ev.kind === 'violation' ? ev.rule : eventName(ev) || ev.kind}</span>
            {ev.kind === 'violation' && <span className={`badge ${ev.severity === 'warning' ? 'badge-warn' : 'badge-fail'}`}>{ev.severity}</span>}
          </div>
          <div className="h-sub">t = {fmtDuration(ev.t_ns, 5)} · seq {ev.seq}{'service' in ev && ev.service ? ` · ${ev.service}` : ''}</div>
        </section>

        {citedBy.length > 0 && (
          <section className="insp-section">
            <div className="insp-title" style={{ color: 'var(--fail)' }}>Cited as evidence by</div>
            <div className="evidence-list">
              {citedBy.map((s) => {
                const v = model.bySeq.get(s) as ViolationEvent | undefined;
                return <button key={s} className="ev-cite" onClick={() => onSelect(s, true)}><span className="kind-tag kind-violation">viol</span><span>#{s} {v?.rule} · {v?.msg_id}</span></button>;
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
            <div className="insp-title">Detail</div>
            <div className="mono" style={{ fontSize: 12, color: 'var(--text-2)', wordBreak: 'break-word' }}>{eventDetail(ev, model)}</div>
          </section>
        )}

        <section className="insp-section">
          <button className="btn btn-ghost btn-sm" style={{ justifySelf: 'start', paddingLeft: 4 }} onClick={() => setRawOpen((o) => !o)} aria-expanded={rawOpen}>
            {rawOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}<Braces size={13} /> Raw event JSON
          </button>
          {rawOpen && <pre className="code" style={{ maxHeight: 260, fontSize: 11 }}>{JSON.stringify(ev, null, 2)}</pre>}
        </section>
      </div>
    </aside>
  );
}

// ------------------------------------------------------------------ messages / replies

function MessageBody({ ev, model, contracts, onSelect }: {
  ev: MsgEvent | ReplyEvent; model: RunModel; contracts: ContractIndex; onSelect: (seq: number, zoom?: boolean) => void;
}) {
  const [hot, setHot] = useState<string | null>(null);
  const ex = model.exchangeByCorr.get(ev.corr);
  const spec = ev.kind === 'msg' ? contracts.message(ev.service, ev.msg_id) : contracts.reply(ev.service, ev.msg_id);
  const bytes = useMemo(() => hexToBytes(ev.payload_hex), [ev.payload_hex]);

  // violations citing this event that name a field: used to flag the field red
  const badFields = new Set<string>();
  for (const vs of model.citedBy.get(ev.seq) ?? []) {
    const v = model.bySeq.get(vs);
    if (v?.kind === 'violation' && v.field) badFields.add(v.field);
  }

  const fields: ContractField[] = spec?.fields ?? [];
  const decodedKeys = Object.keys(ev.decoded ?? {});
  const rows = fields.length
    ? fields.map((f) => {
      const value = ev.decoded?.[f.name] ?? decodeField(bytes, f);
      const badges = checkField(f, value);
      return { name: f.name, type: f.type as string, offset: f.offset, value, badges, bad: badFields.has(f.name) || badges.some((b) => b.ok === false) };
    })
    : decodedKeys.map((k) => ({ name: k, type: '', offset: -1, value: ev.decoded[k], badges: [], bad: badFields.has(k) }));

  const hexFields: HexField[] = rows.filter((r) => r.offset >= 0).map((r) => ({ name: r.name, offset: r.offset, size: fieldSize(r.type), bad: r.bad }));
  const deadline = ex ? contracts.deadlineUs(ex.service, ex.msgId) : null;
  const deadlineNs = deadline !== null ? deadline * 1000 : null;
  const src = ex?.msg?.src ?? ev.src;
  const dstName = ex?.dstLane ?? ev.dst?.comp ?? ev.service;

  return (
    <>
      <section className="insp-section">
        <div className="insp-title">{ev.kind === 'msg' ? 'Request' : 'Reply'} path</div>
        <div className="flow">
          <div className="ep"><b>{src?.comp ?? '?'}</b><span>pid {src?.pid ?? '?'}{src?.tid !== undefined ? ` · tid ${src.tid}` : ''}{src?.prio !== undefined ? ` · prio ${src.prio}` : ''}</span></div>
          <ArrowRight size={14} className="arrow" />
          <div className="ep"><b>{dstName}</b><span>{ev.service}</span></div>
        </div>
        <div className="row wrap" style={{ gap: 6 }}>
          <span className="chip">type {fmtHex16(ev.type)}</span>
          <span className="chip">{ev.size} B{spec ? ` / ${spec.size_min === spec.size_max ? spec.size_min : `${spec.size_min}–${spec.size_max}`} B` : ''}</span>
          <span className="chip">corr {ev.corr}</span>
          {ev.kind === 'reply' && <span className={`chip ${ev.status === 0 ? '' : 'chip-bad'}`}>status {ev.status}</span>}
          {ev.kind === 'msg' && spec && 'min_sender_priority' in spec && spec.min_sender_priority !== null && spec.min_sender_priority !== undefined && (
            <span className={`chip ${src?.prio !== undefined && src.prio < spec.min_sender_priority ? 'chip-bad' : 'chip-ok'}`}>prio ≥ {spec.min_sender_priority}</span>
          )}
        </div>
      </section>

      {ex && (
        <section className="insp-section">
          <div className="insp-title">Round trip</div>
          {ex.latencyNs !== undefined ? (
            <LatencyBar latencyNs={ex.latencyNs} deadlineNs={deadlineNs} />
          ) : <div className="muted">No reply observed{deadlineNs ? ` (deadline ${fmtDuration(deadlineNs)})` : ''}.</div>}
          <div className="row" style={{ gap: 6 }}>
            {ex.msg && ex.msg.seq !== ev.seq && <button className="seq-link" onClick={() => onSelect(ex.msg!.seq)}>request #{ex.msg.seq} {ex.msgId}</button>}
            {ex.reply && ex.reply.seq !== ev.seq && <button className="seq-link" onClick={() => onSelect(ex.reply!.seq)}>reply #{ex.reply.seq} {ex.replyId}</button>}
          </div>
        </section>
      )}

      <section className="insp-section">
        <div className="insp-title">Decoded fields {spec ? <span className="dim" style={{ textTransform: 'none', letterSpacing: 0 }}>· contract {contracts.service(ev.service)?.id}</span> : <span className="dim" style={{ textTransform: 'none', letterSpacing: 0 }}>· no contract loaded</span>}</div>
        {rows.length ? (
          <table className="fields-table">
            <tbody>
              {rows.map((r) => (
                <tr key={r.name} className={`${hot === r.name ? 'hl' : ''} ${r.bad ? 'bad' : ''}`} onMouseEnter={() => setHot(r.name)} onMouseLeave={() => setHot(null)}>
                  <td className="fn">{r.name}{r.type && <span className="ftype">{r.type}@{r.offset}</span>}</td>
                  <td className="fv">{fmtValue(r.value)}</td>
                  <td><div className="fc" style={{ display: 'flex', gap: 4, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                    {r.badges.map((b) => (
                      <span key={b.label} className={`chip ${b.ok === false || (r.bad && b.ok !== true) ? 'chip-bad' : b.ok ? 'chip-ok' : ''}`}>{b.label}</span>
                    ))}
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <div className="muted">No decoded fields.</div>}
      </section>

      <section className="insp-section">
        <div className="insp-title">Payload · {bytes.length} bytes</div>
        <HexDump bytes={bytes} fields={hexFields} hot={hot} onHover={setHot} declaredSize={ev.size} />
      </section>
    </>
  );
}

function LatencyBar({ latencyNs, deadlineNs }: { latencyNs: number; deadlineNs: number | null }) {
  const max = Math.max(latencyNs, deadlineNs ?? 0) * 1.12 || 1;
  const over = deadlineNs !== null && latencyNs > deadlineNs;
  return (
    <div style={{ display: 'grid', gap: 6 }}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <span className="mono" style={{ fontSize: 15, fontWeight: 650, color: over ? 'var(--fail)' : 'var(--text)' }}>{fmtDuration(latencyNs)}</span>
        {deadlineNs !== null && <span className={`badge ${over ? 'badge-fail' : 'badge-pass'}`}>{over ? `+${fmtDuration(latencyNs - deadlineNs)} late` : `${Math.round((latencyNs / deadlineNs) * 100)}% of budget`}</span>}
      </div>
      <svg width="100%" height="14" role="img" aria-label={`latency ${fmtDuration(latencyNs)}${deadlineNs ? ` against deadline ${fmtDuration(deadlineNs)}` : ''}`}>
        <rect x="0" y="4" width="100%" height="6" rx="3" fill="var(--surface-3)" />
        <rect x="0" y="4" width={`${(latencyNs / max) * 100}%`} height="6" rx="3" fill={over ? 'var(--fail)' : 'var(--accent)'} />
        {deadlineNs !== null && <line x1={`${(deadlineNs / max) * 100}%`} x2={`${(deadlineNs / max) * 100}%`} y1="0" y2="14" stroke="var(--fail)" strokeWidth="2" />}
      </svg>
      {deadlineNs !== null && <div className="dim mono" style={{ fontSize: 11 }}>deadline reply_within_us {deadlineNs / 1000}</div>}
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
        <tr><td className="fn">source</td><td className="fv">{ev.src?.comp ?? '?'} (pid {ev.src?.pid ?? '?'})</td></tr>
        <tr><td className="fn">code</td><td className="fv">{ev.code}</td></tr>
        <tr><td className="fn">value</td><td className="fv">{ev.value}</td></tr>
        <tr><td className="fn">interval</td><td className="fv">{ev.interval_ns !== undefined ? fmtDuration(ev.interval_ns) : '—'}</td></tr>
        {period !== null && (
          <tr><td className="fn">contract</td><td className="fv"><span className={`chip ${ok === false ? 'chip-bad' : ok ? 'chip-ok' : ''}`}>{fmtDuration(period)} ± {fmtDuration(jitter)}</span></td></tr>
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
        <div className="viol-msg">{v.message}</div>
        <div className="exp-obs">
          <div><span className="lbl">Expected</span><span className="val">{v.expected}</span></div>
          <div className="obs"><span className="lbl">Observed</span><span className="val">{v.observed}</span></div>
        </div>
        <div className="row wrap" style={{ gap: 6 }}>
          <span className="chip">{v.msg_id}</span>
          {v.field && <span className="chip">field {v.field}</span>}
          <span className="chip">{v.service}</span>
        </div>
      </section>
      <section className="insp-section">
        <div className="insp-title">Evidence · {v.evidence?.length ?? 0} event{v.evidence?.length === 1 ? '' : 's'}</div>
        {(v.evidence ?? []).length === 0 && <div className="muted">The engine attached no evidence events.</div>}
        <div style={{ display: 'grid', gap: 6 }}>
          {(v.evidence ?? []).map((s) => {
            const e = model.bySeq.get(s);
            return (
              <button key={s} className="ev-cite" onClick={() => onSelect(s, true)} title="Show on timeline">
                {e ? <KindTag kind={e.kind} /> : <span className="kind-tag">?</span>}
                <span className="ellipsis">#{s} {e ? `${eventName(e)} · ${fmtDuration(e.t_ns, 4)}${e.kind === 'reply' ? ` · ${fmtDuration(e.latency_ns)}` : ''}` : 'not in this run'}</span>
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
      <div className="insp-title"><Sparkles size={12} style={{ color: 'var(--ai)' }} /> AI assist</div>
      {!enabled ? (
        <AiOffNotice feature="Explaining a violation from its cited evidence" />
      ) : live && state.status === 'idle' ? (
        <div className="callout"><Info size={14} /><span>Explanations are available once the run ends, so the model sees the complete evidence.</span></div>
      ) : state.status === 'idle' ? (
        <button className="btn btn-ai" onClick={run} style={{ justifySelf: 'start' }}>
          <Sparkles size={14} /> Explain this violation <span className="kbd">E</span>
        </button>
      ) : state.status === 'loading' ? (
        <div className="ai-box" aria-busy="true"><div className="ai-head"><Spinner label="Generating explanation" /> Asking {aiModel ?? 'the model'} · reading the cited evidence…</div></div>
      ) : state.status === 'error' ? (
        <div className="callout callout-error" role="alert"><Info size={14} /><span>{state.error} <button className="btn btn-sm" onClick={run} style={{ marginLeft: 8 }}>Retry</button></span></div>
      ) : state.data && (
        <div className="ai-box">
          <div className="ai-head"><span className="badge badge-ai">AI hypothesis — not evidence</span><span className="dim mono" style={{ fontWeight: 400 }}>{state.data.model}</span></div>
          <div className="ai-summary">{state.data.summary}</div>
          {state.data.hypotheses.map((h, i) => (
            <div className="hyp" key={i}>
              <div className="row"><span className={`chip chip-${h.confidence}`}>{h.confidence} confidence</span></div>
              <div className="hyp-text">{h.text}</div>
              {h.evidence.length > 0 && (
                <div className="evidence-list">
                  {h.evidence.map((s) => (
                    <button key={s} className="seq-link" onClick={() => onSelect(s, true)} title={model.bySeq.get(s) ? `${model.bySeq.get(s)!.kind} ${eventName(model.bySeq.get(s)!)}` : 'not in this run'}>#{s}</button>
                  ))}
                </div>
              )}
            </div>
          ))}
          {state.data.next_steps.length > 0 && (
            <div style={{ display: 'grid', gap: 4 }}>
              <div className="insp-title" style={{ color: 'var(--text-3)' }}>Suggested next steps</div>
              <ol className="ai-steps">{state.data.next_steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
            </div>
          )}
          <div className="ai-disclaimer"><Info size={12} style={{ flex: 'none', marginTop: 2 }} />{state.data.disclaimer}</div>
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
