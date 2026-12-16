"""Rerouting sooner and a better GPS start (apps/nav/nav.js): a missed turn is caught on the 2nd fix
instead of the 3rd, far off too, driving the route the wrong way (a U-turn) counts, one jumpy fix doesn't;
a cold start's first fixes rated worse than 100 m are skipped for up to 20 s (and one bad fix right after
good ones), and the first usable fix is logged (distances only)."""
import json, re, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
nav = (ROOT / "apps/nav/nav.js").read_text()
assert "const why = offRoute(best.d, seg);" in nav and "Date.now() - state.lastReroute > rerouteGap()" in nav and "if (!fixGood(f)) return;" in nav
assert "state.offCount = 0; state.wrongWay = 0;" in nav
print("1) the guide asks offRoute() once per fix; the map skips the fixes fixGood() turns down")
if not shutil.which("node"):
    print("2) skipped (needs node)"); print("reroute / gps: all tests passed"); sys.exit(0)
grab = lambda pat: re.search(pat, nav, re.S).group(1)
js = grab(r"(const R = .*?\nfunction bearing\(.*?\n}\n)") + grab(r"(function angleDiff\(.*?\n)") + grab(r"(function offLimits\(\) \{.*?\nfunction gpsPrecise\(.*?\n\}\n)") + grab(r"(function offRoute\(.*?\n}\n)") \
   + grab(r"(const POOR_FIX = .*?\nfunction fixGood\(.*?\n}\n)") + r"""
let clock = 0; const performance = { now: () => clock };
const logged = []; const logEvent = (e, f) => logged.push([e, f]);
const state = { speed: 0, heading: 0, offCount: 0, wrongWay: 0, settings: { lastPos: [-95.45, 30.3] }, gps: { used: 7 } };
const out = {};
const run = (d, heading, speed, n) => { state.heading = heading; state.speed = speed; let r = null, i = 0; for (; i < n && !r; i++) r = offRoute(d, 0); return r ? i : null; };
out.missedTurn = run(30, 90, 15, 5);        // 30 m off, heading 90 degrees from the road: 2nd fix
state.offCount = 0; out.drift = run(50, 10, 15, 5);        // 50 m off but along the road (a parallel frontage road?): 3rd fix
state.offCount = 0; out.far = run(120, 0, 15, 5);          // far off: 2nd fix
state.offCount = 0; out.jitter = run(30, 10, 15, 5);       // 30 m off along the road: GPS error, not off the route
state.offCount = 0; out.uturn = run(5, 180, 10, 8);        // on the road, the wrong way: 5th fix
state.offCount = 0; state.wrongWay = 0; out.slow = run(60, 90, 1, 5);   // walking pace / parked: never
state.offCount = 0;
state.heading = 0; state.speed = 15; offRoute(100, 0); offRoute(5, 0); out.oneJump = offRoute(100, 0);   // one jumpy fix, back, jumpy again
// GPS start
const fix = (eph) => ({ mode: 2, eph, lon: -95.451, lat: 30.3 });
out.g = [];
clock = 1000; out.g.push(fixGood(fix(400)));               // first fixes: poor, skipped
clock = 9000; out.g.push(fixGood(fix(250)));
clock = 12000; out.g.push(fixGood(fix(30)));               // a good one: used
clock = 15000; out.g.push(fixGood(fix(300)));              // one bad fix right after good ones: skipped
clock = 40000; out.g.push(fixGood(fix(300)));              // long after: better than nothing
out.log = logged;
console.log(JSON.stringify(out));
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
assert o["missedTurn"] == 2 and o["drift"] == 3 and o["far"] == 2 and o["jitter"] is None and o["uturn"] == 5 and o["slow"] is None, o
assert o["oneJump"] is None, o
assert o["g"] == [False, False, True, False, True], o["g"]
assert len(o["log"]) == 1 and o["log"][0][0] == "gps_first_fix", o["log"]
f = o["log"][0][1]; assert f["eph"] == 30 and f["waited_s"] == 11 and f["from_last_m"] == 100 and "lat" not in json.dumps(f), f
print("2) a missed turn on the 2nd fix, far off on the 2nd, a U-turn on the 5th; GPS jitter and walking pace never; a poor cold-start fix skipped")
# 3) the GPS sanity check: no road fits the fixes at speed -> the arrow keeps going along the route, no reroute
if shutil.which("node"):
    sus = grab(r"(const SUSPECT_SPEED = .*?\nasync function suspectCheck)").rsplit("async function suspectCheck", 1)[0]
    js3 = grab(r"(const R = .*?\nfunction bearing\(.*?\n}\n)") + grab(r"(function projectOnSeg\(.*?\n}\n)") + grab(r"(function distToRoute\(.*?\n}\n)") + sus + r"""
