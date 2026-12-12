"""Scenic routes: curves, what's beside the road (USGS land cover), a drive not an errand, and hills - the
prettier way there, at most 50 % longer. The real Valhalla on a test town with three ways east: the freeway,
Lake Rd (along a lake, through woods, gently curving) and Ridge Rd (twisty, over a ridge, past fields).
Balanced takes Lake Rd; the Miata's driver's-roads weights take Ridge Rd."""
import functools, gzip, http.server, importlib.util, json, math, os, socket, struct, subprocess, sys, tempfile, threading, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_landcover as L, hu_route_scenic as SC
try:
    import numpy as np, osmium, valhalla, tifffile, hu_valhalla_tar as V
    from valhalla import get_config, Actor
except ImportError:
    print("scenic: skipped (needs numpy, osmium, valhalla, tifffile + imagecodecs)"); sys.exit(0)
T = Path(tempfile.mkdtemp())

# 1) curves, Curvature-style: a straight road none, a hairpin road lots; turns onto other roads don't count
line = [(-95.5 + i * 0.001, 30.3) for i in range(30)]
d, w = SC.curve_profile(line, []); assert sum(w) == 0
wig = [(-95.5 + i * 0.0002, 30.3 + 0.0004 * math.sin(i / 3.0)) for i in range(200)]
d, w = SC.curve_profile(wig, []); assert sum(w) > 500, sum(w)
corner = [(-95.5, 30.3 + i * 0.0005) for i in range(20)] + [(-95.5 + i * 0.0005, 30.3095) for i in range(1, 20)]
d, w = SC.curve_profile(corner, []); assert sum(w) > 0
d2, w2 = SC.curve_profile(corner, [19 * 0.0005 * 111195.0]); assert sum(w2) == 0, "a turn onto another road isn't a curve"
assert SC.weights("driver")["curves"] > SC.weights("balanced")["curves"] and SC.weights(None) == SC.weights("balanced")
print("1) curves: straight 0, a wiggly road lots, a corner where you turn onto another road nothing")

# 2) the land-cover file: a test NLCD GeoTIFF (Albers, 30 m, tiled) -> landcover.bin, read back
spec = importlib.util.spec_from_file_location("build_landcover", ROOT / "maps/build-landcover.py")
BL = importlib.util.module_from_spec(spec); spec.loader.exec_module(BL); BL.log = lambda *a: None
A = L.Albers()
LAKE_RD, VAL, RIDGE = 30.2880, 30.3000, 30.3150
def box(w, s, e, n):
    xs, ys = zip(*[A.forward(x, y) for x in (w, e) for y in (s, n)]); return min(xs), min(ys), max(xs), max(ys)
