"""Source-code archives (.zip, .tar.gz, ...) and folders presented to the model as a file *tree*.

The model first sees only the structure (cheap on small contexts). It asks for what it needs with a line such as
``[[open: app/src/Main.kt]]`` (a path ending with ``/`` lists a folder); Notus then reads those files straight from
the archive and sends them back automatically. Nothing is ever extracted to disk. No Qt imports here.
"""
from __future__ import annotations

import os
import re
import shutil
import tarfile
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import paths
from .attachments import TEXT_EXT, TEXT_NAMES, decode_text

MAX_ENTRIES = 60000                 # refuse absurd archives
MAX_FILE_BYTES = 1024 * 1024        # never read more than this from one file
MAX_COPY_BYTES = 200 * 1024 * 1024  # bigger archives are referenced in place instead of being copied
MAX_OPEN_PER_REQUEST = 6
MAX_AUTO_ROUNDS = 4                 # automatic "send the files you asked for" rounds per user message

IGNORE_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".gradle", ".idea", ".vscode", ".vs", "build", "dist", "out",
    "target", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".next", ".nuxt", ".cache", "pods",
    "deriveddata", ".dart_tool", "__macosx", ".externalnativebuild", ".cxx", "captures",
}
IGNORE_FILES = {".ds_store", "thumbs.db", "desktop.ini"}
JUNK_EXT = {".pyc", ".pyo", ".class", ".o", ".obj", ".tmp", ".swp"}
BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".icns", ".tif", ".tiff", ".psd", ".mp3", ".wav", ".ogg",
    ".flac", ".m4a", ".mp4", ".mkv", ".avi", ".mov", ".webm", ".exe", ".dll", ".so", ".dylib", ".a", ".lib", ".apk",
    ".aab", ".jar", ".aar", ".zip", ".7z", ".rar", ".gz", ".tar", ".bz2", ".xz", ".gguf", ".bin", ".dat", ".db",
    ".sqlite", ".ttf", ".otf", ".woff", ".woff2", ".pdf", ".docx", ".xlsx", ".pptx", ".onnx", ".pt", ".pth", ".safetensors",
}


class ProjectError(Exception):
    pass


@dataclass
class Entry:
    path: str          # display path ('/' separators, common root folder removed)
    size: int


@dataclass
class Listing:
    entries: list = field(default_factory=list)      # list[Entry], after filtering
    raw: dict = field(default_factory=dict)          # display path -> path inside the archive
    total: int = 0                                   # files seen in the archive
    skipped: int = 0                                 # files hidden (build output, .git, node_modules ...)
    root: str = ""                                   # common top folder that was removed from the paths

    @property
    def size(self) -> int:
        return sum(e.size for e in self.entries)


# ---------------------------------------------------------------- sources
class Source:
    def raw_entries(self) -> list:                   # [(path inside the archive, size)]
        raise NotImplementedError

    def read_bytes(self, raw_path: str, limit: int) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def listing(self) -> Listing:
        return make_listing(self.raw_entries())


class ZipSource(Source):
    def __init__(self, path: str) -> None:
        try:
            self.z = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as e:
            raise ProjectError(str(e)) from e

    def raw_entries(self) -> list:
        infos = self.z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ProjectError("too many files in the archive")
        return [(i.filename, i.file_size) for i in infos if not i.is_dir()]

    def read_bytes(self, raw_path: str, limit: int) -> bytes:
        try:
            with self.z.open(raw_path) as f:
                return f.read(limit)
        except (RuntimeError, OSError, KeyError, zipfile.BadZipFile) as e:      # encrypted / damaged member
            raise ProjectError(str(e)) from e

    def close(self) -> None:
        self.z.close()


class TarSource(Source):
    def __init__(self, path: str) -> None:
        try:
            self.t = tarfile.open(path, "r:*")
            self.members = {m.name: m for m in self.t.getmembers() if m.isfile()}
        except (OSError, tarfile.TarError, EOFError) as e:
            raise ProjectError(str(e)) from e
        if len(self.members) > MAX_ENTRIES:
            raise ProjectError("too many files in the archive")

    def raw_entries(self) -> list:
        return [(n, m.size) for n, m in self.members.items()]

    def read_bytes(self, raw_path: str, limit: int) -> bytes:
        try:
            f = self.t.extractfile(self.members[raw_path])
            return f.read(limit) if f is not None else b""
        except (OSError, tarfile.TarError, KeyError, EOFError) as e:
            raise ProjectError(str(e)) from e

    def close(self) -> None:
        self.t.close()


