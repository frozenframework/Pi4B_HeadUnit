"""A drive with the real map page (apps/nav) in a browser, the real bridge and Valhalla on a small test map, and a
fake GPS receiver (gpsd's protocol) moving along the route with a heading, at highway speed: down a motorway, off at
exit 113 onto TX 19, to the destination. What the screen shows must keep up with the car on every fix: the distance to
the turn, the miles and minutes left, the next instruction - and the route ends on arrival. No error on the page.

1.2.80-1.2.86 failed this: with a heading (moving), every fix threw before the route was updated (onFix's heading was
named like track mode's module), so the numbers stood still while driving. Unit tests ran the code parked.
Needs node + playwright (chromium) + osmium + valhalla; skipped otherwise. About a minute."""
import asyncio, json, math, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))

def have_playwright():
    if not shutil.which("node"): return False
    return subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode == 0
try:
    import osmium, valhalla, hu_valhalla_tar as V
    from valhalla import get_config
    ok = have_playwright()
except ImportError:
    ok = False
if not ok:
    print("1) skipped (needs node + playwright, osmium and valhalla)"); print("drive: all tests passed"); sys.exit(0)

T = Path(tempfile.mkdtemp()); data = T / "data"; (data / "routing").mkdir(parents=True)
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
PORT, GPSD = free_port(), free_port()

# the map: a 4 km motorway north; exit 113 at 1.5 km, a short ramp onto TX 19 east (2 km); the destination 1 km along it
LON, LAT0, STEP = -95.45, 30.30, 0.00225                      # (motorway points every ~250 m)
hw = [[LON, LAT0 + STEP * k] for k in range(17)]
K = 6; lat_x = LAT0 + STEP * K
ramp = [[LON + 0.0005, lat_x - 0.001], [LON + 0.0010, lat_x], [LON + 0.0015, lat_x + 0.0005]]
east = [[LON + 0.0015 + 0.02 * k / 20, lat_x + 0.0005] for k in range(1, 21)]
dest = east[9]
pbf = T / "m.osm.pbf"; w = osmium.SimpleWriter(str(pbf)); N, W = osmium.osm.mutable.Node, osmium.osm.mutable.Way
ids = iter(range(1, 100000))
def node(p): i = next(ids); w.add_node(N(id=i, location=tuple(p), tags={})); return i
hw_n = [node(p) for p in hw]
ramp_n = [hw_n[K - 2]] + [node(p) for p in ramp]
east_n = [ramp_n[-1]] + [node(p) for p in east]
w.add_way(W(id=1, nodes=hw_n, tags={"highway": "motorway", "name": "I-45", "ref": "I 45", "oneway": "yes", "maxspeed": "70 mph"}))
w.add_way(W(id=2, nodes=ramp_n, tags={"highway": "motorway_link", "oneway": "yes", "destination": "Riverside;Crockett;Grapeland",
                                     "destination:ref": "TX 19", "junction:ref": "113"}))      # (the real sign: a long instruction)
w.add_way(W(id=3, nodes=east_n, tags={"highway": "primary", "name": "TX 19", "ref": "TX 19", "maxspeed": "65 mph"}))
w.close()
tiles = T / "tiles"; tiles.mkdir()
cfg = get_config(tile_extract="", tile_dir=str(tiles), verbose=False); cfg["mjolnir"]["timezone"] = ""; cfg["mjolnir"]["admin"] = ""
(T / "v.json").write_text(json.dumps(cfg))
subprocess.run([str(Path(valhalla.__file__).parent / "bin" / "valhalla_build_tiles"), "-c", str(T / "v.json"), str(pbf)], check=True, capture_output=True)
V.pack(tiles, data / "routing" / "valhalla_tiles.tar")

# the fake receiver: still until GO, then along the drive (motorway -> ramp -> TX 19, past the destination) at SPEED
path = hw[:K - 1] + ramp + east
R = 6371008.8
def dxy(a, b): return (math.radians(b[0] - a[0]) * math.cos(math.radians((a[1] + b[1]) / 2)) * R, math.radians(b[1] - a[1]) * R)
cum = [0.0]
for i in range(1, len(path)): cum.append(cum[-1] + math.hypot(*dxy(path[i - 1], path[i])))
SPEED, GO = 60.0, threading.Event(); t_go = [0.0]
def at(s):
    s = min(s, cum[-1] - 1); i = max(j for j in range(len(cum) - 1) if cum[j] <= s)
    f = (s - cum[i]) / (cum[i + 1] - cum[i]); a, b = path[i], path[i + 1]; x, y = dxy(a, b)
    return [a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])], (math.degrees(math.atan2(x, y)) + 360) % 360
async def client(r, wr):
    await r.readline(); wr.write(b'{"class":"VERSION","release":"3.25"}\n')
    while True:
        moving = GO.is_set(); p, h = at((time.time() - t_go[0]) * SPEED if moving else 0)
        tpv = {"class": "TPV", "mode": 3, "lat": p[1], "lon": p[0], "speed": SPEED if moving else 0.0, "track": round(h, 1) if moving else None,
               "eph": 4.0, "time": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}
        wr.write((json.dumps(tpv) + "\n").encode() + b'{"class":"SKY","nSat":14,"uSat":10,"satellites":[]}\n')
        try: await wr.drain()
        except Exception: return
        await asyncio.sleep(1)
