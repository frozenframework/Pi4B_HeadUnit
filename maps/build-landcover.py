#!/usr/bin/env python3
"""
Land cover for scenic routes (bin/hu_route_scenic.py): makes HEADUNIT_MAPS/landcover.bin from the USGS
National Land Cover Database (NLCD) - a 30 m map of the lower 48 states telling water, forest, shrub,
grassland, farmland and towns apart. It's public domain and consistent everywhere (OpenStreetMap's forests and
parks depend on what volunteers happened to map: the Smokies yes, the Texas Hill Country hardly).

Get the NLCD once (about 1-2 GB; kept for later builds):
  1. https://www.mrlc.gov/data  ->  "Annual NLCD" -> Land Cover (LndCov), CONUS, the newest year
     (any NLCD land-cover GeoTIFF of the lower 48 works, e.g. Annual_NLCD_LndCov_2024_CU_C1V1.tif)
  2. put the .tif (or the .zip it comes in) in hu-maps-work/landcover/  - maps/build-routing.py then finds
     it and makes landcover.bin by itself - or run this directly:

    python3 maps/build-landcover.py path/to/NLCD.tif --region texas-plus --out HEADUNIT_MAPS

Needs: pip install tifffile imagecodecs numpy  (in the hu-maps environment). Takes about 10-30 minutes for
the whole US (the file is read once; only the part inside the region is decoded). The result is a few
hundred MB for the whole US at 60 m squares (--res 30 keeps the full detail, about 4x the size).
"""
import argparse, json, math, os, struct, sys, time, zipfile, zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bin"))
import hu_landcover as L

# NLCD class codes -> ours (bin/hu_landcover.py)
NLCD = {11: L.WATER, 12: L.ICE, 21: L.DEV_OPEN, 22: L.DEV_LOW, 23: L.DEV_HIGH, 24: L.DEV_HIGH, 31: L.BARREN,
        41: L.FOREST, 42: L.FOREST, 43: L.FOREST, 51: L.SHRUB, 52: L.SHRUB, 71: L.GRASS, 72: L.GRASS, 73: L.GRASS,
        74: L.GRASS, 81: L.FARM, 82: L.FARM, 90: L.FOREST, 95: L.GRASS}
TILE = 512

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

def find_tif(p):
    """The GeoTIFF: p itself, the first .tif in a .zip (unpacked next to it once), or in a folder."""
    p = Path(p)
    if p.is_dir():
        c = sorted(p.glob("*.tif")) + sorted(p.glob("*.tiff")) or sorted(p.glob("*.zip"))
        if not c: return None
        p = c[-1]
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if n.lower().endswith((".tif", ".tiff"))]
            if not names: sys.exit(f"{p}: no GeoTIFF inside")
            out = p.parent / Path(names[0]).name
            if not out.exists() or out.stat().st_size != z.getinfo(names[0]).file_size:
                log("unpacking", names[0]); z.extract(names[0], p.parent)
                ex = p.parent / names[0]
                if ex != out: ex.replace(out)
            p = out
    return p if p.exists() else None

