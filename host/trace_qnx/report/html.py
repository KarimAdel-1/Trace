"""Render a run as a standalone HTML evidence report.

The report is a single file with inline CSS, inline SVG and one tiny inline script (it expands
the event log when an evidence link is followed). Nothing is fetched (no fonts, images or
external scripts), so it can be attached to a ticket or archived as-is. Every evidence
reference is an anchor (``#seq-N``) into the full event log at the end of the document.

Section order: header (target, verdict), summary, expectations, violations (grouped by rule and
message; expected vs observed, raw and decoded payload of the evidence), reply latency (table +
chart), run timeline, AI hypotheses (clearly separated and labelled), full event log.
"""

from __future__ import annotations

import html
import math
from datetime import datetime, timezone
from typing import Any, Iterable

from trace_qnx import __version__
from trace_qnx.report._logo import LOGO_SVG
from trace_qnx.verdict import reply_latencies

MAX_LOG_ROWS = 20000
MAX_VIOLATION_CARDS = 200
MAX_CHART_POINTS = 4000

# Categorical slots 1-3 (validated all-pairs for scatter) + status critical for deadline overruns.
SERIES = ("#257de0", "#f47230", "#00b894")
OTHER_SERIES = "#8a8a8a"
CRITICAL = "#dc3c3d"
GOOD_TEXT = "#006c10"


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


# ---------------------------------------------------------------------------- formatting

def fmt_t(t_ns: object) -> str:
    """Run-relative time, e.g. ``2.004135 s``."""
    if not isinstance(t_ns, (int, float)):
        return ""
    return f"{t_ns / 1e9:.6f} s"


def fmt_lat(ns: float | int | None) -> str:
    if ns is None:
        return "-"
    us = ns / 1000.0
    if us >= 1000:
        return f"{us / 1000:.3f} ms"
    return f"{us:.1f} µs"


def fmt_us(us: float | int | None) -> str:
    return "-" if us is None else fmt_lat(us * 1000)


def seq_link(seq: object) -> str:
    if not isinstance(seq, int):
        return ""
    return f'<a class="seq" href="#seq-{seq}">#{seq}</a>'


def seq_links(seqs: Iterable[object]) -> str:
    links = [seq_link(s) for s in seqs]
    return " ".join(x for x in links if x) or '<span class="muted">none</span>'


def endpoint(ep: object) -> str:
    if not isinstance(ep, dict):
        return "?"
    comp = ep.get("comp") or "?"
    bits = [str(comp)]
    if ep.get("pid") not in (None, -1):
        bits.append(f"pid {ep.get('pid')}")
    if ep.get("prio") not in (None, -1):
        bits.append(f"prio {ep.get('prio')}")
    return f"{bits[0]} ({', '.join(bits[1:])})" if len(bits) > 1 else bits[0]


def summarize(ev: dict) -> str:
    """One-line human description of an event (plain text, escape before use)."""
    kind = ev.get("kind")
    if kind == "msg":
        return (f"{endpoint(ev.get('src'))} → {ev.get('service')} {ev.get('msg_id')} "
                f"type 0x{int(ev.get('type') or 0):04x}, {ev.get('size')} B, corr {ev.get('corr')}")
    if kind == "reply":
        return (f"{ev.get('msg_id')} for corr {ev.get('corr')} after {fmt_lat(ev.get('latency_ns'))}, "
                f"status {ev.get('status')}")
    if kind == "pulse":
        interval = f", interval {fmt_lat(ev.get('interval_ns'))}" if ev.get("interval_ns") is not None else ""
        return (f"{endpoint(ev.get('src'))} → {ev.get('service')} {ev.get('pulse_id')} code {ev.get('code')} "
                f"value {ev.get('value')}{interval}")
    if kind == "violation":
        return f"[{ev.get('severity')}] {ev.get('rule')}: {ev.get('message')}"
    if kind == "component":
        extra = f", exit {ev.get('exit_status')}" if ev.get("exit_status") is not None else ""
        prio = f", prio {ev.get('priority')}" if ev.get("priority") is not None else ""
        return f"{ev.get('comp')} {ev.get('state')} (pid {ev.get('pid')}{prio}{extra})"
    if kind == "fault":
        return f"{ev.get('fault_kind')} on {ev.get('service')} {ev.get('msg_id')} value {ev.get('value')}"
    if kind == "stub_reply":
        return f"stub replied {ev.get('msg_id')} on {ev.get('service')} for corr {ev.get('corr')}"
    if kind == "mark":
        return str(ev.get("label"))
    if kind == "trace":
        size = f", {ev.get('nbytes')} bytes" if ev.get("nbytes") is not None else ""
        return f"kernel trace {ev.get('state')}: {ev.get('path')}{size}"
    if kind == "log":
        return f"[{ev.get('level')}] {ev.get('text')}"
    if kind == "run_start":
        return f"scenario {ev.get('scenario')}, contracts {', '.join(ev.get('contracts') or [])}"
    if kind == "run_end":
        stats = ev.get("stats") or {}
        return (f"reason {ev.get('reason')}: {stats.get('msgs', 0)} msgs, {stats.get('replies', 0)} replies, "
                f"{stats.get('pulses', 0)} pulses, {stats.get('violations', 0)} violations")
    return ""


# ---------------------------------------------------------------------------- statistics