class DirSource(Source):
    def __init__(self, path: str) -> None:
        self.root = path

    def raw_entries(self) -> list:
        out = []
        for base, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if d.lower() not in IGNORE_DIRS]          # do not even walk node_modules & co
            for name in files:
                full = os.path.join(base, name)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                out.append((os.path.relpath(full, self.root).replace(os.sep, "/"), size))
                if len(out) > MAX_ENTRIES:
                    raise ProjectError("too many files in the folder")
        return out

    def read_bytes(self, raw_path: str, limit: int) -> bytes:
        try:
            with open(os.path.join(self.root, raw_path.replace("/", os.sep)), "rb") as f:
                return f.read(limit)
        except OSError as e:
            raise ProjectError(str(e)) from e


def open_source(path: str) -> Source:
    p = Path(path)
    if p.is_dir():
        return DirSource(str(p))
    name = p.name.lower()
    if name.endswith(".zip"):
        return ZipSource(str(p))
    if name.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        return TarSource(str(p))
    raise ProjectError("unsupported archive type (use .zip, .tar.gz or a folder)")


def _normalize(raw: str) -> str:
    parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
    return "" if ".." in parts else "/".join(parts)


def _hidden(path: str) -> bool:
    parts = path.split("/")
    if any(p.lower() in IGNORE_DIRS for p in parts[:-1]):
        return True
    name = parts[-1].lower()
    return name in IGNORE_FILES or PurePosixPath(name).suffix in JUNK_EXT


def make_listing(raw_entries: list) -> Listing:
    """Normalise paths, drop the common root folder (GitHub zips: 'Project-main/') and hide build output / .git / ..."""
    lst = Listing()
    cleaned = [(_normalize(r), r, s) for r, s in raw_entries]
    cleaned = [(n, r, s) for n, r, s in cleaned if n]
    lst.total = len(cleaned)
    firsts = {n.split("/", 1)[0] for n, _r, _s in cleaned}
    if len(firsts) == 1 and all("/" in n for n, _r, _s in cleaned):
        lst.root = firsts.pop()
    for n, r, s in cleaned:
        shown = n[len(lst.root) + 1:] if lst.root else n
        if _hidden(shown):
            lst.skipped += 1
            continue
        lst.entries.append(Entry(shown, int(s)))
        lst.raw[shown] = r
    lst.entries.sort(key=lambda e: e.path.lower())
    return lst


# ---------------------------------------------------------------- text files
def is_text_name(path: str) -> bool:
    """Worth offering as text (by name only): known code / text extensions and extension-less files."""
    p = PurePosixPath(path)
    name, ext = p.name.lower(), p.suffix.lower()
    if name in TEXT_NAMES or ext in TEXT_EXT:
        return True
    return ext == "" and name not in IGNORE_FILES


def read_text(src: Source, lst: Listing, path: str, limit_chars: int) -> tuple:
    """(text, truncated). Raises ProjectError for binary / unreadable files."""
    raw_path = lst.raw.get(path)
    if raw_path is None:
        raise ProjectError("no such file")
    data = src.read_bytes(raw_path, MAX_FILE_BYTES + 1)
    if b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ProjectError("binary file")
    truncated = len(data) > MAX_FILE_BYTES
    text = decode_text(data[:MAX_FILE_BYTES]).replace("\r\n", "\n")
    if len(text) > limit_chars:
        text, truncated = text[:max(limit_chars, 0)], True
    return text, truncated


# ---------------------------------------------------------------- tree rendering
def fmt_size(n: int) -> str:
    if n < 1024:
        return "%d B" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024)
    return "%.1f MB" % (n / 1024 / 1024)


class _Node:
    def __init__(self) -> None:
        self.dirs: dict = {}
        self.files: list = []
        self._count = None

    def count(self) -> tuple:
        if self._count is None:
            n, size = len(self.files), sum(s for _n, s in self.files)
            for d in self.dirs.values():
                dn, ds = d.count()
                n, size = n + dn, size + ds
            self._count = (n, size)
        return self._count


def _build(entries: list) -> _Node:
    root = _Node()
    for e in entries:
        parts = e.path.split("/")
        node = root
        for d in parts[:-1]:
            node = node.dirs.setdefault(d, _Node())
        node.files.append((parts[-1], e.size))
    return root