def georef(tif):
    """(x0, y0, res, Albers parameters, false easting/northing) from the GeoTIFF's tags."""
    g = tif.geotiff_metadata or {}
    scale = g.get("ModelPixelScale"); tie = g.get("ModelTiepoint")
    if not scale or not tie: sys.exit("The land-cover file has no map position (not a GeoTIFF?)")
    i, j, _, X, Y, _ = tie[:6]
    sx, sy = scale[0], scale[1]
    def key(*names, default=None):
        for n in names:
            v = g.get(n)
            if v is not None: return float(v if not hasattr(v, "value") else v.value)
        return default
    proj = {"lat1": key("ProjStdParallel1GeoKey", default=29.5), "lat2": key("ProjStdParallel2GeoKey", default=45.5),
            "lat0": key("ProjFalseOriginLatGeoKey", "ProjNatOriginLatGeoKey", "ProjCenterLatGeoKey", default=23.0),
            "lon0": key("ProjFalseOriginLongGeoKey", "ProjNatOriginLongGeoKey", "ProjCenterLongGeoKey", default=-96.0)}
    fe = key("ProjFalseEastingGeoKey", "ProjFalseOriginEastingGeoKey", default=0.0)
    fn = key("ProjFalseNorthingGeoKey", "ProjFalseOriginNorthingGeoKey", default=0.0)
    if abs(sx - sy) > 1e-6: sys.exit(f"The land-cover squares aren't square ({sx} x {sy})")
    x0, y0 = X - i * sx, Y + j * sy
    if int(g.get("GTRasterTypeGeoKey", 1) if not hasattr(g.get("GTRasterTypeGeoKey"), "value") else g["GTRasterTypeGeoKey"].value) == 2:
        x0, y0 = x0 - sx / 2, y0 + sy / 2            # (PixelIsPoint: the tie point is a square's middle)
    return x0 - fe, y0 - fn, sx, proj

def window(bbox, proj, x0, y0, res, W, H, f):
    """Input rows/cols covering the lon/lat bbox (a little extra), multiples of f."""
    a = L.Albers(**proj)
    w, s, e, n = bbox
    pts = [a.forward(w + (e - w) * k / 20, lat) for k in range(21) for lat in (s, n)] + \
          [a.forward(lon, s + (n - s) * k / 20) for k in range(21) for lon in (w, e)]
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    c0 = max(0, int((min(xs) - x0) / res) - 64); c1 = min(W, int((max(xs) - x0) / res) + 64)
    r0 = max(0, int((y0 - max(ys)) / res) - 64); r1 = min(H, int((y0 - min(ys)) / res) + 64)
    c0 -= c0 % f; r0 -= r0 % f
    return r0, r1, c0, c1

