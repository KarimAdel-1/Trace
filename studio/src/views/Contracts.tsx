/* Contract registry and editor.
 *
 * Left: every contract in the workspace with its compile health. Middle: a YAML editor that
 * compiles on the host as you type (the host compiler is the single source of diagnostics) with
 * line-anchored errors and warnings. Right: what the contract means: byte layouts of every
 * message and reply, the protocol state machine and the KCT the agent receives.
 * AI drafting (optional) produces a starting point that still has to compile and be saved by a
 * person. */
import {
  forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type KeyboardEvent,
} from 'react';
import {
  AlertTriangle, CheckCircle2, CircleAlert, FileCode2, Plus, RotateCcw, Save, Search, Sparkles,
} from 'lucide-react';
import { errorMessage, getApi } from '../api';
import { useApi, useDebounced, useHotkeys } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { href, navigate } from '../lib/router';
import { fmtHex16, fmtUs } from '../lib/format';
import { tokenizeYamlLine } from '../lib/yamlHighlight';
import { AiBadge, AiOffNotice, CodeBlock, Dialog, EmptyState, ErrorState, LoadingRows, useToast } from '../components/ui';
import { ByteLayout } from '../viz/ByteLayout';
import { StateMachine } from '../viz/StateMachine';
import type { AiDraft, CompileResult, ContractModel, Diagnostic } from '../types';

const NEW_TEMPLATE = `contract: new_service
version: 1
service: my_project/new_service
description: Describe what this service does
messages:
  - id: CMD_REQ
    type: 0x3001
    size: 8
    reply: CMD_ACK
    reply_within_us: 5000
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
`;

export function ContractsPage({ id }: { id?: string }) {
  const list = useApi((api) => api.contracts(), []);
  const [query, setQuery] = useState('');
  const [newDraft, setNewDraft] = useState<string | null>(null);
  const [aiOpen, setAiOpen] = useState(false);
  const { status } = useApp();

  useEffect(() => {
    if (!id && newDraft === null && list.data?.length) navigate({ name: 'contracts', id: list.data[0].id }, true);
  }, [id, newDraft, list.data]);
  useEffect(() => { if (id) setNewDraft(null); }, [id]);

  // Opens even when AI assist is off: the dialog then explains how to turn it on.
  useHotkeys({ 'mod+i': () => setAiOpen(true) });

  const filtered = (list.data ?? []).filter((c) => {
    const q = query.trim().toLowerCase();
    return !q || c.id.includes(q) || c.service.toLowerCase().includes(q);
  });

  return (
    <div className="page-full">
      <div className="split">
        <section className="panel list-panel" aria-label="Contract list">
          <div className="panel-head">
            <div className="input-icon grow">
              <Search size={13} />
              <input className="input" placeholder="Filter contracts" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Filter contracts" />
            </div>
          </div>
          <div className="row" style={{ padding: '8px 10px', borderBottom: '1px solid var(--border)', gap: 6 }}>
            <button className="btn btn-sm grow" onClick={() => { setNewDraft(NEW_TEMPLATE); navigate({ name: 'contracts' }, true); }}>
              <Plus size={13} /> New
            </button>
            <button className="btn btn-sm btn-ai grow" onClick={() => setAiOpen(true)}
              title={status?.ai_enabled ? `Draft with ${status.ai_model ?? 'AI'} (Ctrl+I)` : 'AI assist is off: click to see how to enable it (Ctrl+I)'}>
              <Sparkles size={13} /> Draft with AI
            </button>
          </div>
          <div className="list-scroll" role="listbox" aria-label="Contracts">
            {list.status === 'error' && !list.data ? <ErrorState message={list.error!} onRetry={list.reload} />
              : !list.data ? <LoadingRows rows={4} />
              : list.data.length === 0 && newDraft === null ? (
                <EmptyState icon={<FileCode2 size={18} />} title="No contracts yet">Create one, or draft one from a C header with AI.</EmptyState>
              ) : (
                <>
                  {newDraft !== null && (
                    <div className="list-item" role="option" aria-selected>
                      <span className="li-title"><Plus size={13} /> unsaved contract</span>
                      <span className="li-sub">save to add it to contracts/</span>
                    </div>
                  )}
                  {filtered.map((c) => {
                    const errors = c.diagnostics.filter((d) => d.level === 'error').length;
                    const warnings = c.diagnostics.length - errors;
                    return (
                      <a key={c.id} className="list-item" role="option" aria-selected={c.id === id && newDraft === null}
                        href={href({ name: 'contracts', id: c.id })} style={{ color: 'inherit', textDecoration: 'none' }}>
                        <span className="li-title">
                          {errors ? <CircleAlert size={13} color="var(--fail)" aria-label="errors" />
                            : warnings ? <AlertTriangle size={13} color="var(--warn)" aria-label="warnings" />
                            : <CheckCircle2 size={13} color="var(--pass)" aria-label="compiles" />}
                          <span className="ellipsis">{c.id}</span>
                        </span>
                        <span className="li-sub">{c.service} · {c.messages} msg</span>
                      </a>
                    );
                  })}
                </>
              )}
          </div>
        </section>

        {newDraft !== null ? (
          <ContractWork key="__new" initialYaml={newDraft} onSaved={(savedId) => { list.reload(); navigate({ name: 'contracts', id: savedId }); }} />
        ) : id ? (
          <ContractLoader key={id} id={id} onSaved={() => list.reload()} />
        ) : (
          <section className="panel" style={{ display: 'grid', placeItems: 'center' }}><EmptyState title="Select a contract" /></section>
        )}
      </div>
      {aiOpen && (
        <AiDraftDialog onClose={() => setAiOpen(false)} onUse={(yaml) => {
          setAiOpen(false);
          setNewDraft(yaml);
          navigate({ name: 'contracts' }, true);
        }} />
      )}
    </div>
  );
}

