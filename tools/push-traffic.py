#!/usr/bin/env python3
"""
Send a starting traffic profile (tools/timeline-traffic.py's traffic-seed.json) to a head unit over Wi-Fi.
The head unit merges it within a minute (bin/hu_traffic.py) and shows it in Settings > Driving > Traffic.

    python3 tools/push-traffic.py traffic-seed.json --host miata-headunit.local

Before: the head unit and this computer on the same Wi-Fi, and on the head unit Settings > Developer >
SSH login over Wi-Fi: On (tools/push-maps.py --setup-key saves typing the password). No SSH? Copy
traffic-seed.json to the top of a USB stick and plug it into the head unit instead.
"""
import argparse, json, subprocess, sys, time
from pathlib import Path

INBOX = "/var/lib/headunit/traffic/import"

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("seed"); ap.add_argument("--host", default="miata-headunit.local")
    ap.add_argument("--user", default="headunit"); ap.add_argument("--port", type=int, default=22)
    a = ap.parse_args()
    seed = Path(a.seed); data = seed.read_bytes()
    s = json.loads(data)
    if s.get("format") != 1 or not isinstance(s.get("speeds"), list): sys.exit(f"{seed}: not a traffic seed (tools/timeline-traffic.py)")
    name = f"seed-{int(time.time())}.json"
    ssh = ["ssh", "-p", str(a.port), "-o", "ConnectTimeout=20", f"{a.user}@{a.host}",
           f"mkdir -p {INBOX} && cat > {INBOX}/.{name}.part && mv {INBOX}/.{name}.part {INBOX}/{name}"]
    r = subprocess.run(ssh, input=data)
    if r.returncode: sys.exit("couldn't send it (same Wi-Fi? SSH on in Settings > Developer?)")
    print(f"sent: {len(s.get('roads', []))} roads, {len(s['speeds'])} road-hours - the head unit adds them within a minute")

if __name__ == "__main__":
    main()
