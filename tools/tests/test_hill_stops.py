"""Less stops and hills: a stop where you wait on a climb (a hill start, hard with a stick shift) is avoided,
a stop at the bottom of a slope you come down is welcome. The real Valhalla on a small test town on a
ridge, built the way maps/build-routing.py builds the real map (terrain heights from a stand-in for the
SRTM download), plus the strengths Light / Balanced (the default) / Strong."""
import functools, gzip, http.server, importlib.util, json, os, socket, subprocess, sys, tempfile, threading, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_route_style as S
try:
    import numpy as np, osmium, valhalla, hu_valhalla_tar as V
    from valhalla import get_config, Actor
except ImportError:
    print("hill stops: skipped (needs numpy, osmium + valhalla)"); sys.exit(0)

T = Path(tempfile.mkdtemp())

# 1) the numbers: Balanced adds 10 s per % above 4 % (at most 80), a light counts half (green half the time),
#    a left turn without a sign or light 30 %; a downhill stop costs half
B = S.preset("balanced")
pt = lambda kind, g: {"kind": kind, "grade": g, "at": (0, 0)}
assert S.hill_seconds([pt("stop", 8)], B) == 40 and S.hill_seconds([pt("stop", 20)], B) == 80
assert S.hill_seconds([pt("signal", 8)], B) == 20 and abs(S.hill_seconds([pt("left", 8)], B) - 12) < 1e-9
assert S.hill_seconds([pt("stop", -5)], B) == -10 and S.hill_seconds([pt("signal", -5)], B) == -6.25
assert S.hill_seconds([pt("stop", 2), pt("stop", -1), pt("stop", None)], B) == 0, "flat or unknown: nothing"
assert S.hill_seconds([pt("stop", 3.9)], B) == 0 and S.hill_seconds([pt("stop", 5)], B) == 10
assert S.hill_seconds([pt("stop", 8)], S.preset("light")) == 15 and S.hill_seconds([pt("stop", 8)], S.preset("strong")) == 680
assert S.preset("off") is None and S.preset(None) is None
elev = [100 + 0.1 * i for i in range(30)]                 # a 10 % climb, a height every 1 m... (interval 1)
assert abs(S.approach_grade(elev, 1.0, 29, 29) - 10) < 1e-6 and S.approach_grade([-500.0] * 30, 1.0, 29, 29) is None
print("1) hill starts: 10 s per % above 4 % (at most 80 s), lights half, left turns 30 %; downhill stops half price")

# 2) a test town: the valley at the bottom, Main Rd along the top of a ridge. Up to it: Steep St (two stop
#    signs on a 10-13 % climb), Middle St (one on ~10 %), or round by Knob Rd, which comes down a knob to Main Rd
MAIN, VAL = 30.3100, 30.2950
def H(lon, lat):
    t = np.clip((lon + 95.500) / 0.012, 0, 1); w = 70 + 110 * t
    z = 100 + 40 / (1 + np.exp(-((lat - (MAIN - 0.0006)) * 111195) / w))
    return z + 30 * np.exp(-(((lon + 95.480) * 96000) ** 2 + ((lat - 30.3080) * 111195) ** 2) / (2 * 110 ** 2))
srv_root = T / "skadi"; (srv_root / "skadi" / "N30").mkdir(parents=True)
n = 3601; la = 31 - np.arange(n) / (n - 1); lo = -96 + np.arange(n) / (n - 1); LO, LA = np.meshgrid(lo, la)
(srv_root / "skadi" / "N30" / "N30W096.hgt.gz").write_bytes(gzip.compress(H(LO, LA).round().astype(">i2").tobytes(), 1))
pbf = T / "town.osm.pbf"; w = osmium.SimpleWriter(str(pbf)); N = osmium.osm.mutable.Node; W = osmium.osm.mutable.Way
ids = iter(range(1, 99999)); wids = iter(range(1, 9999)); NODES = {}
def node(x, y):
    k = (round(x, 5), round(y, 5))
    if k not in NODES: i = next(ids); w.add_node(N(id=i, location=(x, y))); NODES[k] = i
    return NODES[k]
def line(x0, y0, x1, y1, step=0.0004):
    m = max(1, int(round(max(abs(x1 - x0), abs(y1 - y0)) / step))); return [node(x0 + (x1 - x0) * k / m, y0 + (y1 - y0) * k / m) for k in range(m + 1)]
