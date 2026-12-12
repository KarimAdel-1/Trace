"""Trace - contract-based integration validation for QNX 8.0 systems (host side).

The host package compiles human-authored YAML contracts and scenarios into the line-oriented
KCT/KST formats understood by ``trace-agent``, drives runs over the agent control protocol,
stores every evidence event, computes deterministic verdicts and produces regression scenarios
and evidence reports. See ``docs/PROTOCOL.md`` for the normative formats.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
