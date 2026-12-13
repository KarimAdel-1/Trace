/* Minimal hash router. Hash routing keeps deep links working under any static server
 * (trace serve, vite preview) and preserves the `?mock=1` query string. */
import { useEffect, useState } from 'react';

export type Route =
  | { name: 'overview' }
  | { name: 'contracts'; id?: string }
  | { name: 'run'; runId?: string; scenario?: string }
  | { name: 'runs' }
  | { name: 'runDetail'; runId: string; tab?: string }
  | { name: 'scenarios'; name2?: string }
  /** `fresh` opens the empty form even when there are earlier results to show. */
  | { name: 'tune'; id?: string; scenario?: string; fresh?: boolean }
  | { name: 'fix'; id?: string; scenario?: string; fresh?: boolean };

export function parseRoute(hash: string): Route {
  const raw = hash.replace(/^#\/?/, '');
  const [pathPart, queryPart = ''] = raw.split('?');
  const parts = pathPart.split('/').filter(Boolean).map(decodeURIComponent);
  const q = new URLSearchParams(queryPart);
  switch (parts[0]) {
    case 'contracts': return { name: 'contracts', id: parts[1] };
    case 'run': return { name: 'run', runId: parts[1], scenario: q.get('scenario') ?? undefined };
    case 'history': // alias, matches the "Run history" label
    case 'runs': return parts[1] ? { name: 'runDetail', runId: parts[1], tab: q.get('tab') ?? undefined } : { name: 'runs' };
    case 'scenarios': return { name: 'scenarios', name2: parts[1] };
    case 'tune': return { name: 'tune', id: parts[1], scenario: q.get('scenario') ?? undefined, fresh: q.has('new') };
    case 'fix': return { name: 'fix', id: parts[1], scenario: q.get('scenario') ?? undefined, fresh: q.has('new') };
    default: return { name: 'overview' };
  }
}

export function href(route: Route): string {
  const enc = encodeURIComponent;
  switch (route.name) {
    case 'overview': return '#/';
    case 'contracts': return route.id ? `#/contracts/${enc(route.id)}` : '#/contracts';
    case 'run': {
      const base = route.runId ? `#/run/${enc(route.runId)}` : '#/run';
      return route.scenario ? `${base}?scenario=${enc(route.scenario)}` : base;
    }
    case 'runs': return '#/runs';
    case 'runDetail': return `#/runs/${enc(route.runId)}${route.tab ? `?tab=${enc(route.tab)}` : ''}`;
    case 'fix':
    case 'tune': {
      const base = route.id ? `#/${route.name}/${enc(route.id)}` : `#/${route.name}`;
      if (route.fresh) return `${base}?new`;
      return route.scenario ? `${base}?scenario=${enc(route.scenario)}` : base;
    }
    case 'scenarios': return route.name2 ? `#/scenarios/${enc(route.name2)}` : '#/scenarios';
  }
}

export function navigate(route: Route, replace = false): void {
  const h = href(route);
  if (replace) window.history.replaceState(null, '', h);
  else window.location.hash = h;
  if (replace) window.dispatchEvent(new HashChangeEvent('hashchange'));
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return route;
}
