#!/usr/bin/env python3
"""
Build the offline ROUTING + SEARCH data for the head unit on a computer (Mac, Windows or Linux).
The Pi downloads the map *picture* data (basemap) itself; this script makes the heavier parts:

  valhalla_tiles.tar   turn-by-turn routing graph (Valhalla)
  search.sqlite        offline search: places, POIs, streets (and optionally addresses), and every
                       gas station (fuel table: the map's gas icons, Places > Gas)

Output goes into a folder named HEADUNIT_MAPS. Copy that folder onto any USB stick and plug it
into the head unit: it imports itself. Or copy it over the network with scp (see README).

Setup once:   python3 -m venv hu-maps && source hu-maps/bin/activate   (Windows: hu-maps\\Scripts\\activate)
              pip install pyvalhalla==3.9.1 osmium
Run:          python3 build-routing.py --region texas-plus
              python3 build-routing.py --region us                    (needs ~16 GB RAM, a few hours)
  Scenic routes also use the USGS land-cover map (water, woods, fields, towns): download it once from
  https://www.mrlc.gov/data (Annual NLCD -> Land Cover, CONUS) into hu-maps-work/landcover/ - see build-landcover.py.
  Terrain heights are built into the routing (Less stops avoids stopping on a climb): about 10 GB of
  terrain for the whole US is downloaded once (kept in hu-maps-work/heights); --no-heights skips that.
  Street addresses ("1234 N Main St, Conroe") are included; --no-addresses leaves them out (smaller).
  OpenStreetMap lacks many country-road house numbers: --texas-county Montgomery (repeatable) or
  --all-texas-addresses adds the Texas 911 address points too (or add them later: add-addresses.py).
"""
import argparse, hashlib, importlib.util, json, math, os, shutil, sqlite3, subprocess, sys, tarfile, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REGIONS = json.loads((HERE / "regions.json").read_text())
GEOFABRIK = "https://download.geofabrik.de/"

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)

def download(url, dest, tries=30):
    """Resumable download with a progress line, then MD5 check against Geofabrik's .md5 file.
    A dropped or broken connection (common on long downloads: resets, SSL "record layer failure",
    timeouts) is retried by itself, continuing from the last byte; running the script again later
    also continues. If Geofabrik publishes a newer file meanwhile (If-Range), it starts that one over."""
    dest = Path(dest)
    md5_url = url + ".md5"
    try:
        expected = urllib.request.urlopen(md5_url, timeout=60).read().decode().split()[0]
    except Exception:
        expected = None
    if dest.exists() and expected and md5(dest) == expected:
        log("up to date:", dest.name); return dest
    part = dest.with_suffix(dest.suffix + ".part")
    tag_file = part.with_suffix(part.suffix + ".etag")
    for attempt in range(1, tries + 1):
        have = part.stat().st_size if part.exists() else 0
        hdr = {}
        if have:
            hdr["Range"] = f"bytes={have}-"
            if tag_file.exists(): hdr["If-Range"] = tag_file.read_text().strip()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=120) as r:
                if have and r.status == 200:                       # file changed on the server (or no resume): start over
                    log(f"{dest.name} changed on the server; starting it over"); have = 0
                etag = r.headers.get("ETag") or r.headers.get("Last-Modified")
                if etag: tag_file.write_text(etag)
                total = have + int(r.headers.get("Content-Length", 0))
                got = have; last = 0
                with open(part, "ab" if have else "wb") as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk: break
                        f.write(chunk); got += len(chunk)
                        if time.time() - last > 2:
                            print(f"\r  {dest.name}: {got/2**20:,.0f} / {total/2**20:,.0f} MB", end="", flush=True); last = time.time()
            if total and got < total:
                raise IOError(f"connection closed at {got/2**20:,.0f} MB")
            break
        except urllib.error.HTTPError as e:
            if e.code == 416 and have:                           # already have all of it
                break
            if e.code < 500 and e.code != 429: raise
            err = f"HTTP {e.code}"
        except Exception as e:                                   # reset, SSL error, timeout, short read...
            err = f"{type(e).__name__}: {e}"
        got_now = part.stat().st_size if part.exists() else 0
        wait = min(60, 5 * attempt)
        print(); log(f"{dest.name}: connection dropped at {got_now/2**20:,.0f} MB ({err}); continuing in {wait} s (try {attempt} of {tries})")
        time.sleep(wait)
    else:
        sys.exit(f"{dest.name} kept failing. Run the same command again: it continues where it stopped.")
    print()
    if expected and md5(part) != expected:
        part.unlink(); tag_file.unlink(missing_ok=True)
        sys.exit(f"Checksum mismatch for {dest.name}; run again to re-download.")
    tag_file.unlink(missing_ok=True)
    part.replace(dest); return dest