gx0, gy0, gx1, gy1 = box(-95.62, 30.24, -95.38, 30.37)
gx0, gy1 = math.floor(gx0 / 30) * 30, math.ceil(gy1 / 30) * 30
Wd, Hd = int((gx1 - gx0) // 30) + 1, int((gy1 - gy0) // 30) + 1
X = gx0 + 15 + 30 * np.arange(Wd)[None, :]; Y = gy1 - 15 - 30 * np.arange(Hd)[:, None]
img = np.full((Hd, Wd), 82, np.uint8)                       # fields everywhere
def paint(code, w, s, e, n):
    x0, y0, x1, y1 = box(w, s, e, n); img[(X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)] = code
paint(42, -95.550, LAKE_RD - 0.004, -95.450, VAL - 0.0006)         # pine woods around Lake Rd
paint(11, -95.548, LAKE_RD - 0.0045, -95.452, LAKE_RD - 0.0016)      # the lake just south of it
paint(22, -95.56, RIDGE - 0.004, -95.44, RIDGE + 0.004)              # houses along the ridge
paint(22, -95.56, VAL - 0.002, -95.54, VAL + 0.002)                  # a little town at the start
keys = [1, 1, 0, 3, 1024, 0, 1, 1, 1025, 0, 1, 1, 3072, 0, 1, 5070]
tif = T / "nlcd.tif"
tifffile.imwrite(tif, img, tile=(256, 256), compression="deflate",
                 extratags=[(33550, 12, 3, (30.0, 30.0, 0.0)), (33922, 12, 6, (0, 0, 0, float(gx0), float(gy1), 0)), (34735, 3, len(keys), keys)])
lcf = BL.build(BL.find_tif(T), T / "out" / "landcover.bin", [-95.60, 30.25, -95.40, 30.36], 60, T / "work")
lc = L.LandCover(lcf)
assert lc.res == 60 and lc.class_at(-95.50, LAKE_RD - 0.0025) == L.WATER and lc.class_at(-95.50, LAKE_RD + 0.002) == L.FOREST
assert lc.class_at(-95.50, VAL + 0.006) == L.FARM and lc.class_at(-95.50, RIDGE) == L.DEV_LOW and lc.class_at(-95.555, VAL) == L.DEV_LOW and lc.class_at(-80, 30) == L.NODATA
assert L.WATER in lc.window(-95.50, LAKE_RD, 2) and L.WATER not in lc.window(-95.50, LAKE_RD + 0.005, 2)
assert lc.h["source"] == "nlcd.tif"
assert not (T / "work" / "landcover.grid").exists(), "the work file is cleaned up"
assert L.open_landcover(T / "nope.bin") is None
# the map build makes it from whatever is in hu-maps-work/landcover/, once; again for another region
import argparse
BRm = importlib.util.module_from_spec(importlib.util.spec_from_file_location("br0", ROOT / "maps/build-routing.py"))
BRm.__spec__.loader.exec_module(BRm); BRm.log = lambda *a: None
(T / "mw" / "landcover").mkdir(parents=True); os.link(tif, T / "mw" / "landcover" / "nlcd.tif"); (T / "mo").mkdir()
ns = argparse.Namespace(landcover=None, no_landcover=False)
reg = {"bbox": [-95.60, 30.25, -95.40, 30.36]}
assert BRm.landcover_step(ns, reg, T / "mw", T / "mo") == "landcover.bin"; m1 = (T / "mo" / "landcover.bin").stat().st_mtime_ns
time.sleep(0.05); BRm.landcover_step(ns, reg, T / "mw", T / "mo"); assert (T / "mo" / "landcover.bin").stat().st_mtime_ns == m1, "made once"
BRm.landcover_step(ns, {"bbox": [-95.58, 30.26, -95.42, 30.35]}, T / "mw", T / "mo"); assert (T / "mo" / "landcover.bin").stat().st_mtime_ns != m1
assert BRm.landcover_step(argparse.Namespace(landcover=None, no_landcover=False), reg, T / "nothing", T / "mo2") is None
print(f"2) land cover: NLCD GeoTIFF -> landcover.bin ({lcf.stat().st_size} bytes, {lc.res} m squares); water, woods, fields, town read back")

# 3) the test town (heights from a stand-in terrain download, as maps/build-routing.py builds the real map)
def H_(lon, lat): return 100 + 70 * np.exp(-((lat - RIDGE) * 111195 / 500) ** 2)       # a ridge along Ridge Rd
srv_root = T / "skadi"; (srv_root / "skadi" / "N30").mkdir(parents=True)
n = 3601; la = 31 - np.arange(n) / (n - 1); lo = -96 + np.arange(n) / (n - 1); LO, LA = np.meshgrid(lo, la)
(srv_root / "skadi" / "N30" / "N30W096.hgt.gz").write_bytes(gzip.compress(H_(LO, LA).round().astype(">i2").tobytes(), 1))
pbf = T / "town.osm.pbf"; w = osmium.SimpleWriter(str(pbf)); N = osmium.osm.mutable.Node; W = osmium.osm.mutable.Way
ids = iter(range(1, 99999)); wids = iter(range(1, 9999)); NODES = {}
def node(x, y):
    k = (round(x, 6), round(y, 6))
    if k not in NODES: i = next(ids); w.add_node(N(id=i, location=(x, y))); NODES[k] = i
    return NODES[k]
def poly(pts): return [node(x, y) for x, y in pts]
def way(ns, tags): w.add_way(W(id=next(wids), nodes=ns, tags=tags))
S0, E0 = (-95.56, VAL), (-95.44, VAL)
way(poly([(S0[0] + (E0[0] - S0[0]) * k / 60, VAL) for k in range(61)]), {"highway": "motorway", "oneway": "no", "name": "Freeway", "maxspeed": "55 mph"})
# Lake Rd: down to the lake, east along it with gentle bends, back up
lake = [(-95.546, VAL - (VAL - LAKE_RD) * k / 4) for k in range(1, 4)] + [(-95.546 + 0.0003 * k, LAKE_RD + 0.0008 * math.sin(k * 0.3016)) for k in range(307)] + \
       [(-95.454, LAKE_RD + (VAL - LAKE_RD) * k / 4) for k in range(1, 4)]
way(poly([(-95.546, VAL)] + lake + [(-95.454, VAL)]), {"highway": "tertiary", "name": "Lake Rd", "maxspeed": "55 mph"})
# Ridge Rd: up the ridge, a twisty run along it, back down
ridge = [(-95.55, VAL + (RIDGE - VAL) * k / 8) for k in range(1, 8)] + [(-95.55 + 0.0002 * k, RIDGE + 0.0004 * math.sin(k * 0.402)) for k in range(501)] + \
        [(-95.45, RIDGE + (VAL - RIDGE) * k / 8) for k in range(1, 8)]
way(poly([(-95.55, VAL)] + ridge + [(-95.45, VAL)]), {"highway": "tertiary", "name": "Ridge Rd", "maxspeed": "55 mph"})
w.close()
spec = importlib.util.spec_from_file_location("build_routing", ROOT / "maps/build-routing.py")
BR = importlib.util.module_from_spec(spec); spec.loader.exec_module(BR); BR.log = lambda *a: None
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(srv_root)))
threading.Thread(target=srv.serve_forever, daemon=True).start()
BR.SKADI = f"http://127.0.0.1:{srv.server_address[1]}/skadi/"
BR.subprocess = type("SP", (), {"run": staticmethod(lambda *a, **k: subprocess.run(*a, **{**k, "capture_output": True}))})
work, out = T / "rw", T / "rout"; work.mkdir(); out.mkdir()
tar = BR.build_routing([pbf], work, out, heights=True)
actor = Actor(get_config(tile_extract=str(tar), tile_dir="", verbose=False))
req = {"locations": [{"lon": S0[0], "lat": S0[1]}, {"lon": E0[0], "lat": E0[1]}], "costing": "auto"}
names = lambda t: {n for m in t["legs"][0]["maneuvers"] for n in (m.get("street_names") or [])}
cands = SC.candidates(actor, req, lc=lc)
by = {}
for t, m, src in cands:
    k = next((s for s in ("Lake Rd", "Ridge Rd") if s in names(t)), "Freeway")
    by.setdefault(k, (t, m))
