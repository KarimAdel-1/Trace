"""Trace HTTP server (``trace serve``): JSON API per PROTOCOL.md section 6, SSE run streams and the
built Studio web app.  Entry point: :func:`trace_qnx.server.app.serve`."""

from .app import make_server, serve

__all__ = ["make_server", "serve"]