const logs = []; const logEvent = (e, f) => logs.push([e, f]); const toast = () => {}; const t = (k) => k;
let checks = 0; function suspectCheck() { checks++; }
let now = 1e6; Date.now = () => now;
const shape = [[-95.45, 30.30], [-95.45, 30.31], [-95.45, 30.32]];            // 2.2 km north
const cum = [0, 1112, 2224];
const state = { route: { shape, cum }, progress: 0, along: 500, speed: 30, offCount: 2, wrongWay: 0, gpsSuspect: null };
startSuspect({ d: 300 }, { why: 'no_path', road_m: 320 });
const out = { started: !!state.gpsSuspect, log: logs[0] };
now += 1000; const a = suspectFix([-95.446, 30.3046], 30);                   // the field, 380 m east
now += 1000; const b = suspectFix([-95.445, 30.3049], 30);
out.a = [a.p[0], a.p[1], a.bearing]; out.b = b.p[1];
now += 5000; suspectFix([-95.444, 30.306], 30); out.checks = checks;
const back = suspectFix([-95.45002, 30.309], 30); out.back = back; out.end = logs[logs.length - 1];
state.gpsSuspect = null; startSuspect({ d: 300 }, { why: 'no_path' }); now += SUSPECT_MAX + 1; out.timeout = suspectFix([-95.44, 30.31], 30);
console.log(JSON.stringify(out));
"""
    o = json.loads(subprocess.run(["node", "-e", js3], capture_output=True, text=True, check=True).stdout)
    assert o["started"] and o["log"][0] == "gps_suspect" and o["log"][1]["why"] == "no_path", o
    assert abs(o["a"][0] + 95.45) < 1e-9 and abs(o["a"][2]) < 1, "held on the route, heading along it"
    assert 30.3047 < o["a"][1] < 30.3050 and abs((o["b"] - o["a"][1]) * 111200 - 30) < 1, "moving on at 30 m/s"
    assert o["checks"] == 1 and o["back"] is None and o["end"][1]["how"] == "back" and o["timeout"] is None, o
    print("3) no road fits at speed: the arrow follows the route at the car's speed (looking again every 5 s) until a fix is back by the route, or 3 minutes")
# 4) the GPS's own accuracy: a poor fix (under the dash) needs to be further out to count; the arrow on the route line
if shutil.which("node"):
    js4 = grab(r"(const R = .*?\nfunction bearing\(.*?\n}\n)") + grab(r"(function projectOnSeg\(.*?\n}\n)") + grab(r"(function angleDiff\(.*?\n)") \
        + grab(r"(function offLimits\(\) \{.*?\nfunction gpsPrecise\(.*?\n\}\n)") + grab(r"(function offRoute\(.*?\n}\n)") + grab(r"(function onRouteLine\(.*?\n}\n)") + r"""
const state = { speed: 25, heading: 0, offCount: 0, wrongWay: 0, gps: { eph: 8 }, progress: 0, gpsSuspect: null,
  route: { shape: [[-95.45, 30.30], [-95.45, 30.31]], cum: [0, 1112] } };