assert set(by) == {"Freeway", "Lake Rd", "Ridge Rd"}, [names(c[0]) for c in cands]
P = {k: v[1]["parts"] for k, v in by.items()}
assert P["Freeway"]["road"] < 0.1 and P["Freeway"]["curves"] < 0.05, P["Freeway"]
assert P["Lake Rd"]["nature"] > P["Ridge Rd"]["nature"] + 0.2, (P["Lake Rd"], P["Ridge Rd"])
assert P["Ridge Rd"]["curves"] > P["Lake Rd"]["curves"] and P["Ridge Rd"]["hills"] > P["Lake Rd"]["hills"] + 0.2, (P["Ridge Rd"], P["Lake Rd"])
assert by["Freeway"][0] is cands[0][0], "the fastest first"
print("3) the three ways scored: " + "; ".join(f"{k}: " + ", ".join(f"{a} {round(100 * b)}" for a, b in sorted(v.items())) for k, v in P.items()))

# 4) Balanced takes Lake Rd, the Miata's driver's roads Ridge Rd; never more than 50 % longer
def pick(style, **kw):
    t, i = SC.plan(actor, req, style=style, lc=lc, **kw); return next((s for s in ("Lake Rd", "Ridge Rd") if s in names(t)), "Freeway"), t, i
p_bal, t_bal, i_bal = pick("balanced"); p_drv, t_drv, i_drv = pick("driver")
assert (p_bal, p_drv) == ("Lake Rd", "Ridge Rd"), (p_bal, p_drv, i_bal, i_drv)
assert i_bal["score"] > i_bal["fastest"]["score"] and i_bal["scenic_m"] > i_bal["fastest"]["scenic_m"] and i_bal["fastest"]["time"] < t_bal["summary"]["time"]
SC.MAX_EXTRA = 0.01; p, _, _ = pick("balanced"); SC.MAX_EXTRA = 0.5
assert p == "Freeway", "nothing within the limit: the fastest"
_, _, q = pick("balanced", quick=True); assert q["fastest"] is None
print(f"4) Balanced takes Lake Rd (score {i_bal['score']} vs the freeway's {i_bal['fastest']['score']}), driver's roads Ridge Rd "
      f"({i_drv['score']}); a way more than 50 % longer isn't taken")

