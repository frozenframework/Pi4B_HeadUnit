"""The car arrow glides instead of hopping once a second: between GPS fixes it keeps rolling at the car's
speed and heading; a fix that lands a little off is faded in, not snapped to; parked GPS wander is
ignored; a jump across town (first fix, tunnel) goes straight there. The map follows every frame."""
import json, re, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
nav = (ROOT / "apps/nav/nav.js").read_text()

assert "requestAnimationFrame(frame)" in nav and "const next = { center: [s.pos[0] + sm.camErr[0]" in nav and "m.jumpTo({ ...next" in nav
assert "easing: (x) => x" not in nav, "no separate once-a-second camera glide any more"
assert "if (!fuelTimer) fuelTimer = setTimeout" in nav, "map moving every frame must not starve the fuel / camera refresh"
print("1) one frame loop moves the arrow and the camera together")

if not shutil.which("node"):
    print("2) skipped (needs node)"); 
# 3) the map rests when the camera wouldn't visibly move: the eases' endless tails (fractions of a millimetre, a
#    thousandth of a pixel) no longer redraw the map ~60 times a second while parked - only a real change does
assert "if (!camChanged(now, next)) return;" in nav and "padding: { ...next.padding }" in nav
cam = re.search(r"(const CAM_EPS = .*?\nfunction camChanged\(.*?\n}\n)", nav, re.S).group(1)
js = "function angleDiff(a, b) { return ((a - b + 540) % 360) - 180; }\n" + cam + r"""
const base = { center: [-95.45, 30.3], zoom: 16.4, pitch: 58, bearing: 359.995, padding: { left: 340, right: 80, top: 60, bottom: 0 } };
const w = (o) => ({ ...base, ...o, padding: { ...base.padding, ...(o.padding || {}) } });
console.log(JSON.stringify({
  tiny: camChanged(base, w({ center: [-95.45, 30.3000000025], zoom: 16.4000041, bearing: 0.004, padding: { top: 59.9988 } })),   // 0.3 mm...
  none: camChanged(base, base), first: camChanged(null, base),
  drive: camChanged(base, w({ center: [-95.45, 30.300005] })),          // 0.5 m: one frame at 30 m/s
  zoom: camChanged(base, w({ zoom: 16.41 })), turn: camChanged(base, w({ bearing: 0.2 })), pad: camChanged(base, w({ padding: { left: 330 } })),
}));
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
assert o == {"tiny": False, "none": False, "first": True, "drive": True, "zoom": True, "turn": True, "pad": True}, o
print("3) the map rests when the camera wouldn't visibly move (parked: no more redrawing ~60 times a second); any real move still moves it")
print("smooth arrow: all tests passed"); sys.exit(0)
geo = re.search(r"(const R = .*?\nfunction bearing\(.*?\n}\n)", nav, re.S).group(1)
block = re.search(r"(const FADE = .*?)\nfunction frame\(", nav, re.S).group(1)
js = geo + block + r"""
const out = {};
const P0 = [-95.456, 30.31];
// fix 1, driving north at 20 m/s
newFix(P0, 0, 20, 0, smoothNow(0));
out.at0 = hav(smoothNow(0).pos, P0);
out.after05 = hav(P0, smoothNow(500).pos);                  // rolled forward ~10 m
out.capped = hav(P0, smoothNow(5000).pos);                  // a late fix: stops after PREDICT_MAX
// fix 2 lands 3 m east of where the arrow is drawn: no snap
const shown = smoothNow(1000), p2 = rollForward(shown.pos, 90, 3);
newFix(p2, 10, 20, 1000, shown);
out.snap = hav(smoothNow(1000).pos, shown.pos);             // right after the fix: still where it was drawn
out.headSnap = Math.abs(angleDiff(smoothNow(1000).heading, shown.heading));
for (let i = 0; i < 60; i++) { const k = Math.exp(-(1 / 60) / FADE.pos); sm.err = [sm.err[0] * k, sm.err[1] * k]; sm.herr *= Math.exp(-(1 / 60) / FADE.heading); }
out.faded = hav(smoothNow(1000).pos, p2);                    // a second later the 3 m difference is (nearly) gone
out.headFaded = Math.abs(angleDiff(smoothNow(1000).heading, 10));
// parked: wander under PARK_JITTER is ignored
newFix(P0, 0, 0, 2000, null); sm.err = [0, 0]; sm.herr = 0;
newFix(rollForward(P0, 45, 6), 0, 0.2, 3000, smoothNow(3000));
out.parked = hav(smoothNow(3000).pos, P0);
// a jump across town goes straight there
const far = rollForward(P0, 0, 5000);
newFix(far, 0, 0, 4000, smoothNow(4000));
out.teleport = hav(smoothNow(4000).pos, far);
console.log(JSON.stringify(out));
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
assert o["at0"] < 0.01 and 9.5 < o["after05"] < 10.5 and abs(o["capped"] - 32) < 0.5, o
assert o["snap"] < 0.01 and o["headSnap"] < 0.01, ("a new fix must not snap the arrow", o)
assert o["faded"] < 0.4 and o["headFaded"] < 0.7, o          # (3 m and 10 degrees, a second later)
assert o["parked"] < 0.01 and o["teleport"] < 0.01, o
print("2) rolls forward between fixes (and stops if they stop), fades corrections in, holds still when parked, jumps when far")

# 3) the map rests when the camera wouldn't visibly move: the eases' endless tails (fractions of a millimetre, a
#    thousandth of a pixel) no longer redraw the map ~60 times a second while parked - only a real change does
assert "if (!camChanged(now, next)) return;" in nav and "padding: { ...next.padding }" in nav
cam = re.search(r"(const CAM_EPS = .*?\nfunction camChanged\(.*?\n}\n)", nav, re.S).group(1)
js = "function angleDiff(a, b) { return ((a - b + 540) % 360) - 180; }\n" + cam + r"""
const base = { center: [-95.45, 30.3], zoom: 16.4, pitch: 58, bearing: 359.995, padding: { left: 340, right: 80, top: 60, bottom: 0 } };
const w = (o) => ({ ...base, ...o, padding: { ...base.padding, ...(o.padding || {}) } });
console.log(JSON.stringify({
  tiny: camChanged(base, w({ center: [-95.45, 30.3000000025], zoom: 16.4000041, bearing: 0.004, padding: { top: 59.9988 } })),   // 0.3 mm...
  none: camChanged(base, base), first: camChanged(null, base),
  drive: camChanged(base, w({ center: [-95.45, 30.300005] })),          // 0.5 m: one frame at 30 m/s
  zoom: camChanged(base, w({ zoom: 16.41 })), turn: camChanged(base, w({ bearing: 0.2 })), pad: camChanged(base, w({ padding: { left: 330 } })),
}));
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
assert o == {"tiny": False, "none": False, "first": True, "drive": True, "zoom": True, "turn": True, "pad": True}, o
print("3) the map rests when the camera wouldn't visibly move (parked: no more redrawing ~60 times a second); any real move still moves it")
print("smooth arrow: all tests passed")
