import { useState, type ReactNode } from 'react';
import {
  CircleHelp, FileCode2, FlaskConical, Gauge, History, Keyboard, Moon, Play, SlidersHorizontal, Sparkles, Sun, Unplug,
} from 'lucide-react';
import { MOCK_MODE } from './api';
import { AppProvider, useApp, useTheme } from './lib/appContext';
import { href, navigate, useRoute, type Route } from './lib/router';
import { useHotkeys } from './lib/hooks';
import { BrandLogo, Dialog, Kbd, SimBadge, ToastProvider } from './components/ui';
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
      </AppProvider>
    </ToastProvider>
  );
}

const NAV: { key: Route['name']; label: string; icon: ReactNode; route: Route; kbd: string }[] = [
  { key: 'overview', label: 'Overview', icon: <Gauge size={16} />, route: { name: 'overview' }, kbd: '1' },
  { key: 'contracts', label: 'Contracts', icon: <FileCode2 size={16} />, route: { name: 'contracts' }, kbd: '2' },
  { key: 'run', label: 'Run', icon: <Play size={16} />, route: { name: 'run' }, kbd: '3' },
  { key: 'tune', label: 'Tune', icon: <SlidersHorizontal size={16} />, route: { name: 'tune' }, kbd: '4' },
  { key: 'fix', label: 'Fix with AI', icon: <Sparkles size={16} />, route: { name: 'fix' }, kbd: '5' },
  { key: 'runs', label: 'Run history', icon: <History size={16} />, route: { name: 'runs' }, kbd: '6' },
  { key: 'scenarios', label: 'Scenarios', icon: <FlaskConical size={16} />, route: { name: 'scenarios' }, kbd: '7' },
];

