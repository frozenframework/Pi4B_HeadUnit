#!/usr/bin/env python3
"""
The cooling fan (a 4-pin PWM fan such as the Noctua NF-A6x25 PWM): its speed follows the Pi's temperature,
and its real speed is read back from its tach wire. Runs as root (headunit-fan.service).

  - at or below FAN_START_AT C: FAN_MIN % - slow and quiet, but always moving the air in the enclosure
  - FAN_START_AT .. FAN_FULL_AT C: faster in a straight line; FAN_FULL_AT and above: 100 %
  - a change of less than 3 % isn't made (no hunting up and down)

The fan's blue PWM wire is driven at 25 kHz (Noctua: 21-28 kHz) by the Pi's own PWM hardware on FAN_GPIO
(setup.d/47-fan.sh loads the pwm overlay: GPIO18/19 -> PWM channel 0/1; GPIO12/13 also work). Its green
tach wire (open collector, two pulses per turn) goes to FAN_TACH_GPIO with the Pi's pull-up.
/run/headunit-fan.json: {temp, duty, rpm, ok, ...} for the diagnostics. While the head unit is off the PWM
output is low: a fan on switched 12 V stops with the key anyway.
"""
import glob, json, os, sys, time
from pathlib import Path

def load_conf(path="/etc/headunit/headunit.conf"):
    c = {}
    try:
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1); c[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return c

CHANNEL = {12: 0, 18: 0, 13: 1, 19: 1}          # BCM2711 PWM0: GPIO12/18 = channel 0, GPIO13/19 = channel 1
PERIOD_NS = 40000                                # 25 kHz

def curve(temp, lo=50.0, hi=70.0, minimum=30):
    """Duty (%) for a temperature (C)."""
    if temp is None: return max(minimum, 50)
    if temp <= lo: return minimum
    if temp >= hi: return 100
    return round(minimum + (100 - minimum) * (temp - lo) / (hi - lo))

class PWM:
    """One channel of the Pi's PWM hardware through sysfs (/sys/class/pwm)."""
    def __init__(self, channel, root="/sys/class/pwm"):
        chips = sorted(glob.glob(f"{root}/pwmchip*"))
        # the BCM2711's PWM0 (fe20c000.pwm) when it can be told apart, else the first chip
        pick = next((c for c in chips if "20c000" in os.path.realpath(c)), chips[0] if chips else None)
        if not pick: raise FileNotFoundError("no PWM chip (is the pwm overlay loaded? setup.d/47-fan.sh)")
        self.chip, self.ch = Path(pick), channel
        self.dir = self.chip / f"pwm{channel}"
        if not self.dir.exists():
            (self.chip / "export").write_text(str(channel))
            for _ in range(20):
                if (self.dir / "period").exists(): break
                time.sleep(0.05)
        self._w("enable", "0")
        self._w("period", str(PERIOD_NS)); self._w("duty_cycle", "0"); self._w("polarity", "normal", ok_missing=True)
        self._w("enable", "1")
    def _w(self, name, v, ok_missing=False):
        try: (self.dir / name).write_text(v)
        except OSError:
            if not ok_missing: raise
    def set(self, pct):
        self._w("duty_cycle", str(int(PERIOD_NS * max(0, min(100, pct)) / 100)))

class Tach:
    """Counts the fan's tach pulses on a GPIO with the pull-up on (one edge per pulse)."""
    def __init__(self, gpio):
        from gpiozero import DigitalInputDevice
        self.n = 0; self.at = time.monotonic(); self.seen = False
        self.dev = DigitalInputDevice(gpio, pull_up=True)
        self.dev.when_deactivated = self._tick
    def _tick(self): self.n += 1
    def rpm(self):
        now = time.monotonic(); n, self.n = self.n, 0; dt = now - self.at; self.at = now
        if n: self.seen = True
        return round(n / 2 / dt * 60) if dt > 0 else 0

def read_temp(path="/sys/class/thermal/thermal_zone0/temp"):
    try: return int(Path(path).read_text().strip()) / 1000
    except (OSError, ValueError): return None

def write_status(path, data):
    p = Path(path); tmp = p.with_suffix(".tmp")
    try: tmp.write_text(json.dumps(data)); tmp.replace(p); os.chmod(p, 0o644)
    except OSError: pass

def run(conf, pwm, tach=None, temp=read_temp, sleep=time.sleep, clock=time.monotonic, status="/run/headunit-fan.json", loops=None):
    lo, hi = float(conf.get("FAN_START_AT", 50)), float(conf.get("FAN_FULL_AT", 70))
    minimum = int(conf.get("FAN_MIN", 30)); every = float(conf.get("FAN_EVERY", 5))
    duty, stalled_since, i = None, None, 0
    while loops is None or i < loops:
        i += 1
        t = temp(); want = curve(t, lo, hi, minimum)
        if duty is None or abs(want - duty) >= 3 or want in (minimum, 100) and want != duty:
            pwm.set(want); duty = want
        rpm = tach.rpm() if tach else None
        seen = bool(tach and getattr(tach, "seen", True))    # (a tach that never pulsed: no fan wired, or no tach wire)
        if seen and duty >= 30 and rpm == 0: stalled_since = stalled_since or clock()
        else: stalled_since = None
        ok = None if not seen else not (stalled_since and clock() - stalled_since > 60)
        why = "not spinning (check its 12 V, ground and tach wire)" if ok is False else \
              "no fan seen on the tach wire (none wired, or its green wire isn't connected)" if tach and not seen else None
        write_status(status, {"temp": t, "duty": duty, "rpm": rpm, "ok": ok, "at": int(time.time()), "why": why})
        sleep(every)

def main():
    conf = load_conf()
    if conf.get("FAN", "1") == "0":
        print("fan: off in headunit.conf (FAN=0)"); return
    gpio = int(conf.get("FAN_GPIO", 19)); tach_gpio = conf.get("FAN_TACH_GPIO", "6")
    if gpio not in CHANNEL: sys.exit(f"fan: FAN_GPIO={gpio} has no PWM channel (use 12, 13, 18 or 19)")
    try: pwm = PWM(CHANNEL[gpio])
    except (FileNotFoundError, OSError) as e:          # the overlay loads at the next start (right after an update): wait for it
        write_status("/run/headunit-fan.json", {"ok": None, "why": f"PWM not available yet: {e}", "at": int(time.time())})
        print(f"fan: {e}", flush=True); return            # (exit 0: no restart loop; the next start has the overlay)
    tach = None
    if tach_gpio and tach_gpio != "none":
        try: tach = Tach(int(tach_gpio))
        except Exception as e: print(f"fan: no tach reading ({e})", flush=True)
    print(f"fan: PWM on GPIO{gpio} ({pwm.chip.name}/pwm{pwm.ch}, 25 kHz), tach on GPIO{tach_gpio}", flush=True)
    run(conf, pwm, tach)

if __name__ == "__main__":
    main()
