/* Helpers over the parsed contract model: lookups and local, display-only constraint checks.
 * Verdicts never come from here; the engine/host decide. These only annotate the inspector. */
import type { ContractField, ContractMessage, ContractModel, ContractReply } from '../types';
import { fmtValue } from './format';

export interface ConstraintBadge {
  label: string;
  /** true = satisfied by the observed value, false = broken, null = not checkable locally */
  ok: boolean | null;
}

export function constraintLabels(f: ContractField): string[] {
  const out: string[] = [];
  if (f.eq !== null && f.eq !== undefined) out.push(`= ${fmtValue(f.eq)}`);
  if (f.range) out.push(`[${fmtValue(f.range[0])} … ${fmtValue(f.range[1])}]`);
  if (f.oneof && f.oneof.length) out.push(`∈ {${f.oneof.map(fmtValue).join(', ')}}`);
  if (f.monotonic) out.push('monotonic ↑');
  return out;
}

export function checkField(f: ContractField, value: unknown): ConstraintBadge[] {
  const v = typeof value === 'number' ? value : value === null || value === undefined ? null : Number(value);
  const badges: ConstraintBadge[] = [];
  const known = v !== null && !Number.isNaN(v);
  if (f.eq !== null && f.eq !== undefined) {
    badges.push({ label: `= ${fmtValue(f.eq)}`, ok: known ? approxEq(v as number, f.eq) : null });
  }
  if (f.range) {
    badges.push({
      label: `[${fmtValue(f.range[0])} … ${fmtValue(f.range[1])}]`,
      ok: known ? (v as number) >= f.range[0] - 1e-6 && (v as number) <= f.range[1] + 1e-6 : null,
    });
  }
  if (f.oneof && f.oneof.length) {
    badges.push({
      label: `∈ {${f.oneof.map(fmtValue).join(', ')}}`,
      ok: known ? f.oneof.some((o) => approxEq(v as number, o)) : null,
    });
  }
  // monotonic needs history; the engine reports it as a violation when broken.
  if (f.monotonic) badges.push({ label: 'monotonic ↑', ok: null });
  return badges;
}

function approxEq(a: number, b: number): boolean {
  return Math.abs(a - b) <= Math.max(1e-6, Math.abs(b) * 1e-6);
}

export interface SpecLookup {
  contract: ContractModel;
  message?: ContractMessage;
  reply?: ContractReply;
}

/** Index contract models by service for event annotation. */
export class ContractIndex {
  private byService = new Map<string, ContractModel>();

  constructor(models: ContractModel[]) {
    for (const m of models) this.byService.set(m.service, m);
  }

  get size(): number {
    return this.byService.size;
  }

  service(service: string): ContractModel | undefined {
    return this.byService.get(service);
  }

  message(service: string, msgId: string): ContractMessage | undefined {
    return this.byService.get(service)?.messages.find((m) => m.id === msgId);
  }

  reply(service: string, replyId: string): ContractReply | undefined {
    return this.byService.get(service)?.replies.find((r) => r.id === replyId);
  }

  /** Reply deadline (µs) for a request message id on any service, if declared. */
  deadlineUs(service: string, msgId: string): number | null {
    return this.message(service, msgId)?.reply_within_us ?? null;
  }
}
