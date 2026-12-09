"""YAML loading with line numbers, plus a small validating accessor layer.

PyYAML's ``safe_load`` throws away source positions, and its YAML 1.1 resolver turns plain
scalars such as ``on``/``off``/``yes`` into booleans, which is wrong for keys like the protocol
transition ``on:`` and for names. We therefore *compose* the node graph and build the Python
values ourselves:

* mapping keys are always the scalar text exactly as written;
* every mapping / sequence remembers the line of itself and of each key / item;
* the raw text of every scalar is kept, so name-typed values can bypass YAML 1.1 coercion and
  numbers such as ``1e3`` (a string in YAML 1.1) can still be accepted.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable

import yaml
from yaml.constructor import SafeConstructor
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from .diagnostics import DiagnosticSink


class YMap(dict):
    """A YAML mapping with source positions. Keys are the literal key text."""

    def __init__(self, line: int) -> None:
        super().__init__()
        self.line = line
        self.key_lines: dict[str, int] = {}
        self.raw: dict[str, str] = {}      # raw text of scalar values
        self.plain: dict[str, bool] = {}   # scalar value was written unquoted

    def line_of(self, key: str) -> int:
        return self.key_lines.get(key, self.line)


class YList(list):
    """A YAML sequence with source positions."""

    def __init__(self, line: int) -> None:
        super().__init__()
        self.line = line
        self.lines: list[int] = []
        self.raw: list[str | None] = []
        self.plain: list[bool] = []

    def line_at(self, index: int) -> int:
        return self.lines[index] if 0 <= index < len(self.lines) else self.line


def _line(node: Node) -> int:
    return node.start_mark.line + 1


MAX_NODES = 200_000      # values built per document; aliases (*ref) count each time they expand


class _TooLarge(Exception):
    pass


class _Builder:
    def __init__(self, sink: DiagnosticSink) -> None:
        self.sink = sink
        self.constructor = SafeConstructor()
        self.depth = 0
        self.nodes = 0

    def build(self, node: Node) -> Any:
        self.depth += 1
        self.nodes += 1
        try:
            if self.nodes > MAX_NODES:
                # "Billion laughs": a few lines of nested aliases expand to 10^8+ values.
                raise _TooLarge(_line(node))
            if self.depth > 64:
                self.sink.error(_line(node), "document nested too deeply")
                return None
            if isinstance(node, MappingNode):
                return self._mapping(node)
            if isinstance(node, SequenceNode):
                return self._sequence(node)
            return self._scalar(node)
        finally:
            self.depth -= 1

    def _scalar(self, node: Node) -> Any:
        try:
            return self.constructor.construct_object(node, deep=True)
        except Exception:  # e.g. malformed timestamps: keep the text
            return node.value

    def _mapping(self, node: MappingNode) -> YMap:
        out = YMap(_line(node))
        # Merge keys (<<) are rare in contracts; flatten them like PyYAML does.
        try:
            self.constructor.flatten_mapping(node)
        except Exception as exc:  # pragma: no cover - malformed merge
            self.sink.error(_line(node), f"invalid merge key: {exc}")
        for key_node, value_node in node.value:
            if not isinstance(key_node, ScalarNode):
                self.sink.error(_line(key_node), "mapping keys must be plain scalars")
                continue
            key = str(key_node.value)
            if key in out:
                self.sink.error(_line(key_node), f"duplicate key '{key}' (first defined on line {out.key_lines[key]})")
                continue
            out[key] = self.build(value_node)
            out.key_lines[key] = _line(key_node)
            if isinstance(value_node, ScalarNode):
                out.raw[key] = value_node.value
                out.plain[key] = value_node.style is None
        return out

    def _sequence(self, node: SequenceNode) -> YList:
        out = YList(_line(node))
        for item in node.value:
            out.append(self.build(item))
            out.lines.append(_line(item))
            if isinstance(item, ScalarNode):
                out.raw.append(item.value)
                out.plain.append(item.style is None)
            else:
                out.raw.append(None)
                out.plain.append(False)
        return out


def load_located(text: str, sink: DiagnosticSink) -> Any:
    """Parse one YAML document into YMap/YList/scalars. Returns None (with a diagnostic) on failure."""
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        line = mark.line + 1 if mark is not None else None
        problem = exc.problem or exc.context or "invalid YAML"
        sink.error(line, f"YAML syntax error: {problem}")
        return None
    except yaml.YAMLError as exc:
        sink.error(None, f"YAML error: {exc}")
        return None
    except RecursionError:
        sink.error(None, "YAML error: document nested too deeply")
        return None
    if node is None:
        sink.error(1, "document is empty")
        return None
    try:
        return _Builder(sink).build(node)
    except _TooLarge as exc:
        sink.error(exc.args[0], f"document too large: more than {MAX_NODES} values after expanding "
                                f"aliases (*refs)")
        return None


# ---------------------------------------------------------------------------- value helpers

_INT_TEXT = re.compile(r"^[-+]?(0x[0-9a-fA-F_]+|0o[0-7_]+|0b[01_]+|[0-9][0-9_]*)$")


def parse_number_text(text: str) -> int | float | None:
    """Parse a number written as text (decimal, 0x/0o/0b, or float incl. exponent form)."""
    t = text.strip()
    if not t:
        return None
    if _INT_TEXT.match(t):
        try:
            return int(t.replace("_", ""), 0)
        except ValueError:
            pass
    try:
        value = float(t)
    except ValueError:
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return value


def coerce_number(value: Any, raw: str | None) -> int | float | None:
    """A YAML value as an int/float, or None if it is not numeric. Booleans are not numbers."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, str):
        return parse_number_text(value)
    return None


