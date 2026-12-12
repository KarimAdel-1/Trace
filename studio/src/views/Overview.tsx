import { useState } from 'react';
import {
  AlertTriangle, CheckCircle2, CircleAlert, Cpu, FileCode2, FlaskConical, History, Play, Repeat, Server, X,
} from 'lucide-react';
import { useApi, useInterval } from '../lib/hooks';
import { useApp } from '../lib/appContext';
import { defaultTarget, startRunAndOpen } from '../lib/actions';
import { fmtDuration, fmtRelative } from '../lib/format';
import { href, navigate } from '../lib/router';
import { EmptyState, ErrorState, LoadingRows, SimBadge, VerdictPill, useToast } from '../components/ui';
import { isRunActive, isRunInterrupted, type RunSummary, type Target } from '../types';

export function OverviewPage() {
  const { status, statusError, reloadStatus } = useApp();
  const runs = useApi((api) => api.runs(), []);
  const contracts = useApi((api) => api.contracts(), []);
  const scenarios = useApi((api) => api.scenarios(), []);
  const toast = useToast();
  const [starting, setStarting] = useState<string | null>(null);
  useInterval(runs.reload, 8000);

  const target = defaultTarget(status);
  const quickRun = async (name: string) => {
    setStarting(name);
    const err = await startRunAndOpen(name, target);
    setStarting(null);
    if (err) toast('error', `Could not start ${name}: ${err}`);
  };

  const runList = runs.data ?? [];
  const finished = runList.filter((r) => r.passed !== null);
  const passRate = finished.length ? Math.round((finished.filter((r) => r.passed).length / finished.length) * 100) : null;
  const dayAgo = Date.now() - 86_400_000;
  const recentViolations = runList.filter((r) => (r.started_at ?? 0) > dayAgo).reduce((n, r) => n + r.violations, 0);

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Overview</h1>
          <p className="page-sub mono">{status?.workspace ?? (statusError ? 'workspace unavailable' : 'loading workspace…')}</p>
        </div>
        <div className="actions">
          <a className="btn" href="#/contracts"><FileCode2 size={14} /> Contracts</a>
          <a className="btn btn-primary" href="#/run"><Play size={14} /> New run <span className="kbd">3</span></a>
        </div>
      </div>

      <IntroPanel hasRuns={runList.length > 0} storyScenario={scenarios.data?.some((s) => s.name === DEMO_SCENARIO) ? DEMO_SCENARIO : null}
        starting={starting === DEMO_SCENARIO} disabled={starting !== null} onRun={quickRun} />

      <div className="grid-overview">
        <section className="panel span-4" aria-labelledby="ov-target">
          <div className="panel-head">
            <Server size={15} style={{ color: 'var(--text-3)' }} />
            <h2 className="panel-title" id="ov-target">Target</h2>
          </div>
          <div className="panel-body">
            {statusError ? (
              <ErrorState title="Host not reachable" message={statusError} onRetry={reloadStatus} />
            ) : !status ? <LoadingRows rows={3} /> : <TargetCard targets={status.targets} />}
          </div>
        </section>

        <section className="panel span-8" aria-labelledby="ov-runs">
          <div className="panel-head">
            <History size={15} style={{ color: 'var(--text-3)' }} />
            <h2 className="panel-title" id="ov-runs">Recent runs</h2>
            <span className="spacer" />
            <a href="#/runs" className="btn btn-ghost btn-sm">All runs</a>
          </div>
          <div className="stat-row" style={{ borderTop: 0, borderBottom: '1px solid var(--border)' }}>
            <div className="stat"><div className="v">{runList.length}</div><div className="l">Runs stored</div></div>
            <div className="stat"><div className={`v ${passRate === null ? '' : passRate === 100 ? 'pass' : ''}`}>{passRate === null ? '—' : `${passRate}%`}</div><div className="l">Pass rate</div></div>
            <div className="stat"><div className={`v ${recentViolations ? 'fail' : ''}`}>{recentViolations}</div><div className="l">Violations · 24 h</div></div>
            <div className="stat"><div className="v">{(scenarios.data ?? []).filter((s) => s.is_regression).length}</div><div className="l">Regression tests</div></div>
          </div>
          {runs.status === 'error' && !runs.data ? <ErrorState message={runs.error!} onRetry={runs.reload} />
            : !runs.data ? <LoadingRows rows={5} />
            : runList.length === 0 ? (
              <EmptyState icon={<History size={18} />} title="No runs yet" action={<a className="btn btn-primary btn-sm" href="#/run"><Play size={13} /> Start the first run</a>}>
                Pick a scenario and run it against the simulator or a QNX target. Every run is stored with all of its evidence.
              </EmptyState>
            ) : <RecentRuns runs={runList.slice(0, 7)} />}
        </section>

        <section className="panel span-5" aria-labelledby="ov-health">
          <div className="panel-head">
            <FileCode2 size={15} style={{ color: 'var(--text-3)' }} />
            <h2 className="panel-title" id="ov-health">Contract health</h2>
            <span className="spacer" />
            <span className="meta">{contracts.data?.length ?? 0} contracts</span>
          </div>
          {contracts.status === 'error' && !contracts.data ? <ErrorState message={contracts.error!} onRetry={contracts.reload} />
            : !contracts.data ? <LoadingRows rows={3} />
            : contracts.data.length === 0 ? (
              <EmptyState icon={<FileCode2 size={18} />} title="No contracts in this workspace">
                Add YAML contracts under <code>contracts/</code> or draft one from a C header with AI.
              </EmptyState>
            ) : contracts.data.map((c) => {
              const errors = c.diagnostics.filter((d) => d.level === 'error').length;
              const warnings = c.diagnostics.length - errors;
              return (
                <div key={c.id} className="health-row" role="link" tabIndex={0}
                  onClick={() => navigate({ name: 'contracts', id: c.id })}
                  onKeyDown={(e) => e.key === 'Enter' && navigate({ name: 'contracts', id: c.id })}>
                  {errors ? <CircleAlert size={16} color="var(--fail)" aria-label="errors" />
                    : warnings ? <AlertTriangle size={16} color="var(--warn)" aria-label="warnings" />
                    : <CheckCircle2 size={16} color="var(--pass)" aria-label="compiles cleanly" />}
                  <div style={{ minWidth: 0 }}>
                    <div className="mono strong">{c.id}</div>
                    <div className="mono muted ellipsis" style={{ fontSize: 11.5 }}>{c.service} · {c.messages} message{c.messages === 1 ? '' : 's'}</div>
                  </div>
                  <div className="row" style={{ gap: 6 }}>
                    {errors > 0 && <span className="badge badge-fail">{errors} err</span>}
                    {warnings > 0 && <span className="badge badge-warn">{warnings} warn</span>}
                    {!errors && !warnings && <span className="badge badge-pass">ok</span>}
                  </div>
                </div>
              );
            })}
        </section>

        <section className="panel span-7" aria-labelledby="ov-quick">
          <div className="panel-head">
            <FlaskConical size={15} style={{ color: 'var(--text-3)' }} />
            <h2 className="panel-title" id="ov-quick">Quick run</h2>
            <span className="meta">on <span className="mono">{status?.targets.find((t) => t.id === target)?.label ?? target}</span></span>
            <span className="spacer" />
            <a href="#/scenarios" className="btn btn-ghost btn-sm">All scenarios</a>
          </div>
          <div className="panel-body">
            {scenarios.status === 'error' && !scenarios.data ? <ErrorState message={scenarios.error!} onRetry={scenarios.reload} />
              : !scenarios.data ? <LoadingRows rows={3} />
              : scenarios.data.length === 0 ? (
                <EmptyState icon={<FlaskConical size={18} />} title="No scenarios found">
                  Scenarios live in <code>**/scenarios/*.yaml</code> inside the workspace.
                </EmptyState>
              ) : (
                <div className="quick-grid">
                  {scenarios.data.slice(0, 8).map((s) => (
                    <button key={s.name} className="quick" onClick={() => quickRun(s.name)} disabled={starting !== null}
                      aria-label={`Run scenario ${s.name}`}>
                      <span className="q-name">
                        {s.is_regression ? <Repeat size={13} color="var(--accent)" aria-label="regression" /> : <FlaskConical size={13} color="var(--text-3)" />}
                        <span className="ellipsis" style={{ maxWidth: 190 }}>{s.name}</span>
                      </span>
                      <span className="q-desc">{s.description || 'No description'}</span>
                      <span className="q-run">{starting === s.name ? <span className="spinner" /> : <Play size={14} />}</span>
                    </button>
                  ))}
                </div>
              )}
          </div>
        </section>
      </div>
    </div>
  );
}

/** The scenario the guided demo starts with: a real-time defect only QNX scheduling explains. */
const DEMO_SCENARIO = 'priority_inversion';
const INTRO_KEY = 'trace.intro.dismissed';

/** First-run orientation: what Trace does in one sentence, the three steps of the demo story and
 * one button that starts it. Dismissable once the visitor has seen it. */
function IntroPanel({ hasRuns, storyScenario, starting, disabled, onRun }: {
  hasRuns: boolean; storyScenario: string | null; starting: boolean; disabled: boolean; onRun: (name: string) => void;
}) {
  const [hidden, setHidden] = useState(() => {
    try { return localStorage.getItem(INTRO_KEY) === '1'; } catch { return false; }
  });
  if (hidden) return null;
  const dismiss = () => {
    setHidden(true);
    try { localStorage.setItem(INTRO_KEY, '1'); } catch { /* private mode */ }
  };
  return (
    <section className="panel intro" aria-labelledby="ov-intro">
      <div className="intro-text">
        <h2 id="ov-intro" className="intro-title">Prove how your QNX components really talk to each other.</h2>
        <p className="intro-lede">
          Trace checks every <code>MsgSend</code>, reply and pulse between QNX processes against a contract (layout, value
          ranges, order, reply deadline, sender priority), shows exactly where they disagree with timestamped evidence,
          and turns each failure into a regression test.
        </p>
        <ol className="intro-steps">
          <li><b>Contracts</b><span>messages, deadlines, protocol</span></li>
          <li><b>Run</b><span>live traffic checked against them</span></li>
          <li><b>Evidence</b><span>click a violation for bytes and timing</span></li>
          <li><b>Tune</b><span>find the priorities that meet every deadline</span></li>
        </ol>
      </div>
      <div className="intro-cta">
        {storyScenario ? (
          <>
            <button className="btn btn-primary btn-lg" onClick={() => onRun(storyScenario)} disabled={disabled}>
              {starting ? <span className="spinner" /> : <Play size={15} />} Run the demo story
            </button>
            <p className="intro-hint">
              Starts <code>{storyScenario}</code>: a brake request sent at too low a priority misses its 5 ms deadline under CPU
              load. Then run <code>priority_fixed</code> to see it pass.
            </p>
          </>
        ) : (
          <a className="btn btn-primary btn-lg" href="#/run"><Play size={15} /> Start a run</a>
        )}
      </div>
      {hasRuns && (
        <button className="icon-btn intro-close" onClick={dismiss} aria-label="Hide this introduction" title="Hide introduction"><X size={15} /></button>
      )}
    </section>
  );
}

function TargetCard({ targets }: { targets: Target[] }) {
  if (!targets.length) {
    return <EmptyState icon={<Server size={18} />} title="No targets configured">Start <code>trace serve --target host:7878</code> or use the simulator.</EmptyState>;
  }
  const primary = targets.find((t) => !t.simulated && t.connected !== false) ?? targets.find((t) => t.simulated) ?? targets[0];
  const info = primary.info ?? {};
  const others = targets.filter((t) => t !== primary);
  return (
    <div className="target-card">
      <div className="target-main">
        <div className={`target-glyph ${primary.simulated ? 'sim' : 'hw'}`}>{primary.simulated ? <FlaskConical size={20} /> : <Cpu size={20} />}</div>
        <div style={{ display: 'grid', gap: 4, minWidth: 0 }}>
          <div className="row"><span className="target-name">{primary.label}</span>{primary.simulated && <SimBadge />}</div>
          <div className="mono muted" style={{ fontSize: 11.5 }}>{primary.id}</div>
        </div>
      </div>
      {primary.simulated && (
        <div className="callout callout-sim" style={{ fontSize: 12 }}>
          <FlaskConical size={14} />
          <span>Runs on the simulator are labelled <b>SIMULATED</b> everywhere. Connect a QNX 8.0 target for real timing evidence.</span>
        </div>
      )}
      <dl className="kv">
        <dt>OS</dt><dd>{String(info.os ?? (primary.simulated ? 'QNX (simulated)' : '—'))} {String(info.release ?? '')}</dd>
        <dt>Arch</dt><dd>{String(info.arch ?? '—')}</dd>
        <dt>Agent</dt><dd>{String(info.agent ?? 'trace-agent')} {String(info.version ?? '')}</dd>
        <dt>Status</dt><dd style={{ color: primary.connected === false ? 'var(--fail)' : 'var(--pass)' }}>{primary.connected === false ? 'unreachable' : 'ready'}</dd>
      </dl>
      {others.length > 0 && (
        <div style={{ display: 'grid', gap: 6 }}>
          <div className="label">Other targets</div>
          {others.map((t) => (
            <div key={t.id} className="row" style={{ justifyContent: 'space-between', fontSize: 12 }}>
              <span className="mono ellipsis">{t.label}</span>
              {t.simulated ? <SimBadge /> : <span className={`badge ${t.connected === false ? 'badge-neutral' : 'badge-pass'}`}>{t.connected === false ? 'offline' : 'online'}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function RecentRuns({ runs }: { runs: RunSummary[] }) {
  return (
    <table className="table">
      <thead>
        <tr><th>Verdict</th><th>Scenario</th><th>Target</th><th className="num">Violations</th><th className="num">Duration</th><th className="num">Started</th></tr>
      </thead>
      <tbody>
        {runs.map((r) => (
          <tr key={r.run_id} className="clickable" onClick={() => navigate({ name: 'runDetail', runId: r.run_id })}>
            <td><VerdictPill passed={r.passed} running={isRunActive(r)} interrupted={isRunInterrupted(r)} /></td>
            <td><a className="mono strong" href={href({ name: 'runDetail', runId: r.run_id })} style={{ color: 'var(--text)' }} onClick={(e) => e.stopPropagation()}>{r.scenario}</a></td>
            <td>{r.simulated ? <SimBadge /> : <span className="mono">{r.target}</span>}</td>
            <td className="num" style={{ color: r.violations ? 'var(--fail)' : 'var(--text-3)' }}>{r.violations}</td>
            <td className="num muted">{r.started_at && r.finished_at ? fmtDuration((r.finished_at - r.started_at) * 1e6, 2) : '—'}</td>
            <td className="num muted" title={r.started_at ? new Date(r.started_at).toLocaleString() : ''}>{fmtRelative(r.started_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
