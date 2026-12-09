"""kakuyoku Report UI: a read-only local web server for .kakuyoku/ and registered artifacts.

Python standard library only (3.9+). ky.py loads this file lazily for `ui`, `artifact` and
`dashboard --watch`, so a problem here never stops the other commands.
Every page reads the files again; nothing is built or cached.
"""

import codecs
import contextlib
import fcntl
import hashlib
import html
import json
import mimetypes
import os
import re
import shlex
import shutil
import socketserver
import stat
import subprocess
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

PORT_BASE = 8700
PORT_SPAN = 1000  # 8700-9699
PORT_TRIES = 20  # following ports tried when the project's own port is busy
VIEW_LIMIT = 2 * 1024 * 1024  # bytes shown on a page; larger files show their head, unformatted

# Registered paths may pass through these dot folders (the documents and the squads' worktrees).
DOT_ALLOWED = (".kakuyoku", ".kakuyoku-wt")
# Shared and system folders that cannot be the served base themselves (folders below them can).
SHARED_BASES = ("/tmp", "/var/tmp", "/etc", "/proc", "/sys", "/dev", "/mnt")
DRIVE_ROOT = re.compile(r"/mnt/[A-Za-z]")

# Pinned libraries; the browser runs them only when the content matches the hash (SRI).
# Hashes are of the files in the npm tarballs marked-18.4.0.tgz and mermaid-12.4.1.tgz.
MARKED_URL = "https://cdn.jsdelivr.net/npm/marked@18.4.0/lib/marked.umd.js"
MARKED_SRI = "sha384-q0Ed2cIgG59L08dbSZaVh5GSCi24H034ZHkNOQP6BLSNbmwkJR1wgtdzhmCWOcQy"
MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@12.4.1/dist/mermaid.min.js"
MERMAID_SRI = "sha384-z0cuOi4jvuyyFKlaE/uufTDT1IuX+FasUgwIYWcQpTQbzihEruzZs4waB7YMxREO"

# The UI's own pages: scripts only from this server and the two pinned files, none inline,
# so HTML written in a markdown document cannot run script.
PAGE_CSP = "; ".join([
    "default-src 'none'",
    f"script-src 'self' {MARKED_URL} {MERMAID_URL}",
    "style-src 'self' 'unsafe-inline'",  # mermaid writes inline styles
    "img-src 'self' data:",
    "font-src 'self' data:",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
])
# Raw files (HTML and SVG above all): an opaque origin, so their scripts run but cannot read
# any other document of this server.
RAW_CSP = "sandbox allow-scripts"

