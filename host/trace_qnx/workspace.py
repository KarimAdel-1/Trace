"""Workspace discovery: contracts, scenarios, regressions, evidence store and traces.

Layout (PROTOCOL.md section 6)::

    <ws>/contracts/*.yaml, <ws>/**/contracts/*.yaml   contracts
    <ws>/**/scenarios/*.yaml                          scenarios
    <ws>/regressions/<name>.yaml                      generated regression scenarios
    <ws>/.trace/trace.db                                evidence store
    <ws>/.trace/traces/<run_id>.kev                    kernel traces

Compilation results are cached per file (path, mtime, size) and contract cache entries are
invalidated whenever any contract changes, because scenarios are cross-checked against them.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from trace_qnx.contracts import CompileResult, compile_yaml, render_kct
from trace_qnx.contracts.diagnostics import Diagnostic
from trace_qnx.scenario import ScenarioResult, compile_scenario

SKIP_DIRS = {".trace", ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache"}
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,63}$")


@dataclass
class ContractEntry:
    id: str
    service: str
    path: str
    result: CompileResult


@dataclass
class ScenarioEntry:
    name: str
    path: str
    description: str
    is_regression: bool
    result: ScenarioResult


class WorkspaceError(Exception):
    pass


class Workspace:
    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise WorkspaceError(f"workspace directory does not exist: {self.root}")
        self._lock = threading.RLock()
        self._store = None
        self._file_cache: dict[str, tuple[tuple[float, int], object]] = {}

    # ------------------------------------------------------------------ discovery

    def _walk_yaml(self, leaf_dir: str) -> list[Path]:
        """All ``*.yaml``/``*.yml`` files directly inside any directory named ``leaf_dir``."""
        found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            if os.path.basename(dirpath) == leaf_dir:
                found.extend(Path(dirpath) / f for f in sorted(filenames) if f.endswith((".yaml", ".yml")))
        return found

    def _read(self, path: Path) -> str:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()

    def _cached(self, path: Path, key_extra: object, build):
        st = path.stat()
        stamp = (st.st_mtime, st.st_size, key_extra)
        cache_key = str(path)
        with self._lock:
            hit = self._file_cache.get(cache_key)
            if hit is not None and hit[0] == stamp:
                return hit[1]
        value = build(self._read(path))
        with self._lock:
            self._file_cache[cache_key] = (stamp, value)
        return value

    def contracts(self) -> list[ContractEntry]:
        """Every contract file in the workspace, sorted by id. Duplicate ids are reported as errors."""
        entries: list[ContractEntry] = []
        seen: dict[str, str] = {}
        for path in self._walk_yaml("contracts"):
            result = self._cached(path, "contract", lambda text, p=path: compile_yaml(text, str(p)))
            model = result.model or {}
            cid = model.get("id") or path.stem
            if cid in seen:
                result = CompileResult(False, "", result.model, list(result.diagnostics) + [
                    Diagnostic("error", 1, f"duplicate contract id '{cid}' (also defined in {seen[cid]})")])
            else:
                seen[cid] = self.relpath(path)
            entries.append(ContractEntry(cid, model.get("service") or "", str(path), result))
        entries.sort(key=lambda e: (e.id, e.path))
        return entries

    def contract(self, contract_id: str) -> ContractEntry | None:
        return next((c for c in self.contracts() if c.id == contract_id), None)

    def contract_models(self) -> dict[str, dict]:
        """id -> model of every contract that compiled cleanly (first definition wins)."""
        out: dict[str, dict] = {}
        for c in self.contracts():
            if c.result.ok and c.id not in out:
                out[c.id] = c.result.model
        return out

    def _contracts_stamp(self, models: dict[str, dict]) -> tuple:
        return tuple(sorted((cid, repr(m)) for cid, m in models.items()))

    def scenarios(self) -> list[ScenarioEntry]:
        """Every scenario (``**/scenarios``) and regression (``regressions/``), sorted by name."""
        models = self.contract_models()
        stamp = hash(self._contracts_stamp(models))
        regress_dir = self.root / "regressions"
        paths = [(p, False) for p in self._walk_yaml("scenarios")]
        if regress_dir.is_dir():
            paths += [(p, True) for p in sorted(regress_dir.iterdir())
                      if p.is_file() and p.suffix in (".yaml", ".yml")]
        entries: list[ScenarioEntry] = []
        seen: dict[str, str] = {}
        for path, is_regression in paths:
            result = self._cached(path, ("scenario", stamp),
                                  lambda text, p=path: compile_scenario(text, str(p), contracts=models))
            model = result.model or {}
            name = model.get("name") or path.stem
            if name in seen:
                result = ScenarioResult(False, "", result.model, list(result.diagnostics) + [
                    Diagnostic("error", 1, f"duplicate scenario name '{name}' (also defined in {seen[name]})")])
            else:
                seen[name] = self.relpath(path)
            entries.append(ScenarioEntry(name, str(path), model.get("description") or "", is_regression, result))
        entries.sort(key=lambda e: (e.is_regression, e.name))
        return entries

    def scenario(self, name: str) -> ScenarioEntry | None:
        return next((s for s in self.scenarios() if s.name == name), None)

    def read_text(self, path: str | os.PathLike[str]) -> str:
        return self._read(Path(path))

    def relpath(self, path: str | os.PathLike[str]) -> str:
        try:
            return Path(path).resolve().relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    # ------------------------------------------------------------------ compilation

    def bundle_kct(self, contract_ids: list[str]) -> str:
        """One KCT document containing the given contracts, in the given order.

        Raises WorkspaceError if a contract is unknown or does not compile.
        """
        models = []
        for cid in contract_ids:
            entry = self.contract(cid)
            if entry is None:
                raise WorkspaceError(f"unknown contract '{cid}'")
            if not entry.result.ok:
                first = next((d for d in entry.result.diagnostics if d.level == "error"), None)
                why = first.format(self.relpath(entry.path)) if first else "compile failed"
                raise WorkspaceError(f"contract '{cid}' does not compile: {why}")
            models.append(entry.result.model)
        return render_kct(models)

    # ------------------------------------------------------------------ runtime data

    @property
    def data_dir(self) -> Path:
        return self.root / ".trace"

    @property
    def store(self):
        """The evidence store (created on first use)."""
        with self._lock:
            if self._store is None:
                from trace_qnx.store import Store
                self._store = Store(self.data_dir / "trace.db")
            return self._store

    def trace_path(self, run_id: str) -> str:
        if not NAME_RE.match(run_id):
            raise WorkspaceError(f"invalid run id '{run_id}'")
        return str(self.data_dir / "traces" / f"{run_id}.kev")

    def report_path(self, run_id: str) -> str:
        if not NAME_RE.match(run_id):
            raise WorkspaceError(f"invalid run id '{run_id}'")
        return str(self.data_dir / "reports" / f"{run_id}.html")

    def save_regression(self, name: str, yaml_text: str) -> str:
        """Write ``<ws>/regressions/<name>.yaml`` (overwriting) and return its path."""
        if not NAME_RE.match(name):
            raise WorkspaceError(f"invalid regression name '{name}': use [A-Za-z0-9_-], at most 63 characters")
        target = self.root / "regressions" / f"{name}.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".yaml.tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(yaml_text)
        os.replace(tmp, target)
        return str(target)