def _percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return math.nan
    k = (len(sorted_values) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return sorted_values[int(k)]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def latency_stats(events: list[dict], deadlines_us: dict[str, int] | None = None) -> list[dict]:
    """Per request message: count, min/p50/p95/p99/max latency (ns), deadline and overruns."""
    deadlines_us = deadlines_us or {}
    groups: dict[str, list[dict]] = {}
    for req, ev in reply_latencies(events):
        groups.setdefault(req, []).append(ev)
    out = []
    for msg_id in sorted(groups):
        evs = groups[msg_id]
        lat = sorted(float(e["latency_ns"]) for e in evs)
        deadline = deadlines_us.get(msg_id)
        over = [e for e in evs if deadline is not None and e["latency_ns"] > deadline * 1000]
        worst = max(evs, key=lambda e: e["latency_ns"])
        out.append({"msg_id": msg_id, "service": evs[0].get("service"), "count": len(evs),
                    "min_ns": lat[0], "p50_ns": _percentile(lat, 0.5), "p95_ns": _percentile(lat, 0.95),
                    "p99_ns": _percentile(lat, 0.99), "max_ns": lat[-1], "max_seq": worst.get("seq"),
                    "deadline_us": deadline, "over": len(over),
                    "over_seqs": [e.get("seq") for e in over]})
    return out


def _deadlines(run: dict, verdict: dict | None) -> dict[str, int]:
    meta = run.get("meta") or {}
    deadlines = dict(meta.get("deadlines_us") or {})
    if not deadlines and run.get("scenario_yaml"):
        # Fall back to the scenario's own max_latency_us expectations.
        try:
            from trace_qnx.scenario import compile_scenario
            model = compile_scenario(run["scenario_yaml"]).model or {}
            for e in model.get("expect") or []:
                if e.get("kind") == "max_latency_us":
                    deadlines.setdefault(e["message"], e["value"])
        except Exception:
            pass
    return deadlines


# ---------------------------------------------------------------------------- SVG chart

def _nice_step(span: float, target_ticks: int = 5) -> float:
    if span <= 0:
        return 1.0
    raw = span / target_ticks
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def latency_chart(events: list[dict], deadlines_us: dict[str, int], duration_ns: int | None) -> str:
    """Inline SVG scatter: reply latency (ms) over run time (s), one colour per request message."""
    pairs = reply_latencies(events)
    if not pairs:
        return ""
    by_msg: dict[str, list[dict]] = {}
    for req, ev in pairs:
        by_msg.setdefault(req, []).append(ev)
    # Colour follows the entity: the busiest messages take slots 1..3, the rest fold into "other".
    ordered = sorted(by_msg, key=lambda m: (-len(by_msg[m]), m))
    colors = {m: SERIES[i] if i < len(SERIES) else OTHER_SERIES for i, m in enumerate(ordered)}

    w, h = 960, 320
    ml, mr, mt, mb = 64, 20, 18, 44
    pw, ph = w - ml - mr, h - mt - mb
    t_max = max([duration_ns or 0] + [int(ev.get("t_ns") or 0) for _, ev in pairs]) / 1e9 or 1.0
    lat_max = max(ev["latency_ns"] for _, ev in pairs) / 1e6
    dl_max = max([deadlines_us[m] / 1000.0 for m in by_msg if m in deadlines_us] or [0])
    y_top = max(lat_max, dl_max) * 1.15 or 1.0
    x_step, y_step = _nice_step(t_max), _nice_step(y_top)
    x_top = math.ceil(t_max / x_step) * x_step
    y_top = math.ceil(y_top / y_step) * y_step

    def sx(t_s: float) -> float:
        return ml + pw * (t_s / x_top)

    def sy(ms: float) -> float:
        return mt + ph * (1 - ms / y_top)

    parts = [f'<svg class="chart" viewBox="0 0 {w} {h}" role="img" aria-labelledby="lat-title lat-desc" '
             f'xmlns="http://www.w3.org/2000/svg">',
             '<title id="lat-title">Reply latency over run time</title>',
             f'<desc id="lat-desc">{len(pairs)} replies; dashed lines are contract deadlines. '
             f'The latency table above lists the same data.</desc>']
    # Grid + ticks
    y = 0.0
    while y <= y_top + 1e-9:
        py = sy(y)
        parts.append(f'<line class="grid" x1="{ml}" x2="{w - mr}" y1="{py:.1f}" y2="{py:.1f}"/>')
        parts.append(f'<text class="tick" x="{ml - 8}" y="{py + 4:.1f}" text-anchor="end">{y:g}</text>')
        y += y_step
    x = 0.0
    while x <= x_top + 1e-9:
        px = sx(x)
        parts.append(f'<text class="tick" x="{px:.1f}" y="{h - mb + 18}" text-anchor="middle">{x:g}</text>')
        x += x_step
    parts.append(f'<line class="axis" x1="{ml}" x2="{w - mr}" y1="{sy(0):.1f}" y2="{sy(0):.1f}"/>')
    parts.append(f'<text class="axis-title" x="{ml + pw / 2:.0f}" y="{h - 6}" text-anchor="middle">run time (s)</text>')
    parts.append(f'<text class="axis-title" transform="translate(16 {mt + ph / 2:.0f}) rotate(-90)" '
                 f'text-anchor="middle">latency (ms)</text>')

    # Deadlines
    for m in ordered:
        if m in deadlines_us:
            py = sy(deadlines_us[m] / 1000.0)
            parts.append(f'<line class="deadline" x1="{ml}" x2="{w - mr}" y1="{py:.1f}" y2="{py:.1f}" '
                         f'stroke="{colors[m]}"/>')
            parts.append(f'<text class="dl-label" x="{w - mr - 4}" y="{py - 5:.1f}" text-anchor="end">'
                         f'{esc(m)} deadline {fmt_us(deadlines_us[m])}</text>')

    # Points (downsampled if huge, but every overrun is always drawn)
    for m in ordered:
        evs = by_msg[m]
        limit_ns = deadlines_us[m] * 1000 if m in deadlines_us else None
        stride = max(1, math.ceil(len(evs) * len(ordered) / MAX_CHART_POINTS))
        for i, ev in enumerate(evs):
            over = limit_ns is not None and ev["latency_ns"] > limit_ns
            if not over and i % stride:
                continue
            px, py = sx(int(ev.get("t_ns") or 0) / 1e9), sy(ev["latency_ns"] / 1e6)
            tip = f"#{ev.get('seq')} {m} {fmt_lat(ev['latency_ns'])} at {fmt_t(ev.get('t_ns'))}"
            if over:
                tip += " - exceeds deadline"
                parts.append(f'<a href="#seq-{ev.get("seq")}"><circle class="over" cx="{px:.1f}" cy="{py:.1f}" '
                             f'r="6.5" stroke="{CRITICAL}"/><circle cx="{px:.1f}" cy="{py:.1f}" r="4" '
                             f'fill="{colors[m]}" class="pt"><title>{esc(tip)}</title></circle></a>')
            else:
                parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{colors[m]}" class="pt">'
                             f'<title>{esc(tip)}</title></circle>')
    parts.append("</svg>")

    legend = ['<div class="legend">']
    shown_other = False
    for m in ordered:
        if colors[m] == OTHER_SERIES:
            if shown_other:
                continue
            shown_other = True
            label = "other messages"
        else:
            label = m
        legend.append(f'<span><i class="sw" style="background:{colors[m]}"></i>{esc(label)}</span>')
    if any(m in deadlines_us for m in ordered):
        legend.append(f'<span><i class="ring" style="border-color:{CRITICAL}"></i>reply exceeds deadline '
                      f'(click to jump to evidence)</span>')
    legend.append("</div>")
    return "".join(parts) + "".join(legend)


