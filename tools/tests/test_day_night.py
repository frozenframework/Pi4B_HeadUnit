"""Day and night skins: sunrise/sunset math against published times, and the real bridge switching the skin
for the part of the day it is at the head unit's position (night somewhere dark, day somewhere sunny)."""
import shutil, json, os, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_sun

# 1) accuracy: NOAA / timeanddate.com times for Chicago (CDT -5 h in June, CST -6 h in December)
def utc(y, mo, d, h, mi): return time.mktime((y, mo, d, h, mi, 0, 0, 0, 0)) - time.timezone
for (day, rise, sett) in [((2026, 6, 21), (10, 15), (1, 29)), ((2026, 12, 21), (13, 15), (22, 23))]:
    start = utc(*day, 6, 0)                                       # 06:00 UTC = local midnight-ish in Chicago
    r, s = hu_sun.rise_set(41.8781, -87.6298, start)
    want_r = utc(*day, *rise); want_s = utc(*day, *sett) + (86400 if sett[0] < 6 else 0)
    assert abs(r - want_r) < 120 and abs(s - want_s) < 120, (day, r - want_r, s - want_s)
print("1) sunrise/sunset within 2 minutes of the published Chicago times (June and December)")

# the clock: GPS time wins when the Pi's clock is off (no internet, no clock battery), and for a while after
assert hu_sun.gps_epoch("2026-11-06T23:41:07.500Z") == utc(2026, 11, 6, 23, 41) + 7.5 and hu_sun.gps_epoch("") is None
memo = {}; real = utc(2026, 11, 6, 23, 41)
fix = {"mode": 3, "time": "2026-11-06T23:41:00.000Z"}
assert hu_sun.corrected_now(fix, real - 12 * 3600, memo) == (real, 12 * 3600), "clock 12 h behind (switched off last night)"
assert hu_sun.corrected_now({"mode": 1}, real - 12 * 3600 + 60, memo)[0] == real + 60, "GPS lost in a garage: offset kept"
assert hu_sun.corrected_now({"mode": 1}, real - 12 * 3600 + 7 * 3600, memo)[1] == 0, "...but not forever"
assert hu_sun.corrected_now({"mode": 3, "time": "2026-11-06T23:41:00Z"}, real + 30, {})[1] == 0, "small differences: the Pi's clock"
assert hu_sun.tz_position("America/Chicago") and hu_sun.tz_position("Nowhere/Else") is None
print("1b) GPS time corrects a clock that's off; time zone positions for before the first GPS fix")

# places where it is surely night / day right now
now = time.time()
night_lon = next(lon for lon in range(-180, 180, 10) if hu_sun.elevation(0, lon, now) < -20)
day_lon = next(lon for lon in range(-180, 180, 10) if hu_sun.elevation(0, lon, now) > 20)

T = Path(tempfile.mkdtemp()); (T / "user").mkdir(); (T / "data").mkdir()
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
(T / "headunit.conf").write_text(f"BRIDGE_PORT={port}\nMAP_REGION=us\nPHONE_LINK=0\nCLOCK_FILE={T / 'clock.json'}\nRTC_DEV={T / 'no-rtc'}\n")
(T / "user" / "settings.json").write_text(json.dumps({"theme": "street-heat", "lastPos": [night_lon, 0.0], "syncHudiyColors": False}))
env = {**os.environ, "HU_CONF": str(T / "headunit.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(T / "data"),
       "APP_DIR": str(ROOT / "apps"), "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"),
       "POWER_STATE_FILE": str(T / "state.json"), "HOME": str(T)}
