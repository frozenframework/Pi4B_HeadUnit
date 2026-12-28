"""The Pi's temperature in the usage log every 5 minutes (bin/hu_temp.py, bin/hu-bridge.py temp_log): the
temperature now and the highest of those minutes (read every 30 s, so a spike between two events isn't lost), the
fan's speed while its status is fresh, the car's speed, and the Pi's heat-limit / undervoltage flags only when set;
the diagnostics report sums it up per day. Then the real bridge with a fake sensor: an event lands in the log."""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_temp as H
T = Path(tempfile.mkdtemp())

# 1) the highest between two events is kept; each event starts afresh; no reading at all: no event
tl = H.TempLog()
for c in (52.0, 71.4, None, 61.0): tl.sample(c)
r = tl.take(58.26, fan=61, speed=27.4, throttled="throttled=0x0")
assert r == {"c": 58.3, "max": 71.4, "fan": 61, "speed": 27}, r
assert tl.take(55.0) == {"c": 55.0, "max": 55.0}, "afresh: only what came after"
assert H.TempLog().take(None) is None
print("1) each event: now and the highest of the 5 minutes (read every 30 s), the fan and the car's speed")

# 2) the Pi's own flags: only the ones set, now or since this start
assert H.flags("throttled=0x0") == {} and H.flags("junk") == {}
assert H.flags("throttled=0x80000") == {"heat_limit": "since_start"}
assert H.flags("0x50005") == {"undervoltage": "now"}, "0x5: undervoltage + slowed down (not heat)"
assert H.flags("0x80008") == {"heat_limit": "now"}
print("2) heat limit / undervoltage logged only when set (now, or since this start)")

# 3) the sensor and the fan's status (fresh only)
(T / "temp").write_text("63912\n"); assert H.read_temp(T / "temp") == 63.912 and H.read_temp(T / "none") is None
(T / "fan.json").write_text(json.dumps({"duty": 44, "at": 1000})); assert H.fan_duty(T / "fan.json", now=1030) == 44
assert H.fan_duty(T / "fan.json", now=1200) is None, "a fan status that's gone stale isn't the fan now"
print("3) the temperature from sysfs; the fan's speed while bin/hu-fan.py's status is fresh")

# 4) the report's summary per day
U = T / "usage"; U.mkdir()
ev = lambda m, **k: json.dumps({"t": 1, "event": "temp", "c": m - 2, "max": m, **k})
(U / "2026-12-27.jsonl").write_text("\n".join([ev(55.0, fan=40), ev(72.5, fan=90), ev(74.0, fan=100, heat_limit="since_start"),
                                                json.dumps({"t": 1, "event": "gps"}), "not json"]) + "\n")
(U / "2026-12-28.jsonl").write_text(ev(48.0) + "\n")
lines = H.summary(U)
assert lines[0].startswith("2026-12-27: highest 74.0 C, typical 72.5 C, at 70 C and over: 10 min, fan up to 100 %"), lines
assert "heat limit!" in lines[0] and "(3 readings, 15 min)" in lines[0] and lines[1].startswith("2026-12-28: highest 48.0 C"), lines
assert "no temperature events yet" in H.summary(T / "empty-none")[0]
out = subprocess.run([sys.executable, str(ROOT / "bin/hu_temp.py"), "summary", str(U)], capture_output=True, text=True).stdout
assert out.startswith("2026-12-27: highest 74.0 C"), out
diag = (ROOT / "bin/hu-diag.sh").read_text(); assert "hu_temp.py summary" in diag
print("4) the diagnostics report: per day the highest, the typical, minutes at 70 C and over, the fan's top speed")

# 5) the real bridge, a fake sensor and fan, every 2 s instead of 5 minutes: "temp" events in the usage log
br = (ROOT / "bin/hu-bridge.py").read_text()
assert 'app["templog"] = asyncio.create_task(temp_log())' in br and 'usage("temp", **rec)' in br
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
for d in ("user", "log", "run", "bin"): (T / d).mkdir()
(T / "bin" / "vcgencmd").write_text("#!/bin/sh\necho throttled=0x80000\n"); (T / "bin" / "vcgencmd").chmod(0o755)
(T / "fan.json").write_text(json.dumps({"duty": 61, "at": time.time() + 3600}))
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nGPSD_PORT=1\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\n"
                           f"LISTEN=0\nDIAG_UPLOAD_START_WAIT=9999\nTEMP_EVERY=2\nTEMP_SAMPLE=0.5\nTHERMAL_FILE={T / 'temp'}\nFAN_STATUS={T / 'fan.json'}\n")
env = {**os.environ, "PATH": f"{T / 'bin'}:{os.environ['PATH']}", "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"),
       "DATA_DIR": str(T / "data"), "APP_DIR": str(ROOT / "apps"), "USAGE_LOG_DIR": str(T / "log"), "MEDIA_ROOT": str(T / "m"),
       "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run"), "CLOCK_WAIT": "0"}
p = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(80):
        try: urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2); break
        except OSError: time.sleep(0.25)
    (T / "temp").write_text("78250\n"); time.sleep(1.2); (T / "temp").write_text("64100\n")
    evs = []
    for _ in range(40):
        time.sleep(0.25)
        text = "".join(f.read_text() for f in (T / "log").glob("*.jsonl")) + ((T / "log" / "pending.jsonl").read_text() if (T / "log" / "pending.jsonl").exists() else "")
        evs = [json.loads(l) for l in text.splitlines() if '"event": "temp"' in l]
        if any(e.get("max") == 78.2 or e.get("max") == 78.3 for e in evs): break
finally:
    p.terminate(); p.wait(5)
assert evs, (T / "b.log").read_text()[-2000:]
hot = [e for e in evs if e["max"] >= 78]
assert hot and hot[0]["fan"] == 61 and hot[0]["heat_limit"] == "since_start" and "speed" not in hot[0], evs
print(f"5) the real bridge: {len(evs)} temp event(s) in the usage log, the 78 C spike between two of them kept")
print("temp log: all tests passed")