def _render(node: _Node, depth: int, max_depth: int, max_files: int, out: list) -> None:
    pad = "  " * depth
    for name in sorted(node.dirs, key=str.lower):
        sub = node.dirs[name]
        label = name
        while not sub.files and len(sub.dirs) == 1:                 # a/b/c/ instead of three nested levels
            (k, sub), = sub.dirs.items()
            label += "/" + k
        n, size = sub.count()
        if depth + 1 >= max_depth:
            out.append("%s%s/  [%d files, %s]" % (pad, label, n, fmt_size(size)))
        else:
            out.append("%s%s/" % (pad, label))
            _render(sub, depth + 1, max_depth, max_files, out)
    files = sorted(node.files, key=lambda f: f[0].lower())
    for name, size in files[:max_files]:
        out.append("%s%s (%s)" % (pad, name, fmt_size(size)))
    if len(files) > max_files:
        rest = files[max_files:]
        out.append("%s… +%d more files (%s)" % (pad, len(rest), fmt_size(sum(s for _n, s in rest))))


_LEVELS = [(99, 10 ** 9), (8, 60), (6, 30), (5, 20), (4, 12), (3, 8), (2, 5), (1, 3)]


def render_tree(entries: list, max_chars: int) -> str:
    """Indented file tree that fits into max_chars: deep folders are collapsed to '[N files, size]' when needed."""
    root = _build(entries)
    text = ""
    for max_depth, max_files in _LEVELS:
        out: list = []
        _render(root, 0, max_depth, max_files, out)
        text = "\n".join(out)
        if len(text) <= max_chars:
            return text
    return text[:max(max_chars, 200)] + "\n…"


def tree_text(name: str, lst: Listing, max_chars: int, can_open: bool = True) -> str:
    """Header + file tree. can_open=True: the model may request files itself; False: it must ask the user to send them."""
    if can_open:
        rule = ("To read files, answer with lines like [[open: path/to/file]] (up to %d per reply; a folder path ending "
                "with / lists that folder) and stop - the contents will be sent to you." % MAX_OPEN_PER_REQUEST)
    else:
        rule = ("You cannot open files yourself. When you need a file, ask the user to send it and name its exact "
                "path (for example: please send src/Main.kt).")
    head = ('Project archive "%s": %d files, %s.%s\nYou only see the file tree below, not the contents. %s '
            "Do not guess what unread files contain.\n\n"
            % (name, len(lst.entries), fmt_size(lst.size),
               (" %d build / VCS files hidden." % lst.skipped) if lst.skipped else "", rule))
    return head + render_tree(lst.entries, max(600, max_chars - len(head)))


# ---------------------------------------------------------------- attaching
def store_archive(chat_id: str, path: str) -> str:
    """Keep a private copy of the archive so the model can ask for files later even if the original is moved."""
    p = Path(path)
    if p.is_dir():
        return str(p)
    try:
        if p.stat().st_size > MAX_COPY_BYTES:
            return str(p)
        d = paths.archives_dir() / (chat_id or "misc")
        d.mkdir(parents=True, exist_ok=True)
        dst = d / ("%s_%s" % (uuid.uuid4().hex[:6], p.name))
        shutil.copy2(p, dst)
        return str(dst)
    except OSError:
        return str(p)


def drop_archives(chat_id: str) -> None:
    shutil.rmtree(paths.archives_dir() / chat_id, ignore_errors=True)


def build_attachment(src: Source, lst: Listing, name: str, mode: str, picked: list, max_chars: int,
                     tree_chars: int, can_open: bool = True) -> dict:
    """What goes into the message. mode 'tree': pinned tree + the picked files; mode 'full': all picked files as text.
    Returns {"name", "mode", "files": [{"name", "text", "truncated", "group"}], "pin": bool, "cut": int} where
    'cut' counts the picked files that did not fit, were cut off or could not be read."""
    files: list = []
    cut = 0
    if mode == "full":
        parts, used = [], 0
        for path in picked:
            if used >= max_chars:
                cut += 1
                continue
            try:
                text, trunc = read_text(src, lst, path, max_chars - used)
            except ProjectError:
                cut += 1
                continue
            block = "=== %s ===\n%s" % (path, text)
            parts.append(block)
            used += len(block)
            cut += 1 if trunc else 0
        files.append({"name": "%s (%d)" % (name, len(parts)), "text": "\n\n".join(parts), "truncated": bool(cut),
                      "group": name})
        return {"name": name, "mode": "full", "files": files, "pin": False, "cut": cut}
    files.append({"name": "%s — tree" % name, "text": tree_text(name, lst, tree_chars, can_open), "truncated": False,
                  "group": name})
    used = 0
    for path in picked:
        if used >= max_chars:
            cut += 1
            continue
        try:
            text, trunc = read_text(src, lst, path, max_chars - used)
        except ProjectError:
            cut += 1
            continue
        used += len(text)
        cut += 1 if trunc else 0
        files.append({"name": "%s:%s" % (name, path), "text": text, "truncated": trunc, "group": name})
    return {"name": name, "mode": "tree", "files": files, "pin": True, "cut": cut}


