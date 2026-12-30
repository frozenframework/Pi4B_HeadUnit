"""Dimmer: backlight + DDC methods with fake hardware, method auto-pick, auto night/day, floor clamp."""
import importlib.util, json, os, stat, sys, tempfile
from pathlib import Path
tmp = Path(tempfile.mkdtemp())
os.environ.update(USER_DIR=str(tmp / "user"), POWER_STATE_FILE=str(tmp / "state.json"), HU_BACKLIGHT_DIR=str(tmp / "bl"))
BIN = os.path.join(os.path.dirname(__file__), "..", "..", "bin")
def load():
    spec = importlib.util.spec_from_file_location("dim", os.path.join(BIN, "hu-dimmer.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
(tmp / "user").mkdir()
def settings(**d): (tmp / "user" / "settings.json").write_text(json.dumps({"display": d}))
def lights(on, seen=True): (tmp / "state.json").write_text(json.dumps({"illum": on, "illum_seen": seen}))

# --- fake ddcutil on PATH
binp = tmp / "fakebin"; binp.mkdir(); log = tmp / "ddc.log"
(binp / "ddcutil").write_text(f'#!/bin/sh\necho "$@" >> {log}\ncase "$*" in *getvcp*) echo "VCP 10 C 80 100";; esac\n')
(binp / "ddcutil").chmod(0o755); os.environ["PATH"] = f"{binp}:{os.environ['PATH']}"
now = [0.0]; clk = lambda: now[0]                     # a clock the test moves (day <-> night eases over RAMP_S)
def settle(d): now[0] += 10; d.step()

# 1) no backlight device -> auto picks DDC
dim = load(); m, errs = dim.pick("auto"); assert m.name == "ddc", (m.name, errs)
settings(level=60, auto=False); d = dim.Dimmer(m); d.step()
assert "setvcp 10 60" in log.read_text(), log.read_text()
# 2) backlight device present -> auto picks backlight (preferred over DDC)
bl = tmp / "bl" / "panel"; bl.mkdir(parents=True); (bl / "brightness").write_text("255"); (bl / "max_brightness").write_text("255")
m, _ = dim.pick("auto"); assert m.name == "backlight"
d = dim.Dimmer(m, clock=clk)
settings(level=50, auto=False); d.step(); assert (bl / "brightness").read_text() == "128"
settings(level=100, auto=True, day=90, night=30); lights(True); d.step(); assert (bl / "brightness").read_text() == "76", "night 30%"
lights(False); d.step(); settle(d); assert (bl / "brightness").read_text() == "230", "day 90% (eased)"
settings(level=1, auto=False); d.step(); assert (bl / "brightness").read_text() == "13", "floor 5% on backlight"
st = json.loads((tmp / "user" / "display-status.json").read_text()); assert st["method"] == "backlight" and st["applied"] == 5
# 3) forced method that isn't available -> clear error
os.environ["PATH"] = "/usr/bin:/bin"
try: dim.pick("ddc"); raise SystemExit("should fail")
except RuntimeError as e: assert "ddc" in str(e)
# 4) the dash-light wire never seen on (no CarPiHAT yet): day / night by the sun at the last GPS position
import time as _t
from datetime import datetime, timezone
(tmp / "user" / "sun-position.json").write_text(json.dumps({"lat": 30.3, "lon": -95.5}))
noon = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc).timestamp(); midnight = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc).timestamp()
assert dim.sun_night(noon) is False and dim.sun_night(midnight) is True
lights(False, seen=False)
dim._sun.update(at=_t.monotonic(), night=True); assert dim.night_now() == (True, "sun")
dim._sun.update(at=_t.monotonic(), night=False); assert dim.night_now() == (False, "sun")
dim._sun.update(at=_t.monotonic(), night=None); assert dim.night_now() == (False, "none")
lights(False, seen=True); dim._sun.update(at=_t.monotonic(), night=True); assert dim.night_now() == (False, "lights"), "a working wire wins"
(tmp / "user" / "sun-position.json").unlink(); (tmp / "user" / "settings.json").write_text(json.dumps({"lastPos": [-95.5, 30.3]}))
assert dim.sun_night(midnight) is True and dim.sun_night(1_000_000_000) is None, "the map's last position; no guess on an unset clock"
bl2 = tmp / "bl2"; bl2.mkdir()
os.environ["HU_BACKLIGHT_DIR"] = str(tmp / "bl")
settings(level=100, auto=True, day=80, night=30); lights(False, seen=False)
m, _ = dim.pick("backlight"); d = dim.Dimmer(m)
dim._sun.update(at=_t.monotonic(), night=True); d.step(); assert (bl / "brightness").read_text() == "76", "night by the sun"
st = json.loads((tmp / "user" / "display-status.json").read_text()); assert st["from"] == "sun" and st["night"] is True, st
# 5) hu-power keeps "seen" once the wire has been on
pw = (Path(BIN) / "hu-power.py").read_text()
assert '"illum_seen": self.illum_seen' in pw and 'ILLUM_SEEN_FILE' in pw
th = (Path(BIN) / ".." / "apps/theme/theme.js").read_text(); assert "st.from === 'sun'" in th and "set.sun_down" in th
# 6) day <-> night eases over RAMP_S (2.5 s) instead of jumping; a level changed in Settings, and DDC, at once
assert dim.RAMP_S == 2.5 and dim.RAMP_EVERY == {"backlight": 0.04, "overlay": 0.04} and dim.TICK == 0.25
settings(level=100, auto=True, day=90, night=30); lights(False)
d = dim.Dimmer(m, clock=clk); d.step(); assert d.shown == 90 and d.every() == 0.25, "the first level: at once"
lights(True); d.step(); assert d.ramp and d.shown == 90 and d.every() == 0.04, "the lights came on: easing starts"
seen = []
for _ in range(26): now[0] += 0.1; d.step(); seen.append(d.shown)
assert seen == sorted(seen, reverse=True) and seen[-1] == 30 and 50 < seen[11] < 70 and seen[0] > 88, seen
assert not d.ramp and d.every() == 0.25 and (bl / "brightness").read_text() == "76"
st = json.loads((tmp / "user" / "display-status.json").read_text()); assert st["applied"] == 30 and st["night"] is True, "the status: where it's going"
lights(False); d.step(); now[0] += 1.25; d.step(); assert 55 <= d.shown <= 65, d.shown
lights(True); d.step(); now[0] += 0.5; d.step(); assert 30 < d.shown < 65, "turned back halfway: from where it got to"
settings(level=100, auto=True, day=90, night=60); d.step(); assert d.shown == 60 and not d.ramp, "a level changed in Settings: at once"
settings(level=100, auto=False); lights(False); d.step(); assert d.shown == 100 and not d.ramp, "auto turned off: at once"
os.environ["PATH"] = f"{binp}:{os.environ['PATH']}"; log.write_text("")
md, _ = dim.pick("ddc"); dd = dim.Dimmer(md, clock=clk); settings(level=100, auto=True, day=90, night=30); lights(False); dd.step()
lights(True); dd.step(); assert not dd.ramp and "setvcp 10 30" in log.read_text(), "DDC: one command, at once"
src = (Path(BIN) / "hu-dimmer.py").read_text()
assert "timeout_add(int(dim.every() * 1000), tick)" in src and "time.sleep(dim.every())" in src and "if not self.win.get_visible():" in src
print("6) day <-> night eases over 2.5 s (25 steps a second), from wherever it got to; Settings and DDC at once")
print("dimmer ok: ddc, backlight, auto night/day, floor, method errors, by the sun until the dash-light wire works")
