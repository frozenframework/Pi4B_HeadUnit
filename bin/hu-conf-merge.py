#!/usr/bin/env python3
"""Add keys that are new in the vehicle profile to an existing /etc/headunit/headunit.conf.

headunit.conf is written from config/<vehicle>.conf when a head unit is first set up (setup.sh --vehicle).
Software updates re-run setup.sh with the conf that's there, so a key added to the profile later (say
TRACK_MODE=1 for the Miata) would never reach the car. This adds each profile key the conf doesn't have yet;
a key the conf already has - a value set on the car, or with --set - is never changed. (To turn a profile
key off on one car, set it to 0 rather than deleting the line: a deleted one comes back at the next update.)

  hu-conf-merge.py /etc/headunit/headunit.conf /opt/headunit/config     -> prints the keys added
"""
import re, sys
from pathlib import Path

KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def keys(text):
    return {m.group(1): m.group(0) for m in map(KEY.match, text.splitlines()) if m}


def merge(conf_path, config_dir):
    conf = Path(conf_path)
    text = conf.read_text()
    have = keys(text)
    vid = have.get("VEHICLE_ID", "").split("=", 1)[-1].strip().strip('"')
    if not re.fullmatch(r"[a-z0-9_-]{1,30}", vid): return []
    prof = Path(config_dir) / f"{vid}.conf"
    if not prof.is_file(): return []
    new = [line for k, line in keys(prof.read_text()).items() if k not in have]
    if new:
        tmp = conf.with_suffix(".conf.tmp")
        tmp.write_text(text.rstrip("\n") + "\n# Added by an update (new in config/" + prof.name + "):\n" + "\n".join(new) + "\n")
        try: tmp.chmod(conf.stat().st_mode & 0o777)
        except OSError: pass
        tmp.replace(conf)
    return [line.split("=", 1)[0] for line in new]


if __name__ == "__main__":
    added = merge(sys.argv[1], sys.argv[2])
    if added: print(" ".join(added))
