/* Protocol state machine as SVG: states layered by BFS distance from the initial state, edges
 * labelled by the message that triggers them, self-loops drawn above the node. */
import type { ContractProtocol } from '../types';

const NODE_W = 112;
const NODE_H = 40;
const COL_GAP = 210;
const ROW_GAP = 92;

interface EdgeGroup { from: string; to: string; labels: string[] }

export function StateMachine({ protocol, messages }: { protocol: ContractProtocol; messages: string[] }) {
  const states = new Set<string>([protocol.initial]);
  for (const t of protocol.transitions) { states.add(t.from); states.add(t.to); }

  // BFS layers
  const layer = new Map<string, number>([[protocol.initial, 0]]);
  const queue = [protocol.initial];
  while (queue.length) {
    const s = queue.shift()!;
    for (const t of protocol.transitions) {
      if (t.from === s && !layer.has(t.to)) { layer.set(t.to, layer.get(s)! + 1); queue.push(t.to); }
    }
  }
  const maxLayer = Math.max(0, ...layer.values());
  for (const s of states) if (!layer.has(s)) layer.set(s, maxLayer + 1);
  const unreachable = [...states].filter((s) => (layer.get(s) ?? 0) > maxLayer);

  const columns = new Map<number, string[]>();
  for (const s of states) {
    const l = layer.get(s)!;
    columns.set(l, [...(columns.get(l) ?? []), s]);
  }
  const rowsMax = Math.max(1, ...[...columns.values()].map((c) => c.length));
  const W = 60 + (Math.max(...columns.keys()) + 1) * COL_GAP;
  const H = 70 + rowsMax * ROW_GAP + 30;
  const pos = new Map<string, { x: number; y: number }>();
  for (const [l, col] of columns) {
    col.forEach((s, i) => {
      const offset = (rowsMax - col.length) * ROW_GAP / 2;
      pos.set(s, { x: 50 + l * COL_GAP, y: 70 + offset + i * ROW_GAP });
    });
  }

  const groups = new Map<string, EdgeGroup>();
  for (const t of protocol.transitions) {
    const k = `${t.from}\u0000${t.to}`;
    const g = groups.get(k) ?? { from: t.from, to: t.to, labels: [] };
    g.labels.push(t.on);
    groups.set(k, g);
  }
  const unused = messages.filter((m) => !protocol.transitions.some((t) => t.on === m));

  return (
    <div style={{ display: 'grid', gap: 10 }}>
      <div className="sm-wrap">
        <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} style={{ display: 'block', maxWidth: '100%', height: 'auto' }}
          role="img" aria-label={`Protocol with ${states.size} states and ${protocol.transitions.length} transitions, initial state ${protocol.initial}`}>
          <defs>
            <marker id="sm-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0 0L10 5L0 10z" fill="var(--text-3)" />
            </marker>
            <marker id="sm-arrow-init" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0 0L10 5L0 10z" fill="var(--accent)" />
            </marker>
          </defs>

          {/* initial pointer */}
          {(() => {
            const p = pos.get(protocol.initial)!;
            return (
              <g>
                <circle cx={p.x - 30} cy={p.y + NODE_H / 2} r={5} fill="var(--accent)" />
                <line x1={p.x - 25} y1={p.y + NODE_H / 2} x2={p.x - 2} y2={p.y + NODE_H / 2} stroke="var(--accent)" strokeWidth={1.5} markerEnd="url(#sm-arrow-init)" />
              </g>
            );
          })()}

          {[...groups.values()].map((g) => {
            const a = pos.get(g.from)!;
            const b = pos.get(g.to)!;
            const label = g.labels.join(', ');
            if (g.from === g.to) {
              const cx = a.x + NODE_W / 2;
              const top = a.y;
              return (
                <g key={`${g.from}-${g.to}`}>
                  <path d={`M${cx - 16} ${top} C ${cx - 34} ${top - 46}, ${cx + 34} ${top - 46}, ${cx + 16} ${top}`} fill="none" stroke="var(--text-3)" strokeWidth={1.4} markerEnd="url(#sm-arrow)" />
                  <EdgeLabel x={cx} y={top - 42} text={label} />
                </g>
              );
            }
            const forward = (layer.get(g.to) ?? 0) > (layer.get(g.from) ?? 0);
            const x1 = forward ? a.x + NODE_W : a.x + NODE_W / 2;
            const y1 = forward ? a.y + NODE_H / 2 : a.y + NODE_H;
            const x2 = forward ? b.x : b.x + NODE_W / 2;
            const y2 = forward ? b.y + NODE_H / 2 : b.y + NODE_H;
            const mx = (x1 + x2) / 2;
            const my = forward ? (y1 + y2) / 2 - 6 : Math.max(y1, y2) + 46;
            const d = forward
              ? `M${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`
              : `M${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2 + 2}`;
            return (
              <g key={`${g.from}-${g.to}`}>
                <path d={d} fill="none" stroke="var(--text-3)" strokeWidth={1.4} markerEnd="url(#sm-arrow)" />
                <EdgeLabel x={mx} y={forward ? my - 8 : my - 8} text={label} />
              </g>
            );
          })}

          {[...states].map((s) => {
            const p = pos.get(s)!;
            const initial = s === protocol.initial;
            const dead = unreachable.includes(s);
            return (
              <g key={s}>
                <rect x={p.x} y={p.y} width={NODE_W} height={NODE_H} rx={NODE_H / 2}
                  fill={initial ? 'var(--accent-weak)' : 'var(--surface)'}
                  stroke={dead ? 'var(--warn)' : initial ? 'var(--accent)' : 'var(--border-strong)'} strokeWidth={1.5}
                  strokeDasharray={dead ? '4 3' : undefined} />
                <text x={p.x + NODE_W / 2} y={p.y + NODE_H / 2 + 4} textAnchor="middle" fill="var(--text)" fontFamily="var(--mono)" fontSize={12.5} fontWeight={600}>{s}</text>
              </g>
            );
          })}
        </svg>
      </div>
      <div className="row wrap" style={{ gap: 6 }}>
        <span className="muted" style={{ fontSize: 12 }}>Messages not listed in a transition are protocol violations in every state.</span>
        {unused.map((m) => <span key={m} className="chip chip-bad">{m} · never legal</span>)}
        {unreachable.map((s) => <span key={s} className="badge badge-warn">{s} unreachable</span>)}
      </div>
    </div>
  );
}

function EdgeLabel({ x, y, text }: { x: number; y: number; text: string }) {
  const w = text.length * 7 + 14;
  return (
    <g>
      <rect x={x - w / 2} y={y - 12} width={w} height={18} rx={4} fill="var(--surface-3)" stroke="var(--border)" />
      <text x={x} y={y + 1} textAnchor="middle" fill="var(--accent)" fontFamily="var(--mono)" fontSize={11} fontWeight={600}>{text}</text>
    </g>
  );
}
