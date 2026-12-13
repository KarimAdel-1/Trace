"""``trace demo``: real QNX runs, recorded, in a throwaway workspace that Studio can open.

Most people who want to look at Trace have no QNX target. The simulator shows the workflow, but it
has no kernel, so it cannot show why a reply was late. The recording in ``demo_data`` holds complete
runs from a QNX 8.0 kernel: every event, the verdicts, the priority map and the AI experiments. A
kernel trace is 40 MB per run, so the recording keeps the answers ``trace why`` read from it.

``python -m trace_qnx.demo`` (see :func:`main`) makes the recording from existing workspaces.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
from pathlib import Path

from trace_qnx.workspace import Workspace

DATA = Path(__file__).resolve().parent / "demo_data" / "recorded.json.gz"
MARKER = "recorded.json"


class DemoError(Exception):
    pass


def note(ws: Workspace) -> str | None:
    """Where the runs of a demo workspace were recorded, or None for an ordinary workspace."""
    try:
        return json.loads((ws.data_dir / MARKER).read_text(encoding="utf-8"))["note"]
    except (OSError, ValueError, KeyError):
        return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def unpack(root: str | os.PathLike[str], data: Path = DATA) -> tuple[Workspace, dict]:
    """Create the demo workspace in ``root``. Returns it with the recording's ``start`` page."""
    try:
        with gzip.open(data, "rt", encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError) as exc:
        raise DemoError(f"cannot read the recorded demo: {exc}") from None
    root = Path(root)
    for rel, text in rec["files"].items():
        _write(root / rel, text)
    ws = Workspace(root)
    for r in rec["runs"]:
        ws.store.import_run(r["run"], r["events"])
        if r["why"]:
            from trace_qnx import why
            _write(Path(why.recorded_path(ws, r["run"]["run_id"])), json.dumps(r["why"]))
    for kind in ("tunes", "fixes"):
        for doc in rec[kind]:
            _write(ws.data_dir / kind / f"{doc['id']}.json", json.dumps(doc))
    _write(ws.data_dir / MARKER, json.dumps({"note": rec["note"]}))
    return ws, rec


# --------------------------------------------------------------------------- making the recording

def _record_run(ws: Workspace, run_id: str) -> dict:
    from trace_qnx import why

    run = ws.store.get_run(run_id)
    if run is None:
        raise DemoError(f"unknown run '{run_id}' in {ws.root}")
    if run["simulated"]:
        raise DemoError(f"run '{run_id}' is simulated; a recording holds QNX runs only")
    events = ws.store.get_events(run_id)
    kept = None
    if why.available(ws, run) and why.late_replies(events):
        replies = {}
        for v in why.late_replies(events):
            try:
                replies[str(v["seq"])] = why.explain(ws, run, events, v["seq"])
            except why.WhyError:
                pass
        kept = {"summary": why.summarize(ws, run, events), "replies": replies}
    return {"run": run, "events": events, "why": kept}


def record(workspaces: list[str], *, runs: list[str], tunes: list[str], fixes: list[str], text: str,
           start: str, out: Path = DATA) -> dict:
    from trace_qnx import fix as fixing, tune as tuning

    rec: dict = {"note": text, "start": start, "files": {}, "runs": [], "tunes": [], "fixes": []}
    wanted = list(runs)
    spaces = [Workspace(w) for w in workspaces]
    for ws in spaces:
        for entry in [*ws.contracts(), *ws.scenarios()]:
            folder = "contracts" if hasattr(entry, "service") else "scenarios"
            if not getattr(entry, "is_regression", False):
                rec["files"][f"{folder}/{Path(entry.path).name}"] = ws.read_text(entry.path)
        for t in tunes:
            if doc := tuning.load(ws, t):
                rec["tunes"].append(doc)
                wanted += [trial["run_id"] for p in doc["points"] for trial in p["trials"]]
        for f in fixes:
            if doc := fixing.load(ws, f):
                rec["fixes"].append(doc)
                wanted += [t["run_id"] for x in [{"trials": doc["baseline"]}, *doc["experiments"]] for t in x["trials"]]
    for run_id in dict.fromkeys(wanted):
        ws = next((w for w in spaces if w.store.get_run(run_id)), None)
        if ws is None:
            raise DemoError(f"unknown run '{run_id}'")
        rec["runs"].append(_record_run(ws, run_id))
    if len(rec["tunes"]) != len(tunes) or len(rec["fixes"]) != len(fixes):
        raise DemoError("a tune or fix was not found in the given workspaces")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, compresslevel=9) as fh:
        fh.write(json.dumps(rec, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return rec


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m trace_qnx.demo", description="record QNX runs for 'trace demo'")
    p.add_argument("-w", "--workspace", action="append", required=True)
    p.add_argument("--run", action="append", default=[])
    p.add_argument("--tune", action="append", default=[])
    p.add_argument("--fix", action="append", default=[])
    p.add_argument("--note", required=True, help="where and when the runs were recorded")
    p.add_argument("--start", default="", help="Studio page to open first, e.g. fix/<id>")
    p.add_argument("-o", "--out", type=Path, default=DATA)
    a = p.parse_args(argv)
    rec = record(a.workspace, runs=a.run, tunes=a.tune, fixes=a.fix, text=a.note, start=a.start, out=a.out)
    print(f"{len(rec['runs'])} runs, {a.out.stat().st_size / 1e6:.1f} MB: {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
