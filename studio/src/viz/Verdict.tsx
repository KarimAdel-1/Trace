/* The result of a finished run in plain words: what broke, what was checked, and the numbers. The
 * verdict itself is computed by the host (PROTOCOL.md section 7); this only presents it. */
import { useMemo, useState } from 'react';
import { ArrowRight, CheckCircle2, ChevronDown, ChevronRight, CircleAlert } from 'lucide-react';
import type { ExpectationResult, Verdict, ViolationEvent } from '../types';
import type { ContractIndex } from '../lib/contracts';
import type { RunModel } from '../lib/runModel';
import { fmtDuration, fmtNumber } from '../lib/format';
import { GLOSSARY, ruleCount, ruleName } from '../lib/words';
import { Info } from '../components/ui';
import { Avatars, Column, Tag } from '../components/kit';

export interface Problem { key: string; rule: string; message: string; count: number; first: ViolationEvent; people: string[]; warning: boolean }

/** Violations of one rule on one message are one problem, however often it happened. */
export function problemsOf(model: RunModel): Problem[] {
  const m = new Map<string, Problem>();
  for (const v of model.violations) {
    const key = `${v.rule}|${v.msg_id}|${v.severity}`;
    const p = m.get(key);
    if (p) { p.count += 1; continue; }
    const people = new Set<string>();
    for (const s of v.evidence ?? []) {
      const e = model.bySeq.get(s);
      if (e?.kind === 'msg' || e?.kind === 'reply') {
        const ex = model.exchangeByCorr.get(e.corr);
        if (ex) { people.add(ex.srcLane); people.add(ex.dstLane); }
      }
    }
    m.set(key, { key, rule: v.rule, message: v.msg_id, count: 1, first: v, people: [...people], warning: v.severity === 'warning' });
  }
  // a late reply is what the user notices; its other symptoms follow
  return [...m.values()].sort((a, b) => Number(b.rule.startsWith('timing')) - Number(a.rule.startsWith('timing')) || b.count - a.count);
}

/** One sentence for the top of the page. */
export function headline(verdict: Verdict | null, problems: Problem[]): string {
  const bad = problems.filter((p) => !p.warning);
  if (verdict?.passed) return bad.length ? 'Passed: the expected problems were detected' : 'Every contract held';
  if (!bad.length) return verdict ? 'The test did not pass' : 'No result';
  const total = new Map<string, number>();
  for (const p of bad) total.set(p.rule, (total.get(p.rule) ?? 0) + p.count);
  const [rule, n] = [...total][0];
  return total.size > 1 ? `${ruleCount(rule, n)}, and more` : ruleCount(rule, n);
}

export function RunSummary({ model, verdict, contracts, onOpen, onWhy }: {
  model: RunModel; verdict: Verdict | null; contracts: ContractIndex; onOpen: (seq: number) => void; onWhy?: () => void;
}) {
  const problems = useMemo(() => problemsOf(model), [model]);
  return (
    <div className="board board-3">
      <Column title="What broke" count={problems.length}>
        {!problems.length && <div className="card note good"><CheckCircle2 size={18} /><p>Nothing. Every message did what its contract says.</p></div>}
        {problems.map((p) => (
          <div key={p.key} className="card run-tile">
            <div className="rt-tags"><Tag tone={p.warning ? 'amber' : 'red'} tip={`Rule ${p.rule}`}>{ruleName(p.rule)}</Tag></div>
            <h4>{p.message}, {p.count === 1 ? 'once' : `${fmtNumber(p.count)} times`}</h4>
            <p>{p.count > 1 ? 'First: ' : ''}{p.first.message}</p>
            <footer>
              <Avatars names={p.people} />
              <span className="rt-facts">
                {onWhy && p.rule === 'timing.reply_within' && <button className="link" onClick={onWhy}>Why</button>}
                <button className="link" onClick={() => onOpen(p.first.seq)}>Show it <ArrowRight size={14} /></button>
              </span>
            </footer>
          </div>
        ))}
      </Column>
      <Column title="What was checked" count={verdict?.expectations.length ?? 0}>
        <Checks expectations={verdict?.expectations ?? []} onOpen={onOpen} />
      </Column>
      <Column title="Numbers"><Numbers model={model} contracts={contracts} /></Column>
    </div>
  );
}