# ---------------------------------------------------------------------------- payloads

def hex_dump(payload_hex: str | None, size: int | None = None) -> str:
    if not payload_hex:
        return '<span class="muted">no payload recorded</span>'
    try:
        data = bytes.fromhex(payload_hex)
    except ValueError:
        return f'<code>{esc(payload_hex)}</code>'
    rows = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        cells = "".join(f"<td>{b:02x}</td>" for b in chunk) + "<td></td>" * (16 - len(chunk))
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        rows.append(f'<tr><th>{off:04x}</th>{cells}<td class="txt">{esc(ascii_part)}</td></tr>')
    note = ""
    if size and size > len(data):
        note = (f'<div class="muted small">{size - len(data)} more bytes not captured '
                f'(evidence keeps the first {len(data)})</div>')
    return f'<div class="hex"><table>{"".join(rows)}</table>{note}</div>'


def decoded_table(decoded: object, highlight: str | None = None) -> str:
    if not isinstance(decoded, dict) or not decoded:
        return ""
    rows = []
    for name, value in decoded.items():
        cls = ' class="hl"' if highlight and name == highlight else ""
        shown = f"{value:.6g}" if isinstance(value, float) else value
        rows.append(f"<tr{cls}><th>{esc(name)}</th><td>{esc(shown)}</td></tr>")
    return f'<table class="decoded"><tbody>{"".join(rows)}</tbody></table>'


# ---------------------------------------------------------------------------- sections

def _status(passed: bool | None) -> str:
    if passed is None:
        return '<span class="status pending">○ pending</span>'
    if passed:
        return '<span class="status pass">✓ PASS</span>'
    return '<span class="status fail">✗ FAIL</span>'


def _header(run: dict, verdict: dict, events: list[dict]) -> str:
    run_start = next((e for e in events if e.get("kind") == "run_start"), {})
    info = run.get("target_info") or run_start.get("target") or {}
    target_bits = []
    for key in ("agent", "version", "os", "release", "arch", "hostname"):
        if info.get(key):
            target_bits.append(f"<dt>{esc(key)}</dt><dd>{esc(info[key])}</dd>")
    contracts = run_start.get("contracts") or list(((run.get("meta") or {}).get("contracts") or {}).keys())
    meta_rows = [
        ("Run", f"<code>{esc(run.get('run_id'))}</code>"),
        ("Scenario", esc(run.get("scenario"))),
        ("Target", esc(run.get("target"))),
        ("Contracts", esc(", ".join(contracts)) or "-"),
        ("Started", esc(run.get("started_at"))),
        ("Finished", esc(run.get("finished_at") or "-")),
    ]
    rows = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in meta_rows)
    passed = verdict.get("passed") if verdict else None
    summary = esc((verdict or {}).get("summary") or "")
    error = (verdict or {}).get("error")
    err_html = f'<p class="error-box">Run error: {esc(error)}</p>' if error else ""
    return f"""
<header class="top">
  <div class="brand">{LOGO_SVG}<span>evidence report</span></div>
  <div class="verdict {'v-pass' if passed else 'v-fail' if passed is False else 'v-pending'}">
    {_status(passed)}<div class="vsum">{summary}</div>
  </div>
</header>
<h1>{esc(run.get('scenario'))}</h1>
{err_html}
<section class="meta-grid">
  <dl class="meta">{rows}</dl>
  <dl class="meta target"><dt class="th" colspan="2">Target</dt>{''.join(target_bits) or '<dd class="muted">no target info</dd>'}</dl>
</section>"""


def _summary_cards(events: list[dict]) -> str:
    counts = {k: 0 for k in ("msg", "reply", "pulse", "violation")}
    errors = 0
    for e in events:
        k = e.get("kind")
        if k in counts:
            counts[k] += 1
        if k == "violation" and e.get("severity", "error") == "error":
            errors += 1
    t_end = max([int(e.get("t_ns") or 0) for e in events] or [0])
    cards = [("Messages", counts["msg"]), ("Replies", counts["reply"]), ("Pulses", counts["pulse"]),
             ("Violations", f"{counts['violation']}" + (f" ({errors} error)" if counts["violation"] else "")),
             ("Duration", f"{t_end / 1e9:.2f} s"), ("Events", len(events))]
    return '<section class="cards">' + "".join(
        f'<div class="card"><div class="cv">{esc(v)}</div><div class="cl">{esc(k)}</div></div>' for k, v in cards
    ) + "</section>"


