/* The frame around every page: an icon rail (a bottom bar on phones), a side list that belongs to
 * the current section (a drawer on small screens), and a top bar with the page's name. */
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import {
  Bell, CircleHelp, ChevronsRight, Cpu, FileText, FlaskConical, History, LayoutGrid, Moon, Play, SlidersHorizontal, Sparkles, Sun, Unplug,
} from 'lucide-react';
import { MOCK_MODE } from './api';
import { AppProvider, useApp, useTheme } from './lib/appContext';
import { href, navigate, useRoute, type Route } from './lib/router';
import { useHotkeys } from './lib/hooks';
import { GLOSSARY } from './lib/words';
import { useAttention } from './lib/attention';
import { BrandMark, Dialog, Kbd, SimBadge, TipLayer, ToastProvider } from './components/ui';
import { OverviewPage } from './views/Overview';
import { ContractsPage } from './views/Contracts';
import { RunPage } from './views/Run';
import { RunsPage } from './views/Runs';
import { RunDetailPage } from './views/RunDetail';
import { ScenariosPage } from './views/Scenarios';
import { TunePage } from './views/Tune';
import { FixPage } from './views/Fix';

export function App() {
  return (
    <ToastProvider>
      <AppProvider>
        <Shell />
        <TipLayer />
      </AppProvider>
    </ToastProvider>
  );
}

interface NavItem { key: string; label: string; tip: string; icon: ReactNode; route: Route }

const NAV: NavItem[] = [
  { key: 'overview', label: 'Home', tip: 'Dashboard', icon: <LayoutGrid size={20} />, route: { name: 'overview' } },
  { key: 'runs', label: 'Runs', tip: 'Runs: what broke, and why', icon: <History size={20} />, route: { name: 'runs' } },
  { key: 'scenarios', label: 'Tests', tip: 'Scenarios: the tests you can run', icon: <FlaskConical size={20} />, route: { name: 'scenarios' } },
  { key: 'fix', label: 'Fix', tip: 'Fix with AI: it proposes, Trace tests', icon: <Sparkles size={20} />, route: { name: 'fix' } },
  { key: 'tune', label: 'Tune', tip: 'Tune: find the priorities that work', icon: <SlidersHorizontal size={20} />, route: { name: 'tune' } },
  { key: 'contracts', label: 'Contracts', tip: 'Contracts: what your programs agreed on', icon: <FileText size={20} />, route: { name: 'contracts' } },
];
const PANEL_NAME: Record<string, string> = { runs: 'Runs', fix: 'Fixes', tune: 'Tunes', contracts: 'Contracts', scenarios: 'Scenarios' };