function ContractLoader({ id, onSaved }: { id: string; onSaved: () => void }) {
  const detail = useApi((api) => api.contract(id), [id]);
  if (detail.status === 'error' && !detail.data) {
    return <section className="panel"><ErrorState title={`Contract ${id} could not be loaded`} message={detail.error!} onRetry={detail.reload} /></section>;
  }
  if (!detail.data) return <section className="panel"><LoadingRows rows={10} /></section>;
  return <ContractWork id={id} initialYaml={detail.data.yaml}
    initialResult={{ ok: !detail.data.diagnostics.some((d) => d.level === 'error'), kct: detail.data.kct, model: detail.data.model, diagnostics: detail.data.diagnostics }}
    onSaved={() => { detail.reload(); onSaved(); }} />;
}

// ------------------------------------------------------------------ editor + views

function ContractWork({ id, initialYaml, initialResult, onSaved }: {
  id?: string;
  initialYaml: string;
  initialResult?: CompileResult;
  onSaved: (id: string) => void;
}) {
  const [text, setText] = useState(initialYaml);
  const [saved, setSaved] = useState(initialYaml);
  const [result, setResult] = useState<CompileResult | null>(initialResult ?? null);
  const [compiling, setCompiling] = useState(false);
  const [saving, setSaving] = useState(false);
  const [compileError, setCompileError] = useState<string | null>(null);
  const [tab, setTab] = useState<'layout' | 'protocol' | 'kct'>('layout');
  const editorRef = useRef<EditorHandle>(null);
  const toast = useToast();
  const debounced = useDebounced(text, 350);
  const dirty = text !== saved;

  // live compile on the host
  useEffect(() => {
    if (initialResult && debounced === initialYaml) {
      // back to the loaded text (e.g. after Revert): its compile result is already known
      setResult(initialResult);
      setCompileError(null);
      return;
    }
    let alive = true;
    setCompiling(true);
    getApi()
      .then((api) => api.compileContract(debounced))
      .then((r) => { if (alive) { setResult(r); setCompileError(null); } })
      .catch((e) => alive && setCompileError(errorMessage(e)))
      .finally(() => alive && setCompiling(false));
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced]);

  const model = result?.model ?? null;
  const diagnostics = result?.diagnostics ?? [];
  const errors = diagnostics.filter((d) => d.level === 'error');
  const warnings = diagnostics.filter((d) => d.level === 'warning');
  const targetId = id ?? model?.id ?? null;

  const save = useCallback(async () => {
    if (!targetId || saving) return;
    setSaving(true);
    try {
      const api = await getApi();
      const r = await api.saveContract(targetId, text);
      setResult(r);
      setSaved(text);
      toast(r.ok ? 'ok' : 'info', r.ok ? `Saved ${targetId}` : `Saved ${targetId} with ${r.diagnostics.filter((d) => d.level === 'error').length} compile error(s)`);
      onSaved(targetId);
    } catch (e) {
      toast('error', `Save failed: ${errorMessage(e)}`);
    } finally {
      setSaving(false);
    }
  }, [targetId, saving, text, toast, onSaved]);

  useHotkeys({ 'mod+s': () => void save() });

  return (
    <div className="contract-work">
      <section className="panel editor-panel" aria-label="Contract YAML editor">
        <div className="panel-head">
          <FileCode2 size={15} style={{ color: 'var(--text-3)' }} />
          <h2 className="panel-title mono" style={{ textTransform: 'none', letterSpacing: 0 }}>{id ?? model?.id ?? 'new contract'}</h2>
          {dirty && <span className="badge badge-warn">modified</span>}
          <span className="spacer" />
          <button className="btn btn-sm btn-ghost" onClick={() => setText(saved)} disabled={!dirty} title="Discard changes">
            <RotateCcw size={13} /> Revert
          </button>
          <button className="btn btn-sm btn-primary" onClick={save} disabled={!targetId || saving || (!dirty && id !== undefined)}
            title={targetId ? 'Save (Ctrl+S)' : 'The YAML needs a valid contract id first'}>
            {saving ? <span className="spinner" /> : <Save size={13} />} Save
          </button>
        </div>
        <Editor ref={editorRef} text={text} onChange={setText} diagnostics={diagnostics} />
        {diagnostics.length > 0 && (
          <div className="diag-list" role="list" aria-label="Diagnostics">
            {diagnostics.map((d, i) => (
              <button key={i} role="listitem" className={`diag ${d.level}`} onClick={() => d.line && editorRef.current?.gotoLine(d.line)}>
                {d.level === 'error' ? <CircleAlert size={14} /> : <AlertTriangle size={14} />}
                <span className="ln">{d.line ? `line ${d.line}` : '—'}</span>
                <span>{d.message}</span>
              </button>
            ))}
          </div>
        )}
        <div className="editor-status">
          {compiling ? <span className="row" style={{ gap: 6 }}><span className="spinner" /> compiling on host…</span>
            : compileError ? <span className="bad"><CircleAlert size={13} /> {compileError}</span>
            : errors.length ? <span className="bad"><CircleAlert size={13} /> {errors.length} error{errors.length === 1 ? '' : 's'}</span>
            : <span className="ok"><CheckCircle2 size={13} /> compiles to KCT v1</span>}
          {warnings.length > 0 && <span style={{ color: 'var(--warn)' }}>{warnings.length} warning{warnings.length === 1 ? '' : 's'}</span>}
          <span className="grow" />
          <span className="mono">{text.split('\n').length} lines</span>
          <span><span className="kbd">Ctrl</span> <span className="kbd">S</span> save</span>
        </div>
      </section>

      <section className="panel view-panel" aria-label="Contract views">
        <div className="tabs" role="tablist">
          <button className="tab" role="tab" aria-selected={tab === 'layout'} onClick={() => setTab('layout')}>
            Layout <span className="count">{model ? model.messages.length + model.replies.length : 0}</span>
          </button>
          <button className="tab" role="tab" aria-selected={tab === 'protocol'} onClick={() => setTab('protocol')}>Protocol</button>
          <button className="tab" role="tab" aria-selected={tab === 'kct'} onClick={() => setTab('kct')}>KCT</button>
        </div>
        <div className="view-scroll">
          {!model ? (
            <EmptyState icon={<CircleAlert size={18} />} title="Nothing to show yet">Fix the compile errors to see the layouts.</EmptyState>
          ) : tab === 'layout' ? <LayoutTab model={model} />
            : tab === 'protocol' ? <ProtocolTab model={model} />
            : result?.kct ? <CodeBlock text={result.kct} lang="kct" />
            : <div className="muted">KCT is produced once the contract compiles without errors.</div>}
        </div>
      </section>
    </div>
  );
}

