"""The g-force meter (bin/hu_gforce.py + apps/nav/nav.js): g from the GPS's speed and heading, as the force felt
in the seat (braking up, speeding up down, a left turn pushes right), smoothed; GPS jumps, gaps, slow speeds and
poor fixes; the bridge sends it with each fix and logs the minute's peak; the map's dot glides and leaves a
fading trail; Settings > Driving turns it on and off (on by default in the Miata)."""
import json, math, re, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_gforce as G

def run(fixes, dt=1.0):
    gf = G.GForce(); out = []
    for i, (v, trk) in enumerate(fixes):
        out.append(gf.update({"mode": 3, "speed": v, "track": trk, "eph": 5,
                              "time": f"2026-12-18T15:00:{i * dt:06.3f}Z"}, 0))
    return gf, out

# 1) straight lines: braking up (+y), speeding up down (-y)
gf, o = run([(20, 0), (17, 0), (14, 0), (11, 0)])                 # -3 m/s each second: 0.31 g braking
assert o[0] is None and abs(o[-1]["y"] - 3 / 9.80665) < 0.02 and abs(o[-1]["x"]) < 0.01, o
gf, o = run([(10, 90), (12, 90), (14, 90), (16, 90)])
assert abs(o[-1]["y"] + 2 / 9.80665) < 0.02 and o[-1]["x"] == 0, o
print(f"1) braking 3 m/s/s -> {o and run([(20, 0), (17, 0), (14, 0), (11, 0)])[1][-1]['y']} g up; speeding up -> down")

# 2) a constant left turn at 20 m/s on a 100 m radius: v^2/r = 0.41 g, felt to the right (+x)
w = math.degrees(20 / 100)                                       # degrees of heading per second
gf, o = run([(20, (360 - i * w) % 360) for i in range(6)])
assert abs(o[-1]["x"] - 400 / 100 / 9.80665) < 0.02 and abs(o[-1]["y"]) < 0.01 and o[-1]["g"] == o[-1]["x"], o
gf, o = run([(20, (i * w) % 360) for i in range(6)])              # a right turn: pushed left
assert o[-1]["x"] < -0.39, o
gf, o = run([(20, 350), (20, 10)])                                # across north: +20 degrees, not -340
assert o[-1]["x"] < 0 and abs(o[-1]["x"]) < 0.8, o
print(f"2) a left turn at 20 m/s, 100 m radius: {run([(20, (360 - i * w) % 360) for i in range(6)])[1][-1]['x']} g to the right (v^2/r = 0.41)")

# 3) what isn't believed: a GPS jump, a slow car's wandering heading, a gap, no fix, a poor fix
gf, o = run([(20, 0), (20, 0), (40, 0)]); assert o[-1] == {"x": 0.0, "y": 0.0, "g": 0.0}, "a 2 g jump is thrown away"
gf, o = run([(1.5, 0), (1.5, 120), (1.5, 240)]); assert all(r is None or r["x"] == 0 for r in o), "parked: heading noise isn't cornering"
gf = G.GForce(); gf.update({"mode": 3, "speed": 10, "track": 0, "time": "2026-12-18T15:00:00Z"}, 0)
assert gf.update({"mode": 3, "speed": 20, "track": 0, "time": "2026-12-18T15:00:05Z"}, 0) is None, "5 s gap: starts over"
assert gf.update({"mode": 1}, 0) is None and gf.last is None
assert gf.update({"mode": 3, "speed": 10, "track": 0, "eph": 120, "time": "2026-12-18T15:00:06Z"}, 0) is None
gf = G.GForce()                                                   # no GPS time: the receive time
gf.update({"mode": 2, "speed": 10, "track": 0}, 100.0); r = gf.update({"mode": 2, "speed": 12, "track": 0}, 101.0)
assert r and r["y"] < -0.15
assert G.gps_time("2026-12-18T15:00:00.500Z") % 1 == 0.5 and G.gps_time("junk") is None
print("3) thrown away: a jump past 1.5 g, a slow car's heading, a gap over 3 s, no fix, a fix worse than 50 m")

# 4) smoothing: one noisy fix doesn't throw the dot across; the minute's peak
gf, o = run([(20, 0), (20, 0), (20, 0), (16, 0), (20, 0), (20, 0)])
assert 0.2 < o[3]["y"] < 0.41 and o[4]["y"] < 0, o
gf, o = run([(20, 0), (17, 0), (17, 0)]); p = gf.take_peak(); assert 0.15 < p <= 0.31 and gf.take_peak() == 0.0
print("4) one sudden fix moves the dot part way (smoothed over 0.6 s); the peak of each minute goes to the usage log")