def way(ns, tags): w.add_way(W(id=next(wids), nodes=ns, tags=tags))
way(line(-95.504, MAIN, -95.470, MAIN), {"highway": "primary", "name": "Main Rd"})
way(line(-95.500, VAL, -95.480, VAL), {"highway": "residential", "name": "Valley Rd"})
way(line(-95.500, VAL - 0.003, -95.500, VAL) + line(-95.500, VAL, -95.500, MAIN - 0.0010)[1:] + line(-95.500, MAIN - 0.0010, -95.500, MAIN)[1:], {"highway": "residential", "name": "Steep St"})
way(line(-95.502, MAIN - 0.0010, -95.498, MAIN - 0.0010), {"highway": "tertiary", "name": "Ridge Ln"})
way(line(-95.4964, VAL, -95.4964, MAIN), {"highway": "residential", "name": "Middle St"})
way(line(-95.480, VAL, -95.480, MAIN), {"highway": "residential", "name": "Knob Rd"})
w.close()
print("2) a test town on a ridge: Steep St (two stop signs on the climb), Middle St (one), Knob Rd (comes down to Main Rd)")

# 3) the map build: the graph to "restrictions", the terrain for the squares it covers, then the heights added
spec = importlib.util.spec_from_file_location("build_routing", ROOT / "maps/build-routing.py")
BR = importlib.util.module_from_spec(spec); spec.loader.exec_module(BR); BR.log = lambda *a: None
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(srv_root)))
threading.Thread(target=srv.serve_forever, daemon=True).start()
BR.SKADI = f"http://127.0.0.1:{srv.server_address[1]}/skadi/"
assert BR.skadi_name(30, -96) == "N30W096" and BR.skadi_name(-1, 5) == "S01E005"
work, out = T / "work", T / "out"; work.mkdir(); out.mkdir()
BR.subprocess = type("SP", (), {"run": staticmethod(lambda *a, **k: subprocess.run(*a, **{**k, "capture_output": True}))})
tar = BR.build_routing([pbf], work, out, heights=True)
assert (work / "valhalla_tiles.stage").read_text() == "done-heights" and BR.routing_already_built([pbf], work, out, heights=True)
assert BR.height_cells(work / "valhalla_tiles") == {(30, -96)}, "only the squares with roads"
assert (work / "heights/N30/N30W096.hgt.gz").exists()
got, missing, failed = BR.download_heights({(30, -96), (40, -40)}, work / "heights")
assert (got, missing, failed) == (0, ["N40W040"], []), "kept, and an all-sea square is remembered"
assert "N40W040" in (work / "heights/missing.txt").read_text()
# a build without heights isn't reused when heights are wanted
(work / "valhalla_tiles.stage").write_text("done"); assert not BR.routing_already_built([pbf], work, out, heights=True)
assert BR.routing_already_built([pbf], work, out, heights=False); (work / "valhalla_tiles.stage").write_text("done-heights")
# the same town without heights: an older map
flat_tiles = T / "flat"; flat_tiles.mkdir()
cfg = json.loads(json.dumps(get_config(tile_extract="", tile_dir=str(flat_tiles), verbose=False)))
cfg["mjolnir"]["timezone"] = ""; cfg["mjolnir"]["admin"] = ""; cfg["additional_data"]["elevation"] = ""
(T / "f.json").write_text(json.dumps(cfg))
subprocess.run([str(Path(valhalla.__file__).parent / "bin" / "valhalla_build_tiles"), "-c", str(T / "f.json"), str(pbf)], check=True, capture_output=True)
V.pack(flat_tiles, T / "flat.tar")
print("3) map build: the graph, then terrain only for the squares with roads (sea remembered), then the heights; reused only if it has them")

actor = Actor(get_config(tile_extract=str(tar), tile_dir="", verbose=False))
flat = Actor(get_config(tile_extract=str(T / "flat.tar"), tile_dir="", verbose=False))
req = {"locations": [{"lon": -95.500, "lat": VAL - 0.003}, {"lon": -95.472, "lat": MAIN}], "costing": "auto"}
names = lambda t: [n for m in t["legs"][0]["maneuvers"] for n in (m.get("street_names") or [])]
fast = json.loads(actor.route(json.dumps(req)))["trip"]; c = S.measure(actor, fast)
assert "Steep St" in names(fast) and c["heights"]
g = sorted(round(p["grade"]) for p in c["points"] if p["kind"] == "stop")
assert g == [10, 13], ("two stop signs on the climb", g)
cf = S.measure(flat, json.loads(flat.route(json.dumps(req)))["trip"])
assert not cf["heights"] and all(p["grade"] is None for p in cf["points"]) and S.hill_seconds(cf["points"], B) == 0
print(f"4) the slope you wait on at each stop: {g} % on Steep St; a map without heights counts no hills")

