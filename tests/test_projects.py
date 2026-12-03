"""Logic tests for project archives (tree, requests, budgets, pinned messages). No Qt needed.

    python tests/test_projects.py
"""
import os
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "qtmock"))      # notus.client imports PyQt6
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ["NOTUS_DATA_DIR"] = str(TMP / "data")

from notus import attachments, projects as P          # noqa: E402
from notus.client import fit_messages, message_text   # noqa: E402


def make_zip(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("App-main/README.md", "# App\n```bash\nrun\n```\n")
        z.writestr("App-main/app/src/main/java/com/x/Main.kt", "fun main() {}\n")
        z.writestr("App-main/app/src/main/java/com/x/util/Util.kt", "object Util\n")
        z.writestr("App-main/app/src/main/res/drawable/icon.png", b"\x89PNG\x00\x01")
        z.writestr("App-main/app/build/outputs/app.apk", b"PK\x00")
        z.writestr("App-main/.git/HEAD", "ref")
        z.writestr("App-main/node_modules/a/b.js", "x")
        for i in range(120):
            z.writestr("App-main/app/src/main/res/values/s%03d.xml" % i, "<r/>")


def main():
    zp = TMP / "App-main.zip"
    make_zip(zp)
    src = P.open_source(str(zp))
    lst = src.listing()
    assert lst.root == "App-main" and lst.skipped == 3, (lst.root, lst.skipped)
    assert "app/build/outputs/app.apk" not in lst.raw and ".git/HEAD" not in lst.raw

    big = P.render_tree(lst.entries, 100000)
    assert "app/src/main/" in big and "java/com/x/" in big, big          # single-child folders are merged
    small = P.render_tree(lst.entries, 400)
    assert len(small) <= 400 and "files," in small, small          # collapsed to fit
    head = P.tree_text("App-main.zip", lst, 2000)
    assert "[[open: path/to/file]]" in head and len(head) < 2200
    noacc = P.tree_text("App-main.zip", lst, 2000, can_open=False)         # access switched off in Settings
    assert "[[open" not in noacc and "ask the user to send it" in noacc and "app/src/main/" in noacc

    assert P.parse_open_requests("x [[open: README.md, app/src/main/java/com/x/Main.kt]]\n[[open: README.md]]") == [
        "README.md", "app/src/main/java/com/x/Main.kt"]
    assert P.resolve(lst, "Main.kt") == ("file", "app/src/main/java/com/x/Main.kt")
    assert P.resolve(lst, "App-main/README.md") == ("file", "README.md")
    assert P.resolve(lst, "util/") == ("dir", "app/src/main/java/com/x/util/")
    assert P.resolve(lst, "nope.kt")[0] == "missing"

    a = P.build_attachment(src, lst, "App-main.zip", "tree", ["README.md"], 5000, 2000)
    assert a["pin"] and a["files"][0]["group"] == "App-main.zip" and a["files"][1]["text"].startswith("# App"), a
    a2 = P.build_attachment(src, lst, "App-main.zip", "full", ["README.md", "app/src/main/java/com/x/Main.kt"], 30, 2000)
    assert a2["cut"] >= 1 and len(a2["files"]) == 1                # budget exceeded -> reported, not crashed
    src.close()

    stored = P.store_archive("chat1", str(zp))
    assert Path(stored).is_file() and stored != str(zp)
    files, notes = P.read_requested([{"name": "App-main.zip", "stored": stored}],
                                    ["Main.kt", "app/src/main/res/drawable/", "icon.png", "missing.kt"], 4000)
    assert files[0]["text"].startswith("fun main") and "drawable" in files[1]["name"], files
    assert any("binary" in n for n in notes) and any("Not found" in n for n in notes), notes
    zp.unlink(); P.drop_archives("chat1"); assert not Path(stored).exists()

    # tar.gz and a plain folder
    d = TMP / "proj"; (d / "src").mkdir(parents=True); (d / "src" / "a.kt").write_text("fun a() {}")
    (d / "README.md").write_bytes("привет".encode("cp1251"))
    with tarfile.open(TMP / "p.tar.gz", "w:gz") as tf:
        tf.add(d, arcname="proj")
    for target in (str(TMP / "p.tar.gz"), str(d)):
        s = P.open_source(target); l = s.listing()
        assert [e.path for e in l.entries] == ["README.md", "src/a.kt"], l.entries
        assert P.read_text(s, l, "README.md", 100)[0] == "привет"; s.close()
    for bad in ("x.7z", "x.rar"):
        (TMP / bad).write_bytes(b"x")
        assert attachments.kind_of(str(TMP / bad)) == "bad-archive"
    assert attachments.kind_of(str(d)) == "dir" and attachments.kind_of(str(TMP / "p.tar.gz")) == "archive"
    (TMP / "Dockerfile").write_text("FROM x"); (TMP / "t.foo").write_text("text"); (TMP / "b.dat2").write_bytes(b"\x00\x01")
    assert [attachments.kind_of(str(TMP / n)) for n in ("Dockerfile", "t.foo", "b.dat2")] == ["file", "file", "unknown"]

    # the file tree message stays in the prompt although old messages are dropped
    hist = [{"role": "user", "content": "task", "pin": True, "files": [{"name": "t", "text": "TREE"}]}]
    for i in range(30):
        hist += [{"role": "assistant", "content": "a%d " % i + "x" * 900}, {"role": "user", "content": "u%d " % i + "y" * 900}]
    out = fit_messages("", hist, 4096, 1024)
    assert "TREE" in out[0]["content"] and len(out) < len(hist), len(out)
    assert "````" in message_text({"files": [{"name": "r", "text": "```x```"}], "content": "hi"})
    print("PASS  projects: tree, requests, budgets, tar/dir, pinned tree")


main()