# 5) without land cover or heights, the rest counts; a road off Valhalla's own alternatives is found by the fan
m0 = SC.measure(actor, by["Lake Rd"][0], None); assert "nature" not in m0["parts"] and not m0["landcover"]
s0, _ = SC.score(m0, SC.weights("balanced")); assert 0 < s0 <= 1
class NoAlts:
    def __init__(self, a): self.a = a; self.asked = []
    def route(self, q):
        d = json.loads(q); self.asked.append(d); r = json.loads(self.a.route(q)); r.pop("alternates", None)
        if (d.get("costing_options") or {}).get("auto", {}).get("shortest") or "use_highways" in (d.get("costing_options") or {}).get("auto", {}) and len(d["locations"]) == 2:
            r = json.loads(self.a.route(json.dumps({k: v for k, v in d.items() if k != "costing_options"})))   # (pretend: just the freeway)
        return json.dumps(r)
    def trace_attributes(self, q): return self.a.trace_attributes(q)
na = NoAlts(actor); t, i = SC.plan(na, req, style="balanced", lc=lc)
assert "Lake Rd" in names(t) and any(len(d["locations"]) == 3 and d["locations"][1]["type"] == "through" for d in na.asked)
print("5) no land cover: scored on the rest; a scenic road the routing doesn't offer is found through points to the side")

# 6) through the bridge: style "scenic" (Go sheet), the vehicle's weights (SCENIC_STYLE), route choices
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
data = T / "data"; (data / "routing").mkdir(parents=True); (data / "maps").mkdir(); os.link(tar, data / "routing" / "valhalla_tiles.tar")
os.link(lcf, data / "maps" / "landcover.bin")
def bridge(extra=""):
    (T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\n{extra}")
    for d in ("user", "usage", "run"): (T / d).mkdir(exist_ok=True)
    (T / "user" / "settings.json").unlink(missing_ok=True)
    env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(data), "APP_DIR": str(ROOT / "apps"),
           "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
    b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "a"), stderr=subprocess.STDOUT)
    for _ in range(80):
        try: call("/api/settings"); return b
        except OSError: time.sleep(0.25)
    return b
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=120).read())
st = lambda r: {n for m in r["maneuvers"] for n in m["streets"]}
body = {"from": list(S0), "to": list(E0)}
b = bridge()
try:
    r = call("/api/route", {**body, "style": "scenic"})
    assert r["style"] == "scenic" and "Lake Rd" in st(r) and r["styleInfo"]["score"] > r["styleInfo"]["fastest"]["score"], r.get("styleInfo")
    assert call("/api/route", body)["style"] == "fastest"
    call("/api/settings", {"routeStyle": "scenic"}); o = call("/api/route/options", body)
    sc = next(x for x in o["options"] if "scenic" in x["labels"]); assert "Lake Rd" in st(sc) and o["options"][o["pick"]] is not None
    assert o["options"][o["pick"]]["labels"] == sc["labels"] and sc["style"] == "scenic" and sc["styleInfo"]["scenic_m"] > 0
    assert call("/api/status")["maps"]["landcover"] is True
finally:
    b.terminate(); b.wait(5)
b = bridge("SCENIC_STYLE=driver\n")
try:
    r = call("/api/route", {**body, "style": "scenic"}); assert "Ridge Rd" in st(r) and r["styleInfo"]["weights"] == "driver", r["styleInfo"]
finally:
    b.terminate(); b.wait(5); srv.shutdown()
print("6) bridge: Scenic from the Go sheet or the saved style, in the route choices; the Miata's SCENIC_STYLE=driver takes the twisty road")

# 7) the screen: Fastest -> Less stops -> Scenic on the Go sheet, the note after Go, every language
nav = (ROOT / "apps/nav/nav.js").read_text()
assert "const STYLES = ['fastest', 'manual', 'scenic']" in nav and "nav.scenic_note" in nav and "scenic: 'nav.opt_scenic'" in nav
i18n = json.loads((ROOT / "apps/common/i18n.json").read_text())
for lang, dd in i18n.items():
    if lang == "_comment": continue
    assert dd["nav.style_scenic"] and dd["nav.opt_scenic"] and "{dist}" in dd["nav.scenic_note"] and "{min}" in dd["nav.scenic_note"], lang
imp = (ROOT / "bin/hu-import-maps.sh").read_text(); push = (ROOT / "tools/push-maps.py").read_text()
assert "copy landcover.bin maps" in imp and '"landcover.bin"' in push and '"landcover"' in push
print("7) Go sheet Fastest / Less stops / Scenic, the note after Go, in every language; land cover sent and imported with the maps")
print("scenic: all tests passed")
