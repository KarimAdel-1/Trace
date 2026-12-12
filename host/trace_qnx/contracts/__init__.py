"""Contract compiler: YAML contract -> validated model -> KCT v1 (PROTOCOL.md sections 1-2).

Public API::

    result = compile_yaml(text, path)     # CompileResult(ok, kct, model, diagnostics)
    kct = render_kct([model_a, model_b])  # bundle several validated models into one KCT file
"""

from .compiler import FIELD_TYPES, CompileResult, compile_yaml, type_bounds
from .diagnostics import Diagnostic
from .kct import fmt_number, fmt_type, render_kct

__all__ = [
    "CompileResult", "Diagnostic", "FIELD_TYPES", "compile_yaml", "fmt_number", "fmt_type",
    "render_kct", "type_bounds",
]
