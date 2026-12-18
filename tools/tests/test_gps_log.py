"""The GPS in the usage log (no positions): when a fix is lost and when it's back (after how long, with how
many satellites and how strong their signal), and once a minute how it's doing - to tell a receiver that
can't see the sky (in the dash, a parking garage) from anything else. The map says what the GPS is doing
when there's no position for a while, instead of looking frozen."""
import asyncio, json, re, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin")); import hu_gforce
br = (ROOT / "bin/hu-bridge.py").read_text()
code = br[br.index("class GPS:"):br.index("gps = GPS()")]
logged = []
g = {"time": time, "json": json, "asyncio": asyncio, "usage": lambda e, **f: logged.append((e, f)), "gnss_of": lambda s: "GPS", "hu_gforce": hu_gforce}
exec(code, g)
G = g["GPS"](); G.connected = True
sky = {"class": "SKY", "satellites": [{"used": True, "ss": 38}, {"used": True, "ss": 30}, {"used": False, "ss": 20}, {"used": True, "ss": 34}]}
G.handle(sky); assert G.snr == 34 and G.used == 3 and G.seen == 4
G.since_m = time.monotonic() - 600
G.handle({"class": "TPV", "mode": 3, "lat": 30.3, "lon": -95.4, "eph": 35.4})
assert logged[-1][0] == "gps_fix" and abs(logged[-1][1]["after_s"] - 600) < 2 and logged[-1][1]["used"] == 3 and logged[-1][1]["snr"] == 34 and logged[-1][1]["eph"] == 35
# a one-second blip isn't "lost": counted, and the fix's time goes on
G.since_m = time.monotonic() - 120; n = len(logged)
G.handle({"class": "TPV", "mode": 1}); G.handle({"class": "TPV", "mode": 3, "lat": 30.3, "lon": -95.4})
assert len(logged) == n and G.blips == 1 and abs(time.monotonic() - G.since_m - 120) < 2
# lost for longer than LOST_S: logged with how long it had the fix (the Pi's running time, not the clock)
G.handle({"class": "TPV", "mode": 1}); assert len(logged) == n
G.lost["at"] -= G.LOST_S + 1; G.handle({"class": "TPV", "mode": 1})
assert logged[-1][0] == "gps_lost" and abs(logged[-1][1]["had_s"] - 120) < 2, logged[-1]
G.handle({"class": "TPV", "mode": 1}); assert len(logged) == n + 1, "logged once"
G.lost["at"] -= 30; G.since_m -= 30
G.handle({"class": "TPV", "mode": 3, "lat": 30.3, "lon": -95.4}); assert logged[-1][0] == "gps_fix" and abs(logged[-1][1]["after_s"] - 30) < 3, logged[-1]
code_fix = code[code.index("def handle"):code.index("def run")]
assert "time.time()" not in code_fix, "durations by the Pi's running time (the clock jumps when it's set: 37609 s in 1.2.70)"
assert 'blips=blips' in br and '"ant": ant' in br
assert all("lat" not in f and "lon" not in f for _, f in logged), "no positions in the log"
assert G.info()["snr"] == 34
assert 'usage("gps", mode=' in br and 'app["gpslog"] = asyncio.create_task(gps_log())' in br
nav = (ROOT / "apps/nav/nav.js").read_text(); assert "gpsChip(f);" in nav and "nav.gps_chip" in nav and 'id="gpsChip"' in (ROOT / "apps/nav/index.html").read_text()
print("1) fix lost / back with how long and the satellites' signal; a minute-by-minute GPS line; the map's 'no position for ...' chip")
print("gps log: all tests passed")
