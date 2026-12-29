"""The guide panel's text in the real page at the Miata's size (1280x400), in a browser: the instruction stays inside
the panel (shrinking a long one), and the gray line under it ("Then: ...", "on I 45") stays on one line - one that
doesn't fit shows its start for 5 s, scrolls left, holds its end, and starts over, never running into the arrival
row (Dec 28: "Then: Bear left onto Interstate 45 North Frontage Road." printed over "5:45 PM"). Needs node +
playwright (chromium); skipped otherwise."""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
nav = (ROOT / "apps/nav/nav.js").read_text()
css = (ROOT / "apps/nav/nav.css").read_text()

# 1) wiring
assert "showThenText(then && toNext" in nav and "$('thenRow').textContent" not in nav
assert "white-space: nowrap; overflow: hidden;" in css.split("#thenRow {")[1].split("}")[0]
print("1) the gray line goes through showThenText: one line, no wrapping")

if not shutil.which("node") or subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode != 0:
    print("2) skipped (needs node + playwright)"); print("guide panel: all tests passed"); sys.exit(0)

T = Path(tempfile.mkdtemp())
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
for d in ("user", "log", "run", "bin"): (T / d).mkdir()
(T / "user" / "settings.json").write_text(json.dumps({"units": "imperial", "theme": "neon-overdrive"}))
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nGPSD_PORT=1\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\nLISTEN=0\nDIAG_UPLOAD_START_WAIT=9999\n")
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(T / "data"), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "log"), "MEDIA_ROOT": str(T / "m"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
br = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
js = r"""
const { chromium } = require('playwright'); const fs = require('fs');
(async () => {
  const [port, navPath] = process.argv.slice(2);
  const src = fs.readFileSync(navPath, 'utf8');
  const fns = src.slice(src.indexOf('function showManText'), src.indexOf("// What's said for a maneuver"));
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1280, height: 400 } });
  await p.goto(`http://127.0.0.1:${port}/apps/nav/index.html`); await p.addStyleTag({ content: '#nomaps{display:none!important}' });
  await p.waitForTimeout(2500);
  const out = {};
  const run = (name, focus, man, then, again) => p.evaluate(([fns, focus, man, then, again]) => {
    const $ = (id) => document.getElementById(id); window.state = { focus };
    if (!window.__t) eval(fns.replace(/const THEN_PAUSE/, 'var THEN_PAUSE') + '; window.__m = showManText; window.__t = showThenText; window.__P = [THEN_PAUSE, THEN_SPEED, THEN_HOLD];');
    document.body.classList.add('navigating'); document.body.classList.toggle('focus', focus); $('guide').classList.remove('hidden');
    $('manDist').textContent = '0.7 mi'; $('manIcon').innerHTML = '<svg viewBox="0 0 48 48"><path d="M16 40V22a6 6 0 0 1 6-6h14"/></svg>';
    $('etaTime').textContent = '5:45 PM'; $('etaLeft').textContent = '5 min'; $('etaDist').textContent = '3.3 mi';
    window.__m(man); window.__t(then);
    const span = $('thenRow').firstElementChild, a0 = span.getAnimations()[0];
    if (again) window.__t(then);                                   // the next GPS fix, same text
    const a = span.getAnimations()[0], row = $('thenRow').getBoundingClientRect(), eta = document.querySelector('#guide .eta').getBoundingClientRect();
    const g = $('guide').getBoundingClientRect(), mt = $('manText');
    const at = (ms) => { a.pause(); a.currentTime = ms; return Math.round(new DOMMatrix(getComputedStyle(span).transform).m41); };
    const r = { oneLine: row.height < 1.6 * parseFloat(getComputedStyle($('thenRow')).fontSize), clear: row.bottom <= eta.top,
                manInside: mt.getBoundingClientRect().right <= g.right + 0.5 && mt.scrollHeight <= mt.clientHeight + 1,
                over: Math.ceil(span.offsetWidth - $('thenRow').clientWidth), scrolls: !!a, same: a === a0, P: window.__P };
    if (a) { const d = a.effect.getTiming().duration; r.duration = d; r.x = [at(0), at(4900), at(5000 + 1000), at(d - 50)]; a.play(); }
    return r;
  }, [fns, focus, man, then, !!again]).then(r => { out[name] = r; });
  const man = 'Take exit 83 on the right toward Crighton Road/Grand Central Parkway.';
  await run('long_focus', true, man, 'Then: Bear left onto Interstate 45 North Frontage Road.', true);
  await run('long_parked', false, man, 'Then: Bear left onto Interstate 45 North Frontage Road. ');
  await run('short', true, man, 'Then: Turn left onto Main St.');
  await run('street', true, 'Continue on I 45.', 'on I 45');
  console.log(JSON.stringify(out)); await b.close();
})();"""
try:
    for _ in range(80):
        try: urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2); break
        except OSError: time.sleep(0.25)
    (T / "t.js").write_text(js)
    r = subprocess.run(["node", str(T / "t.js"), str(port), str(ROOT / "apps/nav/nav.js")], capture_output=True, text=True, timeout=120, cwd=str(T))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
finally:
    br.terminate()

P, SPEED, HOLD = o["long_focus"]["P"]
assert (P, SPEED, HOLD) == (5, 40, 1.5), o["long_focus"]["P"]
for name in ("long_focus", "long_parked"):
    x = o[name]
    assert x["oneLine"] and x["clear"] and x["manInside"] and x["scrolls"] and x["over"] > 20, (name, x)
    assert x["x"][0] == 0 and x["x"][1] == 0, ("its start shows for 5 s", name, x)
    assert -SPEED - 2 <= x["x"][2] <= -SPEED + 2, ("then scrolls left at 40 px a second", name, x)
    assert abs(x["x"][3] + x["over"]) <= 1, ("its end comes into view, held before it starts over", name, x)
    assert abs(x["duration"] - 1000 * (P + x["over"] / SPEED + HOLD)) < 2, (name, x)
assert o["long_focus"]["same"], "the next GPS fix with the same text doesn't restart the scroll"
for name in ("short", "street"):
    assert o[name]["oneLine"] and o[name]["clear"] and not o[name]["scrolls"], (name, o[name])
print(f"2) a long gray line: one line, clear of the arrival row; its start for 5 s, left at 40 px/s, its end held 1.5 s, again "
      f"(focus: {o['long_focus']['over']} px to go, {o['long_focus']['duration'] / 1000:.1f} s a loop); not restarted by the next fix")
print("3) a short one (\"Then: Turn left onto Main St.\", \"on I 45\") stays still; the instruction above stays inside the panel")
print("guide panel: all tests passed")
