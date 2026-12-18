"""
G-force from the GPS alone (no accelerometer): the map's g-meter (Settings > Driving > G-force meter).

  forward / back   how fast the speed changes (dv/dt). The receiver measures speed from the satellites'
                   Doppler shift, not from positions, so this is the cleaner of the two.
  sideways         speed x how fast the heading turns (v * dtheta/dt = v^2 / r): only above MIN_TURN_SPEED,
                   where the heading means something.

Reported as the force the driver feels in the seat, in g: y up = braking (pushed forward), y down =
accelerating, x right = pushed right (a left turn). Smoothed over SMOOTH_S (each fix is ~1 s apart: it
takes the edge off one noisy fix without adding much lag). A fix more than MAX_GAP_S after the last one
starts over; a value past MAX_G (a GPS jump, not a car) is thrown away; no fix or a poor one: nothing.
The peak of the last minute goes into the usage log's GPS line (for tuning, and a drive summary later).
"""
import math
from datetime import datetime

G = 9.80665
MIN_TURN_SPEED = 3.0       # m/s (~7 mph): below, the heading wanders
MAX_GAP_S = 3.0
MAX_G = 1.5
SMOOTH_S = 0.6
POOR_EPH = 50.0

def gps_time(t):
    """gpsd's ISO time ("2026-12-18T15:04:05.200Z") -> unix seconds, or None."""
    if not t: return None
    try: return datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    except ValueError: return None

class GForce:
    def __init__(self):
        self.reset(); self.peak = 0.0

    def reset(self):
        self.last = None              # (t, speed, track)
        self.x = self.y = 0.0
        self.ok = False

    def update(self, fix, now):
        """One gpsd TPV ({mode, speed, track, time, eph}); now = the receive time (monotonic) if the fix has
        no time. -> {"x", "y", "g"} in g (rounded to 0.01), or None while there's nothing to say."""
        if (fix.get("mode") or 0) < 2 or fix.get("speed") is None or (fix.get("eph") or 0) > POOR_EPH:
            self.reset(); return None
        t = gps_time(fix.get("time")) or now
        v, trk = float(fix["speed"]), fix.get("track")
        prev, self.last = self.last, (t, v, trk)
        if prev is None: return None
        dt = t - prev[0]
        if dt <= 0.05: self.last = prev; return self.out() if self.ok else None      # (the same fix twice)
        if dt > MAX_GAP_S: self.reset(); self.last = (t, v, trk); return None
        lon = (v - prev[1]) / dt / G                                         # + speeding up
        lat = 0.0
        if trk is not None and prev[2] is not None and min(v, prev[1]) >= MIN_TURN_SPEED:
            d = ((float(trk) - float(prev[2]) + 540) % 360) - 180            # + turning right
            lat = (v + prev[1]) / 2 * math.radians(d) / dt / G
        if abs(lon) > MAX_G or abs(lat) > MAX_G: return self.out() if self.ok else None
        x, y = -lat, -lon                                                    # the force felt in the seat
        k = 1.0 if not self.ok else dt / (SMOOTH_S + dt)
        self.x += k * (x - self.x); self.y += k * (y - self.y); self.ok = True
        g = math.hypot(self.x, self.y); self.peak = max(self.peak, g)
        return self.out()

    def out(self):
        return {"x": round(self.x, 2), "y": round(self.y, 2), "g": round(math.hypot(self.x, self.y), 2)}

    def take_peak(self):
        """The highest g since the last call (the usage log's minute line), then start again."""
        p, self.peak = self.peak, 0.0
        return round(p, 2)
