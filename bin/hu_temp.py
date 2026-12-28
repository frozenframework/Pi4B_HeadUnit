"""
The Pi's temperature in the usage log, so a diagnostics bundle shows how hot it got on every drive - not only
the one moment the bundle was made.

  every SAMPLE s (30)    the CPU temperature is read (sysfs: no program started) and the highest kept
  every EVERY s (300)    one "temp" event: the temperature now, the highest of those 5 minutes, the fan's speed
                         (bin/hu-fan.py's duty, while its status is fresh), the car's speed, and - only when one
                         is set - the Pi's own heat-limit / undervoltage flags since this start (vcgencmd)

The bridge (bin/hu-bridge.py temp_log) runs it; the diagnostics report sums the events up per day
(`hu_temp.py summary <usage folder>`: highest, typical, time at 70 C and over, the fan's highest speed).
The Pi slows itself down at 80-85 C; 70 C and over is where it's worth a look at the cooling.
"""
import json, sys, time
from pathlib import Path

EVERY, SAMPLE = 300, 30
HOT = 70.0                       # C: worth a look (the Pi slows itself down at 80-85 C)
THERMAL = "/sys/class/thermal/thermal_zone0/temp"


def read_temp(path=THERMAL):
    """The CPU temperature in C, or None."""
    try: return int(Path(path).read_text().strip()) / 1000.0
    except (OSError, ValueError): return None


def flags(throttled):
    """vcgencmd get_throttled's value -> the flags worth logging (only those set): heat limit / undervoltage,
    now or since this start."""
    try: v = int(str(throttled).split("=")[-1], 0)
    except ValueError: return {}
    out = {}
    if v & 0x80008: out["heat_limit"] = "now" if v & 0x8 else "since_start"
    if v & 0x10001: out["undervoltage"] = "now" if v & 0x1 else "since_start"
    return out


class TempLog:
    """Samples in, one event's fields out every EVERY s."""
    def __init__(self):
        self.peak = None

    def sample(self, c):
        if c is not None: self.peak = c if self.peak is None else max(self.peak, c)

    def take(self, now_c, fan=None, speed=None, throttled=None):
        """The fields of one "temp" event (the highest since the last one), or None with no reading at all."""
        self.sample(now_c)
        if self.peak is None: return None
        rec = {"c": round(now_c, 1) if now_c is not None else None, "max": round(self.peak, 1)}
        if fan is not None: rec["fan"] = int(fan)
        if speed is not None: rec["speed"] = round(speed)
        rec.update(flags(throttled) if throttled is not None else {})
        self.peak = None
        return rec


def fan_duty(status="/run/headunit-fan.json", now=None, fresh=60):
    """bin/hu-fan.py's speed (%), while its status is fresh."""
    try: d = json.loads(Path(status).read_text())
    except (OSError, ValueError): return None
    if not isinstance(d, dict) or d.get("duty") is None: return None
    if (now if now is not None else time.time()) - (d.get("at") or 0) > fresh: return None
    return d["duty"]


def summary(folder, days=7):
    """Per day, from the usage log's "temp" events: lines for the diagnostics report."""
    per = {}
    for f in sorted(Path(folder).glob("*.jsonl"))[-days:]:
        for line in f.read_text(errors="replace").splitlines():
            try: r = json.loads(line)
            except ValueError: continue
            if not isinstance(r, dict) or r.get("event") != "temp" or r.get("max") is None: continue
            per.setdefault(f.stem.removeprefix("usage-"), []).append(r)
    if not per: return ["(no temperature events yet: one every 5 minutes while the head unit runs)"]
    out = []
    for day, rs in sorted(per.items()):
        mx = [r["max"] for r in rs]; typ = sorted(mx)[len(mx) // 2]
        hot = sum(1 for m in mx if m >= HOT) * EVERY // 60
        fans = [r["fan"] for r in rs if r.get("fan") is not None]
        fl = sorted({k for r in rs for k in ("heat_limit", "undervoltage") if r.get(k)})
        out.append(f"{day}: highest {max(mx):.1f} C, typical {typ:.1f} C, at {HOT:.0f} C and over: {hot} min"
                   f"{f', fan up to {max(fans)} %' if fans else ''} ({len(rs)} readings, {len(rs) * EVERY // 60} min)"
                   + (f" - {' and '.join(x.replace('_', ' ') for x in fl)}!" if fl else ""))
    return out


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "summary":
        print("\n".join(summary(sys.argv[2])))
    else:
        sys.exit("usage: hu_temp.py summary <usage folder>")