EVIDENCE_LINKS_SHOWN = 12


def _evidence_cell(seqs: list) -> str:
    """The first few evidence links of an expectation; the rest are summarised as a count."""
    shown = seq_links(seqs[:EVIDENCE_LINKS_SHOWN])
    if len(seqs) > EVIDENCE_LINKS_SHOWN:
        shown += f' <span class="muted small">+{len(seqs) - EVIDENCE_LINKS_SHOWN} more</span>'
    return shown


def _expectations(verdict: dict | None) -> str:
    exps = (verdict or {}).get("expectations") or []
    if not exps:
        return '<section><h2>Expectations</h2><p class="muted">No verdict has been computed for this run.</p></section>'
    rows = "".join(
        f"<tr><td>{_status(e.get('passed'))}</td><td>{esc(e.get('text'))}</td><td>{esc(e.get('detail'))}</td>"
        f"<td class='ev'>{_evidence_cell(e.get('evidence') or [])}</td></tr>" for e in exps)
    return f"""<section><h2>Expectations</h2>
<table class="grid-table"><thead><tr><th>Result</th><th>Expectation</th><th>Detail</th><th>Evidence</th></tr></thead>
<tbody>{rows}</tbody></table></section>"""


def group_violations(events: list[dict]) -> list[dict]:
    """Violations grouped by (rule, service, msg_id) in order of first occurrence.

    ``[{rule, service, msg_id, severity, count, first_t_ns, last_t_ns, items:[violation events]}]``.
    A run with one systematic defect can produce hundreds of identical violations; grouping keeps
    rarer, different findings (often the interesting ones) visible.
    """
    groups: dict[tuple, dict] = {}
    for v in events:
        if v.get("kind") != "violation":
            continue
        key = (v.get("rule"), v.get("service"), v.get("msg_id"))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"rule": v.get("rule"), "service": v.get("service"), "msg_id": v.get("msg_id"),
                               "severity": v.get("severity", "error"), "count": 0,
                               "first_t_ns": v.get("t_ns"), "last_t_ns": v.get("t_ns"), "items": []}
        g["count"] += 1
        g["last_t_ns"] = v.get("t_ns")
        if v.get("severity", "error") == "error":
            g["severity"] = "error"
        g["items"].append(v)
    return list(groups.values())


def _violation_card(v: dict, by_seq: dict[int, dict]) -> str:
    evidence_html = []
    for s in v.get("evidence") or []:
        ev = by_seq.get(s)
        if not ev or ev.get("kind") not in ("msg", "reply", "pulse"):
            continue
        evidence_html.append(
            f'<div class="evidence"><div class="evh">{seq_link(s)} {esc(ev.get("kind"))} '
            f'{esc(ev.get("msg_id") or ev.get("pulse_id") or "")} at {esc(fmt_t(ev.get("t_ns")))} '
            f'<span class="muted">{esc(summarize(ev))}</span></div>'
            f'<div class="payload">{hex_dump(ev.get("payload_hex"), ev.get("size")) if ev.get("kind") != "pulse" else ""}'
            f'{decoded_table(ev.get("decoded"), v.get("field"))}</div></div>')
    sev = v.get("severity", "error")
    sev_label = "⚠ warning" if sev == "warning" else "✗ error"
    field = f' field <code>{esc(v.get("field"))}</code>' if v.get("field") else ""
    return f"""
<article class="violation sev-{esc(sev)}" id="v-{esc(v.get('seq'))}">
  <div class="vh"><span class="rule">{esc(v.get('rule'))}</span>
    <span class="sev">{sev_label}</span>
    <span class="where">{esc(v.get('service'))} · {esc(v.get('msg_id'))}{field}</span>
    <span class="when">{seq_link(v.get('seq'))} at {esc(fmt_t(v.get('t_ns')))}</span></div>
  <p class="vmsg">{esc(v.get('message'))}</p>
  <div class="eo"><div><div class="lbl">Expected</div><code>{esc(v.get('expected'))}</code></div>
    <div><div class="lbl">Observed</div><code class="obs">{esc(v.get('observed'))}</code></div>
    <div><div class="lbl">Evidence</div>{seq_links(v.get('evidence') or [])}</div></div>
  {''.join(evidence_html)}
</article>"""


