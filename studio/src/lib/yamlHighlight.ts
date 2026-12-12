/*
 * Minimal line-wise YAML tokenizer for the contract editor's highlight layer.
 *
 * It only has to colour the subset of YAML that Trace contracts and scenarios use (block maps,
 * block sequences, flow maps/sequences, scalars, comments). It never changes the text: the
 * concatenated token texts of a line always equal the line, so the overlay stays aligned with
 * the textarea character for character.
 */

export type YamlTokenKind = 'key' | 'str' | 'num' | 'lit' | 'id' | 'com' | 'punct' | 'text';

export interface YamlToken {
  kind: YamlTokenKind;
  text: string;
}

const NUMBER = /^[-+]?(0x[0-9a-fA-F]+|\d+(\.\d+)?([eE][-+]?\d+)?|\.\d+)$/;
const LITERAL = /^(true|false|null|yes|no|on|off|~)$/i;
/** Message, reply and pulse ids are upper case in Trace contracts. */
const IDENT = /^[A-Z][A-Z0-9_]*$/;

function scalarKind(raw: string): YamlTokenKind {
  const v = raw.trim();
  if (!v) return 'text';
  if (NUMBER.test(v)) return 'num';
  if (LITERAL.test(v)) return 'lit';
  if (IDENT.test(v)) return 'id';
  return 'text';
}

/** Tokenize one line. Comments start at `#` at line start or after whitespace, outside quotes. */
export function tokenizeYamlLine(line: string): YamlToken[] {
  const out: YamlToken[] = [];
  const push = (kind: YamlTokenKind, text: string) => {
    if (!text) return;
    const last = out[out.length - 1];
    if (last && last.kind === kind) last.text += text;
    else out.push({ kind, text });
  };

  let i = 0;
  let expectKey = true; // at the start of a mapping entry (line start, after `- `, `{` or `,`)
  let flowDepth = 0;
  while (i < line.length) {
    const ch = line[i];

    if (ch === '#' && (i === 0 || /\s/.test(line[i - 1]))) {
      push('com', line.slice(i));
      break;
    }
    if (ch === ' ' || ch === '\t') {
      let j = i;
      while (j < line.length && (line[j] === ' ' || line[j] === '\t')) j++;
      push('text', line.slice(i, j));
      i = j;
      continue;
    }
    if (ch === '"' || ch === "'") {
      let j = i + 1;
      while (j < line.length && line[j] !== ch) j += line[j] === '\\' && ch === '"' ? 2 : 1;
      const s = line.slice(i, Math.min(j + 1, line.length));
      // a quoted key, e.g. "label": x
      const after = line.slice(i + s.length);
      if (expectKey && /^\s*:(\s|$)/.test(after)) push('key', s);
      else push('str', s);
      i += s.length;
      expectKey = false;
      continue;
    }
    if (ch === '-' && expectKey && (line[i + 1] === ' ' || i + 1 === line.length) && flowDepth === 0) {
      push('punct', '-');
      i += 1;
      continue;
    }
    if (ch === '{' || ch === '[') {
      flowDepth++;
      push('punct', ch);
      i += 1;
      expectKey = ch === '{';
      continue;
    }
    if (ch === '}' || ch === ']') {
      flowDepth = Math.max(0, flowDepth - 1);
      push('punct', ch);
      i += 1;
      continue;
    }
    if (ch === ',' && flowDepth > 0) {
      push('punct', ch);
      i += 1;
      expectKey = true;
      continue;
    }
    if (ch === ':' && (line[i + 1] === ' ' || i + 1 === line.length || (flowDepth > 0 && /[,}\]]/.test(line[i + 1] ?? '')))) {
      push('punct', ':');
      i += 1;
      expectKey = false;
      continue;
    }

    // a plain scalar: runs until a structural character for this context
    let j = i;
    while (j < line.length) {
      const c = line[j];
      if (c === ':' && (line[j + 1] === ' ' || j + 1 === line.length || (flowDepth > 0 && /[,}\]]/.test(line[j + 1] ?? '')))) break;
      if (c === '#' && /\s/.test(line[j - 1] ?? '')) break;
      if (flowDepth > 0 && /[,{}[\]]/.test(c)) break;
      j++;
    }
    const raw = line.slice(i, j);
    // trailing spaces before a comment belong to whitespace, not to the scalar
    const trimmed = raw.replace(/\s+$/, '');
    const isKey = line[j] === ':' && expectKey;
    push(isKey ? 'key' : scalarKind(trimmed), trimmed);
    push('text', raw.slice(trimmed.length));
    i = j;
    if (!isKey) expectKey = false;
  }
  return out;
}
