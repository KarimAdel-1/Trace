import { LOGO_WAVE } from './brand';
import {
  createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode,
} from 'react';
import { AlertTriangle, CheckCircle2, CircleAlert, EllipsisVertical, Inbox, Info as InfoIcon, X } from 'lucide-react';
import { GLOSSARY } from '../lib/words';

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="kbd">{children}</kbd>;
}

export function Spinner({ label = 'Loading' }: { label?: string }) {
  return <span className="spinner" role="status" aria-label={label} />;
}

export function SimBadge() {
  return (
    <span className="badge badge-sim" tabIndex={0} data-tip={GLOSSARY.simulated}>
      <span className="dot" aria-hidden /> Simulated
    </span>
  );
}

export function AiBadge({ model }: { model?: string | null }) {
  return (
    <span className="badge badge-ai" data-tip={model ? `Written by ${model}` : 'Written by an AI model'}>
      AI{model ? <span className="badge-sub">{model}</span> : null}
    </span>
  );
}

/** Shown wherever an AI feature is unavailable: what it would do and exactly how to switch it on. */
export function AiOffNotice({ feature }: { feature: string }) {
  return (
    <div className="ai-off">
      <div className="ai-off-head"><span className="badge badge-neutral">AI assist off</span>
        <span className="muted">{feature} needs an OpenAI model. It is optional: every verdict is computed without AI.</span>
      </div>
      <ol className="ai-off-steps">
        <li>Install the optional SDK: <code>pip install openai</code></li>
        <li>Add <code>OPENAI_API_KEY</code> to the project's <code>.env</code> file</li>
        <li>Restart <code>trace serve</code>, then check with <code>trace doctor</code></li>
      </ol>
    </div>
  );
}

export function VerdictPill({ passed, running, interrupted }: { passed: boolean | null; running?: boolean; interrupted?: boolean }) {
  if (running) {
    return <span className="verdict-pill running"><span className="dot" style={{ animation: 'pulse 1.4s infinite' }} /> Running</span>;
  }
  if (interrupted) {
    return (
      <span className="verdict-pill unknown" data-tip="The run never finished: trace serve stopped while it was executing">
        <AlertTriangle size={13} aria-hidden /> Interrupted
      </span>
    );
  }
  if (passed === null) return <span className="verdict-pill unknown"><span className="dot" /> No result</span>;
  return passed
    ? <span className="verdict-pill pass"><CheckCircle2 size={13} aria-hidden /> Passed</span>
    : <span className="verdict-pill fail"><CircleAlert size={13} aria-hidden /> Failed</span>;
}

const KIND_LABELS: Record<string, string> = {
  msg: 'Request', reply: 'Reply', pulse: 'Pulse', violation: 'Problem', fault: 'Fault', mark: 'Mark', stub_reply: 'Stand-in',
  component: 'Program', run_start: 'Start', run_end: 'End', trace: 'Trace', log: 'Log', other: 'Other',
};
export const kindLabel = (kind: string) => KIND_LABELS[kind] ?? kind;

export function KindTag({ kind }: { kind: string }) {
  return <span className={`kind-tag kind-${kind}`}>{kindLabel(kind)}</span>;
}