MD_EXT = {".md", ".markdown"}
JSON_EXT = {".json"}
HTML_EXT = {".html", ".htm", ".xhtml"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif"}
TEXT_EXT = {
    ".txt", ".log", ".diff", ".patch", ".csv", ".tsv", ".jsonl", ".ndjson", ".yml", ".yaml",
    ".toml", ".ini", ".cfg", ".conf", ".env.example", ".xml", ".css", ".js", ".mjs", ".cjs",
    ".ts", ".tsx", ".jsx", ".py", ".sh", ".bash", ".zsh", ".rb", ".go", ".rs", ".java",
    ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".sql", ".lua", ".pl", ".r",
    ".swift", ".scala", ".vue", ".svelte", ".tex", ".rst", ".adoc", ".org", ".har",
}
RAW_TYPES = {
    ".md": "text/plain", ".markdown": "text/plain", ".json": "application/json",
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".svg": "image/svg+xml", ".html": "text/html", ".htm": "text/html",
    ".xhtml": "application/xhtml+xml",
}

STATUS_LABELS = {
    "planning": "📝 Planning",
    "working": "🔄 Working",
    "review": "🔍 In review",
    "waiting_user": "🙋 Waiting for user",
    "done": "✅ Done",
    "aborted": "🛑 Aborted",
    "closed": "📦 Closed",
}
FINISHED = ("done", "aborted", "closed")
CLOSED_REASONS = {
    "resolved": "Resolved",
    "dropped": "Dropped",
    "github": "Moved to GitHub",
    "github_closed": "Closed on GitHub",
}
DATE_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")
MERMAID_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*mermaid\b", re.MULTILINE | re.IGNORECASE)


class UIError(Exception):
    pass


class Refused(Exception):
    """403: outside what may be served."""


class Missing(Exception):
    """404."""


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def real_home():
    return os.path.realpath(os.path.expanduser("~"))


def data_dir(root):
    return os.path.join(str(root), ".kakuyoku")


def hidden(name):
    """Never listed: dot files, locks and Python caches. Dot names are never served either."""
    return name.startswith(".") or name.endswith((".lock", ".pyc")) or name == "__pycache__"


def read_json(path):
    """(data, error text); a broken or unreadable file never raises."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f), ""
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError) as e:
        return None, f"Cannot read {os.path.basename(path)} ({type(e).__name__})"


# ---------- artifacts ----------
# pmo/artifacts.json: {"next": N, "artifacts": [{"id", "path", "title", "squad", "created"}]}.
# Only pm registers. Paths are stored resolved; ids are never reused.


def artifacts_path(root):
    return os.path.join(data_dir(root), "pmo", "artifacts.json")


def check_target(path):
    """(kind, base, entry) of a registered path, or UIError saying why it cannot be served.

    dir: the folder's tree. html: its folder and below (for css and images). file: that file only.
    """
    try:
        return _check_target(path)
    except (ValueError, TypeError) as e:  # a NUL in a hand-edited path, for one
        raise UIError(f"invalid path: {e}")


def _check_target(path):
    real = os.path.realpath(os.path.expanduser(str(path)))
    if not os.path.exists(real):
        raise UIError(f"not found: {path}")
    name = os.path.basename(real)
    if os.path.isdir(real):
        kind, base, entry = "dir", real, None
    elif os.path.isfile(real):
        base, entry = os.path.dirname(real), name
        kind = "html" if os.path.splitext(name)[1].lower() in HTML_EXT else "file"
    else:
        raise UIError(f"not a file or folder: {path}")
    home = real_home()
    where = "the folder of this file" if entry else "this folder"
    if base == "/" or base == home or home.startswith(base.rstrip("/") + "/"):
        raise UIError(f"{where} would expose the home folder or /: {base}")
    if base in SHARED_BASES or DRIVE_ROOT.fullmatch(base):
        raise UIError(f"{where} is a shared or system folder: {base}. Put the files in a folder of their own")
    dotted = dot_folder(real)
    if dotted:
        raise UIError(f"the path goes through a folder starting with '.': {dotted}")
    return kind, base, entry


def wt_home():
    """The squads' worktrees, as ky.py places them (HJ_WT_HOME or ~/.kakuyoku-wt)."""
    return os.path.realpath(os.environ.get("HJ_WT_HOME") or os.path.expanduser("~/.kakuyoku-wt"))


def dot_folder(real):
    """First name starting with '.' in a resolved path, other than the documents and the worktrees; '' if none."""
    rest = real
    wt = wt_home()
    if real == wt or real.startswith(wt.rstrip("/") + "/"):
        rest = real[len(wt):]  # HJ_WT_HOME may itself be under a dot folder
    for part in rest.split("/"):
        if part.startswith(".") and part not in DOT_ALLOWED:
            return part
    return ""


def load_artifacts(root):
    data, error = read_json(artifacts_path(root))
    if error:
        raise UIError(f"cannot read {artifacts_path(root)}")
    if data is None:
        return {"next": 1, "artifacts": []}
    if not (isinstance(data, dict) and isinstance(data.get("next"), int)
            and isinstance(data.get("artifacts"), list)
            and all(isinstance(a, dict) and isinstance(a.get("id"), int) and isinstance(a.get("path"), str)
                    for a in data["artifacts"])):
        raise UIError(f"{artifacts_path(root)} has the wrong shape")
    return data


@contextlib.contextmanager
def artifacts_lock(root):
    path = os.path.join(data_dir(root), "pmo", "artifacts.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def save_artifacts(root, data):
    path = artifacts_path(root)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def add_artifact(root, path, title, squad=""):
    title = re.sub(r"[\x00-\x1f\x7f]+", " ", title).strip()
    if not title:
        raise UIError("--title is empty")
    check_target(path)
    real = os.path.realpath(os.path.expanduser(str(path)))
    with artifacts_lock(root):
        data = load_artifacts(root)
        same = next((a for a in data["artifacts"] if a["path"] == real), None)
        if same:
            raise UIError(f"already registered as artifact {same['id']}: {real}")
        item = {"id": data["next"], "path": real, "title": title, "squad": squad or "", "created": stamp()}
        data["next"] += 1
        data["artifacts"].append(item)
        save_artifacts(root, data)
    return item


def remove_artifact(root, number):
    with artifacts_lock(root):
        data = load_artifacts(root)
        item = next((a for a in data["artifacts"] if a["id"] == number), None)
        if item is None:
            raise UIError(f"artifact {number} does not exist")
        data["artifacts"].remove(item)
        save_artifacts(root, data)
    return item


# ---------- serving document roots ----------


class DocRoot:
    """A served folder: .kakuyoku/ or one artifact. URLs are <prefix>v/<rel> and <prefix>r/<rel>."""

    def __init__(self, base, view, raw, label, only=None):
        self.base = os.path.realpath(base)
        self.view, self.raw, self.label, self.only = view, raw, label, only

    def resolve(self, parts):
        """Real path of URL components, or Refused / Missing. Checks the resolved path, after symlinks."""
        for part in parts:
            if part in ("", ".", "..") or part.startswith(".") or any(c in part for c in "/\\\x00"):
                raise Refused(part)
        if self.only is not None and parts != [self.only]:
            raise Refused("/".join(parts))
        real = os.path.realpath(os.path.join(self.base, *parts))
        if real != self.base and not real.startswith(self.base.rstrip("/") + "/"):
            raise Refused("/".join(parts))
        rel = os.path.relpath(real, self.base)
        if rel != "." and any(p.startswith(".") for p in rel.split(os.sep)):
            raise Refused("/".join(parts))
        try:
            mode = os.stat(real).st_mode
        except FileNotFoundError:
            raise Missing("/".join(parts))
        except OSError:
            raise Refused("/".join(parts))
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):  # FIFOs and devices would block or never end
            raise Refused("/".join(parts))
        return real

    def rel_url(self, prefix, parts, folder=False):
        return prefix + "/".join(quote(p) for p in parts) + ("/" if folder and parts else "")


def split_parts(raw_rel):
    """URL path after the prefix -> (components, ends with '/')."""
    folder = raw_rel == "" or raw_rel.endswith("/")
    pieces = raw_rel.split("/")
    if folder:
        pieces = pieces[:-1]
    return [unquote(p) for p in pieces], folder


def open_regular(path):
    """Open a regular file for reading without blocking (a FIFO swapped in after the check is refused)."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused(os.path.basename(path))
    return os.fdopen(fd, "rb")


def file_kind(path):
    name = os.path.basename(path).lower()
    ext = os.path.splitext(name)[1]
    if ext in MD_EXT:
        return "md"
    if ext in JSON_EXT:
        return "json"
    if ext in HTML_EXT:
        return "html"
    if ext in IMAGE_EXT:
        return "image"
    if ext in TEXT_EXT or name in ("makefile", "dockerfile", "license", "readme"):
        return "text"
    try:
        with open_regular(path) as f:
            head = f.read(8192)
    except (OSError, Refused):
        return "other"
    if b"\0" in head:
        return "other"
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < len(head) - 3:  # a character cut at the end of the sample is fine
            return "other"
    return "text"


def raw_type(path):
    ext = os.path.splitext(path)[1].lower()
    kind = file_kind(path)
    ctype = RAW_TYPES.get(ext)
    if ctype is None:
        if kind in ("text", "md"):
            ctype = "text/plain"
        else:
            ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/json", "image/svg+xml", "application/xhtml+xml"):
        ctype += "; charset=utf-8"
    return ctype, kind == "other"


def read_text(path, limit=None):
    """(text of at most limit bytes, file size); the rest of a large file is never read."""
    limit = VIEW_LIMIT if limit is None else limit
    with open_regular(path) as f:
        size = os.fstat(f.fileno()).st_size
        data = f.read(limit)
    # A character cut at the limit is dropped, not shown as a replacement mark.
    return codecs.getincrementaldecoder("utf-8")(errors="replace").decode(data, final=size <= limit), size


# ---------- page parts ----------


def content_lang(*texts):
    """lang attribute for content with kana, CJK ideographs or full-width forms: keeps Japanese glyph shapes."""
    cjk = any(0x3000 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xFF00 <= o <= 0xFFEF
              for text in texts for o in map(ord, text))
    return ' lang="ja"' if cjk else ""


def page(project, title, body, scripts=()):
    tags = "".join(scripts)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{esc(title)} - {esc(project)}</title>
<link rel="stylesheet" href="/_ui/style.css">
{tags}</head>
<body{content_lang(project, body)}>
<header><a class="home" href="/">{esc(project)}</a><span class="sub">kakuyoku Report UI</span></header>
<main>
{body}
</main>
</body>
</html>
"""


def cdn_script(url, sri):
    return (f'<script src="{esc(url)}" integrity="{esc(sri)}" crossorigin="anonymous" '
            'referrerpolicy="no-referrer" defer></script>\n')


def note(text, cls="note"):
    return f'<p class="{cls}">{esc(text)}</p>'


def table(headers, rows):
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def link(href, text, cls=""):
    attr = f' class="{cls}"' if cls else ""
    return f'<a href="{esc(href)}"{attr}>{esc(text)}</a>'


def size_text(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def mtime_text(path):
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")
    except OSError:
        return ""


# ---------- the server ----------


class ReportServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, root, port):
        self.root = os.path.realpath(str(root))
        self.project = os.path.basename(self.root) or self.root
        self.data = os.path.realpath(data_dir(self.root))
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"

    def server_bind(self):
        # HTTPServer.server_bind looks up the host name, which can be slow; it is not needed here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        pass  # quiet: nothing may be printed into the dashboard screen


def default_port(root):
    # Non-cryptographic deterministic local port assignment (8700-9699); SHA-1 is kept
    # for backward compatibility so each project retains its existing port.
    digest = hashlib.sha1(os.path.realpath(str(root)).encode(), usedforsecurity=False).hexdigest()
    return PORT_BASE + int(digest, 16) % PORT_SPAN


def make_server(root, port=None):
    """Bind 127.0.0.1. With port: only that one. Without: the project's port, then up to PORT_TRIES following ones."""
    if port is not None:
        try:
            return ReportServer(root, port)
        except OSError as e:
            raise UIError(f"cannot use port {port}: {e.strerror or e}")
    first = default_port(root) - PORT_BASE
    ports = [PORT_BASE + (first + i) % PORT_SPAN for i in range(PORT_TRIES + 1)]
    last = None
    for candidate in ports:
        try:
            return ReportServer(root, candidate)
        except OSError as e:
            last = e
    raise UIError(f"ports {ports[0]}..{ports[-1]} are all in use ({last.strerror or last})")


def start(root, port=None):
    """Start in a daemon thread; it stops with the process."""
    server = make_server(root, port)
    threading.Thread(target=server.serve_forever, name="report-ui", daemon=True).start()
    return server


def on_wsl():
    return bool(os.environ.get("WSL_DISTRO_NAME")) or os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop")


def open_browser(url):
    """Open url without waiting and without printing: $BROWSER, else wslview, else python's webbrowser."""
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 start_new_session=True)
    browser = (os.environ.get("BROWSER") or "").split(os.pathsep)[0].strip()
    if browser:
        cmd = shlex.split(browser)
        cmd = [a.replace("%s", url) for a in cmd] if any("%s" in a for a in cmd) else cmd + [url]
    elif shutil.which("wslview"):
        cmd = ["wslview", url]
    elif on_wsl() and shutil.which("explorer.exe"):
        cmd = ["explorer.exe", url]  # the Windows browser, not a console browser picked by webbrowser
    else:
        cmd = [sys.executable, "-m", "webbrowser", "-t", url]
    p = subprocess.Popen(cmd, **quiet)
    threading.Thread(target=p.wait, daemon=True).start()  # reap it
    return cmd[0]


