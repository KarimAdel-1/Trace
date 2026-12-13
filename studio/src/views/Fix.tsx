/* Fix: an AI model proposes a change of priorities and predicts the result, Trace runs it, and the
 * contracts decide. The page keeps the two voices apart: what the model said, and what was measured. */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { ArrowRight, Check, CircleAlert, CircleCheck, Flag, FlaskConical, Minus, Repeat, Save, Sparkles, Square, Timer, TriangleAlert, X } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import type { Fix, FixExperiment, FixTrial } from '../types';
import { useApp } from '../lib/appContext';
import { fmtRelative, fmtUs, plural } from '../lib/format';
import { useApi, useInterval } from '../lib/hooks';
import { href, navigate } from '../lib/router';
import { AiBadge, AiOffNotice, ErrorState, Info, LoadingRows, SimBadge, Spinner, useToast } from '../components/ui';
import { Column, Fact, HeadCard, PageTitle, SideTree, Tag, type Tone } from '../components/kit';
import { TargetPicker } from './Run';

const OUTCOME: Record<string, string> = {
  fixed: 'Fixed', nothing_to_fix: 'Nothing to fix', no_priority_fix: 'Priorities cannot fix it', not_found: 'Not fixed',
};

function toneOf(f: { outcome: string | null; state: string }): Tone {
  if (f.state === 'running') return 'blue';
  if (f.outcome === 'fixed' || f.outcome === 'nothing_to_fix') return 'green';
  return f.outcome === 'no_priority_fix' ? 'amber' : 'red';
}

export function FixPage({ id, initialScenario, fresh }: { id?: string; initialScenario?: string; fresh?: boolean }) {
  const list = useApi((api) => api.fixes(), [id]);
  const [query, setQuery] = useState('');
  const setup = !id && (fresh || initialScenario !== undefined || list.data?.length === 0);
  const shown = id ?? (setup ? undefined : list.data?.[0]?.id);
  const q = query.trim().toLowerCase();
  return (
    <div className="page">
      <SideTree query={query} onQuery={setQuery} placeholder="Search..." empty={list.data ? 'No fixes yet.' : 'Loading…'}
        groups={[{ title: 'Fixes', nodes: (list.data ?? []).filter((f) => !q || f.scenario.toLowerCase().includes(q)).map((f) => ({
          key: f.id, label: f.scenario, tone: toneOf(f), current: f.id === shown, href: href({ name: 'fix', id: f.id }),
          tip: `${f.outcome ? OUTCOME[f.outcome] : f.state}, ${plural(f.experiments, 'experiment')}, ${fmtRelative(Date.parse(f.started_at))}`,
        })) }]}
        action={{ label: 'New fix', href: '#/fix?new' }} />
      {shown ? <FixResult key={shown} id={shown} onSettled={list.reload} />
        : setup ? <FixSetup initialScenario={initialScenario} /> : (
          <>
            <PageTitle title="Fix with AI" />
            <section className="card">{list.status === 'error' ? <ErrorState message={list.error} onRetry={list.reload} /> : <LoadingRows rows={6} />}</section>
          </>
        )}
    </div>
  );
}

// ------------------------------------------------------------------ start

const HOW: [string, string, ReactNode][] = [
  ['Measure', 'Trace runs the test as it is and records what breaks.', <Timer size={18} />],
  ['Propose', 'The AI reads the measurements, suggests new priorities and predicts the result.', <Sparkles size={18} />],
  ['Test', 'Trace runs the idea. The contracts decide, and a failed idea goes back to the AI.', <FlaskConical size={18} />],
];

function FixSetup({ initialScenario }: { initialScenario?: string }) {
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

  const start = async () => {
    setStarting(true);
    try {
      const { fix_id } = await (await getApi()).startFix({ scenario, target: target || 'sim' });
      navigate({ name: 'fix', id: fix_id });
    } catch (e) { toast('error', `Could not start: ${errorMessage(e)}`); }
    setStarting(false);
  };
  return (
    <>
      <PageTitle title="New fix" />
      <HeadCard title="Let the AI look for a fix"
        facts={<>
          <label className="pick"><span>Test <Info tip="The failing test that the AI should repair" /></span>
            <select className="select" value={scenario} onChange={(e) => setScenario(e.target.value)}>{usable.map((s) => <option key={s.name}>{s.name}</option>)}</select>
          </label>
          <TargetPicker value={target} onChange={setTarget} />
        </>}
        actions={<button className="btn btn-primary" onClick={() => void start()} disabled={starting || !scenario || status?.ai_enabled === false}>
          {starting ? <Spinner label="Starting" /> : <Sparkles size={15} />} Find and test a fix</button>}>
        The AI may change only the priorities of your own programs. It can never change a contract or the load.
      </HeadCard>
      {status && !status.ai_enabled && <section className="card pad"><AiOffNotice feature="Proposing a fix" /></section>}
      <div className="board board-3">
        {HOW.map(([title, text, icon], i) => (
          <Column key={title} title={title} count={i + 1}><div className="card run-tile how"><span className="tile-icon">{icon}</span><p>{text}</p></div></Column>
        ))}
      </div>
    </>
  );
}

