/* What you can do with a finished run. The best next step is the button; the rest is in a menu:
 * evidence report, kernel trace, regression test, tuning and running again. */
import { useEffect, useState } from 'react';
import { Download, FileText, Play, Repeat, SlidersHorizontal, Sparkles } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import { startRunAndOpen } from '../lib/actions';
import type { Experiment } from '../lib/experiments';
import { navigate } from '../lib/router';
import { CodeBlock, Dialog, Menu, useToast, type MenuItem } from '../components/ui';
import type { RegressionResult, StreamEvent } from '../types';

/** A violation that the priority of a component can cause. */
export function isLate(e: StreamEvent): boolean {
  return e.kind === 'violation' && (e.rule === 'timing.reply_within' || e.rule === 'prio.min');
}

/** The one main action for a run, and a menu with the others. */
export function useRunActions({ runId, scenario, target, traceAvailable, finished, simulated, late, experiment }: {
  runId: string;
  scenario: string;
  target: string;
  traceAvailable: boolean;
  finished: boolean;
  /** simulated runs have no kernel trace: the host only stores a text placeholder for them */
  simulated?: boolean;
  /** a reply deadline or a priority rule was broken, so the priorities are worth tuning */
  late?: boolean;
  /** the fix or tune that made this run */
  experiment?: Experiment;
}) {
  // A run made by a tune is a variant of its scenario; there is no scenario of that name to start.
  const variant = /^(tune|fix)_/.test(scenario);
  const [urls, setUrls] = useState<{ report: string; trace: string } | null>(null);
  const [regOpen, setRegOpen] = useState(false);
  const [rerunning, setRerunning] = useState(false);
  const toast = useToast();

  useEffect(() => {
    let alive = true;
    getApi().then((api) => alive && setUrls({ report: api.reportUrl(runId), trace: api.traceUrl(runId) }));
    return () => { alive = false; };
  }, [runId]);

  const rerun = async () => {
    setRerunning(true);
    const err = await startRunAndOpen(scenario, target || 'sim');
    setRerunning(false);
    if (err) toast('error', `Could not start ${scenario}: ${err}`);
  };

  const items: MenuItem[] = [
    { label: 'Report', hint: 'The whole result as one page you can share', icon: <FileText size={17} />, href: urls?.report, disabled: !urls },
    { label: 'Keep as a test', hint: 'Fails until this problem is fixed', icon: <Repeat size={17} />, disabled: !finished, onSelect: () => setRegOpen(true) },
    ...(late && finished && !variant ? [{ label: 'Find a safe priority', hint: 'Tries many values and maps what works', icon: <SlidersHorizontal size={17} />, onSelect: () => navigate({ name: 'tune', scenario }) }] : []),
    ...(traceAvailable && !simulated ? [{ label: 'Kernel trace', hint: 'A .kev file for QNX System Profiler', icon: <Download size={17} />, href: urls?.trace, download: `${runId}.kev` }] : []),
    ...(traceAvailable && simulated ? [{ label: 'Kernel trace', hint: 'Only runs on a QNX target have one', icon: <Download size={17} />, disabled: true }] : []),
  ];
  const fixable = Boolean(late && finished && !variant);
  if (fixable) items.push({ label: 'Run again', icon: <Play size={17} />, disabled: rerunning, onSelect: () => void rerun() });
  return {
    main: fixable ? (
      <button className="btn btn-primary" onClick={() => navigate({ name: 'fix', scenario })}
        data-tip="The AI proposes a change, Trace runs it, and the contracts decide"><Sparkles size={15} /> Fix with AI</button>
    ) : !variant ? (
      <button className="btn btn-primary" onClick={rerun} disabled={rerunning || !scenario}>{rerunning ? <span className="spinner" /> : <Play size={14} fill="currentColor" />} Run again</button>
    ) : experiment ? (
      <a className="btn btn-primary" href={experiment.href}>{experiment.kind === 'fix' ? 'See the whole fix' : 'See the priority map'}</a>
    ) : (
      <a className="btn btn-primary" href={urls?.report} target="_blank" rel="noreferrer">Open report</a>
    ),
    menu: <Menu items={items} />,
    dialog: regOpen ? <RegressionDialog runId={runId} scenario={scenario} target={target} onClose={() => setRegOpen(false)} /> : null,
  };
}

function RegressionDialog({ runId, scenario, target, onClose }: {
  runId: string; scenario: string; target: string; onClose: () => void;
}) {
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RegressionResult | null>(null);
  const toast = useToast();
  const nameOk = name === '' || /^[A-Za-z0-9_-]{1,63}$/.test(name);

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const api = await getApi();
      const r = await api.createRegression(runId, name.trim() || undefined);
      setResult(r);
      toast('ok', `Regression ${r.name} saved to ${r.path}`);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const runIt = async () => {
    if (!result) return;
    setBusy(true);
    const err = await startRunAndOpen(result.name, target || 'sim');
    setBusy(false);
    if (err) setError(err);
    else onClose();
  };

  return (
    <Dialog title="Keep as a test" icon={<Repeat size={16} />} onClose={onClose} wide={result !== null}
      footer={result ? (
        <>
          <button className="btn" onClick={() => { onClose(); navigate({ name: 'scenarios', name2: result.name }); }}>Open scenario</button>
          <button className="btn btn-primary" onClick={runIt} disabled={busy}>{busy ? <span className="spinner" /> : <Play size={14} />} Run it now</button>
        </>
      ) : (
        <>
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={create} disabled={busy || !nameOk}>{busy ? <span className="spinner" /> : <Repeat size={14} />} Create</button>
        </>
      )}>
      {!result ? (
        <>
          <p className="muted" style={{ margin: 0 }}>
            Trace writes a scenario with the same contracts, launch set, stubs and faults as <b>{scenario}</b>,
            and asserts that the violations observed in run <b>{runId}</b> do not recur. It fails while the
            defect is present and passes once it is fixed.
          </p>
          <div className="field">
            <label htmlFor="reg-name">Name (optional)</label>
            <input id="reg-name" className="input" placeholder={`regress_${scenario}`} value={name}
              onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && nameOk && !busy && create()} />
            {!nameOk && <span style={{ color: 'var(--fail)', fontSize: 12 }}>Use letters, digits, '_' or '-' (at most 63).</span>}
          </div>
        </>
      ) : (
        <>
          <div className="row"><span className="badge badge-pass">saved</span><b>{result.path}</b></div>
          <CodeBlock text={result.yaml} lang="yaml" maxHeight={420} />
        </>
      )}
      {error && <div className="callout callout-error" role="alert"><span>{error}</span></div>}
    </Dialog>
  );
}
