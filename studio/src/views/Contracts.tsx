/* Contract registry and editor.
 *
 * The side list has every contract in the workspace. A contract opens on what it means: the byte
 * layout of every message and reply, then the legal order of messages. Edit is a YAML editor that
 * compiles on the host as you type (the host compiler is the single source of diagnostics), with
 * the messages beside it. Compiled is the KCT the agent receives.
 * AI drafting (optional) produces a starting point that still has to compile and be saved by a
 * person. */
import {
  forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type KeyboardEvent,
} from 'react';
import {
  AlertTriangle, ArrowDownToLine, CheckCircle2, CircleAlert, FileText, Pencil, RotateCcw, Save, Sparkles, Zap,
} from 'lucide-react';
import { errorMessage, getApi } from '../api';
import { useApi, useDebounced, useHotkeys } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { href, navigate } from '../lib/router';
import { fmtUs, plural } from '../lib/format';
import { GLOSSARY } from '../lib/words';
import { tokenizeYamlLine } from '../lib/yamlHighlight';
import { AiBadge, AiOffNotice, CodeBlock, Dialog, EmptyState, ErrorState, LoadingRows, Menu, useToast } from '../components/ui';
import { Fact, HeadCard, PageTitle, SideTree, type SubPage } from '../components/kit';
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

  const startNew = () => { setNewDraft(NEW_TEMPLATE); navigate({ name: 'contracts' }, true); };
  return (
    <div className="page page-fill">
      <SideTree query={query} onQuery={setQuery} placeholder="Search..." empty={list.data ? 'No contracts yet.' : 'Loading…'}
        groups={[{ title: 'Contracts', nodes: [
          ...(newDraft !== null ? [{ key: '__new', label: 'New contract', tone: 'amber' as const, current: true, href: '#/contracts', tip: 'Not saved yet' }] : []),
          ...filtered.map((c) => {
            const errors = c.diagnostics.filter((d) => d.level === 'error').length;
            return {
              key: c.id, label: c.id, tone: errors ? 'red' as const : c.diagnostics.length ? 'amber' as const : 'green' as const,
              current: c.id === id && newDraft === null, href: href({ name: 'contracts', id: c.id }),
              tip: errors ? plural(errors, 'error') : c.diagnostics.length ? plural(c.diagnostics.length, 'warning') : plural(c.messages, 'message'),
            };
          }),
        ] }]}
        action={{ label: 'New contract', onClick: startNew }} />
      {newDraft !== null ? (
        <ContractWork key="__new" initialYaml={newDraft} onDraft={() => setAiOpen(true)} onSaved={(savedId) => { list.reload(); navigate({ name: 'contracts', id: savedId }); }} />
      ) : id ? (
        <ContractLoader key={id} id={id} onDraft={() => setAiOpen(true)} onSaved={() => list.reload()} />
      ) : (
        <>
          <PageTitle title="Contracts" />
          <section className="card">
            {list.status === 'error' && !list.data ? <ErrorState message={list.error!} onRetry={list.reload} />
              : !list.data ? <LoadingRows rows={6} />
                : (
                  <EmptyState icon={<FileText size={18} />} title="No contracts yet"
                    action={<div className="row"><button className="btn btn-primary" onClick={startNew}>New contract</button><button className="btn" onClick={() => setAiOpen(true)}><Sparkles size={15} /> Draft with AI</button></div>}>
                    {GLOSSARY.contract}
                  </EmptyState>
                )}
          </section>
        </>
      )}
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

function ContractLoader({ id, onSaved, onDraft }: { id: string; onSaved: () => void; onDraft: () => void }) {
  const detail = useApi((api) => api.contract(id), [id]);
  if (detail.status === 'error' && !detail.data) {
    return <section className="card"><ErrorState title={`Contract ${id} could not be loaded`} message={detail.error!} onRetry={detail.reload} /></section>;
  }
  if (!detail.data) return <><PageTitle title={id} /><section className="card"><LoadingRows rows={10} /></section></>;
  return <ContractWork id={id} onDraft={onDraft} initialYaml={detail.data.yaml}
    initialResult={{ ok: !detail.data.diagnostics.some((d) => d.level === 'error'), kct: detail.data.kct, model: detail.data.model, diagnostics: detail.data.diagnostics }}
    onSaved={() => { detail.reload(); onSaved(); }} />;
}

// ------------------------------------------------------------------ editor + views

type Tab = 'messages' | 'order' | 'edit' | 'compiled';

function ContractWork({ id, initialYaml, initialResult, onSaved, onDraft }: {
  id?: string;
  onDraft: () => void;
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
  const [tab, setTab] = useState<Tab>(id ? 'messages' : 'edit');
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

  const nav: SubPage[] = [
    { key: 'messages', label: 'Messages', tip: 'What each message and reply contains' },
    { key: 'order', label: 'Order', tip: 'In which order messages may arrive' },
    { key: 'edit', label: 'Edit', tip: 'Change the contract file' },
    { key: 'compiled', label: 'Compiled', tip: GLOSSARY.kct },
  ];
  const deadline = model?.messages.map((m) => m.reply_within_us).filter((u): u is number => typeof u === 'number').sort((x, y) => x - y)[0];
  const nothing = <section className="card"><EmptyState icon={<CircleAlert size={18} />} title="Nothing to show yet" action={<button className="btn" onClick={() => setTab('edit')}>Open the file</button>}>Fix the errors in the file first.</EmptyState></section>;

  return (
    <>
      <PageTitle title={id ?? model?.id ?? 'New contract'} nav={nav} value={tab} onNav={(t) => setTab(t as Tab)} />
      <HeadCard title={model?.service ?? 'Contract'}
        icon={errors.length ? <span className="verdict bad"><CircleAlert size={15} /> {plural(errors.length, 'error')}</span>
          : warnings.length ? <span className="verdict warn"><AlertTriangle size={15} /> {plural(warnings.length, 'warning')}</span>
            : <span className="verdict good"><CheckCircle2 size={15} /> Valid</span>}
        tools={<Menu items={[
          { label: 'Draft another with AI', hint: 'From a description or a C header', icon: <Sparkles size={17} />, onSelect: onDraft },
          { label: 'Undo all changes', hint: 'Back to the saved file', icon: <RotateCcw size={17} />, disabled: !dirty, onSelect: () => setText(saved) },
        ]} />}
        facts={model && <>
          <Fact icon={<FileText size={16} />}>{plural(model.messages.length, 'message')}</Fact>
          {deadline !== undefined && <Fact icon={<ArrowDownToLine size={16} />} tip={GLOSSARY.deadline}>shortest deadline {fmtUs(deadline)}</Fact>}
          {model.pulses.length > 0 && <Fact icon={<Zap size={16} />} tip="A QNX pulse is a tiny message that expects no reply, often used as a timer tick.">{plural(model.pulses.length, 'pulse')}</Fact>}
        </>}
        actions={tab === 'edit' || dirty ? (
          <button className="btn btn-primary" onClick={save} disabled={!targetId || saving || (!dirty && id !== undefined)}
            data-tip={targetId ? 'Save' : 'The file needs a valid contract name first'} data-tip-key={targetId ? 'Ctrl S' : undefined}>
            {saving ? <span className="spinner" /> : <Save size={15} />} Save</button>
        ) : <button className="btn btn-primary" onClick={() => setTab('edit')}><Pencil size={14} /> Edit</button>}>
        {model?.description || GLOSSARY.contract}
      </HeadCard>

      {tab === 'edit' ? (
        <div className="contract-work">
          <section className="card editor-panel" aria-label="Contract file">
            <Editor ref={editorRef} text={text} onChange={setText} diagnostics={diagnostics} />
            {diagnostics.length > 0 && (
              <div className="diag-list" role="list" aria-label="Problems in the file">
                {diagnostics.map((d, i) => (
                  <button key={i} role="listitem" className={`diag ${d.level}`} onClick={() => d.line && editorRef.current?.gotoLine(d.line)}>
                    {d.level === 'error' ? <CircleAlert size={15} /> : <AlertTriangle size={15} />}
                    <span className="ln">{d.line ? `Line ${d.line}` : '—'}</span>
                    <span>{d.message}</span>
                  </button>
                ))}
              </div>
            )}
            <div className="editor-status">
              {compiling ? <span className="row"><span className="spinner" /> Checking…</span>
                : compileError ? <span className="bad"><CircleAlert size={14} /> {compileError}</span>
                  : errors.length ? <span className="bad"><CircleAlert size={14} /> {plural(errors.length, 'error')}</span>
                    : <span className="ok"><CheckCircle2 size={14} /> No errors</span>}
              <span className="grow" />
              <span>{dirty ? 'Not saved' : 'Saved'}</span>
            </div>
          </section>
          <div className="edit-preview">{model ? <MessageCards model={model} /> : nothing}</div>
        </div>
      ) : !model ? nothing
        : tab === 'messages' ? <div className="layouts"><MessageCards model={model} /></div>
          : tab === 'order' ? <section className="card pad stack"><ProtocolTab model={model} /></section>
            : <section className="card pad">{result?.kct ? <CodeBlock text={result.kct} lang="kct" /> : <p className="muted">The compiled form appears once the file has no errors.</p>}</section>}
    </>
  );
}

function MessageCards({ model }: { model: ContractModel }) {
  return (
    <>
      {model.messages.map((m) => <ByteLayout key={m.id} spec={m} kind="msg" />)}
      {model.replies.map((r) => <ByteLayout key={r.id} spec={r} kind="reply" />)}
      {model.pulses.length > 0 && (
        <div className="card layout-card">
          <div className="layout-head"><h3>Pulses</h3></div>
          <table className="table">
            <thead><tr><th>Name</th><th className="num">Code</th><th className="num">Every</th><th className="num">Tolerance</th></tr></thead>
            <tbody>
              {model.pulses.map((p) => (
                <tr key={p.id}>
                  <td className="strong">{p.id}</td>
                  <td className="num">{p.code}</td>
                  <td className="num">{p.period_us ? fmtUs(p.period_us) : '—'}</td>
                  <td className="num">{p.jitter_us ? `± ${fmtUs(p.jitter_us)}` : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function ProtocolTab({ model }: { model: ContractModel }) {
  if (!model.protocol) {
    return (
      <EmptyState title="Any order is allowed">
        Add a protocol section to the file, and Trace will report messages that arrive out of order.
      </EmptyState>
    );
  }
  return (
    <>
      <div className="sm-wrap"><StateMachine protocol={model.protocol} messages={model.messages.map((m) => m.id)} /></div>
      <table className="table">
        <thead><tr><th>From state</th><th>When this message arrives</th><th>To state</th></tr></thead>
        <tbody>
          {model.protocol.transitions.map((t, i) => (
            <tr key={i}><td>{t.from}</td><td className="strong">{t.on}</td><td>{t.to}</td></tr>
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
