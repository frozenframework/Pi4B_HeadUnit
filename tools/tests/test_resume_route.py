"""A route in progress survives the power going off: it's kept in the settings (where to, the route choice,
the destination after a gas stop), refreshed while driving and cleared on arrival / End route; at the next
start it continues from where the car is - not when the car is already there, or it's older than 12 hours,
or something else was started meanwhile. Settings are written whole or not at all (fsync + rename)."""
import json, re, shutil, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
nav = (ROOT / "apps/nav/nav.js").read_text()
bridge = (ROOT / "bin/hu-bridge.py").read_text()

assert '"activeRoute": None' in bridge and "hu_safe.write_atomic" in bridge.split("def write_json", 1)[1].split("def ", 1)[0]
assert re.search(r"function endRoute\(arrived = false\) \{\n  logEvent\('route_end', \{ arrived \}\);\n  forgetRoute\(\);", nav), "arriving / End route clears it"
assert "if (state.route && state.dest) rememberRoute();" in nav and "rememberRoute(c.dest)" in nav and "if (reason !== 'preview') rememberRoute(dest);" in nav
assert "else if (!PREVIEW && !SIM) resumeRoute();" in nav and "const keep = KEEP_CHOICE.includes(reason) && state.routeChoice;" in nav and "const KEEP_CHOICE = ['reroute', 'resume', 'first_fix'" in nav
print("1) kept when a route starts / reroutes / every 2 min while driving; cleared on arrival or End route; resumed at start")

if not shutil.which("node"):
    print("2) skipped (needs node)"); print("resume route: all tests passed"); sys.exit(0)
block = re.search(r"(const RESUME_HOURS = .*?\nasync function resumeRoute\(\) \{.*?\n\}\n)", nav, re.S).group(1)
geo = re.search(r"(const R = .*?\nfunction hav\(.*?\n\}\n)", nav, re.S).group(1)
js = geo + r"""
let saved = [], routed = [], now = Date.parse('2026-11-29T15:00:00Z'), routeOk = true;
Date.now = () => now;
const PREVIEW = false, SIM = false;
const state = {};
const saveSettings = async (x) => { saved.push(JSON.parse(JSON.stringify(x))); return {}; };
const logEvent = () => {};
setTimeout = (f) => f();                                    // (no real waiting)
async function routeTo(dest, reason) { routed.push([dest.name, reason, state.routeChoice, state.resumeDest]); return routeOk; }
""" + block + r"""
const DEST = { name: 'Work', lnglat: [-95.5478, 30.7235] }, HOME = [-95.4560, 30.3119];
const kept = (mins, extra = {}) => ({ dest: DEST, choice: { style: 'manual', avoid: 'flock' }, resume: { name: 'Home', lnglat: HOME }, at: now - mins * 60000, ...extra });
const out = {};
(async () => {
  // rememberRoute: what's kept
  Object.assign(state, { routeChoice: { style: 'fastest', avoid: 'off' }, resumeDest: { name: 'Work', lnglat: DEST.lnglat, sub: 'x' } });
  rememberRoute({ name: 'Shell', lnglat: [-95.5, 30.4], sub: 'Gas' }); out.kept = saved.pop();
  // the power went off 20 minutes ago, 30 miles from work: continues from here, with the same route choice
  Object.assign(state, { settings: { activeRoute: kept(20) }, pos: HOME, route: null, choice: null, routeChoice: null, resumeDest: null });
  await resumeRoute(); out.resumed = routed.pop(); out.savedAfter = saved.length;
  // already at work: nothing, and it's forgotten
  Object.assign(state, { settings: { activeRoute: kept(20) }, pos: [-95.5479, 30.7236] }); routed = []; saved = [];
  await resumeRoute(); out.there = [routed.length, saved.pop()];
  // kept 13 hours ago: too old, forgotten
  Object.assign(state, { settings: { activeRoute: kept(13 * 60) }, pos: HOME }); saved = [];
  await resumeRoute(); out.old = [routed.length, saved.pop()];
  // no GPS yet: from the last spot the car was seen
  Object.assign(state, { settings: { activeRoute: kept(5), lastPos: HOME }, pos: null });
  await resumeRoute(); out.nofix = [routed.pop(), JSON.stringify(state.pos)];
  // routing not ready the first time: tries again
  Object.assign(state, { settings: { activeRoute: kept(5) }, pos: HOME }); routeOk = false; routed = [];
  await resumeRoute(); out.retries = routed.length; routeOk = true;
  // the driver already started another route: left alone
  Object.assign(state, { settings: { activeRoute: kept(5) }, pos: HOME, route: { x: 1 } }); routed = [];
  await resumeRoute(); out.busy = routed.length;
  console.log(JSON.stringify(out));
})();
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
k = o["kept"]["activeRoute"]
assert k["dest"] == {"name": "Shell", "lnglat": [-95.5, 30.4], "sub": "Gas"} and k["choice"] == {"style": "fastest", "avoid": "off"} and k["resume"] == {"name": "Work", "lnglat": [-95.5478, 30.7235]} and k["at"], k
assert o["resumed"] == ["Work", "resume", {"style": "manual", "avoid": "flock"}, {"name": "Home", "lnglat": [-95.456, 30.3119]}], o["resumed"]
assert o["there"] == [0, {"activeRoute": None}] and o["old"] == [0, {"activeRoute": None}], o
assert o["nofix"][0][1] == "resume" and o["nofix"][1] == "[-95.456,30.3119]", o["nofix"]
assert o["retries"] == 4 and o["busy"] == 0, o
print("2) resumes to the kept destination with its route choice and after-stop destination; not when already there or 13 h old; from the last spot without GPS; retries while routing starts; leaves a new route alone")
print("resume route: all tests passed")