function Checks({ expectations, onOpen }: { expectations: ExpectationResult[]; onOpen: (seq: number) => void }) {
  const [open, setOpen] = useState(false);
  const failed = expectations.filter((e) => !e.passed);
  const held = expectations.filter((e) => e.passed);
  if (!expectations.length) {
    return <div className="card note"><p>This test has no extra conditions. It passes when no contract is broken.</p></div>;
  }
  const row = (e: ExpectationResult, i: number) => (
    <li key={i} className={e.passed ? 'ok' : 'no'}>
      {e.passed ? <CheckCircle2 size={17} aria-label="held" /> : <CircleAlert size={17} aria-label="failed" />}
      <div>
        <b>{sentence(e.text)}</b>
        {!e.passed && e.detail && <p>{e.detail}</p>}
        {!e.passed && (e.evidence ?? []).length > 0 && (
          <span className="seqs">
            {e.evidence.slice(0, 4).map((s) => <button key={s} className="seq-link" onClick={() => onOpen(s)} data-tip="Show this event on the timeline">#{s}</button>)}
            {e.evidence.length > 4 && <small>and more</small>}
          </span>
        )}
      </div>
    </li>
  );
  return (
    <div className="card checks">
      {failed.length > 0 && <ul>{failed.map(row)}</ul>}
      {held.length > 0 && (
        <>
          <button className="fold" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
            <CheckCircle2 size={17} className="good-text" /> {held.length === 1 ? '1 check held' : `${held.length} checks held`} {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          </button>
          {open && <ul>{held.map(row)}</ul>}
        </>
      )}
    </div>
  );
}

/** "no timing.reply_within violation on any message" reads as "No late reply". */
function sentence(text: string): string {
  const m = /^no (\S+) violation on (any message|.+)$/.exec(text);
  if (!m) return text[0]?.toUpperCase() + text.slice(1);
  return `No ${ruleCount(m[1], 1).slice(2)}${m[2] === 'any message' ? '' : ` on ${m[2]}`}`;
}

function Numbers({ model, contracts }: { model: RunModel; contracts: ContractIndex }) {
  const slow = useMemo(() => {
    let best: { id: string; ns: number; dl: number | null } | null = null;
    for (const s of model.latency.values()) {
      const us = contracts.deadlineUs(s.service, s.msgId);
      const dl = us === null ? null : us * 1000;
      const share = dl ? s.maxNs / dl : 0;
      if (!best || share > (best.dl ? best.ns / best.dl : 0)) best = { id: s.msgId, ns: s.maxNs, dl };
    }
    return best;
  }, [model, contracts]);
  const over = slow?.dl !== null && slow !== null && slow.ns > slow.dl!;
  return (
    <div className="card numbers">
      {slow && (
        <div className="slowest">
          <span>Slowest reply <Info tip={GLOSSARY.deadline} /></span>
          <b className={over ? 'bad-text' : ''}>{fmtDuration(slow.ns)}</b>
          <small>{slow.id}{slow.dl ? `, limit ${fmtDuration(slow.dl)}` : ''}</small>
        </div>
      )}
      <dl>
        <div><dt>Messages sent</dt><dd>{fmtNumber(model.counts.msg)}</dd></div>
        <div><dt>Replies</dt><dd>{fmtNumber(model.counts.reply)}</dd></div>
        {model.counts.pulse > 0 && <div><dt>Pulses <Info tip="A QNX pulse is a tiny message that expects no reply, often used as a timer tick." /></dt><dd>{fmtNumber(model.counts.pulse)}</dd></div>}
        {model.counts.fault > 0 && <div><dt>Faults injected <Info tip="Problems the test caused on purpose, to see whether they are noticed." /></dt><dd>{fmtNumber(model.counts.fault)}</dd></div>}
        <div><dt>Run time</dt><dd>{fmtDuration(model.endNs, 3)}</dd></div>
      </dl>
    </div>
  );
}