def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""): h.update(b)
    return h.hexdigest()

def valhalla_bin(name):
    import valhalla
    exe = Path(valhalla.__file__).parent / "bin" / (name + (".exe" if os.name == "nt" else ""))
    if not exe.exists(): sys.exit(f"Can't find {exe}. Install with: pip install pyvalhalla==3.9.1")
    return str(exe)

def valhalla_env():
    """On Windows the Valhalla programs need the DLLs pyvalhalla ships in site-packages/pyvalhalla.libs on
    PATH (otherwise they exit at once with 3221225781 = 0xC0000135, 'DLL not found'); pyvalhalla's own
    launcher does the same."""
    if os.name != "nt": return None
    import valhalla
    libs = Path(valhalla.__file__).resolve().parent.parent / "pyvalhalla.libs"
    return {**os.environ, "PATH": str(libs) + os.pathsep + os.environ.get("PATH", "")}

SKADI = "https://elevation-tiles-prod.s3.amazonaws.com/skadi/"   # SRTM terrain heights, 1 degree squares (AWS open data)

def height_cells(tiles):
    """The 1 x 1 degree squares the road network touches: from the built tiles of levels 1 (1 degree) and
    2 (0.25 degree), so no terrain is downloaded for ocean or roadless land."""
    cells = set()
    for level, size in ((1, 1.0), (2, 0.25)):
        cols = int(360 / size)
        for f in (tiles / str(level)).rglob("*.gph"):
            tid = int("".join(f.relative_to(tiles / str(level)).with_suffix("").parts))
            lat, lon = -90 + (tid // cols) * size, -180 + (tid % cols) * size
            cells.add((math.floor(lat), math.floor(lon)))
    return cells

def skadi_name(lat, lon):
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'E' if lon >= 0 else 'W'}{abs(lon):03d}"