def is_scalar(value: Any) -> bool:
    return not isinstance(value, (dict, list))


class Validator:
    """Typed accessors over YMap/YList that report problems to a DiagnosticSink."""

    def __init__(self, sink: DiagnosticSink) -> None:
        self.sink = sink

    # -- reporting
    def error(self, line: int | None, message: str) -> None:
        self.sink.error(line, message)

    def warning(self, line: int | None, message: str) -> None:
        self.sink.warning(line, message)

    # -- structure
    def check_keys(self, m: YMap, allowed: Iterable[str], where: str) -> None:
        allowed_set = set(allowed)
        for key in m:
            if key not in allowed_set:
                hint = _closest(key, allowed_set)
                extra = f" (did you mean '{hint}'?)" if hint else ""
                self.warning(m.line_of(key), f"unknown key '{key}' in {where}{extra}; it is ignored")

    def mapping(self, value: Any, line: int, what: str) -> YMap | None:
        if isinstance(value, YMap):
            return value
        self.error(line, f"{what} must be a mapping")
        return None

    def sequence(self, m: YMap, key: str, what: str) -> YList | None:
        """The list under ``key``; None if absent or null. Reports non-lists."""
        if key not in m or m[key] is None:
            return None
        value = m[key]
        if isinstance(value, YList):
            return value
        self.error(m.line_of(key), f"{what} must be a list")
        return None

    # -- scalars
    def name(self, m: YMap, key: str, what: str, *, required: bool = True,
             pattern: re.Pattern[str] | None = None, pattern_desc: str = "",
             maxlen: int = 63) -> str | None:
        """A name-like scalar taken verbatim from the source (no YAML 1.1 coercion)."""
        if key not in m or m[key] is None:
            if required:
                self.error(m.line, f"{what} is required ('{key}:')")
            return None
        value = m[key]
        line = m.line_of(key)
        if not is_scalar(value):
            self.error(line, f"{what} must be a scalar, not a {'mapping' if isinstance(value, dict) else 'list'}")
            return None
        text = m.raw.get(key, str(value)) if not isinstance(value, str) else value
        return self._check_name(text, line, what, pattern, pattern_desc, maxlen)

    def name_item(self, seq: YList, index: int, what: str, *, pattern: re.Pattern[str] | None = None,
                  pattern_desc: str = "", maxlen: int = 63) -> str | None:
        value = seq[index]
        line = seq.line_at(index)
        if value is None or not is_scalar(value):
            self.error(line, f"{what} must be a non-empty scalar")
            return None
        raw = seq.raw[index] if index < len(seq.raw) else None
        text = value if isinstance(value, str) else (raw if raw is not None else str(value))
        return self._check_name(text, line, what, pattern, pattern_desc, maxlen)

    def _check_name(self, text: str, line: int, what: str, pattern: re.Pattern[str] | None,
                    pattern_desc: str, maxlen: int) -> str | None:
        if text == "":
            self.error(line, f"{what} must not be empty")
            return None
        if pattern is not None and not pattern.match(text):
            self.error(line, f"{what} '{text}' is invalid: must match {pattern_desc or pattern.pattern}")
            return None
        if len(text) > maxlen:
            self.error(line, f"{what} '{text[:20]}...' is too long ({len(text)} > {maxlen} characters)")
            return None
        return text

    def text(self, m: YMap, key: str, what: str) -> str | None:
        """Free text (descriptions, labels). Numbers are converted to their source text."""
        if key not in m or m[key] is None:
            return None
        value = m[key]
        if not is_scalar(value):
            self.error(m.line_of(key), f"{what} must be text")
            return None
        if isinstance(value, str):
            return value
        return m.raw.get(key, str(value))

    def integer(self, m: YMap, key: str, what: str, *, required: bool = False,
                lo: int | None = None, hi: int | None = None) -> int | None:
        if key not in m or m[key] is None:
            if required:
                self.error(m.line, f"{what} is required ('{key}:')")
            return None
        line = m.line_of(key)
        num = coerce_number(m[key], m.raw.get(key))
        if num is None or (isinstance(num, float) and not num.is_integer()):
            self.error(line, f"{what} must be an integer, got {_show(m[key])}")
            return None
        num = int(num)
        if lo is not None and num < lo:
            self.error(line, f"{what} must be >= {lo}, got {num}")
            return None
        if hi is not None and num > hi:
            self.error(line, f"{what} must be <= {hi}, got {num}")
            return None
        return num

    def number(self, m: YMap, key: str, what: str, *, required: bool = False) -> int | float | None:
        if key not in m or m[key] is None:
            if required:
                self.error(m.line, f"{what} is required ('{key}:')")
            return None
        num = coerce_number(m[key], m.raw.get(key))
        if num is None:
            self.error(m.line_of(key), f"{what} must be a finite number, got {_show(m[key])}")
        return num

    def number_item(self, seq: YList, index: int, what: str) -> int | float | None:
        raw = seq.raw[index] if index < len(seq.raw) else None
        num = coerce_number(seq[index], raw)
        if num is None:
            self.error(seq.line_at(index), f"{what} must be a finite number, got {_show(seq[index])}")
        return num

    def boolean(self, m: YMap, key: str, what: str, default: bool) -> bool:
        if key not in m or m[key] is None:
            return default
        value = m[key]
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        self.error(m.line_of(key), f"{what} must be true or false, got {_show(value)}")
        return default


def _show(value: Any) -> str:
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, str):
        return f"'{value}'"
    return repr(value)


def _closest(word: str, options: set[str]) -> str | None:
    import difflib

    match = difflib.get_close_matches(word, sorted(options), n=1, cutoff=0.75)
    return match[0] if match else None
