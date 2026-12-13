/* Actions on a finished run: open the standalone evidence report, download the kernel trace, turn
 * the run into a regression scenario, and run the scenario again. */
import { useEffect, useState } from 'react';
import { Download, FileText, Play, Repeat, SlidersHorizontal, Sparkles } from 'lucide-react';
import { errorMessage, getApi } from '../api';
import { startRunAndOpen } from '../lib/actions';
import { navigate } from '../lib/router';
import { CodeBlock, Dialog, useToast } from '../components/ui';
import type { RegressionResult, StreamEvent } from '../types';

/** A violation that the priority of a component can cause. */
export function isLate(e: StreamEvent): boolean {
  return e.kind === 'violation' && (e.rule === 'timing.reply_within' || e.rule === 'prio.min');
}

export function RunActions({ runId, scenario, target, failed, traceAvailable, finished, simulated, late }: {
  runId: string;
  scenario: string;
  target: string;
  failed: boolean;
  traceAvailable: boolean;
  finished: boolean;
  /** simulated runs have no kernel trace: the host only stores a text placeholder for them */
  simulated?: boolean;
  /** a reply deadline or a priority rule was broken, so the priorities are worth tuning */
  late?: boolean;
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

  return (
    <>
      <a className="btn btn-sm" href={urls?.report} target="_blank" rel="noreferrer" aria-disabled={!urls}
        title="Standalone HTML evidence report">
        <FileText size={13} /> Report
      </a>
      {traceAvailable && !simulated && (
        <a className="btn btn-sm" href={urls?.trace} download={`${runId}.kev`} title="QNX kernel event trace with Trace's scenario markers, for System Profiler">
          <Download size={13} /> Trace .kev
        </a>
      )}
      {traceAvailable && simulated && (
        // The wrapper carries the tooltip: a disabled button receives no pointer events.
        <span title="The simulator has no QNX kernel, so there is no .kev trace. Run this scenario on a QNX 8.0 target to get one for System Profiler.">
          <button className="btn btn-sm" disabled aria-label="Trace .kev: not available for simulated runs">
            <Download size={13} /> Trace .kev
          </button>
        </span>
      )}
      <button className={`btn btn-sm${failed ? ' btn-primary' : ''}`} onClick={() => setRegOpen(true)} disabled={!finished}
        title={finished ? 'Create a regression scenario from this run' : 'Available once the run has finished'}>
        <Repeat size={13} /> Make regression
      </button>
      {late && finished && !variant && (
        <button className="btn btn-sm" onClick={() => navigate({ name: 'tune', scenario })}
          title="Try other priorities on the target and find the range that meets every contract">
          <SlidersHorizontal size={13} /> Find a safe priority
        </button>
      )}
      {late && finished && !variant && (
        <button className="btn btn-sm btn-ai" onClick={() => navigate({ name: 'fix', scenario })}
          title="An AI model proposes a change, Trace runs it, and the contracts decide">
          <Sparkles size={13} /> Fix with AI
        </button>
      )}
      {!variant && (
        <button className="btn btn-sm" onClick={rerun} disabled={rerunning || !scenario}>
          {rerunning ? <span className="spinner" /> : <Play size={13} />} Run again
        </button>
      )}
      {regOpen && <RegressionDialog runId={runId} scenario={scenario} target={target} onClose={() => setRegOpen(false)} />}
    </>
  );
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
    <Dialog title="Make regression test" icon={<Repeat size={16} />} onClose={onClose} wide={result !== null}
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
            Trace writes a scenario with the same contracts, launch set, stubs and faults as <span className="mono">{scenario}</span>,
            and asserts that the violations observed in run <span className="mono">{runId}</span> do not recur. It fails while the
            defect is present and passes once it is fixed.
          </p>
          <div className="field">
            <label htmlFor="reg-name">Name (optional)</label>
            <input id="reg-name" className="input mono" placeholder={`regress_${scenario}`} value={name}
              onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && nameOk && !busy && create()} />
            {!nameOk && <span style={{ color: 'var(--fail)', fontSize: 12 }}>Use letters, digits, '_' or '-' (at most 63).</span>}
          </div>
        </>
      ) : (
        <>
          <div className="row"><span className="badge badge-pass">saved</span><span className="mono">{result.path}</span></div>
          <CodeBlock text={result.yaml} lang="yaml" maxHeight={420} />
        </>
      )}
      {error && <div className="callout callout-error" role="alert"><span>{error}</span></div>}
    </Dialog>
  );
}