# 5) the strengths: today (no hills) and Light keep Steep St; Balanced takes Middle St (one hill start instead
#    of two); Strong goes round by Knob Rd (no hill start: it comes down to Main Rd)
picks = {}
for p in ("off", "light", "balanced", "strong"):
    t, info = S.plan(actor, req, hills=S.preset(p))
    picks[p] = next(s for s in ("Middle St", "Knob Rd", "Steep St") if s in names(t))
    if p == "balanced": bal = info
assert picks == {"off": "Steep St", "light": "Steep St", "balanced": "Middle St", "strong": "Knob Rd"}, picks
assert bal["uphill"] == 1 and bal["fastest"]["uphill"] == 2 and bal["downhill"] == 0, bal
t, info = S.plan(flat, req, hills=B); assert "Steep St" in names(t) and info["uphill"] is None
print("5) Light keeps the climb, Balanced takes the gentler street (1 hill start, not 2), Strong comes down to Main Rd")

# 6) when Valhalla's own alternatives miss the way round, it's asked again with the hill starts left out
class NoAlts:
    def __init__(self, a): self.a = a; self.asked = []
    def route(self, q):
        d = json.loads(q); self.asked.append(d); r = json.loads(self.a.route(q))
        if not d.get("exclude_locations"): r.pop("alternates", None)
        return json.dumps(r)
    def trace_attributes(self, q): return self.a.trace_attributes(q)
na = NoAlts(actor)
t, info = S.plan(na, req, hills=B)
assert "Middle St" in names(t) and any(d.get("exclude_locations") for d in na.asked), [list(d) for d in na.asked]
excl = [d["exclude_locations"] for d in na.asked if d.get("exclude_locations")][0]
assert all(abs(x["lon"] + 95.500) < 1e-4 and x["lat"] < MAIN for x in excl), "on Steep St, just before the stops"
na = NoAlts(actor); S.plan(na, req, quick=True, hills=B)
assert sum(1 for d in na.asked if d.get("exclude_locations")) <= 1 and all(d["alternates"] == 0 for d in na.asked if d.get("exclude_locations"))
na = NoAlts(actor); S.plan(na, req, hills=None); assert not any(d.get("exclude_locations") for d in na.asked), "hills off: not asked"
print("6) not among the alternatives: asked again around the hill starts (once, quickly, on a reroute)")

# 7) through the bridge: Balanced unless the saved setting says otherwise; the screen gets the hill starts
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
data = T / "data"; (data / "routing").mkdir(parents=True); os.link(tar, data / "routing" / "valhalla_tiles.tar")
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\n")
for d in ("user", "usage", "run"): (T / d).mkdir()
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(data), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=60).read())
try:
    for _ in range(80):
        try: call("/api/settings"); break
        except OSError: time.sleep(0.25)
    assert call("/api/settings")["hillStops"] == "balanced"
    body = {"from": [-95.500, VAL - 0.003], "to": [-95.472, MAIN], "style": "manual", "traffic": False}
    st = lambda r: [n for m in r["maneuvers"] for n in m["streets"]]
    r = call("/api/route", body); assert "Middle St" in st(r) and r["styleInfo"]["uphill"] == 1 and r["styleInfo"]["fastest"]["uphill"] == 2, r["styleInfo"]
    o = call("/api/route/options", {k: v for k, v in body.items() if k != "style"})
    m = next(x for x in o["options"] if "manual" in x["labels"]); assert "Middle St" in st(m)
    call("/api/settings", {"hillStops": "off"}); assert "Steep St" in st(call("/api/route", body))
    call("/api/settings", {"hillStops": "strong"}); assert "Knob Rd" in st(call("/api/route", body))
    assert "Steep St" in st(call("/api/route", {**body, "style": "fastest"})), "Fastest is left alone"
finally:
    b.terminate(); b.wait(5); srv.shutdown()
print("7) bridge: Balanced by default (setting hillStops / HILL_STOPS), the screen gets the hill starts; Fastest is unchanged")

# 8) after Go: "Less stops: 1 fewer hill starts, 1 min longer"
nav = (ROOT / "apps/nav/nav.js").read_text()
assert "t('nav.hills_saved', { n: hills, min })" in nav and "t('nav.hills_fewer', { n: hills })" in nav
i18n = json.loads((ROOT / "apps/common/i18n.json").read_text())
for lang, d in i18n.items():
    if lang == "_comment": continue
    assert "{n}" in d["nav.hills_saved"] and "{min}" in d["nav.hills_saved"] and "{n}" in d["nav.hills_fewer"], lang
print("8) after Go, the hill starts avoided are said, in every language")
print("hill stops: all tests passed")