function Shell() {
  const route = useRoute();
  const [theme, toggleTheme] = useTheme();
  const [help, setHelp] = useState(false);
  const [panelOpen, setPanelOpen] = useState(() => { try { return localStorage.getItem('trace.panel') !== '0'; } catch { return true; } });
  const [drawer, setDrawer] = useState(false);
  const { statusError, liveRunId, setSlot, setHidePanel } = useApp();
  const titleRef = useCallback((el: HTMLDivElement | null) => setSlot('title', el), [setSlot]);
  const panelRef = useCallback((el: HTMLDivElement | null) => setSlot('panel', el), [setSlot]);

  const active = route.name === 'runDetail' || route.name === 'run' ? 'runs' : route.name;
  const hasPanel = active !== 'overview';
  const where = JSON.stringify(route);
  useEffect(() => { setDrawer(false); document.getElementById('main')?.scrollTo(0, 0); }, [where]);

  const togglePanel = () => {
    if (window.innerWidth <= 1080) { setDrawer((d) => !d); return; }
    setPanelOpen((o) => {
      try { localStorage.setItem('trace.panel', o ? '0' : '1'); } catch { /* private mode */ }
      return !o;
    });
  };

  setHidePanel(togglePanel);

  const keys: Record<string, () => void> = {
    t: toggleTheme, '?': () => setHelp(true),
    n: () => navigate(liveRunId ? { name: 'run', runId: liveRunId } : { name: 'run' }),
  };
  NAV.forEach((n, i) => { keys[String(i + 1)] = () => navigate(n.route); });
  useHotkeys(keys);

  return (
    <div className={`app${hasPanel && panelOpen ? ' panel-open' : ''}${drawer && hasPanel ? ' drawer-open' : ''}`}>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus(); }}>Skip to content</a>
      <nav className="rail" aria-label="Main">
        <a className="rail-brand" href="#/" aria-label="Trace, home"><BrandMark /></a>
        <div className="rail-items">
          {NAV.map((n, i) => (
            <a key={n.key} className={`rail-item${n.key === 'fix' ? ' group' : ''}`} href={href(n.route)} aria-label={n.label}
              aria-current={active === n.key ? 'page' : undefined} data-tip={n.tip} data-tip-key={String(i + 1)}>
              <span className="rail-icon">{n.icon}</span>
              <span className="rail-label" aria-hidden>{n.label}</span>
            </a>
          ))}
        </div>
        <a className={`rail-run${liveRunId ? ' live' : ''}`} href={href(liveRunId ? { name: 'run', runId: liveRunId } : { name: 'run' })}
          aria-label={liveRunId ? 'Watch the run in progress' : 'New run'} data-tip={liveRunId ? 'A run is in progress. Click to watch it.' : 'New run'} data-tip-key="N">
          <Play size={17} fill="currentColor" />
        </a>
        <button className="rail-item rail-help" onClick={() => setHelp(true)} aria-label="Help" data-tip="Help: words and shortcuts" data-tip-key="?">
          <span className="rail-icon"><CircleHelp size={20} /></span>
        </button>
      </nav>

      {hasPanel && <aside className="side" aria-label={PANEL_NAME[active]} ref={panelRef} />}
      {hasPanel && <button className="scrim" aria-label="Close the list" tabIndex={-1} onClick={() => setDrawer(false)} />}

      <div className={`main main-${active}`}>
        <header className="topbar">
          {hasPanel && (
            <button className="icon-btn panel-toggle" onClick={togglePanel} aria-label={`Show ${PANEL_NAME[active].toLowerCase()}`} data-tip={`Show ${PANEL_NAME[active].toLowerCase()}`}>
              <ChevronsRight size={19} />
            </button>
          )}
          <div className="title-slot" ref={titleRef} />
          <div className="topbar-right">
            {MOCK_MODE && <span className="badge badge-warn mock-banner" data-tip="Generated data, no backend">Mock data</span>}
            <TargetPill />
            <button className="theme" onClick={toggleTheme} role="switch" aria-checked={theme === 'light'} aria-label="Light theme"
              data-tip={theme === 'dark' ? 'Switch to light' : 'Switch to dark'} data-tip-key="T">
              <span className={theme === 'dark' ? 'on' : ''}><Moon size={15} /></span>
              <span className={theme === 'light' ? 'on' : ''}><Sun size={15} /></span>
            </button>
            <BellMenu />
            <TargetBadge />
          </div>
        </header>
        {statusError && (
          <div className="callout callout-error offline" role="alert"><Unplug size={15} /><span>Trace Studio lost its connection to <code>trace serve</code>. Check that it is still running. ({statusError})</span></div>
        )}
        <main className="content" id="main" tabIndex={-1}>
          <Page route={route} />
        </main>
      </div>
      {help && <HelpDialog onClose={() => setHelp(false)} />}
    </div>
  );
}

/** What the results on screen come from. Simulated output keeps its own badge everywhere. */
function TargetPill() {
  const { status } = useApp();
  if (!status) return null;
  if (status.recorded) return <span className="status-pill" tabIndex={0} data-tip={status.recorded}>Recorded on QNX 8.0</span>;
  return status.targets.every((t) => t.simulated) ? <SimBadge /> : null;
}

