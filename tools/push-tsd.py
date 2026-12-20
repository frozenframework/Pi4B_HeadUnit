#!/usr/bin/env python3
"""
Send a TSD rally route (a CSV of CAST changes, free zones and checkpoints by mileage) to a head unit over
Wi-Fi, so TSD rally can switch the CAST by itself as the odometer passes each mileage.

    python3 tools/push-tsd.py my-rally.csv --host miata-headunit.local
    python3 tools/push-tsd.py my-rally.csv --check            (just check the file, send nothing)

The file's format: tools/tsd-route-example.csv. It's checked here first (the same reader the head unit
uses, bin/hu_track.py parse_tsd), and only sent if every row reads. On the head unit it appears in
Settings > Driving > Track mode > TSD rally (and on the screen when TSD rally starts). A USB stick works
too: put the file in a folder named tsd on the stick.

Needs the head unit on the same Wi-Fi, with Settings > Developer > SSH login over Wi-Fi on
(python3 tools/push-maps.py --setup-key saves typing the password).
"""
import argparse, os, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import hu_track

DEST = "/var/lib/headunit/track/tsd"

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv"); ap.add_argument("--host", default="miata-headunit.local")
    ap.add_argument("--user", default=os.environ.get("HU_SSH_USER", "headunit")); ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    f = Path(a.csv)
    if not f.is_file(): sys.exit(f"No such file: {f}")
    rows, unit, errs = hu_track.parse_tsd(f.read_text(errors="replace"))
    per = 1000.0 if unit == "km" else 1609.344
    print(f"{f.name}: {len(rows)} instructions, in {'kilometres' if unit == 'km' else 'miles'}")
    for r in rows:
        what = f"CAST {r['shown']:g}" if "cast" in r else "free zone" if r.get("free") is True else "free zone ends" if r.get("free") is False \
               else f"checkpoint {r['cp']}" if "cp" in r else f"note: {r.get('note', '')}"
        print(f"  {r['at'] / per:7.2f}  {what}")
    if errs:
        print("\nProblems (fix these and run it again):"); [print("  " + e) for e in errs]; sys.exit(1)
    if not rows: sys.exit("No instructions in the file.")
    if a.check: print("\nThe file reads fine."); return
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", f.stem)[:50] + ".csv"
    target = f"{a.user}@{a.host}"
    print(f"\nSending to {a.host} as {name} ...")
    subprocess.run(["ssh", target, f"mkdir -p {DEST}"], check=True)
    subprocess.run(["scp", "-q", str(f), f"{target}:{DEST}/{name}"], check=True)
    print("Done. On the head unit: Settings > Driving > Track mode > TSD rally - it's in the list.")

if __name__ == "__main__":
    main()