function LayoutTab({ model }: { model: ContractModel }) {
  return (
    <>
      <div className="stack" style={{ gap: 4 }}>
        <div className="mono strong">{model.service}</div>
        {model.description && <div className="muted">{model.description}</div>}
      </div>
      {model.messages.map((m) => <ByteLayout key={m.id} spec={m} kind="msg" />)}
      {model.replies.map((r) => <ByteLayout key={r.id} spec={r} kind="reply" />)}
      {model.pulses.length > 0 && (
        <div className="layout-card">
          <div className="layout-head"><span className="id">Pulses</span></div>
          <table className="table">
            <thead><tr><th>Id</th><th className="num">Code</th><th className="num">Period</th><th className="num">Jitter</th></tr></thead>
            <tbody>
              {model.pulses.map((p) => (
                <tr key={p.id}>
                  <td className="mono strong">{p.id}</td>
                  <td className="num">{p.code}</td>
                  <td className="num">{p.period_us ? fmtUs(p.period_us) : '—'}</td>
                  <td className="num">{p.jitter_us ? `± ${fmtUs(p.jitter_us)}` : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="muted" style={{ fontSize: 11.5 }}>
        Types: {model.messages.map((m) => `${m.id} ${fmtHex16(m.type)}`).concat(model.replies.map((r) => `${r.id} ${fmtHex16(r.type)}`)).join(' · ')}
      </div>
    </>
  );
}

function ProtocolTab({ model }: { model: ContractModel }) {
  if (!model.protocol) {
    return (
      <EmptyState title="No protocol declared">
        Without a <code>protocol:</code> section any message order is legal. Add <code>initial</code> and
        <code> transitions</code> to have Trace flag out-of-order messages as <code>protocol.order</code>.
      </EmptyState>
    );
  }
  return (
    <>
      <div className="sm-wrap"><StateMachine protocol={model.protocol} messages={model.messages.map((m) => m.id)} /></div>
      <table className="table">
        <thead><tr><th>From</th><th>On message</th><th>To</th></tr></thead>
        <tbody>
          {model.protocol.transitions.map((t, i) => (
            <tr key={i}><td className="mono">{t.from}</td><td className="mono strong">{t.on}</td><td className="mono">{t.to}</td></tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

// ------------------------------------------------------------------ editor

interface EditorHandle { gotoLine: (line: number) => void }

const Editor = forwardRef<EditorHandle, { text: string; onChange: (t: string) => void; diagnostics: Diagnostic[] }>(
  function Editor({ text, onChange, diagnostics }, ref) {
    const taRef = useRef<HTMLTextAreaElement>(null);
    const gutterRef = useRef<HTMLDivElement>(null);
    const hlRef = useRef<HTMLDivElement>(null);
    const lines = useMemo(() => text.split('\n'), [text]);
    const levelByLine = useMemo(() => {
      const m = new Map<number, 'error' | 'warning'>();
      for (const d of diagnostics) {
        if (!d.line) continue;
        if (d.level === 'error' || !m.has(d.line)) m.set(d.line, d.level);
      }
      return m;
    }, [diagnostics]);

    useImperativeHandle(ref, () => ({
      gotoLine: (line: number) => {
        const ta = taRef.current;
        if (!ta) return;
        let start = 0;
        for (let i = 1; i < line && i <= lines.length; i++) start += lines[i - 1].length + 1;
        const end = start + (lines[line - 1]?.length ?? 0);
        ta.focus();
        ta.setSelectionRange(start, end);
        ta.scrollTop = Math.max(0, (line - 4) * 20);
        sync();
      },
    }));

    const sync = () => {
      const ta = taRef.current;
      if (!ta) return;
      if (gutterRef.current) gutterRef.current.scrollTop = ta.scrollTop;
      if (hlRef.current) hlRef.current.style.transform = `translate(${-ta.scrollLeft}px, ${-ta.scrollTop}px)`;
    };

    const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.key === 'Tab' && !e.shiftKey) {
        e.preventDefault();
        const ta = e.currentTarget;
        const { selectionStart: s, selectionEnd: en } = ta;
        const next = text.slice(0, s) + '  ' + text.slice(en);
        onChange(next);
        requestAnimationFrame(() => ta.setSelectionRange(s + 2, s + 2));
      }
    };

    return (
      <div className="editor">
        <div className="editor-gutter" ref={gutterRef} aria-hidden>
          {lines.map((_, i) => {
            const lvl = levelByLine.get(i + 1);
            return (
              <div key={i} className={`ln${lvl === 'error' ? ' err' : lvl === 'warning' ? ' warn' : ''}`}>
                {lvl && <span className="mk" />}{i + 1}
              </div>
            );
          })}
          <div style={{ height: 40 }} />
        </div>
        <div className="editor-area">
          <div className="editor-hl" aria-hidden style={{ overflow: 'visible' }} ref={hlRef}>
            {lines.map((l, i) => {
              const lvl = levelByLine.get(i + 1);
              return (
                <span key={i} className={lvl === 'error' ? 'line-err' : lvl === 'warning' ? 'line-warn' : undefined}>
                  {l ? tokenizeYamlLine(l).map((t, k) => <span key={k} className={`y-${t.kind}`}>{t.text}</span>) : ' '}
                  {lvl ? '' : '\n'}
                </span>
              );
            })}
          </div>
          <textarea ref={taRef} value={text} spellCheck={false} autoCapitalize="off" autoCorrect="off" wrap="off"
            aria-label="Contract YAML" onChange={(e) => onChange(e.target.value)} onScroll={sync} onKeyDown={onKeyDown} />
        </div>
      </div>
    );
  },
);

// ------------------------------------------------------------------ AI draft

function AiDraftDialog({ onClose, onUse }: { onClose: () => void; onUse: (yaml: string) => void }) {
  const { status } = useApp();
  const [requirements, setRequirements] = useState('');
  const [header, setHeader] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState<AiDraft | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const api = await getApi();
      setDraft(await api.draftContract(requirements, header.trim() ? header : undefined));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const errors = draft?.diagnostics.filter((d) => d.level === 'error') ?? [];
  if (status && !status.ai_enabled) {
    return (
      <Dialog title="Draft a contract with AI" icon={<Sparkles size={16} color="var(--ai)" />} onClose={onClose}
        footer={<button className="btn btn-primary" onClick={onClose}>Got it</button>}>
        <AiOffNotice feature="Drafting a contract from requirements text or a C header" />
        <p className="muted" style={{ margin: 0 }}>
          Meanwhile, <b>New</b> opens a starter template you can edit by hand. The editor compiles on the host as you type.
        </p>
      </Dialog>
    );
  }
  return (
    <Dialog wide title="Draft a contract with AI" icon={<Sparkles size={16} color="var(--ai)" />} onClose={onClose}
      footer={draft ? (
        <>
          <span className="grow muted" style={{ fontSize: 12 }}>Review every field: the draft is a starting point, not a verified contract.</span>
          <button className="btn" onClick={() => setDraft(null)}>Back</button>
          <button className="btn btn-primary" onClick={() => onUse(draft.yaml)}>Open in editor</button>
        </>
      ) : (
        <>
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn btn-ai" onClick={run} disabled={busy || (!requirements.trim() && !header.trim())}>
            {busy ? <span className="spinner" /> : <Sparkles size={14} />} Draft
          </button>
        </>
      )}>
      {!draft ? (
        <>
          <div className="callout callout-ai"><Sparkles size={14} />
            <span>{status?.ai_model ?? 'The model'} drafts YAML from your requirements and/or a C header. The host compiler checks the draft and
              the model gets up to two attempts to fix compile errors. Nothing is saved until you save it.</span>
          </div>
          <div className="field">
            <label htmlFor="ai-req">Requirements</label>
            <textarea id="ai-req" className="textarea" rows={6} value={requirements} onChange={(e) => setRequirements(e.target.value)}
              placeholder="e.g. The steering service accepts STEER_CMD (angle in degrees, -35..35) and must reply within 2 ms. Senders must run at priority 20 or higher." />
          </div>
          <div className="field">
            <label htmlFor="ai-hdr">C header (optional)</label>
            <textarea id="ai-hdr" className="textarea" rows={8} value={header} onChange={(e) => setHeader(e.target.value)}
              placeholder={'#define STEER_CMD 0x3001\ntypedef struct __attribute__((packed)) {\n    uint16_t type;\n    uint16_t flags;\n    float angle_deg;\n} steer_cmd_t;'} />
          </div>
        </>
      ) : (
        <>
          <div className="row"><AiBadge model={draft.model} />
            {errors.length ? <span className="badge badge-fail">{errors.length} compile error{errors.length === 1 ? '' : 's'}</span>
              : <span className="badge badge-pass">compiles</span>}
          </div>
          {draft.notes.length > 0 && <ul className="ai-steps">{draft.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
          {draft.diagnostics.map((d, i) => (
            <div key={i} className={`callout ${d.level === 'error' ? 'callout-error' : 'callout-warn'}`}>
              {d.level === 'error' ? <CircleAlert size={14} /> : <AlertTriangle size={14} />}
              <span>{d.line ? `line ${d.line}: ` : ''}{d.message}</span>
            </div>
          ))}
          <CodeBlock text={draft.yaml} lang="yaml" maxHeight={380} />
        </>
      )}
      {error && <div className="callout callout-error" role="alert"><CircleAlert size={14} /><span>{error}</span></div>}
    </Dialog>
  );
}
