"""
Place search by name, near you: the closest store that matches, not just any match in the country.

How a name search ("heb", "walmart", "starbucks conroe") picks its places (bin/hu-bridge.py do_search):
  - around the car (or the city / ZIP typed: "walmart conroe"), within the search radius - Settings >
    Maps > Search radius (5, 10, 15, 20, 25, 30, 40 or 50 miles; 20 unless changed);
  - starting at 5 miles and widening (10, 15, 20, ...) up to that radius until there's a match:
    a place whose NAME has the words typed comes before one that only matches part of a word or its
    address (so "heb" finds the H-E-B 3 miles away, not Hebert's Meats 2 miles away); closest first;
  - nothing within the radius: the closest ones farther away, marked as such.

Names written with letters and dashes / dots / ampersands ("H-E-B", "A&W", "H.E.B.") are stored by the
search data as single letters (h e b): "heb" also looks for the letters in a row.

Fast on the head unit: a small side index (USER_DIR/search-geo.sqlite, built once in the background by the
bridge: python3 hu_search.py build-geo SEARCH_DB OUT) lists which places are in each ~3-mile square, so a
search reads only the matches near you instead of the position of every match in the country. Without
it (still being built) the matches' positions are checked one by one. Either way with a time limit: a very
common prefix while still typing ("st") falls back to the plain search.
"""
import math, os, re, sqlite3, sys, time

STEPS = (5, 10, 15, 20, 25, 30, 40, 50)          # miles: the search radius setting's choices, and the widening steps
DEFAULT_RADIUS = 20
MILE = 1609.344
TIME_LIMIT = 1.2                                # seconds for the radius pass; then the plain search

def radius_setting(v):
    try: v = int(v)
    except (TypeError, ValueError): return DEFAULT_RADIUS
    return v if v in STEPS else DEFAULT_RADIUS

def fts_query(terms):
    """FTS5 query for the words typed: each word as a prefix; a short all-letter word also as its letters
    in a row ("heb" -> "heb"* OR "h e b": H-E-B is stored as h, e, b)."""
    parts = []
    for t in terms:
        if t.isalpha() and 2 <= len(t) <= 5:
            parts.append(f'("{t}"* OR "{" ".join(t.lower())}")')
        else:
            parts.append(f'"{t}"*')
    return " AND ".join(parts)                    # (FTS5 wants AND spelled out next to a bracket)

def words(name):
    """A name's words for matching, with single letters run together: "H-E-B Pharmacy" -> heb, pharmacy."""
    out, run = [], ""
    for w in re.findall(r"[0-9a-zà-ɏ]+", (name or "").lower()):
        if len(w) == 1 and w.isalpha(): run += w; continue
        if run: out.append(run); run = ""
        out.append(w)
    if run: out.append(run)
    return out

def tier(name, terms):
    """0: every word typed is a whole word of the name ("heb" -> H-E-B); 1: the name has them as
    word beginnings; 2: only the address / other text matched."""
    nw = words(name); ts = [t.lower() for t in terms]
    if ts and all(t in nw for t in ts): return 0
    if ts and all(any(w.startswith(t) for w in nw) for t in ts): return 1
    return 2

def miles(a, b):
    dx = (a[0] - b[0]) * math.cos(math.radians((a[1] + b[1]) / 2)); dy = a[1] - b[1]
    return math.hypot(dx, dy) * 111_320 / MILE

# ------------------------------------------------------------------ the side index: places per square
CELLS = 20                                       # squares of 1/20 degree (~3.5 miles)
def cell(lon, lat): return (int(math.floor(lat * CELLS)) + 4000) * 100000 + int(math.floor(lon * CELLS)) + 8000
def cell_ranges(center, mi):
    """[(first, last)] cell numbers covering mi miles around center, one range per row of squares."""
    lon, lat = center; dlat = mi / 69.05; dlon = mi / (69.05 * max(0.2, math.cos(math.radians(lat))))
    return [((y + 4000) * 100000 + int(math.floor((lon - dlon) * CELLS)) + 8000, (y + 4000) * 100000 + int(math.floor((lon + dlon) * CELLS)) + 8000)
            for y in range(int(math.floor((lat - dlat) * CELLS)), int(math.floor((lat + dlat) * CELLS)) + 1)]

def stamp(search_db):
    st = os.stat(search_db); return f"{st.st_size}:{int(st.st_mtime)}"

def geo_ready(geo_db, search_db):
    """The side index, if it's there and made from this search data (else None)."""
    try:
        if not os.path.exists(geo_db): return None
        g = sqlite3.connect(f"file:{geo_db}?mode=ro", uri=True)
        if (g.execute("SELECT value FROM meta WHERE key='source'").fetchone() or [None])[0] == stamp(search_db): return g
        g.close()
    except (sqlite3.Error, OSError):
        pass
    return None