def _why(items: list[dict]) -> str:
    """Scheduling behind the late replies, from the kernel trace (see trace_qnx.why)."""
    if not items:
        return ""
    blocks = []
    for r in items:
        lanes = r["lanes"]
        lo, hi = lanes["from_us"], lanes["to_us"]
        left, width, row = 170, 900, 24
        height = row * len(lanes["threads"]) + 26

        def x(us: float, lo=lo, hi=hi) -> float:
            return left + (us - lo) / (hi - lo) * (width - left)

        svg = []
        for i, lane in enumerate(lanes["threads"]):
            y = i * row + 4
            prios = [s["priority"] for s in lane["segments"] if s["state"] != "blocked"]
            svg.append(f'<text x="{left - 10}" y="{y + 12}" text-anchor="end">{esc(lane["process"])} '
                       f'<tspan class="p">{esc(max(prios, key=prios.count)) if prios else ""}</tspan></text>')
            for s in lane["segments"]:
                a, w = x(s["from_us"]), max(0.6, x(s["to_us"]) - x(s["from_us"]))
                if s["state"] == "blocked":
                    svg.append(f'<rect class="blocked" x="{a:.1f}" y="{y}" width="{w:.1f}" height="16"/>'
                               + (f'<text x="{a + w / 2:.1f}" y="{y + 12}" text-anchor="middle" class="t">waiting '
                                  f'{esc(s["what"])}</text>' if w > 8 * len(s["what"]) + 70 else ""))
                    continue
                kind = "own" if lane["process"] in ("trace-agent", "tracelogger") else lane["role"]
                svg.append(f'<rect class="{esc(s["state"])} {esc(kind)}" x="{a:.1f}" width="{w:.1f}" '
                           + (f'y="{y}" height="16"/>' if s["state"] == "running" else f'y="{y + 5}" height="6"/>'))
        for us, label in ((0, "sent"), (r.get("deadline_us"), "deadline"), (lanes["end_us"], "back in " + r["client"])):
            if us is not None and lo <= us <= hi:
                svg.append(f'<line x1="{x(us):.1f}" x2="{x(us):.1f}" y1="0" y2="{height - 20}" class="at"/>'
                           f'<text x="{x(us):.1f}" y="{height - 6}" text-anchor="middle" class="t">{esc(label)} '
                           f'{us / 1000:.1f} ms</text>')
        more = (f' The same cause explains {r["count"]} late {esc(r["message"])} replies in this run.'
                if r.get("count", 1) > 1 else "")
        blocks.append(f'<article class="why"><p class="vmsg"><b>{esc(r["sentence"])}</b></p>'
                      f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(r["sentence"])}">{"".join(svg)}</svg>'
                      f'<p class="muted">{seq_link(r["violation_seq"])} {esc(r["message"])}: {fmt_us(r["kernel_us"])} in the '
                      f'kernel trace, {fmt_us(r["trace_us"])} measured by Trace. {esc(r["server"])} ran for '
                      f'{fmt_us(r["server_ran_us"])} and waited for the CPU for {fmt_us(r["ready_us"])}, of which '
                      f'{fmt_us(r["own_us"])} was Trace\'s own load.{more}</p></article>')
    return ('<section><h2>Why it was late</h2><p class="muted">Read from the QNX kernel trace of this run. Full bars: '
            'the thread was running. Thin bars: it was ready but another thread had the CPU. Dashed boxes: it was '
            'blocked, waiting for something else.</p>'
            + "".join(blocks) + "</section>")


CARDS_PER_GROUP = 3        # full violation cards per (rule, message); the rest are listed as links
MAX_GROUP_LINKS = 400


def _violations(events: list[dict], by_seq: dict[int, dict]) -> str:
    groups = group_violations(events)
    if not groups:
        return '<section><h2>Violations</h2><p class="ok-note">✓ No contract violations were observed.</p></section>'
    total = sum(g["count"] for g in groups)
    summary_rows = "".join(
        f"<tr><td><span class='rule'>{esc(g['rule'])}</span></td><td>{esc(g['msg_id'])}"
        f"<div class='muted small'>{esc(g['service'])}</div></td>"
        f"<td><span class='sev-chip sev-{esc(g['severity'])}'>{esc(g['severity'])}</span></td>"
        f"<td class='num'>{g['count']}</td><td class='num'>{esc(fmt_t(g['first_t_ns']))}</td>"
        f"<td class='num'>{esc(fmt_t(g['last_t_ns']))}</td>"
        f"<td><a href='#vg-{i}'>details</a></td></tr>" for i, g in enumerate(groups))
    parts = [f"""<section><h2>Violations <span class='count'>{total}</span></h2>
<table class="grid-table"><thead><tr><th>Rule</th><th>Message</th><th>Severity</th><th class="num">Count</th>
<th class="num">First</th><th class="num">Last</th><th></th></tr></thead><tbody>{summary_rows}</tbody></table>"""]
    cards_left = MAX_VIOLATION_CARDS
    for i, g in enumerate(groups):
        parts.append(f"<h3 id='vg-{i}'><span class='rule'>{esc(g['rule'])}</span> on {esc(g['msg_id'])} "
                     f"<span class='muted'>· {g['count']} occurrence{'s' if g['count'] != 1 else ''}</span></h3>")
        shown = g["items"][:min(CARDS_PER_GROUP, max(cards_left, 1))]
        cards_left -= len(shown)
        parts.extend(_violation_card(v, by_seq) for v in shown)
        rest = g["items"][len(shown):]
        if rest:
            links = seq_links(v.get("seq") for v in rest[:MAX_GROUP_LINKS])
            more = f" and {len(rest) - MAX_GROUP_LINKS} more in the event log" if len(rest) > MAX_GROUP_LINKS else ""
            parts.append(f"<p class='more-viol'><span class='muted'>{len(rest)} more identical-rule "
                         f"violation{'s' if len(rest) != 1 else ''}:</span> {links}{more}</p>")
    parts.append("</section>")
    return "".join(parts)


def _latency(events: list[dict], deadlines: dict[str, int]) -> str:
    stats = latency_stats(events, deadlines)
    if not stats:
        return '<section><h2>Reply latency</h2><p class="muted">No request/reply pairs were observed.</p></section>'
    rows = []
    for s in stats:
        ok = s["over"] == 0
        if s["deadline_us"] is None:
            over = '<span class="muted">no deadline</span>'
        elif ok:
            over = '<span class="status pass">✓ 0</span>'
        else:
            over = f'<span class="status fail">✗ {s["over"]}</span>'
        rows.append(
            f"<tr><td><b>{esc(s['msg_id'])}</b><div class='muted small'>{esc(s['service'])}</div></td>"
            f"<td class='num'>{s['count']}</td><td class='num'>{fmt_lat(s['min_ns'])}</td>"
            f"<td class='num'>{fmt_lat(s['p50_ns'])}</td><td class='num'>{fmt_lat(s['p95_ns'])}</td>"
            f"<td class='num'>{fmt_lat(s['p99_ns'])}</td>"
            f"<td class='num'>{fmt_lat(s['max_ns'])} {seq_link(s['max_seq'])}</td>"
            f"<td class='num'>{fmt_us(s['deadline_us'])}</td><td>{over}</td></tr>")
    duration = next((int(e.get("t_ns") or 0) for e in reversed(events) if e.get("kind") == "run_end"), None)
    return f"""<section><h2>Reply latency</h2>
<p class="muted">Measured from MsgSend start to reply received, in the sender's shim (no proxy hop).</p>
<table class="grid-table"><thead><tr><th>Request</th><th class="num">Replies</th><th class="num">Min</th>
<th class="num">p50</th><th class="num">p95</th><th class="num">p99</th><th class="num">Max</th>
<th class="num">Deadline</th><th>Over deadline</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<figure>{latency_chart(events, deadlines, duration)}</figure></section>"""


