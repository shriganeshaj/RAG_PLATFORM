import os
import subprocess
import sys
import tempfile
import time

BACKEND = r"D:/OneDrive - MKCL/mkcl/rag-platform/backend"
N = int(sys.argv[1]) if len(sys.argv) > 1 else 60_000

PATTERNS = {
    "x-run": "x",
    "dash-run": "-",
    "dot-run": ".",
    "underscore-run": "_",
    "space-run": " ",
    "tab-run": "\t",
    "newline-run": "\n",
    "digit-run": "1",
    "accented-run": "\u00e9",
    "cjk-run": "\u6f22",
    "hyphen-words": "ab-",
    "hyphen-eol": "word-\n",
    "dash-space": "- ",
    "heading-lines": "# H\n",
    "numbered-lines": "1. a\n",
    "caps-lines": "ABC DEF\n",
    "backslash-run": "\\",
    "quote-run": "\"",
    "emoji-run": "\U0001f600",
    "table-pipes": "| a | b |\n",
}

CHILD = r'''
import sys, time
sys.path.insert(0, r"%s")
from app.core.config import get_settings
from app.services.ingestion.parsers import parse_txt_structured
from app.services.ingestion.structure import prepare_document
from app.services.ingestion.chunker import chunk_text
path, strategy = sys.argv[1], sys.argv[2]
s = get_settings()
t0 = time.time()
doc = parse_txt_structured(path, s)
prepare_document(doc, s)
chunks = 0
for node in doc.nodes:
    chunks += len(chunk_text(node.text or "", s.chunk_size, s.chunk_overlap, strategy))
print("%%.2f %%d" %% (time.time() - t0, chunks))
''' % BACKEND

rows = []
for name, unit in PATTERNS.items():
    text = (unit * (N // max(1, len(unit)) + 1))[:N]
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
    f.write(text)
    f.close()
    for strategy in ("recursive", "section"):
        t = time.time()
        try:
            r = subprocess.run([sys.executable, "-c", CHILD, f.name, strategy], capture_output=True, text=True, timeout=45)
            out = r.stdout.strip() or ("ERR " + r.stderr.strip().splitlines()[-1][:80] if r.stderr else "?")
        except subprocess.TimeoutExpired:
            out = "TIMEOUT>45s"
        rows.append((name, strategy, out, round(time.time() - t, 1)))
        print(f"{name:16} {strategy:9} {out:18} wall={rows[-1][3]}s", flush=True)
    os.unlink(f.name)