# ---------------------------------------------------------------- model requests
_OPEN_RE = re.compile(r"\[\[\s*(?:open|read|file)\s*:\s*([^\]\n]+?)\s*\]\]", re.I)


def parse_open_requests(text: str) -> list:
    out: list = []
    for m in _OPEN_RE.finditer(text or ""):
        for part in m.group(1).split(","):
            p = part.strip().strip("`'\"")
            if p and p not in out:
                out.append(p)
    return out[:MAX_OPEN_PER_REQUEST]


def resolve(lst: Listing, request: str) -> tuple:
    """('file', path) | ('dir', prefix) | ('ambiguous', [paths]) | ('missing', None)."""
    r = request.strip().strip("`'\"").replace("\\", "/")
    r = re.sub(r"^\./", "", r).lstrip("/")
    want_dir = r.endswith("/")
    r = r.rstrip("/")
    if lst.root and r.lower().startswith(lst.root.lower() + "/"):
        r = r[len(lst.root) + 1:]
    if not r:
        return ("dir", "") if want_dir else ("missing", None)
    low = r.lower()
    names = [e.path for e in lst.entries]
    if not want_dir:
        if r in lst.raw:
            return ("file", r)
        for p in names:
            if p.lower() == low:
                return ("file", p)
    if any(p.lower().startswith(low + "/") for p in names):
        return ("dir", next(p for p in names if p.lower().startswith(low + "/"))[:len(low) + 1])
    cands = [] if want_dir else [p for p in names if p.lower().endswith("/" + low)]
    if len(cands) == 1:
        return ("file", cands[0])
    if len(cands) > 1:
        return ("ambiguous", cands[:6])
    folders = {p[:p.lower().rfind("/" + low + "/") + len(low) + 2] for p in names if "/" + low + "/" in p.lower()}
    if len(folders) == 1:                               # 'ui/' when there is exactly one folder with that name
        return ("dir", folders.pop())
    return ("missing", None)


def folder_listing(lst: Listing, prefix: str, max_chars: int = 3000) -> str:
    sub = [Entry(e.path[len(prefix):], e.size) for e in lst.entries if e.path.startswith(prefix)]
    return render_tree(sub, max_chars)


def read_requested(refs: list, requests: list, budget: int) -> tuple:
    """Answer the model's [[open: ...]] requests from the stored archives. Returns (files, notes)."""
    files: list = []
    notes: list = []
    opened: list = []
    try:
        for ref in refs:
            try:
                src = open_source(ref.get("stored", ""))
                opened.append((ref.get("name", "archive"), src, src.listing()))
            except ProjectError:
                notes.append('Archive "%s" is no longer available.' % ref.get("name", "?"))
        remaining = budget
        for req in requests[:MAX_OPEN_PER_REQUEST]:
            hit = None
            for name, src, lst in opened:
                kind, val = resolve(lst, req)
                if kind != "missing":
                    hit = (name, src, lst, kind, val)
                    break
            if hit is None:
                notes.append("Not found: %s" % req)
                continue
            name, src, lst, kind, val = hit
            if kind == "ambiguous":
                notes.append("%s is ambiguous, candidates: %s" % (req, ", ".join(val)))
            elif kind == "dir":
                files.append({"name": "%s:%s" % (name, val or "/"), "text": folder_listing(lst, val), "truncated": False})
            elif remaining <= 0:
                notes.append("%s: no room left in the context, ask for fewer files" % req)
            else:
                try:
                    text, trunc = read_text(src, lst, val, remaining)
                except ProjectError as e:
                    notes.append("%s: %s" % (req, e))
                    continue
                remaining -= len(text)
                files.append({"name": "%s:%s" % (name, val), "text": text, "truncated": trunc})
    finally:
        for _n, src, _l in opened:
            src.close()
    return files, notes