TIMELINE_KINDS = ("run_start", "component", "mark", "fault", "stub_reply", "trace", "log", "run_end")


def _timeline(events: list[dict]) -> str:
    items = [e for e in events if e.get("kind") in TIMELINE_KINDS and e.get("kind") != "stub_reply"]
    if not items:
        return ""
    rows = "".join(
        f"<tr><td class='num'>{seq_link(e.get('seq'))}</td><td class='num'>{esc(fmt_t(e.get('t_ns')))}</td>"
        f"<td><span class='kind k-{esc(e.get('kind'))}'>{esc(e.get('kind'))}</span></td>"
        f"<td>{esc(summarize(e))}</td></tr>" for e in items[:500])
    return f"""<section><h2>Run timeline</h2><p class="muted">Lifecycle, scenario marks, injected faults and agent
messages. Marks are also written into the kernel trace as TraceEvent user strings.</p>
<table class="grid-table compact"><thead><tr><th class="num">Seq</th><th class="num">Time</th><th>Kind</th>
<th>What</th></tr></thead><tbody>{rows}</tbody></table></section>"""


def _ai(ai: list | None) -> str:
    if not ai:
        return ""
    blocks = []
    for item in ai:
        payload = item.get("payload") if isinstance(item, dict) and "payload" in item else item
        if not isinstance(payload, dict):
            continue
        hyps = "".join(
            f"<li><span class='conf c-{esc(h.get('confidence'))}'>{esc(h.get('confidence'))} confidence</span> "
            f"{esc(h.get('text'))} <span class='cites'>cites {seq_links(h.get('evidence') or [])}</span></li>"
            for h in payload.get("hypotheses") or [] if isinstance(h, dict))
        steps = "".join(f"<li>{esc(s)}</li>" for s in payload.get("next_steps") or [])
        when = esc(item.get("created_at")) if isinstance(item, dict) and item.get("created_at") else ""
        kind = esc(item.get("kind")) if isinstance(item, dict) and item.get("kind") else "analysis"
        meta = f"{kind} · model {esc(payload.get('model') or 'unknown')}"
        if when:
            meta += f" · {when}"
        parts = [f'<div class="ai-block"><div class="ai-meta">{meta}</div>']
        if payload.get("summary"):
            parts.append(f"<p>{esc(payload.get('summary'))}</p>")
        if hyps:
            parts.append(f"<h4>Hypotheses</h4><ul class='hyps'>{hyps}</ul>")
        if steps:
            parts.append(f"<h4>Suggested next steps</h4><ol>{steps}</ol>")
        if payload.get("disclaimer"):
            parts.append(f"<p class='disclaimer'>{esc(payload.get('disclaimer'))}</p>")
        parts.append("</div>")
        blocks.append("".join(parts))
    if not blocks:
        return ""
    return f"""<section class="ai"><h2>AI-generated hypothesis — not evidence</h2>
<p class="ai-warning">The text below was written by a language model from the recorded evidence. It can be wrong.
It did not influence the verdict, which is computed deterministically. Check every cited event before acting on it.</p>
{''.join(blocks)}</section>"""


def _event_log(events: list[dict]) -> str:
    rows = []
    for e in events[:MAX_LOG_ROWS]:
        kind = e.get("kind")
        seq = e.get("seq")
        payload = ""
        if e.get("payload_hex"):
            ellipsis = "…" if len(e["payload_hex"]) > 64 else ""
            payload = f"<code class='small'>{esc(e['payload_hex'][:64])}{ellipsis}</code>"
        rows.append(f"<tr id='seq-{esc(seq)}' class='r-{esc(kind)}'><td class='num'>{esc(seq)}</td>"
                    f"<td class='num'>{esc(fmt_t(e.get('t_ns')))}</td>"
                    f"<td><span class='kind k-{esc(kind)}'>{esc(kind)}</span></td>"
                    f"<td>{esc(e.get('msg_id') or e.get('pulse_id') or e.get('rule') or '')}</td>"
                    f"<td>{esc(summarize(e))}</td><td>{payload}</td></tr>")
    more = ""
    if len(events) > MAX_LOG_ROWS:
        more = f"<p class='muted'>{len(events) - MAX_LOG_ROWS} further events omitted; use the API or Studio.</p>"
    return f"""<section class="log"><details id="event-log"><summary><h2>Full event log
<span class="count">{len(events)}</span></h2><span class="muted">click to expand — every #seq link points here</span></summary>
<table class="grid-table compact"><thead><tr><th class="num">Seq</th><th class="num">Time</th><th>Kind</th><th>Id</th>
<th>Description</th><th>Payload</th></tr></thead><tbody>{''.join(rows)}</tbody></table>{more}</details></section>"""


