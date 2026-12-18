"""Focus mode while driving (apps/nav/nav.js): on after 5 s over 10 mph, off after 30 s parked (or a minute with no
GPS); while on, what needs reading or typing waits (a dropped pin, the address book - not search, skins or Settings,
saved-place edits, Hudiy's call screen) and says so; the road's speed limit beside the speed (bin/hu_match.py),
amber when well over; Settings > Driving turns it off."""
import json, re, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
nav, html, css = (ROOT / "apps/nav/nav.js").read_text(), (ROOT / "apps/nav/index.html").read_text(), (ROOT / "apps/nav/nav.css").read_text()
br = (ROOT / "bin/hu-bridge.py").read_text()
th, thjs = (ROOT / "apps/theme/index.html").read_text(), (ROOT / "apps/theme/theme.js").read_text()

# 1) wiring: each fix, the guarded controls, the speed limit sign, Settings > Driving (on by default)
assert "  focusTick(speed);\n" in nav and "focusNoFix(); return;" in nav
for what in ("search", "settings", "skins", "place_edit", "history"):
    assert f"focusBlocked('{what}')" not in nav, f"{what} is always available"
assert "body.focus #searchBtn" not in css and "body.focus [data-app-btn=\"settings\"]" not in css and "body.focus #themeBtn" not in css
for what in ("pin", "call_screen", "book"):
    assert f"focusBlocked('{what}')" in nav, what
assert 'id="speedLimit"' in html and "#speedo.over #speed" in css and "body.focus #contactsChip" in css
drive = th.split('<section id="drive"')[1].split("</section>")[0]
assert 'id="focusMode" class="sw"' in drive and "'focusMode', " in thjs and '"focusMode": C("FOCUS_MODE", "1") == "1"' in br
assert 'if body.get("for") != "limit":' in br, "the speed-limit look isn't logged every 5 s"
print("1) every fix decides focus; 3 controls wait while moving (search, skins, Settings and saved places never); the speed limit sign; Settings > Driving > Focus mode (on by default)")

if not shutil.which("node"):
    print("2-4) skipped (needs node)"); print("focus: all tests passed"); sys.exit(0)
sec = nav[nav.index("// ------------------------------------------------------------------ focus mode while driving"):nav.index("// --------------------------------------------------------------- end of focus mode")]
stub = r"""
let now = 1e9; Date.now = () => now; const PREVIEW = false, SIM = false;
const cls = () => ({ s: new Set(), add(c) { this.s.add(c); }, remove(c) { this.s.delete(c); }, toggle(c, on) { on ? this.s.add(c) : this.s.delete(c); }, has(c) { return this.s.has(c); } });
const els = {}; const $ = (id) => (els[id] = els[id] || { classList: cls(), textContent: '' });
const document = { body: { classList: cls() } };
const toasts = [], logs = [], asked = []; const toast = (m) => toasts.push(m); const logEvent = (e, f) => logs.push([e, f]); const t = (k) => k;
let currentApp = 'map', shown = 0; const showMap = () => { shown++; currentApp = 'map'; };
let matchAnswer = { ok: true, limit: 113 }; const api = async (u, o) => { asked.push(o.json); return matchAnswer; };
const guide = () => {};
const state = { settings: { focusMode: true }, units: 'imperial', speed: 0, trail: [], rerouting: false };
const drive = async (speed, secs) => { for (let i = 0; i < secs; i++) { now += 1000; state.speed = speed;
  state.trail.push([0, 0, now / 1000, 5]); focusTick(speed, now); await new Promise(r => setTimeout(r, 0)); } };
"""
js = sec + stub + r"""
(async () => {
  const out = {};
  await drive(3, 10); out.slow = !!state.focus;                         // 7 mph: not focused
  await drive(20, 4); out.at4 = !!state.focus; await drive(20, 2); out.at6 = !!state.focus;
  out.body = document.body.classList.has('focus');
  els.searchPanel = { classList: cls() }; els.themePanel = { classList: cls() }; els.bookPanel = { classList: cls() }; currentApp = 'settings';
  state.focus = false; setFocus(true); out.closed = !els.searchPanel.classList.has('hidden') && !els.themePanel.classList.has('hidden') && els.bookPanel.classList.has('hidden') && shown === 0;
  out.blocked = focusBlocked('book'); out.toast = toasts.pop();
  state.listenReady = true; focusBlocked('pin'); out.toastMic = toasts.pop();
  await drive(0, 20); out.stop20 = !!state.focus; await drive(0, 11); out.stop31 = !!state.focus;
  out.free = focusBlocked('book');
  await drive(20, 6); now += 61000; focusNoFix(now); out.nofix = !!state.focus;
  await drive(20, 6); state.settings.focusMode = false; await drive(20, 1); out.offInSettings = !!state.focus;
  out.logs = logs.filter(l => l[0] === 'focus').map(l => l[1].on);
  console.log(JSON.stringify(out));
})();
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
assert o["slow"] is False and o["at4"] is False and o["at6"] is True and o["body"], o
assert o["closed"] and o["blocked"] and o["toast"] == "nav.focus_blocked" and o["toastMic"] == "nav.focus_blocked_mic", o
assert o["stop20"] is True and o["stop31"] is False and o["free"] is False, o
assert o["nofix"] is False and o["offInSettings"] is False and o["logs"][0] is True and False in o["logs"], o
print("2) on after 5 s over 10 mph (not at 7 mph); the address book closes, search / skins / Settings stay; blocked controls say why (and the mic); off after 30 s parked, a minute with no GPS, or Settings")

js = sec + stub + r"""
(async () => {
  const out = {};
  await drive(20, 6); await new Promise(r => setTimeout(r, 5));
  out.asked = asked.length; out.for = asked[0]?.for; out.trail = asked[0]?.trail.length;
  out.sign = els.speedLimit.textContent; out.hidden = els.speedLimit.classList.has('hidden'); out.over = els.speedo.classList.has('over');
  state.speed = 35.8; paintLimit(); out.over80 = els.speedo.classList.has('over');            // 80 mph in a 70
  state.speed = 33; paintLimit(); out.over74 = els.speedo.classList.has('over');              // 74: not "well over"
  state.units = 'metric'; paintLimit(); out.metric = els.speedLimit.textContent;
  matchAnswer = { ok: true, limit: null }; state.units = 'imperial'; await drive(20, 6); await new Promise(r => setTimeout(r, 5));
  out.unknown = els.speedLimit.classList.has('hidden');
  matchAnswer = { ok: true, limit: 113 }; await drive(20, 6); await new Promise(r => setTimeout(r, 5));
  now += 25000; paintLimit(); out.stale = els.speedLimit.classList.has('hidden');
  out.everyFive = asked.length;
  console.log(JSON.stringify(out));
})();
"""
o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
assert o["asked"] == 1 and o["for"] == "limit" and o["trail"] >= 4 and o["sign"] == 70 and not o["hidden"] and not o["over"], o
assert o["over80"] and not o["over74"] and o["metric"] == 113 and o["unknown"] and o["stale"], o
assert o["everyFive"] == 3, o          # (18 s focused: at 5, 11 and 16 s)
print("3) the speed limit: asked every 5 s while focused (not logged), 113 km/h shown as 70 mph, amber past 75 in a 70; "
      "hidden where the map doesn't know it or the answer is old")
print("focus: all tests passed")