/** Round badge for the system under test, with a dot for its state. */
function TargetBadge() {
  const { status, statusError } = useApp();
  const real = status?.targets.find((t) => !t.simulated);
  const ok = !statusError && (real ? real.connected !== false : true);
  const tip = statusError ? 'Trace is not running' : !status ? 'Connecting'
    : real ? (ok ? `${real.label} is ready. Runs go to ${real.id}.` : `${real.label} (${real.id}) does not answer.`)
      : 'New runs use the simulator that is built into Trace.';
  return <span className={`target-badge ${ok ? 'ok' : 'off'}`} tabIndex={0} role="img" aria-label={tip} data-tip={tip}><Cpu size={18} /></span>;
}

function BellMenu() {
  const items = useAttention();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !(e.target as Element).closest('.bell')) setOpen(false);
    };
    window.addEventListener('pointerdown', close);
    window.addEventListener('keydown', close);
    return () => { window.removeEventListener('pointerdown', close); window.removeEventListener('keydown', close); };
  }, [open]);
  return (
    <div className="bell">
      <button className="circle-btn" aria-expanded={open} aria-label={`Needs attention: ${items.length}`} data-tip={open ? undefined : 'Needs attention'} onClick={() => setOpen((o) => !o)}>
        <Bell size={18} />{items.length > 0 && <b>{items.length}</b>}
      </button>
      {open && (
        <div className="bell-list">
          <h2>Needs attention</h2>
          {items.length === 0 && <p className="muted">Nothing. Every last result is good.</p>}
          {items.slice(0, 6).map((i) => (
            <a key={i.key} href={i.href} onClick={() => setOpen(false)}><b>{i.big}{i.unit && <small> {i.unit}</small>}</b><span>{i.text}</span></a>
          ))}
        </div>
      )}
    </div>
  );
}

function Page({ route }: { route: Route }) {
  switch (route.name) {
    case 'overview': return <OverviewPage />;
    case 'contracts': return <ContractsPage id={route.id} />;
    case 'run': return <RunPage runId={route.runId} initialScenario={route.scenario} />;
    case 'runs': return <RunsPage />;
    case 'runDetail': return <RunDetailPage key={route.runId} runId={route.runId} tab={route.tab} />;
    case 'scenarios': return <ScenariosPage name={route.name2} />;
    case 'tune': return <TunePage id={route.id} initialScenario={route.scenario} fresh={route.fresh} />;
    case 'fix': return <FixPage id={route.id} initialScenario={route.scenario} fresh={route.fresh} />;
  }
}

function HelpDialog({ onClose }: { onClose: () => void }) {
  const sc = (label: string, ...keys: string[]) => (
    <div className="sc" key={label}><span>{label}</span><span>{keys.map((k) => <Kbd key={k}>{k}</Kbd>)}</span></div>
  );
  const terms: [string, string][] = [
    ['Contract', GLOSSARY.contract], ['Scenario', GLOSSARY.scenario], ['Violation', GLOSSARY.violation],
    ['Priority', GLOSSARY.priority], ['Target', GLOSSARY.target], ['Regression test', GLOSSARY.regression], ['Kernel trace', GLOSSARY.kernelTrace],
  ];
  return (
    <Dialog title="Help" onClose={onClose} icon={<CircleHelp size={18} />} wide>
      <div className="help-cols">
        <section>
          <h3>What the words mean</h3>
          <dl className="terms">{terms.map(([t, d]) => <div key={t}><dt>{t}</dt><dd>{d}</dd></div>)}</dl>
        </section>
        <section className="shortcuts">
          <h3>Keyboard</h3>
          {NAV.map((n, i) => sc(n.label, String(i + 1)))}
          {sc('New run', 'N')}{sc('Light or dark', 'T')}{sc('This help', '?')}
          <h3>On a run</h3>
          {sc('Next, previous problem', ']', '[')}{sc('Next, previous event', 'J', 'K')}{sc('Search events', '/')}
          {sc('Explain with AI', 'E')}{sc('Zoom the timeline', '+', '−')}{sc('Whole timeline', '0')}{sc('Close details', 'Esc')}
          <h3>On a contract</h3>
          {sc('Save', 'Ctrl', 'S')}{sc('Draft with AI', 'Ctrl', 'I')}
        </section>
      </div>
    </Dialog>
  );
}
