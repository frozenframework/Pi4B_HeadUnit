"""Name search near you: the closest store that matches, within Settings > Maps > Search radius (5 to 50
miles, 20 unless changed), starting at 5 miles and widening until it finds one; nothing within it: the
closest farther away. "heb" finds the H-E-B (stored as h e b). With and without the side index."""
import json, math, os, socket, sqlite3, subprocess, sys, tempfile, time, urllib.parse, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_search as S, hu_addr
T = Path(tempfile.mkdtemp())
CONROE = (-95.4560, 30.3119)
def at(north_mi, east_mi=0.0, c=CONROE):
    return c[0] + east_mi / (69.05 * math.cos(math.radians(c[1]))), c[1] + north_mi / 69.05

db = T / "data/search/search.sqlite"; db.parent.mkdir(parents=True)
con = sqlite3.connect(db)
con.execute("CREATE VIRTUAL TABLE places USING fts5(name, kind UNINDEXED, detail, lon UNINDEXED, lat UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
con.executescript(hu_addr.SCHEMA)
P = [("Hebert's Specialty Meats", "butcher", "", *at(1.0)),          # closer, but only part of a word
     ("H-E-B", "supermarket", "1300 N Frazier St Conroe", *at(3.0)),
     ("H-E-B Pharmacy", "pharmacy", "", *at(3.0, 0.05)),
     ("H-E-B Plus", "supermarket", "", *at(0, 60)),
     ("Walmart Supercenter", "supermarket", "", *at(-12.0)),
     ("Walmart Supercenter", "supermarket", "", *at(0, 40)),
     ("Starbucks", "cafe", "", *at(26.0)),
     ("Conroe", "place:city", "", *CONROE)]
for i in range(3000): P.append((f"Stone Street {i}", "street", "", *at(200 + i * 0.01, 300)))   # lots of far-away matches first
con.executemany("INSERT INTO places VALUES (?,?,?,?,?)", P); con.commit()

# 1) the pieces
assert S.fts_query(["heb"]) == '("heb"* OR "h e b")' and S.fts_query(["walmart"]) == '"walmart"*' and S.fts_query(["7"]) == '"7"*'
c0 = sqlite3.connect(db)
for words in (["heb", "pharmacy"], ["140", "n", "main", "st", "conroe"], ["a", "w"]):
    c0.execute("SELECT count(*) FROM places WHERE places MATCH ?", (S.fts_query(words),)).fetchone()   # valid FTS5 for any mix
assert c0.execute("SELECT name FROM places WHERE places MATCH ?", (S.fts_query(["heb", "pharmacy"]),)).fetchall() == [("H-E-B Pharmacy",)]
assert S.words("H-E-B Pharmacy") == ["heb", "pharmacy"] and S.words("A&W") == ["aw"] and S.tier("H-E-B", ["heb"]) == 0
assert S.tier("Hebert's Specialty Meats", ["heb"]) == 1 and S.tier("Kroger", ["heb"]) == 2
assert S.radius_setting("30") == 30 and S.radius_setting(33) == 20 and S.radius_setting(None) == 20
print("1) 'heb' also looks for h e b; H-E-B is a whole-name match, Hebert's only a word beginning")

def search(q, mi, geo=None):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    terms = q.split()
    r = S.near_places(c, S.fts_query(terms), terms, CONROE, mi, geo=geo)
    return r and ([x[0] for x in r[0]], r[1], r[2])

for geo in (None, "side index"):
    g = None
    if geo:
        S.build_geo(db, T / "geo.sqlite"); g = S.geo_ready(T / "geo.sqlite", db); assert g is not None
    names, within, far = search("heb", 20, g)
    assert names[0] == "H-E-B" and within == 5 and not far and "H-E-B Plus" not in names, (names, within)
    assert names.index("Hebert's Specialty Meats") > names.index("H-E-B Pharmacy"), "the store before the closer partial match"
    names, within, far = search("walmart", 20, g)
    assert names == ["Walmart Supercenter"] and within == 15 and not far, (names, within)     # 12 mi: the 15-mile step
    assert search("walmart", 10, g) == ([], 10, True), "10 mi: nothing within"
    assert search("starbucks", 30, g)[1] == 30 and search("starbucks", 25, g)[2] is True
print("2) closest match within the radius, widening 5 -> 10 -> 15 ...; the store before a closer partial word; nothing within: said so (with and without the side index)")

S.TIME_LIMIT = -1.0                              # (out of time at the first check)
assert search("stone", 20) is None, "too slow: the plain search instead"
S.TIME_LIMIT = 1.2
print("3) a search that takes too long falls back to the plain search")

# 4) through the bridge: the radius setting, the widening and the far ones; the side index made in the background
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nDIAG_AUTO=0\nROUTING_WARM_DELAY=9999\nSEARCH_GEO_DELAY=0\n")
for x in ("user", "usage", "run"): (T / x).mkdir()
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(T / "data"), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=20).read())
near = f"{CONROE[0]},{CONROE[1]}"
q = lambda text: call(f"/api/search?q={urllib.parse.quote(text)}&near={near}")
try:
    for _ in range(80):
        try: st = call("/api/settings"); break
        except OSError: time.sleep(0.25)
    assert st["searchRadius"] == 20
    r = q("heb"); assert r[0]["name"] == "H-E-B" and r[0]["within"] == 5, r[:2]
    r = q("walmart"); assert r[0]["within"] == 15 and len(r) == 1, r
    call("/api/settings", {"searchRadius": 10})
    r = q("walmart"); assert r[0]["beyond"] == 10 and r[0]["name"] == "Walmart Supercenter" and abs(r[0]["lat"] - at(-12)[1]) < 1e-6, r
    call("/api/settings", {"searchRadius": 50})
    r = q("walmart"); assert r[0]["within"] == 15
    for _ in range(80):
        if (T / "user/search-geo.sqlite").exists(): break
        time.sleep(0.25)
    assert S.geo_ready(T / "user/search-geo.sqlite", db) is not None, (T / "b.log").read_text()[-800:]
    r = q("heb"); assert r[0]["name"] == "H-E-B" and r[0]["within"] == 5
finally:
    b.terminate(); b.wait(5)
print("4) bridge: the radius setting (beyond it: the closest farther away, marked), the side index made in the background and used")

nav = (ROOT / "apps/nav/nav.js").read_text(); theme = (ROOT / "apps/theme/theme.js").read_text()
assert "nav.search_beyond" in nav and "nav.search_within" in nav and "const RADII = [5, 10, 15, 20, 25, 30, 40, 50]" in theme
assert 'id="searchRadius"' in (ROOT / "apps/theme/index.html").read_text()
print("5) the map says how far it looked; Settings > Maps > Search radius 5 / 10 / 15 / 20 / 25 / 30 / 40 / 50 mi")
print("search radius: all tests passed")
