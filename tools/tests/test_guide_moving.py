"""The route's turn, distance, time left and arrival update on every GPS fix while driving (apps/nav/nav.js onFix
-> guide). 1.2.80-1.2.86: onFix's GPS heading was named `track`, hiding track mode's module of the same name, so
`track?.offerCheck()` threw on every fix with a heading (moving) and guide() never ran: the numbers, the spoken
turns and the off-route check stood still while driving, and only caught up when something else called guide()."""
import re, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
nav = (ROOT / "apps/nav/nav.js").read_text()

# 1) no function in the map takes a parameter (or declares a local) that hides the track-mode module
assert re.search(r"^let track = null;", nav, re.M)
for m in re.finditer(r"function\s+\w+\s*\(([^)]*)\)", nav):
    params = [p.strip().split("=")[0].strip() for p in m.group(1).split(",")]
    assert "track" not in params, f"a parameter named track hides track mode: {m.group(0)}"
assert not re.search(r"(?:const|let|var)\s+track\b", nav.replace("let track = null;", "")), "a local named track"
on = nav[nav.index("function onFix("):nav.index("// ------------------------------------------------------------------ the arrow glides")]
assert on.index("guide()") < on.index("offerCheck"), "the route first, then the track-mode offer"
print("1) onFix's heading is `course`; nothing hides the track-mode module; the route is updated before the track offer")

if not shutil.which("node"):
    print("2) skipped (needs node)"); print("guide_moving: all tests passed"); sys.exit(0)
stub = r"""
const TRAIL_S = 20; let guided = 0, offers = [], throwOffer = false;
const state = { trail: [], route: { shape: [] }, units: 'imperial', heading: 0, gps: { eph: 4 } };
const els = {}; const $ = (id) => (els[id] = els[id] || { textContent: '' });
const suspectFix = () => null, smoothNow = () => null, newFix = () => {}, onRouteLine = (p) => p, focusTick = () => {};
const hav = () => 0, bearing = () => 0, guide = () => { guided++; };
let track = { offerCheck(p, v) { if (throwOffer) throw new Error('boom'); offers.push(v); } };
"""
run = stub + on + r"""
onFix([-95.5, 30.7], 92.5, 31.3);                            // 70 mph, heading east: what broke
if (guided !== 1 || offers.length !== 1) throw new Error(`moving: guide ${guided}, offers ${offers.length}`);
if (state.heading !== 92.5) throw new Error('heading ' + state.heading);
onFix([-95.5, 30.7], null, 0);                               // parked (no heading): already worked
if (guided !== 2) throw new Error('parked');
throwOffer = true; const err = console.error; console.error = () => {};
onFix([-95.5, 30.7], 180, 20);                               // a track-mode error never stops the route
console.error = err;
if (guided !== 3) throw new Error('a track-mode error stopped the route');
track = null; onFix([-95.5, 30.7], 10, 20);                  // vehicles without track mode
if (guided !== 4) throw new Error('no track mode');
state.route = null; onFix([-95.5, 30.7], 10, 20);
if (guided !== 4) throw new Error('no route: no guide');
console.log('ok');
"""
out = subprocess.run(["node", "-e", run], capture_output=True, text=True)
assert out.returncode == 0 and out.stdout.strip() == "ok", out.stdout + out.stderr
print("2) every fix while moving runs guide() (heading given), parked too; a track-mode error or no track mode never stops it")

# 3) the same test against the broken onFix (1.2.80-1.2.86) fails (so this test would have caught it)
broken = on.replace("function onFix(p, course, speed)", "function onFix(p, track, speed)").replace("course", "track")
broken = broken.replace("  if (state.route) guide();                           // the turn, distance, time left and arrival - every fix\n", "")
broken = re.sub(r"  try \{ track\?\.offerCheck\(p, speed\); \}.*\n.*\n", "  track?.offerCheck(p, speed);\n  if (state.route) guide();\n", broken)
assert "track?.offerCheck(p, speed);\n  if (state.route) guide();" in broken
out = subprocess.run(["node", "-e", stub + broken + "try { onFix([-95.5, 30.7], 92.5, 31.3); } catch (e) {} console.log(guided);"],
                     capture_output=True, text=True)
assert out.stdout.strip() == "0", out.stdout + out.stderr
print("3) 1.2.80-1.2.86 onFix (heading named track) skips guide() while moving - the bug this catches")
print("guide_moving: all tests passed")
