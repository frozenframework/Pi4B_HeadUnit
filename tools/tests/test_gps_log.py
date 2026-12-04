"""The GPS in the usage log (no positions): when a fix is lost and when it's back (after how long, with how
many satellites and how strong their signal), and once a minute how it's doing - to tell a receiver that
can't see the sky (in the dash, a parking garage) from anything else. The map says what the GPS is doing
when there's no position for a while, instead of looking frozen."""
import asyncio, json, re, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
br = (ROOT / "bin/hu-bridge.py").read_text()
code = br[br.index("class GPS:"):br.index("gps = GPS()")]
logged = []
g = {"time": time, "json": json, "asyncio": asyncio, "usage": lambda e, **f: logged.append((e, f)), "gnss_of": lambda s: "GPS"}
exec(code, g)
G = g["GPS"](); G.connected = True
sky = {"class": "SKY", "satellites": [{"used": True, "ss": 38}, {"used": True, "ss": 30}, {"used": False, "ss": 20}, {"used": True, "ss": 34}]}
G.handle(sky); assert G.snr == 34 and G.used == 3 and G.seen == 4
G.since = time.time() - 600
G.handle({"class": "TPV", "mode": 3, "lat": 30.3, "lon": -95.4, "eph": 35.4})
assert logged[-1][0] == "gps_fix" and abs(logged[-1][1]["after_s"] - 600) < 2 and logged[-1][1]["used"] == 3 and logged[-1][1]["snr"] == 34 and logged[-1][1]["eph"] == 35
G.since = time.time() - 120; G.handle({"class": "TPV", "mode": 1})
assert logged[-1][0] == "gps_lost" and abs(logged[-1][1]["had_s"] - 120) < 2
assert all("lat" not in f and "lon" not in f for _, f in logged), "no positions in the log"
assert G.info()["snr"] == 34
assert 'usage("gps", mode=' in br and 'app["gpslog"] = asyncio.create_task(gps_log())' in br
nav = (ROOT / "apps/nav/nav.js").read_text(); assert "gpsChip(f);" in nav and "nav.gps_chip" in nav and 'id="gpsChip"' in (ROOT / "apps/nav/index.html").read_text()
print("1) fix lost / back with how long and the satellites' signal; a minute-by-minute GPS line; the map's 'no position for ...' chip")
print("gps log: all tests passed")