export function EmptyState({ icon, title, children, action }: {
  icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="empty-icon" aria-hidden>{icon ?? <Inbox size={18} />}</div>
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function ErrorState({ title = 'Something went wrong', message, onRetry }: {
  title?: string; message: string; onRetry?: () => void;
}) {
  return (
    <div className="empty error" role="alert">
      <div className="empty-icon" aria-hidden><AlertTriangle size={18} /></div>
      <h3>{title}</h3>
      <p>{message}</p>
      {onRetry && <button className="btn btn-sm" onClick={onRetry}>Retry</button>}
    </div>
  );
}

export function LoadingRows({ rows = 4 }: { rows?: number }) {
  return (
    <div style={{ padding: 14, display: 'grid', gap: 10 }} aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton" style={{ height: 14, width: `${88 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ page frame

export function PillTabs<T extends string>({ tabs, value, onChange, label }: {
  tabs: { key: T; label: ReactNode; icon?: ReactNode; count?: ReactNode; alert?: boolean; tip?: string }[];
  value: T; onChange: (key: T) => void; label: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onKey = (e: React.KeyboardEvent) => {
    const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
    if (!d) return;
    e.preventDefault();
    const i = (tabs.findIndex((t) => t.key === value) + d + tabs.length) % tabs.length;
    onChange(tabs[i].key);
    ref.current?.querySelectorAll('button')[i]?.focus();
  };
  return (
    <div className="pills" role="tablist" aria-label={label} ref={ref} onKeyDown={onKey}>
      {tabs.map((t) => (
        <button key={t.key} type="button" role="tab" aria-selected={t.key === value} tabIndex={t.key === value ? 0 : -1}
          onClick={() => onChange(t.key)} data-tip={t.tip}>
          {t.icon}{t.label}
          {t.count !== undefined && <span className={`pill-count${t.alert ? ' alert' : ''}`}>{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

export interface MenuItem { label: string; icon: ReactNode; hint?: string; href?: string; download?: string; disabled?: boolean; onSelect?: () => void }

/** Everything that is not the main action of a page: one quiet button, with words for each entry. */
export function Menu({ items, label = 'More actions' }: { items: MenuItem[]; label?: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const entries = () => [...(ref.current?.querySelectorAll<HTMLElement>('[role=menuitem]:not([aria-disabled=true])') ?? [])];
    entries()[0]?.focus();
    const onDown = (e: PointerEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); ref.current?.querySelector('button')?.focus(); }
      else if (e.key === 'Tab') setOpen(false);
      else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const all = entries();
        const i = all.indexOf(document.activeElement as HTMLElement) + (e.key === 'ArrowDown' ? 1 : -1);
        all[(i + all.length) % all.length]?.focus();
      }
    };
    window.addEventListener('pointerdown', onDown);
    window.addEventListener('keydown', onKey, true);
    return () => { window.removeEventListener('pointerdown', onDown); window.removeEventListener('keydown', onKey, true); };
  }, [open]);
  return (
    <div className="menu" ref={ref}>
      <button className="icon-btn round" aria-haspopup="menu" aria-expanded={open} aria-label={label} data-tip={open ? undefined : label}
        onClick={() => setOpen((o) => !o)}><EllipsisVertical size={18} /></button>
      {open && (
        <div className="menu-list" role="menu" aria-label={label}>
          {items.map((it) => {
            const body = <>{it.icon}<span><b>{it.label}</b>{it.hint && <small>{it.hint}</small>}</span></>;
            return it.href && !it.disabled
              ? <a key={it.label} role="menuitem" href={it.href} target={it.download ? undefined : '_blank'} rel="noreferrer" download={it.download} onClick={() => setOpen(false)}>{body}</a>
              : <button key={it.label} type="button" role="menuitem" tabIndex={-1} aria-disabled={it.disabled || undefined}
                onClick={() => { if (it.disabled) return; setOpen(false); it.onSelect?.(); }}>{body}</button>;
          })}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ tooltips

/** A small "i" that explains the word beside it. Works with mouse, keyboard and touch. */
export function Info({ tip }: { tip: string }) {
  return <button type="button" className="info" data-tip={tip} aria-label={tip} onClick={(e) => { e.preventDefault(); e.stopPropagation(); }}><InfoIcon size={14} aria-hidden /></button>;
}

/** One tooltip for the whole app: any element with `data-tip` gets it on hover and on keyboard focus. */
export function TipLayer() {
  const [tip, setTip] = useState<{ el: HTMLElement; text: string; key?: string } | null>(null);
  const [pos, setPos] = useState<{ left: number; top: number; below: boolean } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let timer = 0;
    let current: HTMLElement | null = null;
    const hide = () => { window.clearTimeout(timer); current = null; setTip(null); setPos(null); };
    const show = (el: HTMLElement, wait: number) => {
      if (el === current) return;
      hide();
      current = el;
      timer = window.setTimeout(() => {
        const text = el.dataset.tip;
        if (text && el.isConnected) setTip({ el, text, key: el.dataset.tipKey });
      }, wait);
    };
    const find = (t: EventTarget | null) => (t instanceof Element ? t.closest<HTMLElement>('[data-tip]') : null);
    const over = (e: PointerEvent) => {
      if (e.pointerType === 'touch') return;
      const el = find(e.target);
      if (el) show(el, 220); else if (current) hide();
    };
    const focus = (e: FocusEvent) => {
      const el = find(e.target);
      if (el && (el.classList.contains('info') || el.matches(':focus-visible'))) show(el, 0);
    };
    const down = (e: PointerEvent) => { if (!find(e.target)?.classList.contains('info')) hide(); };
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') hide(); };
    document.addEventListener('pointerover', over);
    document.addEventListener('focusin', focus);
    document.addEventListener('focusout', hide);
    document.addEventListener('pointerdown', down);
    document.addEventListener('keydown', key);
    document.addEventListener('scroll', hide, true);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('pointerover', over);
      document.removeEventListener('focusin', focus);
      document.removeEventListener('focusout', hide);
      document.removeEventListener('pointerdown', down);
      document.removeEventListener('keydown', key);
      document.removeEventListener('scroll', hide, true);
    };
  }, []);
  useLayoutEffect(() => {
    if (!tip || !box.current) return;
    const a = tip.el.getBoundingClientRect();
    const b = box.current.getBoundingClientRect();
    const beside = tip.el.closest('.rail') && window.innerWidth > 720;
    if (beside) {
      setPos({ left: a.right + 10, top: Math.max(8, a.top + a.height / 2 - b.height / 2), below: false });
      return;
    }
    const below = a.top - b.height - 10 < 4;
    const left = Math.min(Math.max(8, a.left + a.width / 2 - b.width / 2), window.innerWidth - b.width - 8);
    setPos({ left, top: below ? a.bottom + 8 : a.top - b.height - 8, below });
  }, [tip]);
  if (!tip) return null;
  return (
    <div ref={box} role="tooltip" className="tip" style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}>
      {tip.text}{tip.key && <Kbd>{tip.key}</Kbd>}
    </div>
  );
}

// ------------------------------------------------------------------ dialog

export function Dialog({ title, onClose, children, footer, wide, labelledBy, icon }: {
  title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; wide?: boolean;
  labelledBy?: string; icon?: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const id = labelledBy ?? 'dialog-title';
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    const el = ref.current;
    const first = el?.querySelector<HTMLElement>('textarea, input, select, button:not([data-close])');
    (first ?? el)?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      } else if (e.key === 'Tab' && el) {
        const items = [...el.querySelectorAll<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')]
          .filter((n) => !n.hasAttribute('disabled'));
        if (!items.length) return;
        const firstEl = items[0];
        const lastEl = items[items.length - 1];
        if (e.shiftKey && document.activeElement === firstEl) { e.preventDefault(); lastEl.focus(); }
        else if (!e.shiftKey && document.activeElement === lastEl) { e.preventDefault(); firstEl.focus(); }
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      prev?.focus?.();
    };
  }, [onClose]);
  return (
    <div className="backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`dialog${wide ? ' dialog-wide' : ''}`} role="dialog" aria-modal="true" aria-labelledby={id} ref={ref} tabIndex={-1}>
        <div className="dialog-head">
          {icon}
          <h2 id={id}>{title}</h2>
          <span className="grow" />
          <button className="icon-btn" onClick={onClose} aria-label="Close" data-tip="Close" data-tip-key="Esc" data-close><X size={16} /></button>
        </div>
        <div className="dialog-body">{children}</div>
        {footer && <div className="dialog-foot">{footer}</div>}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ toasts

interface Toast { id: number; kind: 'ok' | 'error' | 'info'; text: string }
const ToastCtx = createContext<(kind: Toast['kind'], text: string) => void>(() => undefined);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((kind: Toast['kind'], text: string) => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t.slice(-3), { id, kind, text }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === 'error' ? 7000 : 3500);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            {t.kind === 'error' ? <AlertTriangle size={15} /> : <CheckCircle2 size={15} />}
            <span>{t.text}</span>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

export function useToast() {
  return useContext(ToastCtx);
}

// ------------------------------------------------------------------ code view

/** Lightweight highlighter for KCT/KST/YAML: keywords, numbers, comments, ids. */
export function CodeBlock({ text, lang, maxHeight }: { text: string; lang: 'kct' | 'yaml'; maxHeight?: number }) {
  const lines = text.split('\n');
  return (
    <pre className="code" style={maxHeight ? { maxHeight } : undefined}>
      {lines.map((line, i) => (
        <span key={i}>{highlightLine(line, lang)}{i < lines.length - 1 ? '\n' : ''}</span>
      ))}
    </pre>
  );
}

const KCT_KW = new Set(['kct', 'kst', 'service', 'msg', 'rmsg', 'field', 'stub', 'pulse', 'state', 'trans', 'end', 'name',
  'duration_ms', 'trace', 'launch', 'fault', 'mark', 'send', 'expect']);
const KCT_ATTR = new Set(['type', 'size', 'reply', 'within_us', 'min_prio', 'eq', 'range', 'oneof', 'monotonic', 'code', 'period_us', 'jitter_us', 'initial']);

function highlightLine(line: string, lang: 'kct' | 'yaml'): ReactNode {
  const hash = line.indexOf('#');
  const body = hash >= 0 ? line.slice(0, hash) : line;
  const comment = hash >= 0 ? line.slice(hash) : '';
  const parts: ReactNode[] = [];
  if (lang === 'kct') {
    body.split(/(\s+)/).forEach((tok, i) => {
      if (/^\s+$/.test(tok) || !tok) parts.push(tok);
      else if (i === 0 && KCT_KW.has(tok)) parts.push(<span key={i} className="tok-kw">{tok}</span>);
      else if (KCT_ATTR.has(tok)) parts.push(<span key={i} className="dim">{tok}</span>);
      else if (/^-?(0x[0-9a-f]+|\d+(\.\d+)?(e-?\d+)?)$/i.test(tok) || /^[\d.,-]+$/.test(tok)) parts.push(<span key={i} className="tok-num">{tok}</span>);
      else if (/^[A-Z][A-Z0-9_]+$/.test(tok)) parts.push(<span key={i} className="tok-id">{tok}</span>);
      else parts.push(tok);
    });
  } else {
    const m = /^(\s*-?\s*)([\w.$]+)(:)(.*)$/.exec(body);
    if (m) {
      parts.push(m[1], <span key="k" className="tok-kw">{m[2]}</span>, m[3]);
      parts.push(...yamlValue(m[4]));
    } else parts.push(...yamlValue(body));
  }
  if (comment) parts.push(<span key="c" className="tok-cm">{comment}</span>);
  return parts;
}

function yamlValue(s: string): ReactNode[] {
  return s.split(/("[^"]*"|\b0x[0-9a-fA-F]+\b|\b\d+(?:\.\d+)?\b|\b[A-Z][A-Z0-9_]{2,}\b)/).map((tok, i) => {
    if (!tok) return null;
    if (tok.startsWith('"')) return <span key={i} className="tok-str">{tok}</span>;
    if (/^(0x[0-9a-f]+|\d)/i.test(tok)) return <span key={i} className="tok-num">{tok}</span>;
    if (/^[A-Z][A-Z0-9_]{2,}$/.test(tok)) return <span key={i} className="tok-id">{tok}</span>;
    return tok;
  });
}

/** The wave from the Trace logo. */
export function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="-12 -12 472 272" aria-hidden>
      <path d={LOGO_WAVE} fill="var(--accent)" stroke="var(--accent)" strokeWidth={10} strokeLinejoin="round" />
    </svg>
  );
}