// ------------------------------------------------------------------ result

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
    return (
      <>
        <PageTitle title="Fix with AI" />
        <section className="card">{q.status === 'error' ? <ErrorState message={q.error} onRetry={q.reload} /> : <LoadingRows rows={8} />}</section>
      </>
    );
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
  const steps = [...fix.experiments, ...(fix.pending ? [fix.pending] : [])];
  const [title, text] = answer(fix);
  const tone = toneOf(fix);
  const mood = tone === 'green' ? 'good' : tone === 'red' ? 'bad' : 'warn';
  const thinking = running && fix.phase === 'thinking';
  const gaveUp = fix.outcome === 'no_priority_fix' && fix.answer;

  return (
    <>
      <PageTitle title={fix.scenario} />
      <HeadCard title={title} tone={mood === 'warn' ? undefined : mood}
        icon={running ? <Spinner label="Working" /> : fix.outcome
          ? <span className={`verdict ${mood}`}>{mood === 'good' ? <CircleCheck size={15} /> : <CircleAlert size={15} />} {gaveUp ? 'AI conclusion' : OUTCOME[fix.outcome]}</span> : undefined}
        tools={fix.simulated ? <SimBadge /> : undefined} people={Object.keys(fix.original)}
        facts={<>
          <Fact icon={<Repeat size={16} />}>{plural(fix.runs_done, 'run')} {fix.simulated ? 'in the simulator' : 'on QNX'}</Fact>
          <Fact icon={<Sparkles size={16} />} tip={fix.model ? `The ideas come from ${fix.model}` : undefined}>{plural(fix.experiments.length, 'idea')} tested</Fact>
          <Fact icon={<Flag size={15} className="flag" fill="currentColor" />}>{fmtRelative(Date.parse(fix.started_at))}</Fact>
        </>}
        actions={running ? <button className="btn btn-stop" onClick={() => void stop()}><Square size={13} fill="currentColor" /> Stop</button>
          : fix.outcome === 'fixed' ? (saved
            ? <a className="btn btn-primary" href={href({ name: 'scenarios', name2: saved })}><FlaskConical size={15} /> Open the test</a>
            : <button className="btn btn-primary" onClick={() => void save()} data-tip="Saves a test that fails if this problem comes back"><Save size={15} /> Keep as a test</button>)
            : fix.outcome === 'not_found' ? <a className="btn btn-primary" href={href({ name: 'tune', scenario: fix.scenario })}>Map all priorities</a> : undefined}>
        {text}
      </HeadCard>
      {fix.error && <div className="callout callout-error" role="alert"><TriangleAlert size={15} /><span>{fix.error}</span></div>}

      <div className="board board-fix" aria-live="polite">
        <Column title="Before any change" action={<StepMark trials={fix.baseline} busy={fix.phase === 'baseline'} />}>
          <div className="card run-tile">
            <div className="rt-tags"><Tag>Your system</Tag></div>
            <h4>{Object.entries(fix.original).map(([c, p]) => p === null || p === undefined ? `${c} (not set)` : `${c} at ${p}`).join(', ')}</h4>
            <p>The priorities that the test starts with.</p>
          </div>
          <Measured fix={fix} trials={fix.baseline} />
        </Column>
        {steps.map((x, i) => (
          <Column key={i} title={`Experiment ${i + 1}`} action={<StepMark trials={x.trials} busy={x.status === 'running'} />}>
            <div className="card run-tile">
              <div className="rt-tags"><AiBadge model={fix.model} /></div>
              <h4>{Object.entries(x.changes).map(([c, p]) => (
                <span key={c} className="change">{c} {fix.original[c] ?? 'not set'} <ArrowRight size={15} aria-label="to" /> {p}</span>
              ))}</h4>
              <Said parts={[x.diagnosis, x.reason]} />
            </div>
            <Predictions x={x} />
            <Measured fix={fix} trials={x.trials} />
          </Column>
        ))}
        {thinking && (
          <Column title="Next idea" action={<Spinner label="Thinking" />}>
            <div className="card run-tile"><div className="rt-tags"><AiBadge model={fix.model} /></div><p>Reading the measurements and choosing the next experiment…</p></div>
          </Column>
        )}
        {gaveUp && (
          <Column title="No experiment worth running">
            <div className="card run-tile">
              <div className="rt-tags"><AiBadge model={fix.model} /></div>
              <h4>Priorities are not the cause</h4>
              <Said parts={[gaveUp.diagnosis, gaveUp.reason]} />
            </div>
            {gaveUp.advice && <div className="card run-tile"><div className="rt-tags"><Tag tone="amber">Look at this instead</Tag></div><p>{gaveUp.advice}</p></div>}
          </Column>
        )}
      </div>
    </>
  );
}

