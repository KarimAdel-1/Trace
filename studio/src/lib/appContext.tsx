import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type { Status } from '../types';
import { errorMessage, getApi } from '../api';
import { useInterval } from './hooks';

interface AppState {
  status: Status | null;
  statusError: string | null;
  reloadStatus: () => void;
  /** run currently streaming in this browser session, for the sidebar live indicator */
  liveRunId: string | null;
  setLiveRunId: (id: string | null) => void;
  /** places in the shell that the current page fills: its title, its actions and its side list */
  slots: Slots;
  setSlot: (name: keyof Slots, el: HTMLElement | null) => void;
  /** hides the side list; the shell decides whether that closes a drawer or a column */
  hidePanel: () => void;
  setHidePanel: (fn: () => void) => void;
}

interface Slots { title: HTMLElement | null; panel: HTMLElement | null }

const Ctx = createContext<AppState>({
  status: null, statusError: null, reloadStatus: () => undefined, liveRunId: null, setLiveRunId: () => undefined,
  slots: { title: null, panel: null }, setSlot: () => undefined, hidePanel: () => undefined, setHidePanel: () => undefined,
});

export function AppProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [liveRunId, setLiveRunId] = useState<string | null>(null);
  const [slots, setSlots] = useState<Slots>({ title: null, panel: null });
  const setSlot = useCallback((name: keyof Slots, el: HTMLElement | null) => {
    setSlots((s) => (s[name] === el ? s : { ...s, [name]: el }));
  }, []);

  const hideRef = useRef<() => void>(() => undefined);
  const hidePanel = useCallback(() => hideRef.current(), []);
  const setHidePanel = useCallback((fn: () => void) => { hideRef.current = fn; }, []);

  const reloadStatus = useCallback(() => {
    getApi()
      .then((api) => api.status())
      .then((s) => { setStatus(s); setStatusError(null); })
      .catch((e) => setStatusError(errorMessage(e)));
  }, []);

  useEffect(reloadStatus, [reloadStatus]);
  useInterval(reloadStatus, 15000);

  return (
    <Ctx.Provider value={{ status, statusError, reloadStatus, liveRunId, setLiveRunId, slots, setSlot, hidePanel, setHidePanel }}>
      {children}
    </Ctx.Provider>
  );
}

export function useApp(): AppState {
  return useContext(Ctx);
}

export type Theme = 'dark' | 'light';

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => (document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'));
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  // Only an explicit toggle is remembered; until then the page follows the OS preference.
  const toggle = () => setTheme((t) => {
    const next = t === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('trace.theme', next); } catch { /* private mode */ }
    return next;
  });
  return [theme, toggle];
}