CSS = """
:root{--ink:#191919;--ink2:#666;--line:#e7e7e7;--axis:#c2c2c2;--page:#f9f9f9;--surface:#fff;
--good:#006c10;--crit:#dc3c3d;--warn:#9a6700;--accent:#1757ac}
*{box-sizing:border-box}
html{background:var(--page)}
body{margin:0;font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink)}
main{max-width:1120px;margin:0 auto;padding:28px 32px 64px;background:var(--surface);min-height:100vh;
box-shadow:0 0 0 1px rgba(11,11,11,.06)}
code,pre{font-family:inherit;font-variant-numeric:tabular-nums;font-size:13px}
a{color:var(--accent)}
h1{font-size:28px;margin:6px 0 14px;letter-spacing:-.01em}
h2{font-size:17px;margin:34px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line);display:inline-flex;gap:8px;align-items:center}
.why{border:1px solid var(--line,#8884);border-radius:8px;padding:12px 16px;margin:10px 0}
.why svg{width:100%;height:auto;font:12px system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}.why svg text{fill:currentColor}
.why .p,.why .t{opacity:.65}.why .t{font-size:11px}.why .at{stroke:currentColor;opacity:.45;stroke-dasharray:4 3}
.why rect{fill:#2a78d6}.why rect.other{fill:#d0661a}.why rect.own{fill:#8a94a2}.why rect.ready{opacity:.4}
.why rect.blocked{fill:none;stroke:currentColor;stroke-opacity:.4;stroke-dasharray:3 3}
section>h2{display:flex}
h4{margin:14px 0 6px;font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:var(--ink2)}
.muted{color:var(--ink2)}.small{font-size:12px}
.top{display:flex;justify-content:space-between;align-items:center;gap:16px;border-bottom:3px solid var(--ink);padding-bottom:12px}
.brand{display:flex;align-items:center;gap:12px;font-size:15px}.brand .logo{width:118px;height:auto}.brand span{font-weight:500;letter-spacing:.02em;color:var(--ink2)}
.verdict{display:flex;align-items:center;gap:12px;padding:8px 14px;border-radius:8px;border:1px solid var(--line)}
.v-pass{background:#eef8ef;border-color:#b9dfbf}.v-fail{background:#fdeeee;border-color:#f3c0c0}
.verdict .status{font-size:20px}.vsum{color:var(--ink2);font-size:13px}
.status{font-weight:700;white-space:nowrap}.status.pass{color:var(--good)}.status.fail{color:var(--crit)}.status.pending{color:var(--ink2)}
.meta-grid{display:grid;grid-template-columns:1.4fr 1fr;gap:16px}
dl.meta{display:grid;grid-template-columns:110px 1fr;margin:0;padding:12px 16px;border:1px solid var(--line);border-radius:8px;row-gap:3px}
dl.meta dt{color:var(--ink2)}dl.meta dd{margin:0;word-break:break-all}
dl.meta .th{grid-column:1/-1;font-weight:700;color:var(--ink);margin-bottom:4px}
.cards{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;margin-top:16px}
.card{border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.cv{font-size:20px;font-weight:700}.cl{color:var(--ink2);font-size:12px;text-transform:uppercase;letter-spacing:.05em}
table.grid-table{width:100%;border-collapse:collapse;font-size:13px}
.grid-table th{text-align:left;font-weight:600;color:var(--ink2);border-bottom:1px solid var(--axis);padding:6px 8px;white-space:nowrap}
.grid-table td{border-bottom:1px solid var(--line);padding:6px 8px;vertical-align:top}
.grid-table.compact td{padding:3px 8px}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.ev{max-width:260px}
a.seq{font-variant-numeric:tabular-nums;font-size:12px;text-decoration:none;background:#eef3fb;
border-radius:4px;padding:0 4px;margin-right:2px;white-space:nowrap}
.count{background:var(--ink);color:#fff;border-radius:10px;padding:0 8px;font-size:12px;font-weight:600}
.ok-note{color:var(--good);font-weight:600}
.error-box{background:#fdeeee;border:1px solid #f3c0c0;border-radius:8px;padding:10px 14px;color:#8f1d1d}
.violation{border:1px solid var(--line);border-left:4px solid var(--crit);border-radius:8px;padding:12px 16px;margin:12px 0;break-inside:avoid}
.violation.sev-warning{border-left-color:#d28e05}
.vh{display:flex;flex-wrap:wrap;gap:12px;align-items:baseline}
.rule{font-variant-numeric:tabular-nums;font-weight:700;font-size:14px}
.sev{font-weight:700;color:var(--crit);font-size:12px;text-transform:uppercase}.sev-warning .sev{color:var(--warn)}
.where{color:var(--ink2)}.when{margin-left:auto}
.vmsg{margin:6px 0 10px;font-size:14.5px}
.eo{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;background:#fafafa;border-radius:6px;padding:8px 12px}
.lbl{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink2)}
code.obs{color:var(--crit);font-weight:600}
.evidence{margin-top:10px;border-top:1px dashed var(--line);padding-top:8px}
.payload{display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap;margin-top:6px}
.hex{background:#f4f4f4;border-radius:6px;padding:8px 10px;overflow-x:auto}
.hex table{border-collapse:collapse;font-size:12.5px;line-height:1.5}
.hex td,.hex th{padding:0;min-width:21px;text-align:center;font-weight:400}
.hex th{color:var(--ink2);text-align:left;padding-right:10px}.hex td.txt{text-align:left;padding-left:12px;letter-spacing:.08em;white-space:pre}
table.decoded{border-collapse:collapse;font-size:12.5px}
.decoded th{text-align:left;color:var(--ink2);font-weight:500;padding:2px 12px 2px 0}
.decoded td{font-variant-numeric:tabular-nums;padding:2px 0}
.decoded tr.hl td,.decoded tr.hl th{color:var(--crit);font-weight:700}
figure{margin:16px 0 0}
svg.chart{width:100%;height:auto;display:block}
.chart .grid{stroke:var(--line);stroke-width:1}.chart .axis{stroke:var(--axis);stroke-width:1}
.chart .tick{fill:var(--ink2);font-size:11px;font-variant-numeric:tabular-nums}
.chart .axis-title{fill:var(--ink2);font-size:12px}
.chart .deadline{stroke-width:1.5;stroke-dasharray:6 4}
.chart .dl-label{fill:var(--ink);font-size:11.5px;font-weight:600}
.chart .pt{stroke:#fff;stroke-width:1.5}.chart .over{fill:none;stroke-width:2}
.legend{display:flex;gap:18px;flex-wrap:wrap;font-size:12.5px;color:var(--ink2);margin-top:6px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.sw{width:10px;height:10px;border-radius:50%;display:inline-block}
.ring{width:12px;height:12px;border-radius:50%;border:2px solid;display:inline-block}
.kind{font-variant-numeric:tabular-nums;font-size:11.5px;padding:0 5px;border-radius:4px;background:#f0f0f0}
.k-violation{background:#fdeeee;color:#8f1d1d}.k-fault{background:#fff4dc;color:#7a5200}.k-mark{background:#eef3fb;color:var(--accent)}
.k-component{background:#eef8ef;color:var(--good)}
tr.r-violation td{background:#fff8f8}
tr:target td{background:#fff6c7 !important}
.ai{border:2px dashed #b9a8f0;border-radius:10px;padding:4px 18px 14px;margin-top:34px;background:#fbfaff}
.ai h2{border:none;color:#4a32b8}
.ai-warning{font-weight:600;color:#4a32b8}
.ai-block{border-top:1px solid #e4defa;padding-top:8px;margin-top:8px}
.ai-meta{font-size:12px;color:var(--ink2)}
.conf{font-size:11px;text-transform:uppercase;font-weight:700;border-radius:4px;padding:0 5px;background:#eee}
.c-high{background:#e5f3e7}.c-medium{background:#fff1d6}.c-low{background:#f3f3f3}
.hyps li{margin-bottom:6px}.cites{font-size:12px;color:var(--ink2)}
.disclaimer{font-size:12px;color:var(--ink2);font-style:italic}
details summary{cursor:pointer;list-style:none;display:flex;align-items:baseline;gap:12px}
details summary::-webkit-details-marker{display:none}
.sim-banner{background:repeating-linear-gradient(135deg,#fff4dc,#fff4dc 12px,#fdeccc 12px,#fdeccc 24px);
border:1px solid #f0d49a;color:#7a5200;font-weight:700;border-radius:8px;padding:10px 14px;margin:14px 0}
.watermark{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;pointer-events:none;z-index:0}
.watermark span{transform:rotate(-28deg);font-size:150px;font-weight:900;letter-spacing:.08em;color:rgba(220,60,61,.075)}
h3{font-size:14.5px;margin:22px 0 4px;font-weight:600}
.sev-chip{font-size:11px;text-transform:uppercase;font-weight:700;border-radius:4px;padding:0 6px;
background:#fdeeee;color:#8f1d1d}.sev-chip.sev-warning{background:#fff4dc;color:var(--warn)}
.more-viol{font-size:12.5px;line-height:1.9;margin:6px 0 0}
footer{margin-top:48px;padding-top:12px;border-top:1px solid var(--line);color:var(--ink2);font-size:12px}
@media (max-width:820px){.cards{grid-template-columns:repeat(3,1fr)}.meta-grid,.eo{grid-template-columns:1fr}}
@media print{html{background:#fff}main{box-shadow:none;padding:0;max-width:none}a{color:var(--ink);text-decoration:none}
.violation,.card,figure{break-inside:avoid}h2{break-after:avoid}.watermark span{color:rgba(220,60,61,.12)}}
"""