/** What the model wrote: the start of it, with the rest on demand. */
function Said({ parts }: { parts: (string | undefined)[] }) {
  const [open, setOpen] = useState(false);
  const long = parts.join(' ').length > 220;
  return (
    <div className="said">
      <div className={long && !open ? 'clamp' : undefined}>{parts.filter(Boolean).map((p, i) => <p key={i}>{p}</p>)}</div>
      {long && <button className="link" aria-expanded={open} onClick={() => setOpen((o) => !o)}>{open ? 'Show less' : 'Read all'}</button>}
    </div>
  );
}

function StepMark({ trials, busy }: { trials: FixTrial[]; busy: boolean }) {
  if (busy) return <span className="step-mark"><Spinner label="Running" /></span>;
  if (!trials.length) return <span className="step-mark"><Minus size={14} /></span>;
  return trials.some((t) => t.violations.length > 0) ? <span className="step-mark bad" data-tip="Broke a contract"><X size={14} aria-label="Broke a contract" /></span>
    : <span className="step-mark good" data-tip="Met every contract"><Check size={14} aria-label="Met every contract" /></span>;
}

function Predictions({ x }: { x: FixExperiment }) {
  if (!x.predictions.length) return null;
  const word = (v: boolean | null) => (v === null ? '—' : v ? 'in time' : 'late');
  return (
    <div className="card run-tile">
      <h4>Was the AI right?</h4>
      <table className="pred">
        <thead><tr><th>Reply to</th><th>AI predicted</th><th>Trace measured</th></tr></thead>
        <tbody>
          {x.predictions.map((p) => {
            const known = p.measured !== null && p.predicted !== null;
            const wrong = known && p.predicted !== p.measured;
            return (
              <tr key={p.message}>
                <td>{p.message}</td><td>{word(p.predicted)}</td>
                <td><span className="row">{word(p.measured)} {known && (wrong ? <Tag tone="red">wrong</Tag> : <Check size={15} className="good-text" aria-label="right" />)}</span></td>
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
    <div className="card run-tile">
      <h4>{fix.simulated ? 'Measured in the simulator' : 'Measured on QNX'} <Info tip="The slowest reply to each message. The line marks the deadline in the contract." /></h4>
      <div className="fix-bars">
        {messages.map(([m, l]) => {
          const pct = (l.worst_us / l.deadline_us) * 100;
          return (
            <div key={m} className="fix-bar">
              <span className="ellipsis">{m}</span>
              <b className={pct > 100 ? 'bad-text' : ''}>{fmtUs(l.worst_us)}</b>
              <span className="track" aria-hidden><i className={pct > 100 ? 'bad' : ''} style={{ width: `${Math.max(1, Math.min(100, pct / 2.5))}%` }} /><u /></span>
              <small>limit {fmtUs(l.deadline_us)}{l.late ? `, ${l.late} of ${l.n} late` : ''}</small>
            </div>
          );
        })}
      </div>
      {shown.causes.slice(0, 1).map((c) => <p key={c.example_seq}><b>Why:</b> {c.sentence}</p>)}
      <footer className="fix-runs">
        {trials.map((t, i) => (
          <a key={t.run_id} className={`fix-run ${t.violations.length ? 'bad' : 'good'}`} href={href({ name: 'runDetail', runId: t.run_id })}
            data-tip={t.violations.length ? 'A contract broke. Open this run.' : 'Every contract held. Open this run.'}>
            {t.violations.length ? <X size={13} aria-hidden /> : <Check size={13} aria-hidden />} Run {i + 1}
          </a>
        ))}
      </footer>
    </div>
  );
}

/** Title and sentence for the top card. */
function answer(fix: Fix): [string, string] {
  const n = fix.experiments.length;
  const last = fix.experiments[n - 1];
  if (fix.state === 'running') {
    return [fix.phase === 'baseline' ? 'Measuring the system as it is' : fix.phase === 'thinking' ? 'Choosing the next experiment' : `Testing experiment ${n + 1}`,
      'You can leave this page. The work continues.'];
  }
  if (fix.outcome === 'fixed' && fix.answer?.changes) {
    const wrong = n - 1;
    return [
      `Run ${Object.entries(fix.answer.changes).map(([c, p]) => `${c} at priority ${p}`).join(' and ')}`,
      `Every contract held in all ${last.trials.length} confirmation runs.${wrong > 0
        ? ` The AI's first ${wrong === 1 ? 'idea' : `${wrong} ideas`} failed on the target, and it used those results to find this one.` : ' The first experiment worked.'}`,
    ];
  }
  if (fix.outcome === 'nothing_to_fix') return ['Nothing to fix', `Every contract held in ${plural(fix.baseline.length, 'run')}.`];
  if (fix.outcome === 'no_priority_fix') return ['Priorities cannot fix this', 'This is the AI\'s conclusion from the measurements below. It was not tested.'];
  if (fix.outcome === 'not_found') return ['No fix found', `${plural(n, 'experiment')} tested, and each broke a contract. Use Tune to map the whole range.`];
  return fix.state === 'failed' ? ['The fix could not run', ''] : ['Stopped', `${plural(fix.runs_done, 'run')} done.`];
}
