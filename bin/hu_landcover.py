"""
Land cover for scenic routes: what's beside the road (water, forest, farmland, town) from landcover.bin,
which maps/build-landcover.py makes on a computer from the USGS National Land Cover Database (NLCD).

The file keeps the NLCD grid as it is (Albers equal-area metres, EPSG:5070 for the lower 48), coarsened to
RES metres, one class byte per square, in square tiles that are each zlib-compressed:

    b"HULC1\\0\\0\\0"  u32 header length  JSON header  then per tile (rows x cols): u64 offset, u32 length
    JSON: {proj: {lat1, lat2, lat0, lon0}, x0, y0 (top-left corner, metres), res, width, height, tile,
           cols, rows, classes, built, source}

Here: class_at(lon, lat), and window(lon, lat, r) - the classes in the (2r+1) x (2r+1) squares around a
spot - with a small cache of unpacked tiles, so a route (one look every 50 m) reads each tile once.
Pure Python + zlib; numpy when it's there (the Pi has it).
"""
import json, math, struct, zlib, os
from collections import OrderedDict

MAGIC = b"HULC1\0\0\0"
# our classes (one byte); NLCD codes in maps/build-landcover.py
NODATA, WATER, FOREST, SHRUB, GRASS, FARM, BARREN, DEV_OPEN, DEV_LOW, DEV_HIGH, ICE = range(11)
NAMES = {NODATA: "none", WATER: "water", FOREST: "forest", SHRUB: "shrub", GRASS: "grass", FARM: "farm", BARREN: "barren",
         DEV_OPEN: "developed-open", DEV_LOW: "developed-low", DEV_HIGH: "developed", ICE: "ice"}
GREEN = {FOREST, SHRUB, GRASS, BARREN, ICE}    # wild land: woods, brush, prairie, rock and canyon
OPEN = {FARM, DEV_OPEN}                         # countryside: pasture, fields, parks and lawns

# GRS80 (NAD83) - the NLCD grid's ellipsoid
A, E2 = 6378137.0, 0.00669438002290
E = math.sqrt(E2)

class Albers:
    """Albers equal-area conic (Snyder, "Map Projections - A Working Manual", 14-3 to 14-15)."""
    def __init__(self, lat1=29.5, lat2=45.5, lat0=23.0, lon0=-96.0):
        def m(p): return math.cos(p) / math.sqrt(1 - E2 * math.sin(p) ** 2)
        p1, p2, p0 = map(math.radians, (lat1, lat2, lat0))
        self.lon0 = math.radians(lon0)
        q1, q2, q0 = self.q(p1), self.q(p2), self.q(p0)
        m1, m2 = m(p1), m(p2)
        self.n = (m1 * m1 - m2 * m2) / (q2 - q1) if abs(lat1 - lat2) > 1e-9 else math.sin(p1)
        self.C = m1 * m1 + self.n * q1
        self.rho0 = A * math.sqrt(self.C - self.n * q0) / self.n
    @staticmethod
    def q(p):
        s = math.sin(p)
        return (1 - E2) * (s / (1 - E2 * s * s) - (1 / (2 * E)) * math.log((1 - E * s) / (1 + E * s)))
    def forward(self, lon, lat):
        rho = A * math.sqrt(max(0.0, self.C - self.n * self.q(math.radians(lat)))) / self.n
        th = self.n * (math.radians(lon) - self.lon0)
        return rho * math.sin(th), self.rho0 - rho * math.cos(th)

class LandCover:
    def __init__(self, path, cache_tiles=48):
        self.path = str(path)
        self.f = open(self.path, "rb")
        if self.f.read(8) != MAGIC:
            raise ValueError(f"{path}: not a land-cover file")
        n = struct.unpack("<I", self.f.read(4))[0]
        self.h = json.loads(self.f.read(n))
        h = self.h
        p = h["proj"]; self.proj = Albers(p["lat1"], p["lat2"], p["lat0"], p["lon0"])
        self.x0, self.y0, self.res, self.T = h["x0"], h["y0"], h["res"], h["tile"]
        self.W, self.H, self.cols, self.rows = h["width"], h["height"], h["cols"], h["rows"]
        raw = self.f.read(12 * self.cols * self.rows)
        self.index = [struct.unpack_from("<QI", raw, 12 * i) for i in range(self.cols * self.rows)]
        self.cache = OrderedDict(); self.max = cache_tiles
    def close(self):
        self.f.close()
    def _tile(self, tr, tc):
        k = tr * self.cols + tc
        t = self.cache.get(k)
        if t is not None:
            self.cache.move_to_end(k); return t
        off, ln = self.index[k]
        if ln == 0:
            t = b""                                       # all "no data" (sea, outside the map)
        else:
            self.f.seek(off); t = zlib.decompress(self.f.read(ln))
        self.cache[k] = t
        if len(self.cache) > self.max: self.cache.popitem(last=False)
        return t
    def pixel(self, lon, lat):
        """(row, col) of the square under lon/lat (may be outside the grid)."""
        x, y = self.proj.forward(lon, lat)
        return int((self.y0 - y) // self.res), int((x - self.x0) // self.res)
    def at(self, row, col):
        if not (0 <= row < self.H and 0 <= col < self.W): return NODATA
        tr, r = divmod(row, self.T); tc, c = divmod(col, self.T)
        t = self._tile(tr, tc)
        if not t: return NODATA
        w = min(self.T, self.W - tc * self.T)
        return t[r * w + c]
    def class_at(self, lon, lat):
        return self.at(*self.pixel(lon, lat))
    def window(self, lon, lat, r):
        """The classes of the (2r+1)^2 squares around lon/lat, as a list."""
        row, col = self.pixel(lon, lat)
        return [self.at(row + dr, col + dc) for dr in range(-r, r + 1) for dc in range(-r, r + 1)]
    def covers(self, lon, lat):
        row, col = self.pixel(lon, lat)
        return 0 <= row < self.H and 0 <= col < self.W

def open_landcover(path):
    """The land cover at path, or None (no file yet, or not readable): scenic routes then leave nature out."""
    try:
        return LandCover(path) if path and os.path.exists(path) else None
    except Exception:
        return None
