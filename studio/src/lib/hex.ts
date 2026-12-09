import { FIELD_TYPE_SIZE, type ContractField, type FieldType } from '../types';

export function hexToBytes(hex: string | undefined | null): Uint8Array {
  if (!hex) return new Uint8Array(0);
  const clean = hex.replace(/[^0-9a-fA-F]/g, '');
  const out = new Uint8Array(Math.floor(clean.length / 2));
  for (let i = 0; i < out.length; i++) out[i] = parseInt(clean.substr(i * 2, 2), 16);
  return out;
}

export function bytesToHex(bytes: Uint8Array): string {
  let s = '';
  for (const b of bytes) s += b.toString(16).padStart(2, '0');
  return s;
}

export function fieldSize(t: FieldType | string): number {
  return FIELD_TYPE_SIZE[t as FieldType] ?? 1;
}

/** Decode one little-endian field from raw bytes, or null if it lies outside the payload. */
export function decodeField(bytes: Uint8Array, f: Pick<ContractField, 'offset' | 'type'>): number | null {
  const size = fieldSize(f.type);
  if (f.offset + size > bytes.length) return null;
  const dv = new DataView(bytes.buffer, bytes.byteOffset + f.offset, size);
  switch (f.type) {
    case 'u8': return dv.getUint8(0);
    case 'i8': return dv.getInt8(0);
    case 'u16': return dv.getUint16(0, true);
    case 'i16': return dv.getInt16(0, true);
    case 'u32': return dv.getUint32(0, true);
    case 'i32': return dv.getInt32(0, true);
    case 'f32': return dv.getFloat32(0, true);
    case 'f64': return dv.getFloat64(0, true);
    case 'u64': return Number(dv.getBigUint64(0, true));
    case 'i64': return Number(dv.getBigInt64(0, true));
    default: return null;
  }
}

/** Printable ASCII column for a hex dump. */
export function asciiOf(b: number): string {
  return b >= 0x20 && b < 0x7f ? String.fromCharCode(b) : '·';
}
