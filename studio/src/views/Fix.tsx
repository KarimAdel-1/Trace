/* Fix: an AI model proposes a change of priorities and predicts the result, Trace runs it, and the
 * contracts decide. The page keeps the two voices apart: what the model said, and what was measured. */
import { useEffect, useMemo, useState } from 'react';
import { ArrowRight, Check, FlaskConical, Minus, Save, Sparkles, Square, TriangleAlert, X } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import type { Fix, FixExperiment, FixTrial } from '../types';
import { useApp } from '../lib/appContext';
import { defaultTarget } from '../lib/actions';
import { fmtRelative, fmtUs, plural } from '../lib/format';
import { useApi, useInterval } from '../lib/hooks';
import { href, navigate } from '../lib/router';
import { AiBadge, AiOffNotice, EmptyState, ErrorState, LoadingRows, SimBadge, Spinner, useToast } from '../components/ui';

const OUTCOME: Record<string, string> = {
  fixed: 'fixed', nothing_to_fix: 'nothing to fix', no_priority_fix: 'priorities cannot fix it', not_found: 'not fixed',
};

export function FixPage({ id, initialScenario }: { id?: string; initialScenario?: string }) {
  const { status } = useApp();
  const list = useApi((api) => api.fixes(), [id]);
  const shown = id ?? (initialScenario ? undefined : list.data?.[0]?.id);
  return (
    <div className="page tune-page fix-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Fix with AI</h1>
          <p className="page-sub">The AI proposes a change and predicts the result. Trace runs it, and the contracts decide.</p>
        </div>
      </div>
      {status && (status.ai_enabled ? <FixForm initialScenario={initialScenario} />
        : !status.recorded && <section className="panel panel-body"><AiOffNotice feature="Proposing a fix" /></section>)}
      {shown ? <FixResult key={shown} id={shown} onSettled={list.reload} />
        : list.status === 'error' ? <section className="panel"><ErrorState message={list.error} onRetry={list.reload} /></section>
          : !list.data ? <section className="panel"><LoadingRows rows={5} /></section>
            : (
              <section className="panel">
                <EmptyState icon={<Sparkles size={18} />} title="No experiments yet">
                  Pick a scenario that fails and start. The AI can change only the priorities of your own components: never a contract, and never the load.
                </EmptyState>
              </section>
            )}
      {(list.data?.length ?? 0) > 1 && (
        <section className="panel" aria-label="Earlier fixes">
          <div className="panel-head"><h2 className="panel-title">Earlier fixes</h2></div>
          <div className="tune-history fix-history">
            {list.data!.map((f) => (
              <a key={f.id} href={href({ name: 'fix', id: f.id })} aria-current={f.id === shown ? 'true' : undefined}>
                <b className="mono ellipsis">{f.scenario}</b>
                <span>{f.outcome ? OUTCOME[f.outcome] : f.state}</span>
                <span className="muted">{plural(f.experiments, 'experiment')}</span>
                <span className="muted">{f.simulated ? 'simulator' : f.target}</span>
                <span className="muted">{fmtRelative(Date.parse(f.started_at))}</span>
              </a>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

function FixForm({ initialScenario }: { initialScenario?: string }) {
  const { status } = useApp();
  const toast = useToast();
  const scenarios = useApi((api) => api.scenarios(), []);
  const [scenario, setScenario] = useState(initialScenario ?? '');
  const [target, setTarget] = useState('');
  const [starting, setStarting] = useState(false);
  const usable = useMemo(() => (scenarios.data ?? []).filter((s) => s.ok !== false), [scenarios.data]);
  useEffect(() => {
    if (!scenario && usable.length) setScenario((usable.find((s) => s.name.startsWith('priority_inversion')) ?? usable[0]).name);
  }, [scenario, usable]);
  useEffect(() => { if (!target && status) setTarget(defaultTarget(status)); }, [status, target]);

  const start = async () => {
    setStarting(true);
    try {
      const { fix_id } = await (await getApi()).startFix({ scenario, target: target || 'sim' });
      navigate({ name: 'fix', id: fix_id });
    } catch (e) { toast('error', `Could not start: ${errorMessage(e)}`); }
    setStarting(false);
  };
  return (
    <form className="panel tune-form fix-form" onSubmit={(e) => { e.preventDefault(); void start(); }}>
      <div className="field">
        <label htmlFor="fx-sc">Scenario</label>
        <select id="fx-sc" className="select mono" value={scenario} onChange={(e) => setScenario(e.target.value)}>
          {usable.map((s) => <option key={s.name}>{s.name}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="fx-ta">Target</label>
        <select id="fx-ta" className="select mono" value={target} onChange={(e) => setTarget(e.target.value)}>
          {(status?.targets ?? []).map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
        </select>
      </div>
      <button className="btn btn-ai" type="submit" disabled={starting || !scenario}>
        {starting ? <Spinner label="Starting" /> : <Sparkles size={14} />} Find and test a fix
      </button>
    </form>
  );
}

function FixResult({ id, onSettled }: { id: string; onSettled: () => void }) {
  const toast = useToast();
  const q = useApi((api) => api.fix(id), [id]);
  const fix = q.data;
  const running = fix?.state === 'running';
  useInterval(q.reload, running ? 800 : null);
  const [wasRunning, setWasRunning] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  useEffect(() => {
    if (running) setWasRunning(true);
    else if (wasRunning && fix) { setWasRunning(false); onSettled(); }
  }, [running, wasRunning, fix, onSettled]);
  if (!fix) {
    return <section className="panel">{q.status === 'error' ? <ErrorState message={q.error} onRetry={q.reload} /> : <LoadingRows rows={8} />}</section>;
  }
  const stop = async () => {
    try { await (await getApi()).stopFix(id); } catch (e) { toast('error', errorMessage(e)); }
    q.reload();
  };
  const save = async () => {
    try {
      const r = await (await getApi()).saveFix(id);
      setSaved(r.name);
      toast('ok', `Saved ${r.path}`);
    } catch (e) { toast('error', errorMessage(e)); }
  };
  const tone = fix.outcome === 'fixed' || fix.outcome === 'nothing_to_fix' ? 'found'
    : fix.outcome === 'not_found' || fix.state === 'failed' ? 'none' : '';
  const steps = [...fix.experiments, ...(fix.pending ? [fix.pending] : [])];
  return (
    <>
      <section className={`panel tune-hero ${tone}`} aria-live="polite">
        <Answer fix={fix} />
        <div className="tune-actions">
          {fix.simulated && <SimBadge />}
          {running && <button className="btn btn-danger" onClick={() => void stop()}><Square size={13} /> Stop</button>}
          {fix.outcome === 'fixed' && (saved
            ? <a className="btn" href={href({ name: 'scenarios', name2: saved })}><FlaskConical size={14} /> Open the regression test</a>
            : <button className="btn" onClick={() => void save()}><Save size={14} /> Keep as a regression test</button>)}
        </div>
      </section>
      {fix.error && <div className="callout callout-error" role="alert"><TriangleAlert size={14} /><span>{fix.error}</span></div>}

      <ol className="fix-steps">
        <li>
          <StepMark trials={fix.baseline} busy={fix.phase === 'baseline'} />
          <section className="panel fix-step" aria-label="The system as it is">
            <div className="fix-title"><h2>The system as it is</h2><Priorities fix={fix} /></div>
            <Measured fix={fix} trials={fix.baseline} />
          </section>
        </li>
        {steps.map((x, i) => (
          <li key={i}>
            <StepMark trials={x.trials} busy={x.status === 'running'} />
            <section className="panel fix-step" aria-label={`Experiment ${i + 1}`}>
              <div className="fix-title">
                <h2>Experiment {i + 1}</h2>
                {Object.entries(x.changes).map(([c, p]) => (
                  <span key={c} className="fix-change mono">{c} {fix.original[c] ?? 'not set'} <ArrowRight size={13} aria-label="to" /> <b>{p}</b></span>
                ))}
              </div>
              <div className="fix-said">
                <AiBadge model={fix.model} />
                <p>{x.diagnosis}</p>
                <p>{x.reason}</p>
              </div>
              <Predictions x={x} />
              <Measured fix={fix} trials={x.trials} />
            </section>
          </li>
        ))}
        {fix.phase === 'thinking' && running && (
          <li>
            <span className="fix-mark busy"><Spinner label="Thinking" /></span>
            <section className="panel fix-step"><div className="fix-said"><AiBadge model={fix.model} /><p>Reading the measurements and choosing the next experiment…</p></div></section>
          </li>
        )}
        {fix.outcome === 'no_priority_fix' && fix.answer && (
          <li>
            <span className="fix-mark stop"><Minus size={14} /></span>
            <section className="panel fix-step" aria-label="Conclusion">
              <div className="fix-title"><h2>No experiment worth running</h2></div>
              <div className="fix-said">
                <AiBadge model={fix.model} />
                <p>{fix.answer.diagnosis}</p>
                <p>{fix.answer.reason}</p>
                {fix.answer.advice && <p><b>Look at this instead.</b> {fix.answer.advice}</p>}
              </div>
            </section>
          </li>
        )}
      </ol>
    </>
  );
}

const failed = (trials: FixTrial[]) => trials.some((t) => t.violations.length > 0);

function StepMark({ trials, busy }: { trials: FixTrial[]; busy: boolean }) {
  if (busy) return <span className="fix-mark busy"><Spinner label="Running" /></span>;
  if (!trials.length) return <span className="fix-mark"><Minus size={14} /></span>;
  return failed(trials) ? <span className="fix-mark bad"><X size={15} aria-label="Broke a contract" /></span>
    : <span className="fix-mark good"><Check size={15} aria-label="Met every contract" /></span>;
}

function Priorities({ fix }: { fix: Fix }) {
  return <>{Object.entries(fix.original).map(([c, p]) => <span key={c} className="fix-change mono">{c} <b>{p ?? 'not set'}</b></span>)}</>;
}

function Predictions({ x }: { x: FixExperiment }) {
  if (!x.predictions.length) return null;
  const word = (v: boolean | null) => (v === null ? '—' : v ? 'in time' : 'late');
  return (
    <div className="fix-scroll">
      <table className="table fix-pred">
        <thead><tr><th>Reply to</th><th>AI predicted</th><th>Trace measured</th><th>Prediction</th></tr></thead>
        <tbody>
          {x.predictions.map((p) => {
            const known = p.measured !== null && p.predicted !== null;
            return (
              <tr key={p.message}>
                <td className="mono">{p.message}</td><td>{word(p.predicted)}</td><td>{word(p.measured)}</td>
                <td>{!known ? <span className="muted">—</span> : p.predicted === p.measured ? 'right' : <b className="fix-wrong">wrong</b>}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Measured({ fix, trials }: { fix: Fix; trials: FixTrial[] }) {
  if (!trials.length) return null;
  const shown = trials.find((t) => t.violations.length) ?? trials[trials.length - 1];
  const messages = Object.entries(shown.latency).sort(([, a], [, b]) => b.worst_us / b.deadline_us - a.worst_us / a.deadline_us);
  return (
    <div className="fix-measured">
      <div className="fix-source">
        <span className="badge badge-neutral">Measured{fix.simulated ? ' in the simulator' : ' on QNX'}</span>
        {trials.map((t, i) => (
          <a key={t.run_id} className={`fix-run ${t.violations.length ? 'bad' : 'good'}`} title={t.run_id} href={href({ name: 'runDetail', runId: t.run_id })}>
            {t.violations.length ? <X size={12} aria-hidden /> : <Check size={12} aria-hidden />} Run {i + 1}
          </a>
        ))}
      </div>
      <div className="fix-bars">
        {messages.map(([m, l]) => {
          const pct = (l.worst_us / l.deadline_us) * 100;
          return (
            <div key={m} className="fix-bar">
              <span className="mono ellipsis">{m}</span>
              <span className="track" aria-hidden><i className={pct > 100 ? 'bad' : ''} style={{ width: `${Math.max(1, Math.min(100, pct / 2.5))}%` }} /><u /></span>
              <span><b>{fmtUs(l.worst_us)}</b> <span className="muted">of {fmtUs(l.deadline_us)}{l.late ? `, ${l.late} of ${l.n} late` : ''}</span></span>
            </div>
          );
        })}
      </div>
      {shown.causes.slice(0, 2).map((c) => <p key={c.example_seq} className="fix-cause"><b>{c.count} late:</b> {c.sentence}</p>)}
    </div>
  );
}

function Answer({ fix }: { fix: Fix }) {
  const n = fix.experiments.length;
  const last = fix.experiments[n - 1];
  if (fix.state === 'running') {
    const text = fix.phase === 'baseline' ? 'Measuring the system as it is'
      : fix.phase === 'thinking' ? 'Choosing the next experiment' : `Testing experiment ${n + 1}`;
    return <div className="tune-answer"><div className="big"><Spinner label="Working" /> {text}</div><p>{plural(fix.runs_done, 'run')} done.</p></div>;
  }
  if (fix.outcome === 'fixed' && fix.answer?.changes) {
    const wrong = n - 1;
    return (
      <div className="tune-answer">
        <div className="big">{Object.entries(fix.answer.changes).map(([c, p], i) => <span key={c}>{i ? 'and ' : 'Run '}{c} at priority <em>{p}</em></span>)}</div>
        <p>Every contract held in all {last.trials.length} confirmation runs.
          {wrong > 0 ? ` The AI's first ${wrong === 1 ? 'idea' : `${wrong} ideas`} failed on the target, and it used those results to find this one.` : ' The first experiment worked.'}</p>
      </div>
    );
  }
  const [big, small] = fix.outcome === 'nothing_to_fix' ? ['Nothing to fix', `Every contract held in ${plural(fix.baseline.length, 'run')}.`]
    : fix.outcome === 'no_priority_fix' ? ['Priorities cannot fix this', 'This is the AI\'s conclusion from the measurements below. It was not tested.']
      : fix.outcome === 'not_found' ? ['No fix found', `${plural(n, 'experiment')} tested, and each broke a contract. Use Tune to map the whole range.`]
        : fix.state === 'failed' ? ['The fix could not run', ''] : ['Stopped', `${plural(fix.runs_done, 'run')} done.`];
  return <div className="tune-answer"><div className="big">{big}</div>{small && <p>{small}</p>}</div>;
}
