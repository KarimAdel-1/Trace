"""Static file serving for the built Trace Studio (``trace_qnx/server/static``), path-traversal safe."""

from __future__ import annotations

import mimetypes
import posixpath
from pathlib import Path
from urllib.parse import unquote

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Explicit types: the Windows registry often maps .js to text/plain, which browsers refuse to run
# as a module script.
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".wasm": "application/wasm",
    ".txt": "text/plain; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}

NOT_BUILT_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Trace Studio is not built</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1419;color:#d7dde4;
      font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
 main{max-width:620px;padding:32px 36px;border:1px solid #26313d;border-radius:12px;background:#151c24}
 h1{margin:0 0 8px;font-size:20px;color:#fff} code,pre{font-family:ui-monospace,Consolas,monospace}
 pre{background:#0b1015;border:1px solid #26313d;border-radius:8px;padding:12px 14px;overflow:auto}
 a{color:#7cc4ff} .muted{color:#8a96a3}
</style></head><body><main>
<h1>Trace server is running &mdash; Studio is not built</h1>
<p>The HTTP API is available under <a href="/api/status"><code>/api/status</code></a>, but the
Studio web app has not been built into <code>host/trace_qnx/server/static/</code> yet.</p>
<p>Build it once:</p>
<pre>cd studio
npm install
npm run build</pre>
<p class="muted">Or run the Studio dev server with <code>npm run dev</code> and open
<a href="http://localhost:5173">http://localhost:5173</a>; it talks to this API directly.</p>
</main></body></html>
"""


def content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def resolve(url_path: str, root: Path = STATIC_DIR) -> Path | None:
    """Map a URL path to a file under ``root``; None if it does not exist or escapes ``root``."""
    raw = unquote(url_path.split("?", 1)[0].split("#", 1)[0])
    if "\x00" in raw or "\\" in raw:
        return None
    norm = posixpath.normpath("/" + raw.lstrip("/"))
    parts = [p for p in norm.split("/") if p]
    if any(p in ("..", ".") or ":" in p or p.startswith(".") for p in parts):
        return None                               # no traversal, drive letters, or dotfiles
    candidate = root.joinpath(*parts) if parts else root
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    if resolved.is_dir():
        resolved = resolved / "index.html"
    return resolved if resolved.is_file() else None


def looks_like_asset(url_path: str) -> bool:
    """Paths with a file extension are assets: never answer them with the SPA fallback."""
    last = url_path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    return "." in last


def cache_control(path: Path, root: Path | None = None) -> str:
    try:
        rel = path.resolve().relative_to((root or STATIC_DIR).resolve()).as_posix()
    except ValueError:
        rel = path.name
    if rel.startswith("assets/"):
        return "public, max-age=31536000, immutable"   # Vite emits content-hashed asset names
    return "no-cache"