# 5) wiring: the bridge sends it with each fix, logs the peak; Settings > Driving; the Miata on by default
br = (ROOT / "bin/hu-bridge.py").read_text()
assert 'g = self.gforce.update(self.fix, now)' in br and 'if g: self.fix["g"] = g' in br and 'gmax = gps.gforce.take_peak()' in br
assert '"gMeter": C("G_METER", "0") == "1"' in br and "G_METER=1" in (ROOT / "config/miata.conf").read_text()
th, thjs = (ROOT / "apps/theme/index.html").read_text(), (ROOT / "apps/theme/theme.js").read_text()
drive = th.split('<section id="drive"')[1].split("</section>")[0]
assert 'id="gMeter" class="sw"' in drive and "'traffic', 'gMeter', 'focusMode']" in thjs, "the switch is on the Driving page"
nav, html, css = (ROOT / "apps/nav/nav.js").read_text(), (ROOT / "apps/nav/index.html").read_text(), (ROOT / "apps/nav/nav.css").read_text()
assert 'id="gMeter"' in html and 'id="gCanvas"' in html and "gMeter(state.gpsSuspect ? null : f);" in nav and "body.navigating #gMeter" in css
assert "  gmShow();" in nav and "body.choosing #gMeter { left: 392px; }" in css and "body.choosing #gMeter, " not in css, "never hidden while switched on"
print("5) the bridge sends g with each fix; Settings > Driving > G-force meter; on by default in the Miata")

# 6) the dot glides to each new value and its trail fades (nav.js in node, with a stand-in canvas)
if shutil.which("node"):
    sec = nav[nav.index("// ------------------------------------------------------------------ the g-force meter"):nav.index("// No position for more than 20 s")]
    js = sec + r"""
let clock = 0; const performance = { now: () => clock }; const PREVIEW = false;
const frames = []; let rafs = 0; const requestAnimationFrame = (fn) => { rafs++; frames.push(fn); return rafs; };
const ops = []; const ctx = new Proxy({}, { get: (o, k) => k in o ? o[k] : (...a) => ops.push([k, a]), set: (o, k, v) => { o[k] = v; return true; } });
const els = { gMeter: { classList: { s: new Set(['hidden']), add(c) { this.s.add(c); }, remove(c) { this.s.delete(c); }, toggle(c, on) { on ? this.s.add(c) : this.s.delete(c); } } },
  gVal: { textContent: '' }, gCanvas: { clientWidth: 120, width: 0, height: 0, getContext: () => ctx } };
const $ = (id) => els[id]; const window = { devicePixelRatio: 1 };
const getComputedStyle = () => ({ getPropertyValue: () => '' });
const document = { body: { classList: { s: new Set(), add(c) { this.s.add(c); }, remove(c) { this.s.delete(c); }, toggle(c, on) { on ? this.s.add(c) : this.s.delete(c); } } } };
const state = { settings: { gMeter: true } };
const step = (ms) => { clock += ms; const f = frames.splice(0); f.forEach(fn => fn(clock)); };
const out = {};
gmShow(); out.atStart = !els.gMeter.classList.s.has('hidden') && els.gVal.textContent === '– g' && document.body.classList.s.has('gm');   // (no fix yet: shown)
for (let i = 0; i < 40; i++) step(16); gm.pts.length = 0;
gMeter({ g: { x: 0.4, y: 0, g: 0.4 } }); out.shown = !els.gMeter.classList.s.has('hidden'); out.val = els.gVal.textContent;
step(16); out.early = gmAt(clock).x; for (let i = 0; i < 40; i++) step(16); out.done = gmAt(clock).x; out.stopped = frames.length === 0;
out.trail = gm.pts.length;
clock += 7000; gMeter({ g: { x: 0, y: 0.6, g: 0.6 } }); step(16); out.trailAfter = gm.pts.length;   // (6 s later: the old trail is gone)
out.color = ops.length > 0 && ctx.fillStyle;
for (let i = 0; i < 40; i++) step(16); out.color2 = ctx.fillStyle;
gMeter(null); out.keptLast = els.gVal.textContent;                          // one missing value: the last kept
clock += 4000; gMeter(null); out.noFix = [!els.gMeter.classList.s.has('hidden'), els.gVal.textContent];   // GPS gone: still shown, "– g"
for (let i = 0; i < 40; i++) step(16); out.rest = gmAt(clock); out.grey = ctx.fillStyle;
state.settings.gMeter = false; gMeter({ g: { x: 0, y: 0, g: 0 } }); out.off = els.gMeter.classList.s.has('hidden') && !document.body.classList.s.has('gm');
console.log(JSON.stringify(out));
"""
    o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert o["shown"] and o["val"] == "0.40 g" and 0 < o["early"] < 0.1 and abs(o["done"] - 0.4) < 1e-9 and o["stopped"], o
    assert o["trail"] > 20 and o["trailAfter"] <= 2, o
    assert o["color2"] == "#ffb020", "0.6 g: amber"
    assert o["atStart"] and o["keptLast"] == "0.60 g" and o["noFix"] == [True, "– g"] and o["rest"] == {"x": 0, "y": 0} and o["grey"] == "#888", o
    assert o["off"], o
print("6) on from the start, fix or not; the dot glides to each value, leaves a 6 s trail, amber past 0.5 g; no GPS: grey in the middle, "
      "still on screen; hidden only when switched off")
print("g-force: all tests passed")
