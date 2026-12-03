"""Pure-logic tests for code blocks (Python) and parity with the web chat's JavaScript port (needs node, optional).

    python tests/test_codeblocks.py
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from notus import codefiles as cf  # noqa: E402

CASES = json.loads((ROOT / "tests" / "codeblocks_cases.json").read_text(encoding="utf-8"))


def py_view(text):
    segs = [{"kind": s.kind, "text": s.text, "lang": s.lang, "closed": s.closed,
             "name": cf.guess_name(s) if s.kind == "code" else ""} for s in cf.split_segments(text)]
    blocks = cf.code_blocks(text)
    return {"segs": segs, "zip": [list(m) for m in cf.zip_members(blocks)],
            "suggest": [cf.suggest_filename(b, i + 1) for i, b in enumerate(blocks)]}


def check_python():
    v = py_view(CASES[0])
    assert [s["kind"] for s in v["segs"]] == ["text", "code", "text"] and v["segs"][1]["lang"] == "python"
    v = py_view(CASES[1])
    assert [s["name"] for s in v["segs"] if s["kind"] == "code"] == ["main.py", "app/build.gradle.kts"]
    v = py_view(CASES[2])                                    # ```markdown with an inner ```bash block stays one block
    assert [s["kind"] for s in v["segs"]] == ["code", "text"] and "```bash" in v["segs"][0]["text"]
    v = py_view(CASES[3])                                    # indented fence in a list item is dedented
    assert v["segs"][1]["text"] == "ls -la"
    v = py_view(CASES[4])
    assert [s["name"] for s in v["segs"]] == ["src/app.py", "main.py", "utils/helper.js"]
    assert py_view(CASES[5])["segs"][1]["name"] == ""        # 'os.path' in prose is not a file name for a bash block
    assert py_view(CASES[7])["segs"][-1]["closed"] is False  # streaming: fence not closed yet
    assert [m[0] for m in py_view(CASES[8])["zip"]] == ["a.py", "a_2.py"]
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "x.zip"
        cf.pack_zip(cf.zip_members(cf.code_blocks(CASES[8])), str(out))
        with zipfile.ZipFile(out) as z:
            assert z.read("a.py") == b"1\n" and z.testzip() is None
    print("PASS  python: code block parsing")


def check_js():
    node = shutil.which("node")
    if not node:
        print("SKIP  js parity (node not installed)")
        return
    from notus import webui
    script = re.search(r"/\*CODE-BEGIN\*/(.*)/\*CODE-END\*/", webui.HTML, re.S).group(1)
    harness = """
%s
const cases=%s, out=[];
for(const text of cases){
  const segs=splitSegments(text).map(g=>({kind:g.kind,text:g.text,lang:g.lang||"",closed:g.kind==="code"?g.closed:true,name:g.kind==="code"?guessName(g):""}));
  const blocks=codeBlocks(text);
  out.push({segs:segs,zip:zipMembers(blocks),suggest:blocks.map((b,i)=>suggestName(b,i+1))});
}
(async()=>{
  const zb=makeZip(zipMembers(codeBlocks(cases[8])));
  require("fs").writeFileSync(process.argv[2],Buffer.from(await zb.arrayBuffer()));
  console.log(JSON.stringify(out));
})();
""" % (script, json.dumps(CASES))
    with tempfile.TemporaryDirectory() as d:
        js, zp = Path(d) / "h.js", Path(d) / "z.zip"
        js.write_text(harness, encoding="utf-8")
        r = subprocess.run([node, str(js), str(zp)], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        got = json.loads(r.stdout)
        for i, text in enumerate(CASES):
            want = py_view(text)
            assert got[i] == want, "case %d differs:\nJS : %s\nPY : %s" % (i, json.dumps(got[i], ensure_ascii=False), json.dumps(want, ensure_ascii=False))
        with zipfile.ZipFile(zp) as z:                       # the hand-written ZIP writer must produce a valid archive
            assert z.testzip() is None and z.namelist() == ["a.py", "a_2.py"] and z.read("a_2.py") == b"2\n"
    print("PASS  js: identical to python on %d cases, ZIP writer valid" % len(CASES))


if __name__ == "__main__":
    check_python()
    check_js()
