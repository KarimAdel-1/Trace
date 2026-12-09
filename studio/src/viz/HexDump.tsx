/* Raw payload hex dump with contract-field highlighting (16 bytes per row, little-endian data). */
import { asciiOf } from '../lib/hex';

export interface HexField {
  name: string;
  offset: number;
  size: number;
  bad?: boolean;
}

export function HexDump({ bytes, fields, hot, onHover, declaredSize }: {
  bytes: Uint8Array;
  fields: HexField[];
  hot: string | null;
  onHover: (name: string | null) => void;
  declaredSize?: number;
}) {
  if (!bytes.length) return <div className="muted mono" style={{ fontSize: 12 }}>No payload captured.</div>;
  const owner: (HexField | null)[] = new Array(bytes.length).fill(null);
  const colour = new Map<string, number>();
  fields.forEach((f, i) => {
    colour.set(f.name, i % 4);
    for (let b = f.offset; b < f.offset + f.size && b < bytes.length; b++) owner[b] = f;
  });
  const rows: number[] = [];
  for (let o = 0; o < bytes.length; o += 16) rows.push(o);
  return (
    <div className="hexdump" role="table" aria-label={`Payload, ${bytes.length} bytes`} onMouseLeave={() => onHover(null)}>
      {rows.map((o) => (
        <div className="hex-line" key={o} role="row">
          <span className="hex-off">{o.toString(16).padStart(4, '0')}</span>
          <span className="hex-bytes">
            {Array.from(bytes.slice(o, o + 16)).map((b, i) => {
              const idx = o + i;
              const f = owner[idx];
              const hdr = !f && idx < 2;
              const cls = ['hex-b'];
              if (i === 8) cls.push('gap8');
              if (f) {
                cls.push('in-field', `f${colour.get(f.name)}`);
                if (f.bad) cls.push('bad');
                if (hot === f.name) cls.push('hot');
              } else if (hdr) cls.push('hdr');
              return (
                <span key={i} className={cls.join(' ')} onMouseEnter={() => onHover(f ? f.name : hdr ? '__type' : null)}
                  title={f ? `${f.name} @${f.offset} (${f.size} B)` : hdr ? 'u16 message type header' : `byte ${idx}`}>
                  {b.toString(16).padStart(2, '0')}
                </span>
              );
            })}
          </span>
          <span className="hex-ascii">{Array.from(bytes.slice(o, o + 16)).map(asciiOf).join('')}</span>
        </div>
      ))}
      {declaredSize !== undefined && declaredSize > bytes.length && (
        <div className="dim" style={{ fontSize: 11, marginTop: 4 }}>
          showing {bytes.length} of {declaredSize} bytes (events carry at most 256 bytes)
        </div>
      )}
    </div>
  );
}
