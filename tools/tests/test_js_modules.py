"""Every page script parses as the ES module the browser loads it as (a name declared twice, for one,
is fine in a plain script but stops a module - and the whole page - from loading)."""
import shutil, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
if not shutil.which("node"): print("js modules: skipped (needs node)"); sys.exit(0)
T = Path(tempfile.mkdtemp()); bad = []
files = sorted(p for p in (ROOT / "apps").rglob("*.js") if "vendor" not in p.parts and "lib" not in p.parts)
for f in files:
    m = T / (f.stem + ".mjs"); m.write_text(f.read_text())
    r = subprocess.run(["node", "--check", str(m)], capture_output=True, text=True)
    if r.returncode: bad.append(f"{f.relative_to(ROOT)}: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else '?'}")
assert not bad, "\n".join(bad)
print(f"js modules: {len(files)} page scripts parse as modules")