class Handler(BaseHTTPRequestHandler):
    server_version = "ky-report-ui"
    sys_version = ""
    timeout = 30  # a connection that sends nothing does not hold its thread for ever

    def log_message(self, format, *args):
        pass

    def log_error(self, format, *args):
        pass

    # ----- plumbing -----

    def do_GET(self):
        self.respond(body=True)

    def do_HEAD(self):
        self.respond(body=False)

    def refuse_method(self):
        self.finish_response(405, b"405 GET and HEAD only\n", "text/plain; charset=utf-8",
                             {"Allow": "GET, HEAD"}, raw=True, body=True)

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = refuse_method

    def host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def finish_response(self, status, data, ctype, headers=None, raw=False, body=True):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.common_headers(raw)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(data)

    def common_headers(self, raw):
        self.send_header("Content-Security-Policy", RAW_CSP if raw else PAGE_CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        if not raw:
            self.send_header("X-Frame-Options", "DENY")

    def html_page(self, status, title, body, scripts=()):
        data = page(self.server.project, title, body, scripts).encode("utf-8")
        self.finish_response(status, data, "text/html; charset=utf-8", body=self.with_body)

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.common_headers(raw=False)
        self.end_headers()

    def error_page(self, status, text):
        self.html_page(status, text, f"<h1>{esc(text)}</h1><p>{link('/', 'Back to top')}</p>")

    def respond(self, body):
        self.with_body = body
        try:
            if not self.host_ok():
                self.finish_response(403, b"403 wrong Host header\n", "text/plain; charset=utf-8",
                                     raw=True, body=body)
                return
            self.route()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Refused:
            self.error_page(403, "This file cannot be shown")
        except Missing:
            self.error_page(404, "Not found")
        except Exception as e:  # one bad file must not take the server down
            try:
                self.error_page(500, f"Could not show this page ({type(e).__name__})")
            except Exception:
                pass

    def route(self):
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        if path == "/":
            return self.top()
        if path == "/_ui/app.js":
            return self.finish_response(200, APP_JS.encode(), "text/javascript; charset=utf-8", body=self.with_body)
        if path == "/_ui/style.css":
            return self.finish_response(200, STYLE_CSS.encode(), "text/css; charset=utf-8", body=self.with_body)
        m = re.fullmatch(r"/s/([a-z]{3})", path)
        if m:
            return self.squad(m.group(1))
        project = self.project_doc_root()
        for prefix, mode in ((project.view, "view"), (project.raw, "raw")):
            if path.startswith(prefix):
                return self.serve(project, path[len(prefix):], mode, query)
        m = re.fullmatch(r"/a/(\d+)(/(?:([vr])/(.*))?)?", path)
        if m:
            doc_root, entry = self.artifact_doc_root(int(m.group(1)))
            if not m.group(2) or not m.group(3):  # /a/N or /a/N/
                return self.redirect(entry)
            return self.serve(doc_root, m.group(4), "view" if m.group(3) == "v" else "raw", query)
        raise Missing(path)

    # ----- document roots -----

    def project_doc_root(self):
        return DocRoot(self.server.data, "/d/", "/r/", "Documents")

    def artifact_doc_root(self, number):
        """(DocRoot, entry URL) of a registered artifact, or Missing / Refused."""
        try:
            data = load_artifacts(self.server.root)
        except UIError:
            raise Missing(number)
        item = next((a for a in data["artifacts"] if a["id"] == number), None)
        if item is None:
            raise Missing(number)
        try:
            kind, base, entry = check_target(item["path"])
        except UIError:
            raise Missing(number)
        prefix = f"/a/{number}/"
        doc_root = DocRoot(base, prefix + "v/", prefix + "r/", str(item.get("title") or number),
                           only=entry if kind == "file" else None)
        if kind == "html":
            return doc_root, doc_root.raw + quote(entry)
        if kind == "file":
            return doc_root, doc_root.view + quote(entry)
        if os.path.isfile(os.path.join(base, "index.html")):
            return doc_root, doc_root.raw + "index.html"
        return doc_root, doc_root.view

    def serve(self, doc_root, raw_rel, mode, query):
        parts, folder = split_parts(raw_rel)
        real = doc_root.resolve(parts)
        if os.path.isdir(real):
            if mode == "raw" or doc_root.only is not None:
                raise Refused(raw_rel)
            if not folder:
                return self.redirect(doc_root.rel_url(doc_root.view, parts, folder=True))
            return self.listing(doc_root, parts, real)
        if folder:
            raise Missing(raw_rel)
        if mode == "raw":
            return self.raw_file(real)
        kind = file_kind(real)
        if kind in ("html", "other"):
            return self.redirect(doc_root.rel_url(doc_root.raw, parts))
        return self.view_file(doc_root, parts, real, kind, query)

    def raw_file(self, real):
        ctype, download = raw_type(real)
        with open_regular(real) as f:
            size = os.fstat(f.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            if download:
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(os.path.basename(real))}")
            self.common_headers(raw=True)
            self.end_headers()
            if self.with_body:
                shutil.copyfileobj(f, self.wfile)

    def crumbs(self, doc_root, parts):
        items = [link(doc_root.view, doc_root.label)] if doc_root.only is None else [esc(doc_root.label)]
        for i, p in enumerate(parts):
            last = i == len(parts) - 1
            items.append(esc(p) if last else link(doc_root.rel_url(doc_root.view, parts[:i + 1], folder=True), p))
        return f'<nav class="crumbs">{" / ".join(items)}</nav>'

    def entry_link(self, doc_root, parts, real):
        """Where an entry of a listing points: folders and readable files to the viewer, the rest to the file."""
        if os.path.isdir(real):
            return doc_root.rel_url(doc_root.view, parts, folder=True)
        if file_kind(real) in ("html", "other"):
            return doc_root.rel_url(doc_root.raw, parts)
        return doc_root.rel_url(doc_root.view, parts)

    def listing(self, doc_root, parts, real):
        rows = []
        try:
            entries = sorted(os.scandir(real), key=lambda e: (not e.is_dir(), e.name))
        except OSError:
            raise Refused("/".join(parts))
        for e in entries:
            if hidden(e.name):
                continue
            sub = parts + [e.name]
            try:
                target = doc_root.resolve(sub)
            except (Refused, Missing):
                continue
            is_dir = os.path.isdir(target)
            name = e.name + ("/" if is_dir else "")
            size = "" if is_dir else size_text(os.path.getsize(target))
            rows.append([link(self.entry_link(doc_root, sub, target), name), esc(size), esc(mtime_text(target))])
        title = "/".join(parts) or doc_root.label
        body = self.crumbs(doc_root, parts) + f"<h1>{esc(title)}</h1>"
        body += table(["Name", "Size", "Updated"], rows) if rows else note("No files")
        self.html_page(200, title, body)

    def view_file(self, doc_root, parts, real, kind, query):
        name = parts[-1]
        raw_url = doc_root.rel_url(doc_root.raw, parts)
        head = self.crumbs(doc_root, parts) + f'<div class="doc-head"><h1>{esc(name)}</h1><span class="tools">'
        scripts = []
        if kind == "image":
            body = head + f"{link(raw_url, 'Open file')}</span></div>"
            body += f'<p class="image"><img src="{esc(raw_url)}" alt="{esc(name)}"></p>'
            return self.html_page(200, name, body)
        text, size = read_text(real)
        if size > VIEW_LIMIT:
            # Only the head is read; formatting a part of a document would mislead.
            body = head + f"{link(raw_url, 'Open file')}</span></div>"
            body += note(f"Large file ({size_text(size)}): only the first {size_text(VIEW_LIMIT)} is shown, "
                         "without formatting. Use \"Open file\" to read all of it.")
            body += f'<pre class="source">{esc(text)}</pre>'
        elif kind == "md":
            source = query.get("raw") == ["1"]
            toggle = link("?", "Show formatted") if source else link("?raw=1", "Show source")
            body = head + f"{toggle} {link(raw_url, 'Open file')}</span></div>"
            if source:
                body += f'<pre class="source">{esc(text)}</pre>'
            else:
                body += ('<p id="md-note" class="note" hidden></p>'
                         '<noscript><p class="note">Scripts are disabled, so the source is shown.</p></noscript>'
                         f'<pre id="md-source" class="source">{esc(text)}</pre>'
                         '<article id="md-out" class="markdown" hidden></article>')
                scripts.append(cdn_script(MARKED_URL, MARKED_SRI))
                if MERMAID_FENCE.search(text):
                    scripts.append(cdn_script(MERMAID_URL, MERMAID_SRI))
                scripts.append('<script src="/_ui/app.js" defer></script>\n')
        elif kind == "json":
            body = head + f"{link(raw_url, 'Open file')}</span></div>"
            try:
                body += f'<pre class="source">{esc(json.dumps(json.loads(text), ensure_ascii=False, indent=2))}</pre>'
            except ValueError:
                body += note("Not valid JSON, so it is shown as it is")
                body += f'<pre class="source">{esc(text)}</pre>'
        else:
            body = head + f"{link(raw_url, 'Open file')}</span></div>"
            body += f'<pre class="source">{esc(text)}</pre>'
        self.html_page(200, name, body, scripts)

    # ----- top and squad pages -----

    def squads(self):
        """(states, errors) from pmo/squads/*.json; broken files become errors."""
        folder = os.path.join(self.server.data, "pmo", "squads")
        states, errors = [], []
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".json") and not n.startswith("."))
        except OSError:
            return states, errors
        for n in names:
            data, error = read_json(os.path.join(folder, n))
            if isinstance(data, dict) and isinstance(data.get("squad"), str):
                states.append(data)
            else:
                errors.append(error or f"{n} has the wrong format")
        return states, errors

    def doc_link(self, path, label=None):
        """Link to a path inside .kakuyoku/ (absolute or relative to root), else plain text."""
        try:
            p = path if os.path.isabs(path) else os.path.join(self.server.root, path)
            real = os.path.realpath(p)
        except (ValueError, OSError):  # a NUL in a hand-edited file, for one
            return esc(label or path)
        text = label or os.path.basename(real.rstrip("/")) or path
        base = self.server.data
        if not os.path.exists(real):
            return f'{esc(text)} <span class="missing">Not found</span>'
        if real.startswith(base + "/"):
            parts = os.path.relpath(real, base).split(os.sep)
            doc_root = self.project_doc_root()
            try:
                doc_root.resolve(parts)
            except (Refused, Missing):
                return esc(text)
            return link(self.entry_link(doc_root, parts, real), text)
        return esc(path)

    def report_links(self, reports):
        items = []
        for r in reports if isinstance(reports, list) else []:
            r = str(r)
            label = None
            if r.startswith("attachments="):
                r = r[len("attachments="):]
                label = "Attachments: " + os.path.basename(r.rstrip("/"))
            items.append(f"<li>{self.doc_link(r, label)}</li>")
        return f"<ul>{''.join(items)}</ul>" if items else note("No reports yet")

    def artifact_rows(self, squad=None):
        try:
            items = load_artifacts(self.server.root)["artifacts"]
        except UIError as e:
            return None, str(e)
        rows = []
        for a in sorted(items, key=lambda a: a["id"], reverse=True):
            if squad is not None and a.get("squad") != squad:
                continue
            title = str(a.get("title") or a["path"])
            try:
                check_target(a["path"])
                cell = link(f"/a/{a['id']}/", title)
            except UIError:
                state = "Not found" if not os.path.exists(a["path"]) else "Cannot be served"
                cell = f'{esc(title)} <span class="missing">{esc(state)}</span>'
            s = str(a.get("squad") or "")
            scell = link(f"/s/{s}", s) if re.fullmatch(r"[a-z]{3}", s) else esc(s)
            rows.append([esc(a["id"]), cell, scell, esc(a.get("created", "")), f'<code>{esc(a["path"])}</code>'])
        return rows, ""

    def artifacts_html(self, squad=None):
        rows, _ = self.artifact_rows(squad)
        if rows is None:
            return note("Cannot read the artifact list: pmo/artifacts.json", "missing")
        if not rows:
            return note("No registered artifacts")
        return table(["No.", "Title", "Squad", "Registered", "Location"], rows)

    def top(self):
        body = [f"<h1>{esc(self.server.project)}</h1>",
                f'<p class="meta">{esc(self.server.root)} · Shown {esc(stamp())} · Reload the page to update</p>']
        states, errors = self.squads()
        body.append("<h2>Squads</h2>")
        rows = []
        newest = sorted(states, key=lambda st: str(st.get("created", "")), reverse=True)
        for st in sorted(newest, key=lambda st: st.get("status") in FINISHED):  # running squads first
            goals = st.get("goals") if isinstance(st.get("goals"), list) else []
            done = sum(1 for g in goals if isinstance(g, dict) and g.get("done"))
            s = str(st["squad"])
            name = link(f"/s/{s}", s) if re.fullmatch(r"[a-z]{3}", s) else esc(s)
            status = str(st.get("status", ""))
            waiting = str(st.get("waiting_on_user") or "")
            rows.append([name, esc(STATUS_LABELS.get(status, status)), esc(st.get("mission", "")),
                         esc(f"{done}/{len(goals)}"),
                         f'<span class="waiting">{esc(waiting)}</span>' if waiting else "",
                         esc(st.get("updated", ""))])
        body.append(table(["Squad", "Status", "Mission", "Goals", "Waiting for user", "Updated"], rows)
                    if rows else note("No squads"))
        body += [note(e, "missing") for e in errors]
        body.append("<h2>Artifacts</h2>" + self.artifacts_html())
        body.append("<h2>Reports</h2>" + self.reports_html())
        body.append("<h2>pmo documents</h2>" + self.pmo_html())
        body.append("<h2>Issues</h2>" + self.issues_html())
        self.html_page(200, "Top", "\n".join(body))

    def reports_html(self):
        base = self.server.data
        try:
            days = sorted((n for n in os.listdir(base) if DATE_DIR.fullmatch(n)), reverse=True)
        except OSError:
            days = []
        doc_root = self.project_doc_root()
        blocks = []
        for day in days:
            try:
                names = sorted((n for n in os.listdir(os.path.join(base, day)) if not hidden(n)), reverse=True)
            except OSError:
                continue
            items = []
            for n in names:
                try:
                    real = doc_root.resolve([day, n])
                except (Refused, Missing):
                    continue
                if os.path.isdir(real):
                    label = ("Attachments: " if os.path.exists(real + ".md") else "Folder: ") + n
                else:
                    label = n[:-3] if n.endswith(".md") else n
                items.append(f"<li>{link(self.entry_link(doc_root, [day, n], real), label)}</li>")
            if items:
                blocks.append(f"<h3>{link(doc_root.rel_url(doc_root.view, [day], folder=True), day)}</h3><ul>{''.join(items)}</ul>")
        return "".join(blocks) or note("No reports yet")

    def pmo_html(self):
        doc_root = self.project_doc_root()
        try:
            real = doc_root.resolve(["pmo"])
            names = sorted(n for n in os.listdir(real) if not hidden(n))
        except (Refused, Missing, OSError):
            return note("No pmo documents")
        items = []
        for n in names:
            try:
                target = doc_root.resolve(["pmo", n])
            except (Refused, Missing):
                continue
            label = n + ("/" if os.path.isdir(target) else "")
            items.append(f"<li>{link(self.entry_link(doc_root, ['pmo', n], target), label)}</li>")
        return f"<ul class='cols'>{''.join(items)}</ul>" if items else note("No pmo documents")

    def issues_html(self):
        data, error = read_json(os.path.join(self.server.data, "pmo", "issues.json"))
        if error or (data is not None and not (isinstance(data, dict) and isinstance(data.get("issues"), list))):
            return note("Cannot read the issue list: pmo/issues.json", "missing")
        issues = [i for i in (data or {}).get("issues", []) if isinstance(i, dict)]
        if not issues:
            return note("No issues")
        out = []
        for title, chosen in (("Open", [i for i in issues if i.get("status") == "open"]),
                              ("Closed", [i for i in issues if i.get("status") != "open"])):
            rows = []
            for i in sorted(chosen, key=lambda i: i.get("id") if isinstance(i.get("id"), int) else 0, reverse=True):
                github = i.get("github") if isinstance(i.get("github"), dict) else None
                status = i.get("status")
                if status == "open":
                    state = "Open"
                else:
                    if status == "closed":
                        state = CLOSED_REASONS.get(str(i.get("closed_reason")), str(i.get("closed_reason") or ""))
                    elif status == "github":
                        state = CLOSED_REASONS["github"]
                    else:
                        state = str(status or "")
                    extras = []
                    if github:
                        extras.append(f"{github.get('repo', '')}#{github.get('number', '')}")
                    if i.get("closed_note"):
                        extras.append(str(i["closed_note"]))
                    if extras:
                        state += f" ({', '.join(extras)})"
                detail = str(i.get("detail") or "")
                summary = esc(i.get("title", ""))
                cell = (f"<details><summary>{summary}</summary><pre class='wrap'>{esc(detail)}</pre></details>"
                        if detail else summary)
                rows.append([esc(f"KY-{i.get('id')}"), cell, esc(i.get("from", "")), esc(state),
                             esc(i.get("updated", ""))])
            out.append(f"<h3>{title} {len(rows)}</h3>")
            out.append(table(["No.", "Title", "From", "Status", "Updated"], rows) if rows else note("None"))
        return "".join(out)

    def squad(self, s):
        data, error = read_json(os.path.join(self.server.data, "pmo", "squads", f"{s}.json"))
        if error:
            return self.html_page(200, s, f"<h1>{esc(s)}</h1>" + note(error, "missing"))
        if not isinstance(data, dict):
            raise Missing(s)
        status = str(data.get("status", ""))
        goals = data.get("goals") if isinstance(data.get("goals"), list) else []
        done = sum(1 for x in goals if isinstance(x, dict) and x.get("done"))
        body = [f'<nav class="crumbs">{link("/", "Top")} / Squad {esc(s)}</nav>',
                f"<h1>[{esc(s)}] {esc(data.get('mission', ''))}</h1>",
                f'<p class="meta">{esc(STATUS_LABELS.get(status, status))} · Created {esc(data.get("created", ""))}'
                f' · Updated {esc(data.get("updated", ""))}</p>']
        if data.get("waiting_on_user"):
            body.append(f'<p class="waiting">Waiting for user: {esc(data["waiting_on_user"])}</p>')
        body.append(f"<h2>Goals {done}/{len(goals)}</h2>")
        items = []
        for x in goals:
            if isinstance(x, dict):
                mark = "✅" if x.get("done") else "⬜"
                items.append(f"<li>{mark} {esc(x.get('text', ''))}</li>")
        body.append(f"<ul class='goals'>{''.join(items)}</ul>" if items else note("No goals"))
        body.append("<h2>Note</h2>" + (f"<p>{esc(data['note'])}</p>" if data.get("note") else note("None")))
        body.append("<h2>Reports</h2>" + self.report_links(data.get("reports")))
        rows, _ = self.artifact_rows(s)
        if rows:
            body.append("<h2>Artifacts</h2>" + self.artifacts_html(s))
        self.html_page(200, f"Squad {s}", "\n".join(body))


