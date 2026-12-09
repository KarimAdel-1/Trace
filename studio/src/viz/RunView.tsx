/* The shared run visualisation used by the live console and run history: counters, swimlane
 * timeline, latency charts, event table and inspector, all driven by one RunModel. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Activity, GitCommitHorizontal, ListTree } from 'lucide-react';
import type { ContractModel } from '../types';
import type { RunModel } from '../lib/runModel';
import { ContractIndex } from '../lib/contracts';
import { fmtDuration, fmtEndReason, fmtNumber } from '../lib/format';
import { useHotkeys } from '../lib/hooks';
import { getApi } from '../api';
import { Timeline, type FocusRequest } from './Timeline';
import { LatencyCharts } from './LatencyChart';
import { EventTable, type EventTableHandle } from './EventTable';
import { Inspector, triggerExplain } from './Inspector';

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
  model: RunModel;
  version: number;
  runId: string;
  live: boolean;
  durationMs: number | null;
  aiEnabled: boolean;
  aiModel: string | null;
  /** externally requested selection (e.g. expectation evidence) */
  selectRequest?: { seq: number; nonce: number } | null;
}

export function RunView({ model, version, runId, live, durationMs, aiEnabled, aiModel, selectRequest }: Props) {
  const contracts = useRunContracts(model.runStart?.contracts);
  const [selected, setSelected] = useState<number | null>(null);
  const [focus, setFocus] = useState<FocusRequest | null>(null);
  const tableRef = useRef<EventTableHandle>(null);
  const nonce = useRef(0);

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
    select(next.seq, true);
  };

  useHotkeys({
    Escape: () => setSelected(null),
    ']': () => stepViolation(1),
    '[': () => stepViolation(-1),
    j: () => tableRef.current?.step(1),
    k: () => tableRef.current?.step(-1),
    '/': () => tableRef.current?.focusSearch(),
    e: () => triggerExplain(),
  });

  const spanNs = model.spanNs(durationMs);
  const maxLat = useMemo(() => {
    let best: { id: string; ns: number; over: boolean } | null = null;
    for (const s of model.latency.values()) {
      const dl = deadlineNs(s.service, s.msgId);
      const over = dl !== null && s.maxNs > dl;
      if (!best || (over && !best.over) || (over === best.over && s.maxNs > best.ns)) best = { id: s.msgId, ns: s.maxNs, over };
    }
    return best;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, deadlineNs]);

  const progress = Math.min(1, model.endNs / Math.max(1, (durationMs ?? 0) * 1_000_000 || model.endNs));

  return (
    <>
      <div className="counters" role="group" aria-label="Run counters">
        <Counter v={fmtNumber(model.counts.msg)} l="Messages" />
        <Counter v={fmtNumber(model.counts.reply)} l="Replies" />
        <Counter v={fmtNumber(model.counts.pulse)} l="Pulses" />
        <Counter v={fmtNumber(model.violationsError)} l="Violations" tone={model.violationsError ? 'fail' : undefined} />
        <Counter v={fmtNumber(model.violationsWarning)} l="Warnings" tone={model.violationsWarning ? 'warn' : undefined} />
        <Counter v={fmtNumber(model.counts.fault)} l="Faults" />
        <Counter v={maxLat ? fmtDuration(maxLat.ns) : '—'} l={maxLat ? `Max · ${maxLat.id}` : 'Max latency'} tone={maxLat?.over ? 'fail' : undefined} />
        <div className="counter progress">
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <span className="mono" style={{ fontSize: 12 }}>{fmtDuration(model.endNs, 3)}{durationMs ? <span className="dim"> / {fmtDuration(durationMs * 1e6, 3)}</span> : null}</span>
            <span className="l" style={{ margin: 0 }}>{live ? 'Elapsed' : model.runEnd ? fmtEndReason(model.runEnd.reason) : 'Incomplete'}</span>
          </div>
          <div className="progress-track" aria-hidden>
            <div className={`progress-fill${live ? '' : model.violationsError ? ' done-fail' : ' done-pass'}`} style={{ width: `${(live ? progress : 1) * 100}%` }} />
          </div>
        </div>
      </div>

      <div className={`run-layout${selected !== null ? ' with-inspector' : ''}`}>
        <div className="run-main">
          <section className="panel timeline-panel" aria-label="Swimlane timeline">
            <div className="panel-head">
              <GitCommitHorizontal size={15} style={{ color: 'var(--text-3)' }} />
              <h2 className="panel-title">Timeline</h2>
              <span className="meta tl-meta">{model.lanes.length} lanes · {fmtNumber(model.exchanges.length)} exchanges</span>
              <span className="spacer" />
              <div className="legend" aria-hidden>
                <span className="l-msg"><i />request</span>
                <span className="l-reply"><i style={{ background: 'none', height: 0, borderTop: '2px dashed currentColor' }} />reply</span>
                <span className="l-pulse"><i style={{ width: 2, height: 8 }} />pulse</span>
                <span className="l-fault"><i style={{ width: 8, height: 8 }} />fault</span>
                <span className="l-viol"><i style={{ width: 8, height: 8, transform: 'rotate(45deg)' }} />violation</span>
                <span className="l-help"><b>wheel</b>&nbsp;zoom · <b>drag</b>&nbsp;pan · <b>0</b>&nbsp;fit</span>
              </div>
            </div>
            <Timeline model={model} version={version} spanNs={spanNs} live={live} selectedSeq={selected}
              onSelect={(s) => select(s)} focus={focus} deadlineNs={deadlineNs} />
          </section>
          <div className="run-lower">
            <section className="panel events-panel" aria-label="Event table">
              <div className="panel-head">
                <ListTree size={15} style={{ color: 'var(--text-3)' }} />
                <h2 className="panel-title">Evidence events</h2>
                <span className="spacer" />
                <span className="meta"><span className="kbd">j</span> <span className="kbd">k</span> step · <span className="kbd">[</span> <span className="kbd">]</span> violations</span>
              </div>
              <EventTable ref={tableRef} model={model} version={version} live={live} selectedSeq={selected}
                onSelect={(s) => select(s)} deadlineNs={deadlineNs} />
            </section>
            <section className="panel latency-panel" aria-label="Latency charts">
              <div className="panel-head">
                <Activity size={15} style={{ color: 'var(--text-3)' }} />
                <h2 className="panel-title">Reply latency vs deadline</h2>
              </div>
              <LatencyCharts model={model} version={version} spanNs={spanNs} deadlineNs={deadlineNs}
                selectedSeq={selected} onSelect={(s) => select(s, true)} />
            </section>
          </div>
        </div>
        {selected !== null && (
          <Inspector model={model} runId={runId} seq={selected} contracts={contracts} aiEnabled={aiEnabled} aiModel={aiModel} live={live}
            onSelect={select} onClose={() => setSelected(null)} />
        )}
      </div>
    </>
  );
}

function Counter({ v, l, tone }: { v: string; l: string; tone?: 'fail' | 'warn' }) {
  return (
    <div className={`counter${tone ? ` ${tone}` : ''}`}>
      <div className="v">{v}</div>
      <div className="l">{l}</div>
    </div>
  );
}