def build_geo(search_db, geo_db):
    """Every place's square (one pass over the search data; a few minutes on the head unit). Written
    next to geo_db and renamed when complete."""
    tmp = str(geo_db) + ".part"
    try: os.remove(tmp)
    except OSError: pass
    src = sqlite3.connect(f"file:{search_db}?mode=ro", uri=True)
    out = sqlite3.connect(tmp); out.execute("PRAGMA journal_mode=OFF"); out.execute("PRAGMA synchronous=OFF")
    out.execute("CREATE TABLE geo(cell INTEGER, id INTEGER, PRIMARY KEY(cell, id)) WITHOUT ROWID")
    out.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    n, batch = 0, []
    for i, lon, lat in src.execute("SELECT id, c3, c4 FROM places_content"):
        if not isinstance(lon, (int, float)) or not isinstance(lat, (int, float)): continue
        batch.append((cell(lon, lat), i)); n += 1
        if len(batch) >= 200000:
            batch.sort(); out.executemany("INSERT INTO geo VALUES (?,?)", batch); batch = []
    batch.sort(); out.executemany("INSERT INTO geo VALUES (?,?)", batch)
    out.execute("INSERT INTO meta VALUES ('source', ?)", (stamp(search_db),)); out.commit(); out.close(); src.close()
    os.replace(tmp, geo_db)
    return n

def _limited(con, t_end, sql, args):
    con.set_progress_handler(lambda: 1 if time.monotonic() > t_end else 0, 20000)
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        if "interrupt" in str(e).lower(): return None
        raise
    finally:
        con.set_progress_handler(None, 0)

def near_places(con, fts, terms, center, max_mi, limit=25, geo=None):
    """(rows, within miles, beyond) - rows (name, kind, detail, lon, lat) around center: the smallest
    radius step with a match (a whole-name match if there's one within max_mi), closest first; nothing
    within max_mi: the closest farther ones and beyond=True. None when it took too long (the caller
    falls back to the plain search)."""
    lon, lat = center
    t_end = time.monotonic() + TIME_LIMIT
    if geo is not None:                          # the matches' ids, and the ids in the squares around: both from indexes
        ids = _limited(con, t_end, "SELECT rowid FROM places WHERE places MATCH ?", (fts,))
        if ids is None: return None
        near = set()
        for a, b in cell_ranges(center, max_mi):
            near.update(r[0] for r in geo.execute("SELECT id FROM geo WHERE cell BETWEEN ? AND ?", (a, b)))
        hit = [i for (i,) in ids if i in near][:3000]
        rows = [r for r in (con.execute("SELECT c0, c1, c2, c3, c4 FROM places_content WHERE id = ?", (i,)).fetchone() for i in hit) if r]
    else:                                        # no side index yet: every match's position looked at
        dlat = max_mi / 69.05; dlon = max_mi / (69.05 * max(0.2, math.cos(math.radians(lat))))
        rows = _limited(con, t_end, "SELECT name, kind, detail, lon, lat FROM places WHERE places MATCH ? "
                        "AND lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?", (fts, lon - dlon, lon + dlon, lat - dlat, lat + dlat))
        if rows is None: return None
    scored = [(tier(r[0], terms), miles(center, (r[3], r[4])), r) for r in rows]
    scored = [s for s in scored if s[1] <= max_mi]
    if scored:
        steps = [s for s in STEPS if s <= max_mi] or [max_mi]
        if steps[-1] != max_mi: steps.append(max_mi)
        best = min(s[0] for s in scored)
        reach = next(r for r in steps if any(s[0] == best and s[1] <= r for s in scored))
        within = [s for s in scored if s[1] <= reach]
        within.sort(key=lambda s: (s[0], s[1]))
        return [s[2] for s in within[:limit]], reach, False
    return None if time.monotonic() > t_end else ([], max_mi, True)

def beyond(rows, terms, center, limit=5):
    """The closest few of rows (anywhere), for "nothing within N miles"."""
    scored = sorted(((tier(r[0], terms), miles(center, (r[3], r[4])), r) for r in rows), key=lambda s: (s[0] > 1, s[1]))
    return [s[2] for s in scored[:limit]]

if __name__ == "__main__":                       # (bin/hu-bridge.py, in the background at low priority)
    if sys.argv[1:2] == ["build-geo"] and len(sys.argv) == 4:
        t = time.time(); n = build_geo(sys.argv[2], sys.argv[3])
        print(f"search side index: {n} places in {time.time() - t:.0f} s")
    else:
        sys.exit("hu_search.py build-geo SEARCH_DB OUT")