def gpsd():
    async def main(): await (await asyncio.start_server(client, "127.0.0.1", GPSD)).serve_forever()
    asyncio.run(main())
threading.Thread(target=gpsd, daemon=True).start()

# the bridge on the test map
for d in ("user", "usage", "run", "bin"): (T / d).mkdir()
(T / "bin" / "pw-play").write_text("#!/bin/sh\ncat > /dev/null\n"); (T / "bin" / "pw-play").chmod(0o755)
(T / "user" / "settings.json").write_text(json.dumps({"units": "imperial", "voice": False}))
(T / "hu.conf").write_text(f"BRIDGE_PORT={PORT}\nGPSD_PORT={GPSD}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\n"
                           "TRACK_MODE=1\nVEHICLE_ID=miata\nLISTEN=0\nDIAG_UPLOAD_START_WAIT=9999\n")
env = {**os.environ, "PATH": f"{T / 'bin'}:{os.environ['PATH']}", "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(data),
       "APP_DIR": str(ROOT / "apps"), "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "m"), "POWER_STATE_FILE": str(T / "st.json"),
       "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
br = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "bridge.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(120):
        try: urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=2); break
        except OSError: time.sleep(0.25)
    # the browser: the page started on the route (?route=from;to - the real GPS, not the simulator), then the car drives
    (T / "go").unlink(missing_ok=True)
    js = r"""
const { chromium } = require('playwright'); const fs = require('fs');
(async () => {
  const [port, from, to, go, secs] = process.argv.slice(2);
  const b = await chromium.launch({ args: ['--use-gl=swiftshader', '--enable-unsafe-swiftshader'] });
  const p = await b.newPage({ viewport: { width: 1280, height: 400 } }); const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto(`http://127.0.0.1:${port}/apps/nav/index.html?route=${from};${to}`);
  await p.waitForFunction(() => !document.getElementById('guide').classList.contains('hidden'), null, { timeout: 30000 });
  await p.waitForTimeout(1500); fs.writeFileSync(go, '1');
  const rows = [], t0 = Date.now();
  while (Date.now() - t0 < secs * 1000) {
    rows.push(await p.evaluate(() => ({ man: document.getElementById('manDist').textContent, text: document.getElementById('manText').textContent,
      left: document.getElementById('etaLeft').textContent, dist: document.getElementById('etaDist').textContent,
      speed: document.getElementById('speed').textContent, on: !document.getElementById('guide').classList.contains('hidden'),
      inside: (() => { const g = document.getElementById('guide').getBoundingClientRect(), t = document.getElementById('manText');
        return t.getBoundingClientRect().right <= g.right + 0.5 && t.scrollHeight <= t.clientHeight + 1; })() })));
    await p.waitForTimeout(3000);
  }
  console.log(JSON.stringify({ rows, errs })); await b.close();
})();"""
    (T / "drive.js").write_text(js)
    def watch_go():
        while not (T / "go").exists(): time.sleep(0.05)
        t_go[0] = time.time(); GO.set()
    threading.Thread(target=watch_go, daemon=True).start()
    secs = cum[-1] / SPEED + 4
    out = subprocess.run(["node", str(T / "drive.js"), str(PORT), ",".join(map(str, hw[0])), ",".join(map(str, dest)), str(T / "go"), str(round(secs))],
                         capture_output=True, text=True, timeout=secs + 90, cwd=str(T), env={**os.environ, "NODE_PATH": os.environ.get("NODE_PATH", "")})
    assert out.returncode == 0, out.stdout[-2000:] + out.stderr[-2000:]
    res = json.loads(out.stdout.strip().splitlines()[-1]); rows, errs = res["rows"], res["errs"]
finally:
    br.terminate()

assert not errs, f"errors on the page while driving: {errs}"
print("1) a drive at highway speed with the real page, bridge and Valhalla: no error on the page")

def metres(s):
    v, u = s.split(); v = float(v)
    return v * 1609.344 if u == "mi" else v * 0.3048 if u == "ft" else v * 1000 if u == "km" else v
moving = [r for r in rows[1:] if r["on"]]
assert len(moving) >= 4, rows
assert all(r["speed"] == "134" for r in moving), [r["speed"] for r in moving]
d = [metres(r["dist"]) for r in moving]
assert all(b < a for a, b in zip(d, d[1:])), f"the miles left must drop at every look (3 s = 180 m): {[r['dist'] for r in moving]}"
assert "113" in moving[0]["text"], moving[0]
first = [metres(r["man"]) for r in moving if "113" in r["text"]]
assert len(first) >= 2 and all(b < a for a, b in zip(first, first[1:])), f"the distance to the exit must drop: {[r['man'] for r in moving]}"
assert any("113" not in r["text"] for r in moving), "past the exit: the next instruction"
print(f"2) the miles left drop at every look ({moving[0]['dist']} -> {moving[-1]['dist']}), the distance to exit 113 too; then the next instruction")
assert not rows[-1]["on"], "arrived: the route ends"
bad = [r["text"] for r in moving if not r["inside"]]
assert not bad, f"the instruction past the guide panel's edge, or cut off: {bad[:2]}"
assert any("Riverside/" in r["text"] for r in moving), [r["text"] for r in moving][:3]
print("3) the long sign (exit 113 onto TX 19 toward Riverside/Crockett/Grapeland) stays inside the guide panel, whole")
print("4) at the destination the route ends")
print("drive: all tests passed")