function Shell() {
  const route = useRoute();
  const [theme, toggleTheme] = useTheme();
  const [help, setHelp] = useState(false);
  const { status, statusError, liveRunId } = useApp();

  useHotkeys({
    '1': () => navigate({ name: 'overview' }),
    '2': () => navigate({ name: 'contracts' }),
    '3': () => navigate(liveRunId ? { name: 'run', runId: liveRunId } : { name: 'run' }),
    '4': () => navigate({ name: 'tune' }),
    '5': () => navigate({ name: 'fix' }),
    '6': () => navigate({ name: 'runs' }),
    '7': () => navigate({ name: 'scenarios' }),
    t: toggleTheme,
    '?': () => setHelp(true),
  });

  const active = route.name === 'runDetail' ? 'runs' : route.name;
  const simOnly = status ? status.targets.every((t) => t.simulated) : false;

  return (
    <div className="app">
      <nav className="sidebar" aria-label="Main">
        <div className="brand">
          <BrandLogo />
          <div className="brand-sub">Studio for QNX 8.0</div>
        </div>
        {NAV.map((n) => (
          <a key={n.key} className="nav-item" href={n.key === 'run' && liveRunId ? href({ name: 'run', runId: liveRunId }) : href(n.route)}
            aria-current={active === n.key ? 'page' : undefined}>
            {n.icon}
            <span>{n.label}</span>
            {n.key === 'run' && liveRunId
              ? <span className="nav-live badge badge-live"><span className="dot" />live</span>
              : <span className="kbd">{n.kbd}</span>}
          </a>
        ))}
        <div className="sidebar-foot">
          {MOCK_MODE && (
            <div className="row"><span className="badge badge-warn mock-banner" title="Generated data, no backend">Mock data</span></div>
          )}
          <div className="row">
            <span className="muted">Host</span>
            {statusError
              ? <span className="row" style={{ color: 'var(--fail)', gap: 5 }}><Unplug size={12} /> offline</span>
              : <span className="mono">{status ? `trace ${status.version}` : '…'}</span>}
          </div>
          <div className="row">
            <span className="muted">AI assist</span>
            <span className="mono" style={{ color: status?.ai_enabled ? 'var(--ai)' : 'var(--text-4)' }}>{status ? (status.ai_enabled ? 'on' : 'off') : '…'}</span>
          </div>
          <button className="btn btn-ghost btn-sm" onClick={() => setHelp(true)} style={{ justifyContent: 'flex-start', paddingLeft: 0 }}>
            <Keyboard size={13} /> Shortcuts <Kbd>?</Kbd>
          </button>
        </div>
      </nav>

      <div className="main">
        <header className="topbar">
          <Crumbs route={route} />
          <div className="topbar-right">
            {status?.recorded ? <span className="badge badge-neutral" title={status.recorded}>Recorded on QNX 8.0</span> : simOnly && <SimBadge />}
            {statusError && <span className="badge badge-fail" title={statusError}><Unplug size={11} /> Host unreachable</span>}
            <button className="icon-btn" onClick={toggleTheme} aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme (T)`} title="Toggle theme (T)">
              {theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
            </button>
            <button className="icon-btn" onClick={() => setHelp(true)} aria-label="Keyboard shortcuts (?)" title="Shortcuts (?)"><CircleHelp size={16} /></button>
          </div>
        </header>
        <main className="content" id="main">
          <Page route={route} />
        </main>
      </div>
      {help && <ShortcutsDialog onClose={() => setHelp(false)} />}
    </div>
  );
}

function Page({ route }: { route: Route }) {
  switch (route.name) {
    case 'overview': return <OverviewPage />;
    case 'contracts': return <ContractsPage id={route.id} />;
    case 'run': return <RunPage runId={route.runId} initialScenario={route.scenario} />;
    case 'runs': return <RunsPage />;
    case 'runDetail': return <RunDetailPage runId={route.runId} />;
    case 'scenarios': return <ScenariosPage name={route.name2} />;
    case 'tune': return <TunePage id={route.id} initialScenario={route.scenario} />;
    case 'fix': return <FixPage id={route.id} initialScenario={route.scenario} />;
  }
}

function Crumbs({ route }: { route: Route }) {
  const parts: ReactNode[] = [];
  switch (route.name) {
    case 'overview': parts.push(<b key="o">Overview</b>); break;
    case 'contracts':
      parts.push(route.id ? <a key="c" href="#/contracts">Contracts</a> : <b key="c">Contracts</b>);
      if (route.id) parts.push(<span key="s" className="sep">/</span>, <b key="i" className="mono">{route.id}</b>);
      break;
    case 'run':
      parts.push(<b key="r">Run console</b>);
      if (route.runId) parts.push(<span key="s" className="sep">/</span>, <b key="i" className="mono">{route.runId}</b>);
      break;
    case 'runs': parts.push(<b key="h">Run history</b>); break;
    case 'runDetail':
      parts.push(<a key="h" href="#/runs">Run history</a>, <span key="s" className="sep">/</span>, <b key="i" className="mono">{route.runId}</b>);
      break;
    case 'tune':
      parts.push(route.id ? <a key="t" href="#/tune">Tune</a> : <b key="t">Tune</b>);
      if (route.id) parts.push(<span key="s" className="sep">/</span>, <b key="i" className="mono">{route.id}</b>);
      break;
    case 'fix':
      parts.push(route.id ? <a key="f" href="#/fix">Fix with AI</a> : <b key="f">Fix with AI</b>);
      if (route.id) parts.push(<span key="s" className="sep">/</span>, <b key="i" className="mono">{route.id}</b>);
      break;
    case 'scenarios':
      parts.push(route.name2 ? <a key="sc" href="#/scenarios">Scenarios</a> : <b key="sc">Scenarios</b>);
      if (route.name2) parts.push(<span key="s" className="sep">/</span>, <b key="i" className="mono">{route.name2}</b>);
      break;
  }
  return <nav className="crumbs" aria-label="Breadcrumb">{parts}</nav>;
}

function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  const sc = (label: string, ...keys: string[]) => (
    <div className="sc" key={label}><span>{label}</span><span>{keys.map((k) => <Kbd key={k}>{k}</Kbd>)}</span></div>
  );
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose} icon={<Keyboard size={16} />}>
      <div className="shortcuts">
        <h4>Navigation</h4>
        {sc('Overview', '1')}{sc('Contracts', '2')}{sc('Run console', '3')}{sc('Tune', '4')}{sc('Fix with AI', '5')}{sc('Run history', '6')}{sc('Scenarios', '7')}
        {sc('Toggle theme', 'T')}{sc('This help', '?')}
        <h4>Run console &amp; run detail</h4>
        {sc('Start run', 'R')}{sc('Stop run', 'S')}
        {sc('Next / previous event', 'J', 'K')}{sc('Next / previous violation', ']', '[')}
        {sc('Filter events', '/')}{sc('Explain violation (AI)', 'E')}
        {sc('Close inspector', 'Esc')}{sc('Timeline zoom', '+', '−')}
        {sc('Timeline pan', '←', '→')}{sc('Timeline fit', '0')}
        <h4>Contract editor</h4>
        {sc('Save contract', 'Ctrl', 'S')}{sc('Draft with AI', 'Ctrl', 'I')}
      </div>
    </Dialog>
  );
}