const run = (d, n) => { state.offCount = 0; let r = null; for (let i = 0; i < n && !r; i++) r = offRoute(d, 0); return r; };
const out = { good: !!run(50, 3) };
state.gps.eph = 50; out.poor50 = !!run(50, 3); out.poor80 = !!run(80, 3); out.poorFar = !!run(130, 2);
out.lim = offLimits();
state.gps.eph = 10;
const near = onRouteLine([-95.4497, 30.305]), off = onRouteLine([-95.448, 30.305]);
out.snapped = near[0] === -95.45; out.leftAlone = off[0] === -95.448;
state.heading = 180; out.wrongDir = onRouteLine([-95.4497, 30.305])[0] !== -95.45;
console.log(JSON.stringify(out));
"""
    o = json.loads(subprocess.run(["node", "-e", js4], capture_output=True, text=True, check=True).stdout)
    assert o["good"] and not o["poor50"] and o["poor80"] and o["poorFar"] and o["lim"] == {"precise": False, "off": 75, "far": 125, "turn": 50, "snap": 60, "drift": 25, "need": 3}, o
    assert o["snapped"] and o["leftAlone"] and o["wrongDir"], o
    print("4) a GPS that says it's 50 m unsure needs 75 m to count as off the route; the arrow drawn on the route line when close and going its way")
# 5) a route picked before the first fix (planned from the last parked spot): at the first good fix, a new one
#    from there at once when the car isn't on it - not the off-route wait
assert "firstFixRoute([f.lon, f.lat]);" in nav and "state.routeGuess = !gpsStart.logged" in nav
if shutil.which("node"):
    js5 = grab(r"(const R = .*?\nfunction bearing\(.*?\n}\n)") + grab(r"(function projectOnSeg\(.*?\n}\n)") + grab(r"(function distToRoute\(.*?\n}\n)") \
        + grab(r"(function offLimits\(\) \{.*?\nfunction gpsPrecise\(.*?\n\}\n)") + grab(r"(function firstFixRoute\(.*?\n}\n)") + r"""
const logs = [], routed = []; const logEvent = (e, f) => logs.push([e, f]);
const routeTo = (d, why) => { routed.push(why); return Promise.resolve(true); };
const state = { gps: { eph: 20 }, progress: 0, rerouting: false, dest: { lnglat: [-95.45, 30.4] },
  route: { shape: [[-95.45, 30.30], [-95.45, 30.31]], cum: [0, 1112] }, routeGuess: true };
firstFixRoute([-95.4416, 30.305]);                      // 800 m east of the route: new one from here
const out = { routed: [...routed], log: logs[0] };
state.routeGuess = true; firstFixRoute([-95.4502, 30.305]);   // on it: kept
out.kept = routed.length; firstFixRoute([-95.40, 30.305]); out.once = routed.length;    // only at the first fix
console.log(JSON.stringify(out));
"""
    o = json.loads(subprocess.run(["node", "-e", js5], capture_output=True, text=True, check=True).stdout)
    assert o["routed"] == ["first_fix"] and o["log"][0] == "route_from_fix" and 700 < o["log"][1]["d"] < 900, o
    assert o["kept"] == 1 and o["once"] == 1, o
    print("5) a route planned before the first fix is planned again from the first good fix if the car isn't on it (once)")
# 6) a precise GPS (an external antenna): off the highway onto the frontage road ~35 m away is seen on the 2nd fix
#    and the arrow goes there; the same with an unsure GPS stays on the route line (it may be drift)
if shutil.which("node"):
    js6 = grab(r"(const R = .*?\nfunction bearing\(.*?\n}\n)") + grab(r"(function projectOnSeg\(.*?\n}\n)") + grab(r"(function angleDiff\(.*?\n)") \
        + grab(r"(function offLimits\(\) \{.*?\nfunction gpsPrecise\(.*?\n\}\n)") + grab(r"(function offRoute\(.*?\n}\n)") + grab(r"(function onRouteLine\(.*?\n}\n)") \
        + grab(r"(function distToRoute\(.*?\n}\n)") + grab(r"(const TRAIL_S = .*?\n)") + grab(r"(function rerouteGap\(.*?\n}\n)") + grab(r"(async function rerouteCheck\(.*?\n}\n)") + r"""