def render_html(run: dict, events: list[dict], verdict: dict | None, ai: list | None = None,
                why: list[dict] | None = None) -> str:
    """The complete standalone HTML report for one run."""
    events = sorted(events, key=lambda e: e.get("seq") if isinstance(e.get("seq"), int) else 0)
    verdict = verdict or run.get("verdict") or {}
    simulated = bool(run.get("simulated")) or any(e.get("simulated") is True for e in events)
    by_seq = {e["seq"]: e for e in events if isinstance(e.get("seq"), int)}
    deadlines = _deadlines(run, verdict)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    sim_html = ""
    if simulated:
        sim_html = ('<div class="watermark" aria-hidden="true"><span>SIMULATED</span></div>'
                    '<div class="sim-banner">SIMULATED — these events were produced by the Trace simulator, '
                    'not observed on a QNX target. Use them to explore the workflow, not as evidence about '
                    'a real system.</div>')
    title = f"Trace report — {run.get('scenario')} — {'PASS' if verdict.get('passed') else 'FAIL'}"
    body = "".join([
        _header(run, verdict, events), sim_html, _summary_cards(events), _expectations(verdict),
        _why(why or []), _violations(events, by_seq), _latency(events, deadlines), _timeline(events), _ai(ai), _event_log(events),
    ])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="trace {esc(__version__)}">
<title>{esc(title)}</title>
<style>{CSS}</style></head>
<body><main>
{body}
<footer>Generated {esc(generated)} by Trace {esc(__version__)} from run <code>{esc(run.get('run_id'))}</code>.
Verdicts are computed deterministically from the recorded evidence. Trace produces engineering evidence,
not safety certification.</footer>
</main>{OPEN_LOG_SCRIPT}</body></html>
"""


# Evidence links point into the (collapsed) event log. This tiny inline script opens it when a
# #seq-N anchor is followed; without scripts the log can still be expanded by hand.
OPEN_LOG_SCRIPT = """<script>
(function(){function open(){var h=location.hash;if(h.indexOf('#seq-')!==0)return;
var row=document.getElementById(h.slice(1));var log=document.getElementById('event-log');
if(row&&log&&!log.open){log.open=true;row.scrollIntoView();}}
window.addEventListener('hashchange',open);open();})();
</script>"""