def build(src, out, bbox=None, res=60, work=None):
    import numpy as np, tifffile
    lut = np.zeros(256, np.uint8)
    for k, v in NLCD.items(): lut[k] = v
    tif = tifffile.TiffFile(str(src)); page = tif.pages[0]
    H, W = page.imagelength, page.imagewidth
    x0, y0, res_in, proj = georef(tif)
    f = max(1, int(round(res / res_in))); res_out = res_in * f
    r0, r1, c0, c1 = window(bbox, proj, x0, y0, res_in, W, H, f) if bbox else (0, H, 0, W)
    Ho, Wo = (r1 - r0 + f - 1) // f, (c1 - c0 + f - 1) // f
    log(f"land cover: {W} x {H} squares of {res_in:g} m; keeping {c1 - c0} x {r1 - r0} -> {Wo} x {Ho} of {res_out:g} m")
    work = Path(work or out.parent); work.mkdir(parents=True, exist_ok=True)
    mm_path = work / "landcover.grid"
    grid = np.memmap(mm_path, dtype=np.uint8, mode="w+", shape=(Ho, Wo))
    if page.is_tiled: tw, th = page.tilewidth, page.tilelength
    else: tw, th = W, page.rowsperstrip or H
    t0 = time.time()
    def segments():
        """(first row, first col, classes) pieces of the image that start on whole f x f blocks."""
        if th % f == 0 and tw % f == 0:
            across = (W + tw - 1) // tw; fh = tif.filehandle; n = len(page.dataoffsets)
            for k, (off, cnt) in enumerate(zip(page.dataoffsets, page.databytecounts)):
                ty, tx = divmod(k, across); ry, cx = ty * th, tx * tw
                if ry >= r1 or ry + th <= r0 or cx >= c1 or cx + tw <= c0 or cnt == 0: continue
                fh.seek(off); seg = np.asarray(page.decode(fh.read(cnt), k)[0])
                if seg.ndim > 2: seg = seg.reshape(seg.shape[-3], seg.shape[-2], -1)[..., 0]   # (1, rows, cols, 1)
                if k % 5000 == 0: log(f"land cover: {k * 100 // n} % read")
                yield ry, cx, seg[:min(th, H - ry), :min(tw, W - cx)]
        else:                                   # strips of odd heights: the whole picture through a file on disk
            log("land cover: unpacking the whole picture first (strips)")
            full = page.asarray(out=str(work / "landcover.full"))
            for ry in range(r0, r1, 2048):
                yield ry, c0, np.asarray(full[ry:min(ry + 2048, r1), c0:c1])
    for ry, cx, a in segments():
        ya, yb = max(ry, r0), min(ry + a.shape[0], r1); xa, xb = max(cx, c0), min(cx + a.shape[1], c1)
        if ya >= yb or xa >= xb: continue
        part = lut[a[ya - ry:yb - ry, xa - cx:xb - cx]]
        # to f x f blocks: water if any of the block is water (keeps rivers), otherwise its first square
        oy, ox = (ya - r0) // f, (xa - c0) // f
        hb, wb = (part.shape[0] + f - 1) // f, (part.shape[1] + f - 1) // f
        part = np.pad(part, ((0, hb * f - part.shape[0]), (0, wb * f - part.shape[1])))
        blk = part.reshape(hb, f, wb, f)
        small = np.where((blk == L.WATER).any(axis=(1, 3)), L.WATER, blk[:, 0, :, 0])
        hb, wb = min(hb, Ho - oy), min(wb, Wo - ox)
        grid[oy:oy + hb, ox:ox + wb] = small[:hb, :wb]
    grid.flush()
    cols, rows = (Wo + TILE - 1) // TILE, (Ho + TILE - 1) // TILE
    head = {"proj": proj, "x0": x0 + c0 * res_in, "y0": y0 - r0 * res_in, "res": res_out, "width": Wo, "height": Ho,
            "tile": TILE, "cols": cols, "rows": rows, "classes": {str(k): v for k, v in L.NAMES.items()},
            "built": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": Path(src).name, "bbox": bbox}
    hj = json.dumps(head).encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(out.suffix + ".part")
    with open(part, "wb") as o:
        o.write(L.MAGIC); o.write(struct.pack("<I", len(hj))); o.write(hj)
        idx_at = o.tell(); o.write(b"\0" * 12 * cols * rows)
        index = []
        for tr in range(rows):
            for tc in range(cols):
                t = np.ascontiguousarray(grid[tr * TILE:(tr + 1) * TILE, tc * TILE:(tc + 1) * TILE])
                if not t.any(): index.append((0, 0)); continue
                z = zlib.compress(t.tobytes(), 6); index.append((o.tell(), len(z))); o.write(z)
        o.seek(idx_at); o.write(b"".join(struct.pack("<QI", a, b) for a, b in index))
    del grid
    part.replace(out)
    for p in (mm_path, work / "landcover.full"):
        try: p.unlink()
        except OSError: pass
    log(f"land cover: {out} ({out.stat().st_size / 2**20:.0f} MB, {sum(1 for a in index if a[1])} tiles) in {time.time() - t0:.0f} s")
    return out

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("nlcd", help="the NLCD land-cover GeoTIFF, its .zip, or a folder with one")
    ap.add_argument("--region", help="clip to this region of maps/regions.json (default: all of it)")
    ap.add_argument("--out", default="HEADUNIT_MAPS")
    ap.add_argument("--res", type=int, default=60, help="square size in metres (30 = full detail; default 60)")
    a = ap.parse_args()
    src = find_tif(a.nlcd)
    if not src: sys.exit(f"No land-cover GeoTIFF found at {a.nlcd}")
    bbox = json.loads((HERE / "regions.json").read_text())[a.region]["bbox"] if a.region else None
    build(src, Path(a.out) / "landcover.bin", bbox, a.res)

if __name__ == "__main__":
    main()