const SUSPECT_SPEED = 8; let now = 1e6; Date.now = () => now;
const logs = [], routed = []; const logEvent = (e, f) => logs.push([e, f]); const toast = () => {}, say = () => {}, t = (k) => k;
let match = null, suspect = 0; const api = async (u, o) => { matchAsked.push(o.json.trail.length); return match; }; const matchAsked = [];
const startSuspect = () => { suspect++; };
const routeTo = async (d, why, at) => { routed.push([why, at]); return true; };
const ext = { eph: 6, used: 10, snr: 34, antenna: 'external' }, inside = { eph: 12, used: 7, snr: 24, antenna: 'internal' };
const state = { speed: 29, heading: 0, offCount: 0, wrongWay: 0, gps: ext, progress: 0, gpsSuspect: null, rerouting: false, reroutes: [], lastReroute: 0,
  saidReroute: 0, driftUntil: 0, dest: { lnglat: [-95.45, 30.4] }, route: { shape: [[-95.45, 30.30], [-95.45, 30.31]], cum: [0, 1112] },
  trail: [] };
const fresh = () => { state.trail = Array.from({ length: 20 }, (_, i) => [-95.45, 30.30 + i * 0.0003, now / 1000 - 19 + i, 6]); };   // (the last 20 s of fixes)
fresh();
const frontage = [-95.45 + 35 / (111195 * Math.cos(30.305 * Math.PI / 180)), 30.305];   // 35 m east, the same direction
const run = (d, n) => { state.offCount = 0; let r = null, i = 0; for (; i < n && !r; i++) r = offRoute(d, 0); return r ? i : null; };
(async () => {
  const out = { precise: run(35, 5), preciseSnap: onRouteLine(frontage)[0] !== -95.45, lim: offLimits() };
  state.gps = inside; out.inside = run(35, 5); out.insideSnap = onRouteLine(frontage)[0] === -95.45;
  state.gps = { ...ext, antenna: 'external (shorted?)' }; out.shorted = offLimits().precise;
  state.gps = { eph: 6, used: 10, snr: 36 }; out.ubloxStrong = offLimits().precise;
  state.gps = { ...ext, eph: 25 }; out.unsure = offLimits().precise;
  // rerouting: map matching on the frontage road -> a new route; matching says no path but the fix is by a road -> still rerouted
  state.gps = ext; match = { ok: true, pos: frontage, heading: 0, off_m: 2 }; await rerouteCheck({ d: 35, precise: true });
  out.r1 = routed.length; out.trail = matchAsked[0];
  match = { ok: false, why: 'no_path', road_m: 4 }; now += 60000; fresh(); await rerouteCheck({ d: 35, precise: true }); out.r2 = routed.length; out.s2 = suspect;
  state.gps = inside; now += 60000; fresh(); await rerouteCheck({ d: 60 }); out.r3 = routed.length; out.s3 = suspect; out.trail3 = matchAsked[2];
  match = { ok: true, pos: [-95.45004, 30.305], heading: 0, off_m: 30 }; state.gps = ext; now += 60000; fresh(); await rerouteCheck({ d: 30, precise: true });
  out.skip = logs[logs.length - 1];
  console.log(JSON.stringify(out));
})();
"""
    o = json.loads(subprocess.run(["node", "-e", js6], capture_output=True, text=True, check=True).stdout)
    assert o["precise"] == 2 and o["preciseSnap"] and o["inside"] is None and o["insideSnap"], o
    assert o["lim"] == {"precise": True, "off": 25, "far": 50, "turn": 12, "snap": 12, "drift": 12, "need": 2}, o["lim"]
    assert not o["shorted"] and o["ubloxStrong"] and not o["unsure"], o
    assert o["r1"] == 1 and o["trail"] == 9, "matched on the last 8 s: the frontage road -> rerouted"
    assert o["r2"] == 2 and o["s2"] == 0, "no path, but the precise fix is 4 m from a road: rerouted, not held on the route"
    assert o["r3"] == 2 and o["s3"] == 1 and o["trail3"] == 20, ("an unsure GPS: held on the route as before", o)
    assert o["skip"][0] == "reroute_skip" and o["skip"][1]["precise"], "matched back on the route: drift, as before"
    print("6) a precise GPS (external antenna): the frontage road 35 m from the highway on the 2nd fix, the arrow there, map matching on the last 8 s,"
          " a fix by a road not held on the route; an unsure GPS as before")
print("reroute / gps: all tests passed")
