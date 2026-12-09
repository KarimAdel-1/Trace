/* Verdict banner and expectation list, shared by the live console (after a run ends) and the run
 * detail view. The verdict is computed by the host (PROTOCOL.md section 7); this only renders it. */
import type { ReactNode } from 'react';
import { CheckCircle2, CircleAlert, ListChecks } from 'lucide-react';
import type { ExpectationResult, Verdict } from '../types';
import { SimBadge } from '../components/ui';

export function VerdictBanner({ verdict, title, subtitle, simulated, actions, running }: {
  verdict: Verdict | null;
  title: ReactNode;
  subtitle?: ReactNode;
  simulated: boolean;
  actions?: ReactNode;
  running?: boolean;
}) {
  const state = running ? 'running' : verdict === null ? 'none' : verdict.passed ? 'pass' : 'fail';
  const word = state === 'running' ? 'RUNNING' : state === 'none' ? 'NO VERDICT' : state === 'pass' ? 'PASS' : 'FAIL';
  return (
    <div className={`verdict-banner ${state === 'pass' ? 'pass' : state === 'fail' ? 'fail' : ''}`} role="status"
      aria-label={`Verdict ${word}`}>
      <div className="row" style={{ gap: 10 }}>
        {state === 'pass' ? <CheckCircle2 size={22} color="var(--pass)" aria-hidden />
          : state === 'fail' ? <CircleAlert size={22} color="var(--fail)" aria-hidden />
          : state === 'running' ? <span className="spinner" aria-hidden /> : null}
        <span className="verdict-word" style={state === 'running' ? { color: 'var(--accent)' } : state === 'none' ? { color: 'var(--text-3)' } : undefined}>{word}</span>
      </div>
      <div className="verdict-meta">
        <div className="t row" style={{ gap: 8 }}>{title}{simulated && <SimBadge />}</div>
        {subtitle && <div className="s">{subtitle}</div>}
      </div>
      {actions && <div className="verdict-actions">{actions}</div>}
    </div>
  );
}

export function ExpectationList({ expectations, onSelectEvidence }: {
  expectations: ExpectationResult[];
  onSelectEvidence: (seq: number) => void;
}) {
  if (!expectations.length) {
    return (
      <div className="expect pass">
        <ListChecks size={16} color="var(--text-3)" aria-hidden />
        <div>
          <div className="x-text">No expect lines</div>
          <div className="x-detail">The run passes iff it has zero error-severity violations (PROTOCOL.md section 7).</div>
        </div>
        <span />
      </div>
    );
  }
  return (
    <div className="expectations">
      {expectations.map((e, i) => (
        <div key={i} className={`expect ${e.passed ? 'pass' : 'fail'}`}>
          {e.passed ? <CheckCircle2 size={16} aria-label="held" /> : <CircleAlert size={16} aria-label="failed" />}
          <div style={{ minWidth: 0 }}>
            <div className="x-text">{e.text}</div>
            {e.detail && <div className="x-detail">{e.detail}</div>}
          </div>
          <div className="x-ev">
            {(e.evidence ?? []).slice(0, 8).map((s) => (
              <button key={s} className="seq-link" onClick={() => onSelectEvidence(s)} title={`Show event #${s}`}>#{s}</button>
            ))}
            {(e.evidence ?? []).length > 8 && <span className="muted mono" style={{ fontSize: 11 }}>+{e.evidence.length - 8}</span>}
          </div>
        </div>
      ))}
    </div>
  );
}