(T / "usage").mkdir()
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "bridge.log", "w"), stderr=subprocess.STDOUT)
def call(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    return json.loads(urllib.request.urlopen(req, timeout=10).read())
try:
    for _ in range(50):
        try: call("/api/settings"); break
        except OSError: time.sleep(0.2)
    else: raise SystemExit(open(T / "bridge.log").read())
    sun = call("/api/sun")
    assert sun["night"] and sun["source"] == "last", sun
    s = call("/api/settings", {"dayNight": True, "dayTheme": "sunset-junction", "nightTheme": "after-midnight"})
    if subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True).stdout.strip() != "yes" \
            if shutil.which("timedatectl") else True:
        assert s["theme"] == "street-heat", "the clock isn't known to be right yet (last night's time?): no switch"
    (T / "clock.json").write_text(json.dumps({"action": "set", "off_s": 37521}))     # (bin/hu-gps-time.py set it)
    time.sleep(2.5)
    s = call("/api/settings", {"dayNight": True})
    assert s["theme"] == "after-midnight", s["theme"]
    print("2) turning it on at night switches straight to the night skin")
    s = call("/api/settings", {"theme": "neon-overdrive"})          # picked on the map while it's night
    assert s["nightTheme"] == "neon-overdrive" and s["dayTheme"] == "sunset-junction" and s["theme"] == "neon-overdrive", s
    print("3) a skin picked at night becomes the night skin; the day skin stays")
    s = call("/api/settings", {"lastPos": [day_lon, 0.0]})            # drove into daylight
    deadline = time.time() + 40
    while time.time() < deadline and call("/api/settings")["theme"] != "sunset-junction": time.sleep(1)
    assert call("/api/settings")["theme"] == "sunset-junction" and not call("/api/sun")["night"]
    print("4) at sunrise (here: daylight at the position) the bridge switches to the day skin by itself")
    s = call("/api/settings", {"dayNight": False, "theme": "street-heat"})
    time.sleep(1); assert call("/api/settings")["theme"] == "street-heat"
    print("5) switched off: one skin again, nothing changes it")
    # 5b) one rule for "night" (screen dimmer, the map's shade for light skins, Settings > Display): the dash-light
    #     wire once it has been seen working, before that the sun - the map's shade used to go by the wire alone
    call("/api/settings", {"lastPos": [night_lon, 0.0]}); assert call("/api/sun")["night"]
    st = T / "state.json"
    st.write_text(json.dumps({"illum": False, "illum_seen": False})); assert call("/api/status")["night"] is True, "no wire yet: the sun"
    st.write_text(json.dumps({"illum": False, "illum_seen": True})); assert call("/api/status")["night"] is False, "the wire works: lights off"
    st.write_text(json.dumps({"illum": True, "illum_seen": True})); assert call("/api/status")["night"] is True
    call("/api/settings", {"lastPos": [day_lon, 0.0]}); st.write_text(json.dumps({"illum": False, "illum_seen": False}))
    assert call("/api/status")["night"] is False, "no wire, daylight"
    (T / "user" / "display-status.json").write_text(json.dumps({"night": True, "from": "sun", "applied": 45}))
    d = call("/api/display/status"); assert d["night"] is True and d["from"] == "sun", "the dimmer's own verdict shown, not replaced"
    print("5b) night: the dash-light wire once seen working, else the sun - the same for the dimmer, the map's shade and Settings")
    # 5c) the map's extra shade for light skins only when the screen dimmer isn't already dimming for the night -
    #     with both, the map came out darker than the menus (headlights on, day skin: Miata, Dec 28)
    st.write_text(json.dumps({"illum": True, "illum_seen": True}))
    call("/api/settings", {"nightAuto": True, "display": {"auto": True}})
    assert call("/api/status")["night"] is True and call("/api/status")["mapShade"] is False, "auto-dim on: the dimmer dims it all, no extra shade"
    call("/api/settings", {"display": {"auto": False}}); assert call("/api/status")["mapShade"] is True, "fixed brightness: the shade stops a glaring map"
    call("/api/settings", {"nightAuto": False}); assert call("/api/status")["mapShade"] is False, "switched off"
    call("/api/settings", {"nightAuto": True}); st.write_text(json.dumps({"illum": False, "illum_seen": True}))
    assert call("/api/status")["mapShade"] is False, "lights off: day"
    nav = (ROOT / "apps/nav/nav.js").read_text()
    assert "const shade = !!state.mapShade && !state.theme?.dark;" in nav and nav.count("state.mapShade = !!st") == 2
    print("5c) the map's shade for light skins only with a fixed brightness - with auto-dim the map dims exactly like the menus")
finally:
    b.terminate(); b.wait(5)

# 6) no GPS fix ever, whole-US map (the Miata): not the middle of the 'United States' box (in the Pacific),
#    but Home if it's set, else the time zone
T2 = Path(tempfile.mkdtemp()); (T2 / "user").mkdir(); (T2 / "data").mkdir(); (T2 / "usage").mkdir()
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
(T2 / "headunit.conf").write_text(f"BRIDGE_PORT={port}\nMAP_REGION=us\nPHONE_LINK=0\nCONTACTS=0\n")
(T2 / "user" / "settings.json").write_text(json.dumps({"theme": "street-heat", "syncHudiyColors": False}))
env2 = {**env, "USER_DIR": str(T2 / "user"), "DATA_DIR": str(T2 / "data"), "HU_CONF": str(T2 / "headunit.conf"), "USAGE_LOG_DIR": str(T2 / "usage"),
        "HOME": str(T2), "TZ": "America/Chicago"}
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env2, stdout=open(T2 / "bridge.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(50):
        try: sun = call("/api/sun"); break
        except OSError: time.sleep(0.2)
    assert sun["source"] == "timezone" and abs(sun["lat"] - 33.5) < 0.1 and abs(sun["lon"] + 94.0) < 0.1 and sun["clock_ok"], sun
    call("/api/places", {"op": "save", "label": "home", "name": "Home", "lnglat": [-95.46, 30.31]})
    sun = call("/api/sun"); assert sun["source"] == "home" and abs(sun["lat"] - 30.31) < 0.01, sun
finally:
    b.terminate(); b.wait(5)
print("6) no GPS yet: sunrise / sunset for Home, else the time zone (never the middle of the Pacific)")
print("day/night skins: all tests passed")
