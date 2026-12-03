"""Fenced code blocks inside a model answer: splitting, file-name guessing, saving and ZIP packing (no Qt).

The same parsing rules are mirrored in the web chat (notus/webui.py) - keep both in sync.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass

_OPEN = re.compile(r"^([ \t]*)(`{3,})[ \t]*([^`\n]*)$")
_CLOSE = re.compile(r"^[ \t]*(`{3,})[ \t]*$")

# canonical language -> (aliases, extensions; the first one is used for new files)
_LANGS = {
    "python": (("py", "python3"), ("py", "pyw")),
    "javascript": (("js", "node", "jsx"), ("js", "mjs", "cjs", "jsx")),
    "typescript": (("ts", "tsx"), ("ts", "tsx")),
    "kotlin": (("kt", "kts"), ("kt", "kts")),
    "java": ((), ("java",)),
    "c": (("h",), ("c", "h")),
    "cpp": (("c++", "cc", "cxx", "hpp"), ("cpp", "cc", "cxx", "hpp", "hh", "h")),
    "csharp": (("cs", "c#"), ("cs",)),
    "go": (("golang",), ("go",)),
    "rust": (("rs",), ("rs",)),
    "swift": ((), ("swift",)),
    "dart": ((), ("dart",)),
    "php": ((), ("php",)),
    "ruby": (("rb",), ("rb",)),
    "lua": ((), ("lua",)),
    "bash": (("sh", "shell", "zsh", "console", "terminal"), ("sh", "bash", "zsh")),
    "powershell": (("ps1", "pwsh"), ("ps1", "psm1")),
    "bat": (("batch", "cmd"), ("bat", "cmd")),
    "html": (("htm",), ("html", "htm")),
    "css": (("scss", "less"), ("css", "scss", "less")),
    "json": (("jsonc",), ("json", "jsonc")),
    "yaml": (("yml",), ("yml", "yaml")),
    "toml": ((), ("toml",)),
    "ini": (("cfg", "conf", "properties"), ("ini", "cfg", "conf", "properties")),
    "xml": (("svg",), ("xml", "svg", "xaml", "plist")),
    "sql": ((), ("sql",)),
    "gradle": ((), ("gradle", "kts")),
    "markdown": (("md",), ("md", "markdown")),
    "diff": (("patch",), ("diff", "patch")),
    "text": (("txt", "plaintext", "plain", "log", "csv"), ("txt", "log", "csv")),
}
_ALIAS = {}
for _canon, (_aliases, _exts) in _LANGS.items():
    _ALIAS[_canon] = _canon
    for _a in _aliases:
        _ALIAS[_a] = _canon

KNOWN_NAMES = {"dockerfile", "makefile", "gemfile", "procfile", "jenkinsfile", "vagrantfile", "license", "readme"}
_PATH = re.compile(r"^(?:[\w.@+-]+/)*(?:[\w@+-][\w.@+-]*\.[A-Za-z0-9]{1,8}|\.[\w.-]+)$")
_NAME_ATTR = re.compile(r"""(?:title|file|filename|path|name)\s*[=:]\s*["']?([^"'\s}]+)""", re.I)
_COMMENT = re.compile(
    r"^\s*(?:#|//|--|;|%|/\*+|<!--|\*|rem\b)\s*(?:(?:file(?:name)?|path|name)\s*[:=]\s*)?(\S+?)\s*(?:\*/|-->)?\s*$", re.I)


@dataclass
class Segment:
    kind: str                 # "text" | "code"
    text: str                 # prose, or the code without the fences
    lang: str = ""            # canonical language ("" if unknown / not given)
    info: str = ""            # everything after the opening fence
    closed: bool = True       # False while the closing fence has not arrived yet (streaming)
    before: str = ""          # last non-empty prose line in front of a code block


@dataclass
class Block:
    lang: str
    code: str
    name: str = ""            # guessed file name / relative path ("" = unknown)


# ---------------------------------------------------------------- splitting
def _dedent(line: str, n: int) -> str:
    i = 0
    while i < n and i < len(line) and line[i] in " \t":
        i += 1
    return line[i:]


def _last_line(buf: list) -> str:
    for ln in reversed(buf):
        if ln.strip():
            return ln
    return ""


def split_segments(text: str) -> list[Segment]:
    """Cut an answer into prose and fenced code. Understands indented fences (inside lists), longer fences and
    ```markdown blocks that contain ```bash blocks of their own (typical for generated README files)."""
    lines = text.replace("\r\n", "\n").split("\n")
    segs: list[Segment] = []
    buf: list[str] = []
    i, n = 0, len(lines)

    def flush() -> None:
        if "".join(buf).strip():
            segs.append(Segment("text", "\n".join(buf)))
        buf.clear()

    while i < n:
        m = _OPEN.match(lines[i])
        if not m:
            buf.append(lines[i])
            i += 1
            continue
        before = _last_line(buf)
        flush()
        indent, fence, info = len(m.group(1)), len(m.group(2)), m.group(3).strip()
        lang, _name = parse_info(info)
        nest = fence == 3 and lang in ("markdown",)
        depth, body, closed = 0, [], False
        i += 1
        while i < n:
            ln = lines[i]
            c = _CLOSE.match(ln)
            if c and len(c.group(1)) >= fence:
                if depth == 0:
                    closed = True
                    i += 1
                    break
                depth -= 1
            elif nest:
                o = _OPEN.match(ln)
                if o and o.group(3).strip():
                    depth += 1
            body.append(_dedent(ln, indent))
            i += 1
        segs.append(Segment("code", "\n".join(body), lang, info, closed, before))
    flush()
    return segs


# ---------------------------------------------------------------- language / file name helpers
def canon_lang(lang: str) -> str:
    return _ALIAS.get((lang or "").strip().lower(), (lang or "").strip().lower())


def exts_for(lang: str) -> tuple:
    return _LANGS.get(canon_lang(lang), ((), ()))[1]


def ext_for(lang: str) -> str:
    e = exts_for(lang)
    return e[0] if e else "txt"


def is_pathlike(s: str) -> bool:
    s = (s or "").strip()
    if not s or len(s) > 200 or s.lower().startswith(("http", "www.")):
        return False
    if re.fullmatch(r"[\d.]+", s):                       # version numbers
        return False
    if s.rsplit("/", 1)[-1].lower() in KNOWN_NAMES:
        return True
    return bool(_PATH.match(s))


def _ext_of(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def _ext_matches(name: str, lang: str) -> bool:
    exts = exts_for(lang)
    return not exts or _ext_of(name) in exts or name.rsplit("/", 1)[-1].lower() in KNOWN_NAMES


def parse_info(info: str) -> tuple:
    """(canonical language, file name) from an opening fence like ``python title="app/main.py"`` or ``main.py``."""
    info = (info or "").strip()
    if not info:
        return "", ""
    first = re.split(r"[\s:{,(=\[]", info, maxsplit=1)[0]
    rest = info[len(first):]
    name = ""
    m = _NAME_ATTR.search(info)
    if m and is_pathlike(m.group(1)):
        name = m.group(1)
    if not name:
        for tok in re.split(r"[\s:,\[\]{}()=]+", rest):
            if tok and is_pathlike(tok):
                name = tok
                break
    lang = first
    if not name and is_pathlike(first) and "." in first:     # ```main.py
        name, lang = first, _ext_of(first)
    elif first.lower() in KNOWN_NAMES:
        lang = first
    return canon_lang(lang), name


def _comment_name(code: str) -> str:
    for line in code.split("\n"):
        if not line.strip():
            continue
        m = _COMMENT.match(line)
        if m and is_pathlike(m.group(1)):
            return m.group(1)
        return ""
    return ""


def _before_name(line: str, lang: str) -> str:
    s = (line or "").strip()
    if not s or len(s) > 200:
        return ""
    t = re.sub(r"^[#>\-*\d.)\s]+", "", s).replace("**", "").replace("__", "")
    t = re.sub(r"^(?:file(?:name)?|path|файл|имя файла|путь)\s*[:\-–—]?\s*", "", t, flags=re.I)
    t = t.strip().rstrip(":").strip().strip("`'\"").strip()
    if is_pathlike(t) and _ext_matches(t, lang):
        return t
    cands = [x.strip() for x in re.findall(r"`([^`\n]+)`", s) if is_pathlike(x.strip())]
    if len(cands) == 1 and _ext_matches(cands[0], lang) and lang not in ("bash", "powershell", "bat"):
        return cands[0]
    return ""


def guess_name(seg: Segment) -> str:
    """Best guess of the file name a code block is meant for ('' if none)."""
    lang, name = parse_info(seg.info)
    name = name or _comment_name(seg.text) or _before_name(seg.before, lang)
    return safe_arcname(name) if name and _ext_matches(name, lang) else ""


def safe_arcname(name: str) -> str:
    n = re.sub(r"^[A-Za-z]:", "", (name or "").replace("\\", "/"))
    parts = []
    for p in n.split("/"):
        if p in ("", ".", ".."):
            continue
        p = re.sub(r'[<>:"|?*\x00-\x1f]', "_", p).strip(" ")
        if p:
            parts.append(p)
    return "/".join(parts[:12])[:200]


# ---------------------------------------------------------------- blocks of a whole answer
def code_blocks(text: str) -> list[Block]:
    return [Block(s.lang, s.text, guess_name(s)) for s in split_segments(text) if s.kind == "code"]


def suggest_filename(block: Block, index: int = 1) -> str:
    """File name proposed in the 'Save' dialog (no folders)."""
    if block.name:
        return block.name.rsplit("/", 1)[-1]
    return "code%s.%s" % ("" if index <= 1 else "-%d" % index, ext_for(block.lang))


def zip_members(blocks: list) -> list:
    """[(archive path, text)] for blocks whose file name is known; duplicate names get a numeric suffix."""
    out, seen = [], {}
    for b in blocks:
        if not b.name:
            continue
        name = safe_arcname(b.name)
        if not name:
            continue
        k = name.lower()
        seen[k] = seen.get(k, 0) + 1
        if seen[k] > 1:
            stem, dot, ext = name.rpartition(".")
            name = "%s_%d.%s" % (stem, seen[k], ext) if dot and stem else "%s_%d" % (name, seen[k])
        out.append((name, b.code))
    return out


def pack_zip(members: list, path: str) -> int:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, code in members:
            z.writestr(name, code if code.endswith("\n") else code + "\n")
    return len(members)


def write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text if text.endswith("\n") else text + "\n")
