"""Settings > Developer > Restart: a second tap within 4 s confirms, the bridge flushes the usage log and
asks the root helper, which restarts the system (systemctl reboot)."""
import json, os, re, subprocess, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
T = Path(tempfile.mkdtemp())
(T / "systemctl").write_text(f'#!/bin/sh\necho "$@" >> {T}/calls\n'); (T / "systemctl").chmod(0o755)
r = subprocess.run(["bash", str(ROOT / "bin/hu-system.sh"), "reboot"], env={**os.environ, "PATH": f"{T}:{os.environ['PATH']}"},
                   capture_output=True, text=True)
assert r.returncode == 0 and json.loads(r.stdout) == {"ok": True} and (T / "calls").read_text().split() == ["reboot", "--no-block"], (r, r.stdout)
print("1) the root helper restarts the system")
br = (ROOT / "bin/hu-bridge.py").read_text()
blk = br[br.index('if action == "reboot"'):br.index('return web.json_response({"ok": False, "error": "unknown action"}')]
assert blk.index('usage("dev_reboot")') < blk.index("hu_safe.flush()") < blk.index('run_helper("reboot"')
js = (ROOT / "apps/theme/theme.js").read_text(); html = (ROOT / "apps/theme/index.html").read_text()
w = js[js.index("// Restart: a second tap"):]
assert 'id="rebootBtn"' in html and "setTimeout(disarm, 4000)" in w and w.index("if (!armed)") < w.index("/api/dev/reboot")
print("2) the button asks for a second tap first; the bridge flushes the logs before the restart")
print("dev reboot: all tests passed")