def serve_forever(root, port=None):
    """`ky ui`: run in the foreground until Ctrl+C."""
    server = make_server(root, port)
    print(f"Report UI: {server.url}  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


# ---------- static files ----------

STYLE_CSS = """
:root { color-scheme: light; --fg: #1f2328; --muted: #59636e; --line: #d1d9e0; --bg2: #f6f8fa; --accent: #0969da; }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.6 system-ui, -apple-system, "Segoe UI", "Hiragino Sans", "Noto Sans JP", "Yu Gothic UI", sans-serif; color: var(--fg); }
header { display: flex; gap: 12px; align-items: baseline; padding: 10px 24px; border-bottom: 1px solid var(--line); background: var(--bg2); }
header .home { font-weight: 700; font-size: 17px; color: var(--fg); text-decoration: none; }
header .sub { color: var(--muted); font-size: 13px; }
main { max-width: 1100px; margin: 0 auto; padding: 16px 24px 64px; }
a { color: var(--accent); }
h1 { font-size: 24px; margin: 12px 0; word-break: break-word; }
h2 { font-size: 19px; margin: 28px 0 8px; padding-bottom: 4px; border-bottom: 1px solid var(--line); }
h3 { font-size: 16px; margin: 16px 0 4px; }
.meta, .note, .crumbs { color: var(--muted); font-size: 13px; }
.missing { color: #b42318; font-size: 13px; }
.waiting { color: #9a6700; font-weight: 600; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; margin: 8px 0; }
th, td { border: 1px solid var(--line); padding: 4px 10px; text-align: left; vertical-align: top; }
th { background: var(--bg2); }
pre { background: var(--bg2); border: 1px solid var(--line); border-radius: 6px; padding: 10px 12px; overflow-x: auto; font: 13px/1.5 ui-monospace, "Cascadia Code", Consolas, monospace; }
pre.wrap, pre.source { white-space: pre-wrap; word-break: break-word; }
code { font-family: ui-monospace, "Cascadia Code", Consolas, monospace; font-size: 90%; }
td code { font-size: 12px; word-break: break-all; }
ul.cols { columns: 2; }
ul.goals { list-style: none; padding-left: 4px; }
.doc-head { display: flex; gap: 16px; align-items: baseline; flex-wrap: wrap; }
.doc-head .tools { font-size: 13px; }
.image img { max-width: 100%; border: 1px solid var(--line); }
details summary { cursor: pointer; }
.markdown img { max-width: 100%; }
.markdown blockquote { margin: 0; padding: 0 12px; color: var(--muted); border-left: 4px solid var(--line); }
.markdown pre.mermaid { background: #fff; text-align: center; }
"""

APP_JS = r"""
(function () {
  "use strict";
  var source = document.getElementById("md-source");
  if (!source) { return; }
  var out = document.getElementById("md-out");
  var note = document.getElementById("md-note");
  function say(text) { note.textContent = text; note.hidden = false; }

  if (!window.marked || typeof window.marked.parse !== "function") {
    say("The formatting library (marked) could not be loaded, so the source is shown.");
    return;
  }
  var html;
  try {
    window.marked.use({
      renderer: {
        code: function (token) {
          var lang = String(token.lang || "").trim().split(/\s+/)[0].toLowerCase();
          if (lang !== "mermaid") { return false; }
          var pre = document.createElement("pre");
          pre.className = "mermaid";
          pre.textContent = token.text;
          return pre.outerHTML + "\n";
        }
      }
    });
    html = window.marked.parse(source.textContent, { gfm: true, async: false });
  } catch (e) {
    say("The document could not be formatted, so the source is shown.");
    return;
  }

  // HTML written in the document is shown, but cannot run script or load anything outside.
  var doc = new DOMParser().parseFromString("<!DOCTYPE html><body>" + html, "text/html");
  var drop = "script,iframe,frame,frameset,object,embed,applet,base,meta,link,style,form,template,portal,noscript,button,select,textarea,animate,set,animateMotion,animateTransform";
  doc.body.querySelectorAll(drop).forEach(function (el) { el.remove(); });
  doc.body.querySelectorAll("input").forEach(function (el) {
    if (el.getAttribute("type") !== "checkbox") { el.remove(); } else { el.disabled = true; }
  });
  doc.body.querySelectorAll("*").forEach(function (el) {
    Array.prototype.slice.call(el.attributes).forEach(function (a) {
      var name = a.name.toLowerCase();
      var value = a.value.replace(/[\s\u0000-\u001f]+/g, "").toLowerCase();
      if (name.indexOf("on") === 0 || name === "srcdoc" || name === "formaction" || name === "style" ||
          (/(^|:)(href|src|action|xlink:href|data|poster|background)$/.test(name) &&
           (value.indexOf("javascript:") === 0 || value.indexOf("vbscript:") === 0 ||
            (value.indexOf("data:") === 0 && !(el.tagName === "IMG" && value.indexOf("data:image/") === 0))))) {
        el.removeAttribute(a.name);
      }
    });
  });
  // Relative images and pages: the viewer URL of a file is /d/... (or /a/N/v/...); its bytes are under /r/.
  function toRaw(path) {
    if (path.indexOf("/d/") === 0) { return "/r/" + path.slice(3); }
    var m = /^\/a\/(\d+)\/v\//.exec(path);
    return m ? "/a/" + m[1] + "/r/" + path.slice(m[0].length) : path;
  }
  function local(value) {
    if (!value || /^[a-z][a-z0-9+.-]*:/i.test(value) || value.indexOf("//") === 0 || value.charAt(0) === "#") { return null; }
    var u = new URL(value, location.href);
    return u.origin === location.origin ? u : null;
  }
  doc.body.querySelectorAll("img[src]").forEach(function (el) {
    var u = local(el.getAttribute("src"));
    if (u) { el.setAttribute("src", toRaw(u.pathname) + u.search); }
  });
  doc.body.querySelectorAll("a[href]").forEach(function (el) {
    var u = local(el.getAttribute("href"));
    if (u && /\.(html?|xhtml)$/i.test(u.pathname)) { el.setAttribute("href", toRaw(u.pathname) + u.search + u.hash); }
  });
  while (doc.body.firstChild) { out.appendChild(document.adoptNode(doc.body.firstChild)); }
  source.hidden = true;
  out.hidden = false;

  var diagrams = out.querySelectorAll("pre.mermaid");
  if (!diagrams.length) { return; }
  if (!window.mermaid || typeof window.mermaid.run !== "function") {
    say("The diagram library (mermaid) could not be loaded, so diagrams are shown as source.");
    return;
  }
  try {
    window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
    window.mermaid.run({ nodes: diagrams, suppressErrors: true }).catch(function () {
      say("Some diagrams could not be drawn.");
    });
  } catch (e) {
    say("The diagrams could not be drawn, so they are shown as source.");
  }
})();
"""
