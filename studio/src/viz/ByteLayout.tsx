/* Byte-ruler diagram of a message layout: 16 bytes per row, fields drawn at their offsets with
 * type and constraints, the u16 type header, padding gaps and the variable-size tail. */
import type { ContractField, ContractMessage, ContractReply } from '../types';
import { constraintLabels } from '../lib/contracts';
import { fieldSize } from '../lib/hex';
import { fmtHex16, fmtUs } from '../lib/format';

const COLS = 16;
const VB_W = 680;
const LEFT = 36;
const CELL = (VB_W - LEFT - 6) / COLS;
const ROW_H = 44;
const TOP = 18;
const PALETTE = ['var(--accent)', 'var(--reply)', 'var(--sim)', 'var(--pass)', 'var(--warn)'];

export function ByteLayout({ spec, kind }: { spec: ContractMessage | ContractReply; kind: 'msg' | 'reply' }) {
  const size = Math.max(spec.size_max, spec.size_min, 2);
  const shown = Math.min(size, 256);
  const rows = Math.ceil(shown / COLS);
  const H = TOP + rows * ROW_H + 6;
  const fields = [...spec.fields].sort((a, b) => a.offset - b.offset);
  const covered = new Array<boolean>(shown).fill(false);
  covered[0] = covered[1] = !fields.some((f) => f.offset < 2);
  for (const f of fields) for (let b = f.offset; b < f.offset + fieldSize(f.type) && b < shown; b++) covered[b] = true;

  /** Split a byte span into per-row segments. */
  const segments = (start: number, len: number) => {
    const out: { row: number; col: number; n: number; first: boolean }[] = [];
    let b = start;
    const end = Math.min(start + len, shown);
    while (b < end) {
      const row = Math.floor(b / COLS);
      const col = b % COLS;
      const n = Math.min(COLS - col, end - b);
      out.push({ row, col, n, first: b === start });
      b += n;
    }
    return out;
  };

  const box = (key: string, start: number, len: number, fill: string, stroke: string, label: string, sub: string, dashed = false, labelColor = 'var(--text)') =>
    segments(start, len).map((s, i) => {
      const x = LEFT + s.col * CELL + 1.5;
      const y = TOP + s.row * ROW_H + 3;
      const w = s.n * CELL - 3;
      const h = ROW_H - 8;
      const fits = w > Math.max(label.length, sub.length) * 6.4 + 8;
      return (
        <g key={`${key}-${i}`}>
          <rect x={x} y={y} width={w} height={h} rx={4} fill={fill} stroke={stroke} strokeDasharray={dashed ? '4 3' : undefined} />
          {s.first && (fits || w > 30) && (
            <>
              <text x={x + 7} y={y + 15} fill={labelColor} fontSize={11.5} fontFamily="var(--mono)" fontWeight={600}>
                {fits ? label : `${label.slice(0, Math.max(1, Math.floor((w - 10) / 7)))}…`}
              </text>
              {fits && <text x={x + 7} y={y + 29} fill="var(--text-3)" fontSize={10} fontFamily="var(--mono)">{sub}</text>}
            </>
          )}
        </g>
      );
    });

  const gaps: { start: number; len: number }[] = [];
  for (let b = 0; b < Math.min(spec.size_min, shown); b++) {
    if (covered[b]) continue;
    const last = gaps[gaps.length - 1];
    if (last && last.start + last.len === b) last.len++;
    else gaps.push({ start: b, len: 1 });
  }

  return (
    <div className="layout-card">
      <div className="layout-head">
        <span className={`kind-tag ${kind === 'msg' ? 'kind-msg' : 'kind-reply'}`}>{kind === 'msg' ? 'request' : 'reply'}</span>
        <span className="id">{spec.id}</span>
        <span className="meta">type {fmtHex16(spec.type)}</span>
        <span className="meta">{spec.size_min === spec.size_max ? `${spec.size_min} B` : `${spec.size_min}–${spec.size_max} B`}</span>
        {'reply' in spec && spec.reply && <span className="meta">→ {spec.reply}{spec.reply_within_us ? ` within ${fmtUs(spec.reply_within_us)}` : ''}</span>}
        {'min_sender_priority' in spec && spec.min_sender_priority !== null && spec.min_sender_priority !== undefined && (
          <span className="chip">sender prio ≥ {spec.min_sender_priority}</span>
        )}
      </div>
      <svg className="layout-svg" viewBox={`0 0 ${VB_W} ${H}`} role="img" aria-label={`Byte layout of ${spec.id}, ${size} bytes, ${fields.length} fields`}>
        <defs>
          <pattern id={`pad-${spec.id}`} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="6" stroke="var(--border-strong)" strokeWidth="1.5" />
          </pattern>
        </defs>
        {Array.from({ length: COLS }, (_, c) => (
          <text key={c} x={LEFT + c * CELL + CELL / 2} y={11} textAnchor="middle" fill="var(--text-4)" fontSize={9.5} fontFamily="var(--mono)">
            {c.toString(16)}
          </text>
        ))}
        {Array.from({ length: rows }, (_, r) => (
          <g key={r}>
            <text x={LEFT - 8} y={TOP + r * ROW_H + ROW_H / 2 + 1} textAnchor="end" fill="var(--text-4)" fontSize={10} fontFamily="var(--mono)">
              {(r * COLS).toString(16).padStart(2, '0')}
            </text>
            {Array.from({ length: COLS }, (_, c) => {
              const b = r * COLS + c;
              if (b >= shown) return null;
              return <rect key={c} x={LEFT + c * CELL + 0.5} y={TOP + r * ROW_H + 1} width={CELL - 1} height={ROW_H - 4} rx={2} fill="var(--bg-sunken)" stroke="var(--grid-strong)" />;
            })}
          </g>
        ))}
        {gaps.map((g) => box(`gap${g.start}`, g.start, g.len, `url(#pad-${spec.id})`, 'var(--border)', 'pad', `${g.len} B`, false, 'var(--text-3)'))}
        {spec.size_max > spec.size_min && box('tail', spec.size_min, spec.size_max - spec.size_min, 'transparent', 'var(--text-4)', 'optional', `${spec.size_max - spec.size_min} B`, true, 'var(--text-3)')}
        {!fields.some((f) => f.offset < 2) && box('type', 0, 2, 'var(--surface-3)', 'var(--border-strong)', 'type', fmtHex16(spec.type), false, 'var(--text-2)')}
        {fields.map((f, i) => {
          const c = PALETTE[i % PALETTE.length];
          const fill = `color-mix(in srgb, ${c} 16%, transparent)`;
          const outside = f.offset + fieldSize(f.type) > size;
          return box(f.name, f.offset, fieldSize(f.type), fill, outside ? 'var(--fail)' : c, f.name, `${f.type}${constraintLabels(f).length ? ' · ' + shortConstraint(f) : ''}`);
        })}
      </svg>
      {fields.length > 0 && (
        <div className="layout-fields">
          {fields.map((f, i) => (
            <FieldRow key={f.name} f={f} colour={PALETTE[i % PALETTE.length]} />
          ))}
        </div>
      )}
      {size > 256 && <div className="dim" style={{ padding: '6px 12px', fontSize: 11 }}>Showing the first 256 of {size} bytes.</div>}
    </div>
  );
}

function shortConstraint(f: ContractField): string {
  return constraintLabels(f)[0] ?? '';
}

function FieldRow({ f, colour }: { f: ContractField; colour: string }) {
  const labels = constraintLabels(f);
  return (
    <>
      <div><span className="dot" style={{ color: colour }} /><span className="fname">{f.name}</span></div>
      <div className="mono muted">{f.type}</div>
      <div className="mono muted">@{f.offset}…{f.offset + fieldSize(f.type) - 1}</div>
      <div>{labels.length ? labels.map((l) => <span className="chip" key={l}>{l}</span>) : <span className="dim">no constraint</span>}</div>
    </>
  );
}
