/* The evidence of a run, one part at a time: the timeline, the reply times or the event list, with
 * the inspector beside them. Used by the live run and by stored runs, driven by one RunModel. */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ContractModel } from '../types';
import type { RunModel } from '../lib/runModel';
import { ContractIndex } from '../lib/contracts';
import { fmtNumber, plural } from '../lib/format';
import { useHotkeys } from '../lib/hooks';
import { getApi } from '../api';
import { Info } from '../components/ui';
import { Timeline, type FocusRequest } from './Timeline';
import { LatencyCharts } from './LatencyChart';
import { EventTable, type EventTableHandle } from './EventTable';
import { Inspector, triggerExplain } from './Inspector';

export type RunTab = 'summary' | 'why' | 'timeline' | 'times' | 'events';

/** Fetch the contract models a run declared in run_start, for deadlines and field annotation. */
export function useRunContracts(ids: string[] | undefined): ContractIndex {
  const [index, setIndex] = useState(() => new ContractIndex([]));
  const key = (ids ?? []).join(',');
  useEffect(() => {
    if (!ids?.length) return;
    let alive = true;
    getApi().then(async (api) => {
      const models: ContractModel[] = [];
      await Promise.all(ids.map(async (id) => {
        try {
          const c = await api.contract(id);
          if (c.model) models.push(c.model);
        } catch {
          // a contract deleted since the run still lets the run render, just without annotations
        }
      }));
      if (alive) setIndex(new ContractIndex(models));
    });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return index;
}

interface Props {
  tab: RunTab;
  onTab: (tab: RunTab) => void;
  model: RunModel;
  version: number;
  runId: string;
  live: boolean;
  durationMs: number | null;
  contracts: ContractIndex;
  aiEnabled: boolean;
  aiModel: string | null;
  /** externally requested selection (e.g. the evidence of a check) */
  selectRequest?: { seq: number; nonce: number } | null;
}

export function RunView({ tab, onTab, model, version, runId, live, durationMs, contracts, aiEnabled, aiModel, selectRequest }: Props) {
  const [selected, setSelected] = useState<number | null>(null);
  const [focus, setFocus] = useState<FocusRequest | null>(null);
  const tableRef = useRef<EventTableHandle>(null);
  const nonce = useRef(0);
  const visual = tab === 'timeline' || tab === 'times' || tab === 'events';

  const select = useCallback((seq: number, zoom = false) => {
    setSelected(seq);
    nonce.current += 1;
    setFocus({ seq, nonce: nonce.current, zoom });
  }, []);

  useEffect(() => {
    if (selectRequest) select(selectRequest.seq, true);
  }, [selectRequest, select]);

  // reset selection when switching runs
  useEffect(() => { setSelected(null); }, [runId]);

  const deadlineNs = useCallback((service: string, msgId: string) => {
    const us = contracts.deadlineUs(service, msgId);
    return us !== null ? us * 1000 : null;
  }, [contracts]);

  const stepViolation = (dir: 1 | -1) => {
    const vs = model.violations;
    if (!vs.length) return;
    const cur = selected ?? (dir > 0 ? -Infinity : Infinity);
    const next = dir > 0 ? vs.find((v) => v.seq > cur) ?? vs[0] : [...vs].reverse().find((v) => v.seq < cur) ?? vs[vs.length - 1];
    if (!visual) onTab('timeline');
    select(next.seq, true);
  };
  const stepEvent = (dir: 1 | -1) => {
    if (tableRef.current) { tableRef.current.step(dir); return; }
    const i = selected === null ? (dir > 0 ? -1 : model.events.length) : model.events.findIndex((e) => e.seq === selected);
    const next = model.events[Math.min(model.events.length - 1, Math.max(0, i + dir))];
    if (!next) return;
    if (!visual) onTab('timeline');
    select(next.seq);
  };
  const focusSearch = () => {
    onTab('events');
    window.setTimeout(() => tableRef.current?.focusSearch(), 60);
  };

  useHotkeys({
    Escape: () => setSelected(null),
    ']': () => stepViolation(1),
    '[': () => stepViolation(-1),
    j: () => stepEvent(1),
    k: () => stepEvent(-1),
    '/': focusSearch,
    e: () => triggerExplain(),
  });

  if (!visual) return null;
  const spanNs = model.spanNs(durationMs);
  return (
    <div className={`run-layout${selected !== null ? ' with-inspector' : ''}`}>
      {tab === 'timeline' && (
        <section className="card view-card" aria-label="Timeline">
          <div className="view-head">
            <h2>Timeline</h2><Info tip="One row per program, time runs to the right. Blue lines are requests, dashed lines are the replies. Scroll to zoom, drag to move, click anything for its details." />
            <span className="muted hide-s">{plural(model.lanes.length, 'program')}, {plural(model.exchanges.length, 'request')}</span>
            <span className="grow" />
            <div className="legend" aria-hidden>
              <span className="l-msg"><i />request</span>
              <span className="l-reply"><i />reply</span>
              <span className="l-viol"><i className="dia" />problem</span>
            </div>
          </div>
          <Timeline model={model} version={version} spanNs={spanNs} live={live} selectedSeq={selected}
            onSelect={(s) => select(s)} focus={focus} deadlineNs={deadlineNs} />
        </section>
      )}
      {tab === 'times' && (
        <section className="card view-card" aria-label="Reply times">
          <div className="view-head">
            <h2>Reply times</h2><Info tip="Each dot is one reply. The dashed line is the deadline from the contract; dots above it are late. Click a dot to see that reply." />
            <span className="grow" />
            <div className="legend" aria-hidden><span className="l-msg"><i className="dot-k" />in time</span><span className="l-viol"><i className="dot-k" />late</span></div>
          </div>
          <LatencyCharts model={model} version={version} spanNs={spanNs} deadlineNs={deadlineNs}
            selectedSeq={selected} onSelect={(s) => select(s, true)} />
        </section>
      )}
      {tab === 'events' && (
        <section className="card view-card events-panel" aria-label="Events">
          <div className="view-head">
            <h2>Events</h2><Info tip="Every message, reply and pulse that Trace recorded, in order. These are the proof behind the result." />
            <span className="muted">{fmtNumber(model.events.length)}</span>
          </div>
          <EventTable ref={tableRef} model={model} version={version} live={live} selectedSeq={selected}
            onSelect={(s) => select(s)} deadlineNs={deadlineNs} />
        </section>
      )}
      {selected !== null && (
        <Inspector model={model} runId={runId} seq={selected} contracts={contracts} aiEnabled={aiEnabled} aiModel={aiModel} live={live}
          onSelect={select} onClose={() => setSelected(null)} />
      )}
    </div>
  );
}