def download_heights(cells, folder, tries=5):
    """Terrain heights for these squares into folder/N30/N30W096.hgt.gz (Valhalla reads them gzipped).
    Squares already there are kept (running again continues); squares that are all sea don't exist
    on the server and are remembered in missing.txt. Returns (got, missing, failed)."""
    from concurrent.futures import ThreadPoolExecutor
    folder.mkdir(parents=True, exist_ok=True)
    gone_file = folder / "missing.txt"
    gone = set(gone_file.read_text().split()) if gone_file.exists() else set()
    todo = [(la, lo) for la, lo in sorted(cells) if skadi_name(la, lo) not in gone
            and not (folder / skadi_name(la, lo)[:3] / (skadi_name(la, lo) + ".hgt.gz")).exists()]
    log(f"terrain heights: {len(cells) - len(todo)} of {len(cells)} squares already here, downloading {len(todo)}")
    done = {"got": 0, "missing": [], "failed": []}
    def one(cell):
        name = skadi_name(*cell); dest = folder / name[:3] / (name + ".hgt.gz")
        dest.parent.mkdir(exist_ok=True); part = dest.with_suffix(".gz.part")
        for attempt in range(tries):
            try:
                with urllib.request.urlopen(f"{SKADI}{name[:3]}/{name}.hgt.gz", timeout=120) as r, open(part, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                part.replace(dest); done["got"] += 1; return
            except urllib.error.HTTPError as e:
                if e.code in (403, 404): done["missing"].append(name); return   # all sea: no file
            except Exception:
                pass
            time.sleep(2 * (attempt + 1))
        done["failed"].append(name)
    with ThreadPoolExecutor(8) as ex:
        for i, _ in enumerate(ex.map(one, todo), 1):
            if i % 50 == 0 or i == len(todo): log(f"terrain heights: {i}/{len(todo)}")
    if done["missing"]: gone_file.write_text("\n".join(sorted(gone | set(done["missing"]))))
    return done["got"], done["missing"], done["failed"]

def build_routing(pbfs, work, out, heights=True):
    """The Valhalla routing graph. With heights (the default), the ground's height along every road is
    built in (terrain from SRTM): Less stops then knows which stops are on a hill (bin/hu_route_style.py).
    Built in two halves, so a dropped terrain download doesn't cost the hours of the first: the graph
    up to Valhalla's "restrictions" stage, then the heights for the squares it covers, then the rest."""
    from valhalla import get_config
    tiles = work / "valhalla_tiles"; stage = work / "valhalla_tiles.stage"
    newest = max(Path(p).stat().st_mtime for p in pbfs)
    resume = heights and stage.exists() and stage.read_text().strip() == "restrictions" and tiles.exists() \
        and stage.stat().st_mtime > newest
    if not resume:
        if tiles.exists(): shutil.rmtree(tiles)
        tiles.mkdir(parents=True); stage.unlink(missing_ok=True)
    cfg = json.loads(json.dumps(get_config(tile_extract="", tile_dir=str(tiles), verbose=True)))   # (a copy: pyvalhalla shares it)
    cfg["additional_data"]["elevation"] = ""
    cfg["mjolnir"]["concurrency"] = os.cpu_count() or 4
    cfg["mjolnir"]["timezone"] = ""; cfg["mjolnir"]["admin"] = ""   # skip optional admin/timezone DBs
    cfg_path = work / "valhalla.json"; cfg_path.write_text(json.dumps(cfg, indent=1))
    run = lambda *args: subprocess.run([valhalla_bin("valhalla_build_tiles"), "-c", str(cfg_path), *args, *map(str, pbfs)],
                                       check=True, env=valhalla_env())
    if resume:
        log("routing graph: continuing the build that stopped before the terrain heights")
    else:
        log("building routing graph (this is the slow part)")
        if not heights:
            run()
        else:
            run("-e", "restrictions"); stage.write_text("restrictions")
    if heights:
        hfolder = work / "heights"
        got, missing, failed = download_heights(height_cells(tiles), hfolder)
        if failed:
            sys.exit(f"Couldn't download terrain heights for {len(failed)} squares (e.g. {failed[0]}): check the internet "
                     "connection and run the same command again - it continues where it stopped (the routing graph "
                     "isn't built again). Or add --no-heights to build without them (no hill check for Less stops).")
        log(f"terrain heights ready ({got} downloaded, {len(missing)} all-sea squares skipped): adding them to the roads")
        cfg["additional_data"]["elevation"] = str(hfolder.resolve()); cfg_path.write_text(json.dumps(cfg, indent=1))
        stage.write_text("elevating")                    # (stopped in here: the next run starts over - tiles half done)
        run("-s", "elevation", "-e", "cleanup"); stage.write_text("done-heights")
    else:
        stage.write_text("done")
    tar_path = out / "valhalla_tiles.tar"
    log("packing", tar_path.name, "(with index.bin, so the head unit's router starts in a second)")
    sys.path.insert(0, str(HERE.parent / "bin")); import hu_valhalla_tar
    n = hu_valhalla_tar.pack(tiles, tar_path)     # written as .part, renamed when complete
    log(f"packed {n:,} routing tiles")
    return tar_path

def routing_already_built(pbfs, work, out, heights=True):
    """The routing graph from a run that stopped later (e.g. in the search step) is reused instead of
    spending hours building it again: valhalla_tiles.tar is newer than the map data and holds every
    tile that was built - and has the terrain heights, when they're wanted."""
    tar_path, tiles = out / "valhalla_tiles.tar", work / "valhalla_tiles"
    if not tar_path.exists() or not tiles.exists(): return False
    if tar_path.stat().st_mtime < max(Path(p).stat().st_mtime for p in pbfs): return False
    stage = work / "valhalla_tiles.stage"
    done = stage.read_text().strip() if stage.exists() else "done"          # (older builds: no heights)
    if done not in ("done", "done-heights") or (heights and done != "done-heights"): return False
    try:
        with tarfile.open(tar_path) as t: n = sum(1 for m in t if m.isfile() and m.name.endswith(".gph"))
    except (tarfile.TarError, OSError):
        return False
    if n == 0 or n != sum(1 for _ in tiles.rglob("*.gph")): return False
    sys.path.insert(0, str(HERE.parent / "bin")); import hu_valhalla_tar
    if not hu_valhalla_tar.has_index(tar_path):   # packed by an older version: give it index.bin (fast start)
        log("adding index.bin to the routing data (fast start on the head unit)")
        hu_valhalla_tar.pack(tiles, tar_path)
    return True

BIG_PBF = 2 * 2**30      # above this much OpenStreetMap data, node positions go to a file on disk
KIND_KEYS = ("amenity", "shop", "tourism", "leisure", "aeroway", "railway", "office", "healthcare", "craft", "historic")
def build_search(pbfs, out, addresses, work=Path(".")):
    import osmium
    db_path = out / "search.sqlite"
    for f in (db_path, out / "search.sqlite-journal", out / "search.sqlite-wal", out / "search.sqlite-shm"):
        f.unlink(missing_ok=True)                    # incl. the leftovers of a run that stopped part way
    con = sqlite3.connect(db_path)
    con.execute("CREATE VIRTUAL TABLE places USING fts5(name, kind UNINDEXED, detail, lon UNINDEXED, lat UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
    # street addresses (house number lookups) in plain indexed tables: see bin/hu_addr.py
    sys.path.insert(0, str(HERE.parent / "bin"))
    import hu_addr
    con.executescript(hu_addr.SCHEMA)
    # gas stations, named or not (bin/hu_fuel.py): diesel 1 = sells it, -1 = doesn't, 0 = not mapped
    con.execute("CREATE TABLE fuel(lon REAL, lat REAL, name TEXT, brand TEXT, diesel INTEGER, detail TEXT)")
    # license-plate cameras (bin/hu_cameras.py: the "avoid Flock cameras" route option)
    con.execute("CREATE TABLE cameras(lon REAL, lat REAL, flock INTEGER)")
    import hu_cameras
    rows = []; addr_rows = []; street_rows = []; fuel_rows = []; cam_rows = []; seen_streets = set(); seen_pts = set()
    def flush():
        con.executemany("INSERT INTO places VALUES (?,?,?,?,?)", rows); rows.clear()
        con.executemany("INSERT INTO addr VALUES (?,?,?,?,?,?,?,?)", addr_rows); addr_rows.clear()
        con.executemany("INSERT INTO street_pts VALUES (?,?,?,?,?)", street_rows); street_rows.clear()
        con.executemany("INSERT INTO fuel VALUES (?,?,?,?,?,?)", fuel_rows); fuel_rows.clear()
        con.executemany("INSERT INTO cameras VALUES (?,?,?)", cam_rows); cam_rows.clear()
    class H(osmium.SimpleHandler):
        def place(self, tags, lon, lat, is_way):
            name = tags.get("name")
            city = tags.get("addr:city", "")
            if tags.get("surveillance:type") == "ALPR":
                cam_rows.append((lon, lat, 1 if hu_cameras.is_flock(tags) else 0))
            if tags.get("amenity") == "fuel":
                brand = tags.get("brand") or tags.get("operator") or ""
                dz = tags.get("fuel:diesel", "")
                diesel = 1 if dz in ("yes", "only") else -1 if dz == "no" else 0
                detail = " ".join(x for x in (tags.get("addr:housenumber", ""), tags.get("addr:street", ""), city) if x)
                fuel_rows.append((lon, lat, name or "", brand, diesel, detail))
                if not name and brand: name = brand              # "Shell" finds the unnamed Shell stations too
            if name:
                kind = tags.get("place") and "place:" + tags["place"]
                if not kind:
                    for k in KIND_KEYS:
                        if k in tags: kind = tags[k].replace("_", " "); break
                if kind:
                    rows.append((name, kind, " ".join(x for x in (tags.get("addr:housenumber", ""), tags.get("addr:street", ""), city) if x), lon, lat))
            if addresses and "addr:housenumber" in tags:
                a = hu_addr.addr_row(tags, lon, lat)
                if a: addr_rows.append(a)
            if len(rows) + len(addr_rows) > 50000: flush()
        def node(self, n):
            if n.tags and n.location.valid():
                self.place(n.tags, n.location.lon, n.location.lat, False)
        def way(self, w):
            t = w.tags
            try:
                nodes = w.nodes; mid = nodes[len(nodes) // 2]
                if not mid.location.valid(): return
                lon, lat = mid.location.lon, mid.location.lat
            except Exception:
                return
            if "highway" in t and "name" in t and t["highway"] not in ("footway", "path", "service", "cycleway", "steps"):
                key = (t["name"], round(lon, 2), round(lat, 2))       # one hit per street per ~1 km cell
                if key not in seen_streets:
                    seen_streets.add(key); rows.append((t["name"], "street", t.get("ref", ""), lon, lat))
                if addresses:                                         # points along the street, ~300 m apart
                    for i in range(0, len(nodes), max(1, len(nodes) // 4)):
                        nd = nodes[i]
                        if not nd.location.valid(): continue
                        pk = (t["name"], round(nd.location.lon * 300), round(nd.location.lat * 300))
                        if pk in seen_pts: continue
                        seen_pts.add(pk); street_rows.append(hu_addr.street_row(t["name"], "", nd.location.lon, nd.location.lat))
                    if len(street_rows) > 50000: flush()
            else:
                self.place(t, lon, lat, True)
    # Node positions: kept in memory for a state or two; for big regions (the whole US is ~10 GB of
    # OpenStreetMap data) in a file on disk instead, so it runs on a 16 GB computer.
    big = sum(Path(p).stat().st_size for p in pbfs) > BIG_PBF
    def remove(f):                                   # Windows may still hold the file for a moment: not fatal
        try: f.unlink(missing_ok=True)
        except OSError: log(f"(couldn't delete {f.name} yet; it's only a work file, delete hu-maps-work later)")
    for old in work.glob("node-locations*.idx"): remove(old)
    for i, p in enumerate(pbfs):
        idx_file = work / f"node-locations-{i}.idx"
        idx = f"sparse_file_array,{idx_file}" if big else "flex_mem"
        log("indexing", Path(p).name, "(node positions on disk)" if big else "")
        h = H(); h.apply_file(str(p), locations=True, idx=idx); del h
        flush(); con.commit()                        # what's indexed is saved before anything else can fail
        if big:
            import gc; gc.collect(); remove(idx_file)
    flush(); con.execute("INSERT INTO places(places) VALUES('optimize')"); con.commit()
    log("indexing street addresses")
    con.executescript(hu_addr.INDEXES)
    # ZIP code centres, so "..., 77301" searches that ZIP first
    con.execute("INSERT INTO areas SELECT 'zip', zip, avg(lon), avg(lat), count(*) FROM addr WHERE zip != '' GROUP BY zip")
    con.execute("INSERT OR REPLACE INTO meta VALUES ('format', '3')"); con.commit()
    n = con.execute("SELECT count(*) FROM places").fetchone()[0]
    na = con.execute("SELECT count(*) FROM addr").fetchone()[0]; con.execute("ANALYZE"); con.close()
    log(f"search index: {n:,} places and streets, {na:,} street addresses")
    return db_path

def check_packages(routing, search):
    """Stop at once (not after a multi-GB download) when a needed package is missing - usually because
    the script was started outside the map-building environment."""
    missing = []
    if search and importlib.util.find_spec("osmium") is None: missing.append("osmium")
    if routing and importlib.util.find_spec("valhalla") is None: missing.append("pyvalhalla==3.9.1")
    if missing:
        sys.exit("Missing Python packages: " + ", ".join(missing) + ". Run it inside the map-building environment:\n"
                 "    source hu-maps/bin/activate          (Windows: hu-maps\\Scripts\\activate)\n"
                 "    pip install " + " ".join(missing) + "\n"
                 "then run this again (anything already downloaded is kept).")

sys.path.insert(0, str(HERE.parent / "bin"))

def landcover_step(a, reg, work, out):
    """landcover.bin from the USGS land-cover GeoTIFF in hu-maps-work/landcover/ (or --landcover): made once,
    again only when that file is newer. No GeoTIFF: a note, and the maps work without (scenic routes then
    score curves, hills and the roads only)."""
    if a.no_landcover: return "landcover.bin" if (out / "landcover.bin").exists() else None
    spec = importlib.util.spec_from_file_location("build_landcover", HERE / "build-landcover.py")
    bl = importlib.util.module_from_spec(spec); spec.loader.exec_module(bl)
    where = Path(a.landcover) if a.landcover else work / "landcover"
    src = bl.find_tif(where) if where.exists() else None
    dest = out / "landcover.bin"
    if not src:
        if not dest.exists():
            log(f"no land cover yet: for scenic routes put the USGS land-cover GeoTIFF (https://www.mrlc.gov/data -> Annual NLCD, "
                f"Land Cover, CONUS) or its .zip in {where} and run this again (see maps/build-landcover.py)")
        return "landcover.bin" if dest.exists() else None
    same = False
    if dest.exists() and dest.stat().st_mtime > src.stat().st_mtime:
        try:
            import hu_landcover; old = hu_landcover.LandCover(dest); same = old.h.get("bbox") == reg["bbox"]; old.close()
        except Exception: same = False
    if same:
        log("land cover already made from", src.name); return "landcover.bin"
    if importlib.util.find_spec("tifffile") is None or importlib.util.find_spec("imagecodecs") is None:
        log("land cover: needs 'pip install tifffile imagecodecs numpy' in the map-building environment; skipped for now")
        return "landcover.bin" if dest.exists() else None
    bl.build(src, dest, reg["bbox"], 60, work)
    return "landcover.bin"

def tracks_step(a, pbfs, work, out):
    """tracks.json.gz: every road course and kart track in the map data, for track mode (maps/build-tracks.py).
    Made again when the map data is newer; several extracts: the first (the region's)."""
    if a.no_tracks: return "tracks.json.gz" if (out / "tracks.json.gz").exists() else None
    dest = out / "tracks.json.gz"
    if dest.exists() and dest.stat().st_mtime >= max(Path(p).stat().st_mtime for p in pbfs):
        log("race tracks already made from this map data"); return "tracks.json.gz"
    spec = importlib.util.spec_from_file_location("build_tracks", HERE / "build-tracks.py")
    bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt); bt.log = log
    try:
        bt.build(pbfs[0], dest, work / "tracks-work")
    except Exception as e:                                # (track mode works without it: no offer on arrival)
        log("race tracks: couldn't make them:", e); return "tracks.json.gz" if dest.exists() else None
    return "tracks.json.gz"

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", default="texas-plus", choices=sorted(k for k in REGIONS if not k.startswith("_")))
    ap.add_argument("--pbf", nargs="*", help="use local .osm.pbf files instead of downloading")
    ap.add_argument("--out", default="HEADUNIT_MAPS")
    ap.add_argument("--work", default="hu-maps-work")
    ap.add_argument("--no-addresses", action="store_true", help="skip street addresses in search (much smaller)")
    ap.add_argument("--texas-county", action="append", default=[], metavar="COUNTY",
                    help="also add Texas 911 house numbers for this county (repeat for more): see add-addresses.py")
    ap.add_argument("--all-texas-addresses", action="store_true", help="add Texas 911 house numbers for every county")
    ap.add_argument("--no-heights", action="store_true",
                    help="build routing without terrain heights (smaller download; Less stops then can't see hills)")
    ap.add_argument("--landcover", metavar="PATH", help="the USGS land-cover GeoTIFF (or .zip / folder) for scenic routes "
                    "(default: whatever is in hu-maps-work/landcover/)")
    ap.add_argument("--no-landcover", action="store_true", help="don't make landcover.bin")
    ap.add_argument("--no-tracks", action="store_true", help="don't make tracks.json.gz (race tracks for track mode)")
    ap.add_argument("--skip-routing", action="store_true"); ap.add_argument("--skip-search", action="store_true")
    a = ap.parse_args()
    check_packages(routing=not a.skip_routing, search=not a.skip_search)
    reg = REGIONS[a.region]
    out = Path(a.out); work = Path(a.work); out.mkdir(parents=True, exist_ok=True); work.mkdir(parents=True, exist_ok=True)
    if a.pbf:
        pbfs = [Path(p) for p in a.pbf]
    else:
        pbfs = [download(f"{GEOFABRIK}{g}-latest.osm.pbf", work / (g.split("/")[-1] + "-latest.osm.pbf")) for g in reg["geofabrik"]]
    files = {}
    if not a.skip_routing:
        if routing_already_built(pbfs, work, out, heights=not a.no_heights):
            log("routing graph already built from this map data; reusing it (delete HEADUNIT_MAPS/valhalla_tiles.tar to rebuild)")
            files["routing"] = "valhalla_tiles.tar"
        else:
            files["routing"] = build_routing(pbfs, work, out, heights=not a.no_heights).name
    elif (out / "valhalla_tiles.tar").exists():
        files["routing"] = "valhalla_tiles.tar"
    lc = landcover_step(a, reg, work, out)                # land cover for scenic routes (maps/build-landcover.py)
    if lc: files["landcover"] = lc
    tr = tracks_step(a, pbfs, work, out)                  # race tracks for track mode (maps/build-tracks.py)
    if tr: files["tracks"] = tr
    if a.skip_search and (out / "search.sqlite").exists():
        files["search"] = "search.sqlite"
    if not a.skip_search:
        files["search"] = build_search(pbfs, out, addresses=not a.no_addresses, work=work).name
        if (a.texas_county or a.all_texas_addresses) and not a.no_addresses:   # house numbers OpenStreetMap lacks
            spec = importlib.util.spec_from_file_location("add_addresses", HERE / "add-addresses.py")
            aa = importlib.util.module_from_spec(spec); spec.loader.exec_module(aa)
            aa.add_to_db(out / "search.sqlite", [aa.fetch_county(c.strip().title(), work / "addresses")
                                                 for c in (["*"] if a.all_texas_addresses else a.texas_county)])
    manifest = {"region": a.region, "name": reg["name"], "bbox": reg["bbox"], "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "sources": [p.name for p in pbfs], "files": files, "format": 1,
                "heights": "routing" in files and (work / "valhalla_tiles.stage").exists()
                           and (work / "valhalla_tiles.stage").read_text().strip() == "done-heights"}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    size = sum(f.stat().st_size for f in out.iterdir()) / 2**30
    log(f"done: {out.resolve()}  ({size:.2f} GB). Send it to the head unit with tools/push-maps.py (or a USB stick).")

if __name__ == "__main__":
    main()
