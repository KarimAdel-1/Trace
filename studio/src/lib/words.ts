/* Plain words for things that have machine names: rules, generated scenarios, and the terms the
 * Studio explains in tooltips. One place, so a term means the same on every page. */
import { fmtNumber } from './format';

export const GLOSSARY = {
  contract: 'What two programs agreed on: which messages exist, what they contain, and how fast the reply must come.',
  scenario: 'A repeatable test: which programs to start, at which priorities, and what must hold.',
  priority: 'In QNX, the ready thread with the highest number gets the CPU first. A server works at the priority of the client that called it.',
  violation: 'One moment where a program did something its contract does not allow.',
  deadline: 'The longest time the contract allows between a request and its reply.',
  target: 'Where the programs run: a QNX 8.0 system, or the simulator built into Trace.',
  regression: 'A saved test that fails while this problem exists and passes once it is fixed.',
  evidence: 'The recorded messages that prove a result. Every number in Trace leads back to them.',
  kernelTrace: 'QNX\'s own record of which thread had the CPU at every moment.',
  simulated: 'Made by the Trace simulator, not by a QNX system.',
  kct: 'The contract in the compact form that is sent to the agent on the target.',
  kst: 'The scenario in the compact form that is sent to the agent on the target.',
} as const;

const RULES: Record<string, { one: string; many: string; verb: string }> = {
  'timing.reply_within': { one: 'late reply', many: 'late replies', verb: 'replies arrive late' },
  'timing.no_reply': { one: 'missing reply', many: 'missing replies', verb: 'gets no reply' },
  'prio.min': { one: 'message sent at too low a priority', many: 'messages sent at too low a priority', verb: 'is sent below its minimum priority' },
  'protocol.order': { one: 'message out of order', many: 'messages out of order', verb: 'arrives out of order' },
  'field.range': { one: 'value out of range', many: 'values out of range', verb: 'carries a value out of range' },
  'field.eq': { one: 'unexpected value', many: 'unexpected values', verb: 'carries an unexpected value' },
  'field.oneof': { one: 'value not allowed', many: 'values not allowed', verb: 'carries a value that is not allowed' },
  'field.monotonic': { one: 'counter that went backwards', many: 'counters that went backwards', verb: 'has a counter that goes backwards' },
  size: { one: 'message of the wrong size', many: 'messages of the wrong size', verb: 'has the wrong size' },
  'reply.type': { one: 'reply of the wrong type', many: 'replies of the wrong type', verb: 'gets the wrong type of reply' },
  'reply.size': { one: 'reply of the wrong size', many: 'replies of the wrong size', verb: 'gets a reply of the wrong size' },
  'reply.field': { one: 'reply with a wrong value', many: 'replies with a wrong value', verb: 'gets a reply with a wrong value' },
};

/** "4 late replies", "1 value out of range"; unknown rules keep their own name. */
export function ruleCount(rule: string, n: number): string {
  const w = RULES[rule];
  return w ? `${fmtNumber(n)} ${n === 1 ? w.one : w.many}` : `${fmtNumber(n)} × ${rule}`;
}

export function ruleName(rule: string): string {
  const w = RULES[rule]?.one;
  return w ? w[0].toUpperCase() + w.slice(1) : rule;
}

/** Continues a sentence that starts with the message: "BRAKE_REQ replies arrive late". */
export function ruleVerb(rule: string): string {
  return RULES[rule]?.verb ?? `breaks ${rule}`;
}

/** Runs made by Tune and Fix have generated scenario names; say what they are instead. */
export function runTitle(scenario: string): { title: string; origin: 'tune' | 'fix' | null } {
  const m = /^(tune|fix)_(.+)$/.exec(scenario);
  if (!m) return { title: scenario, origin: null };
  const origin = m[1] as 'tune' | 'fix';
  if (m[2] === 'original') return { title: 'Before any change', origin };
  const parts = [...m[2].matchAll(/([A-Za-z][A-Za-z0-9_]*?)_(\d+)(?=_|$)/g)];
  return { title: parts.length ? `${parts.map((p) => `${p[1]} at ${p[2]}`).join(', ')}` : m[2], origin };
}

export const ORIGIN: Record<'tune' | 'fix', string> = { tune: 'Tune', fix: 'Fix with AI' };
