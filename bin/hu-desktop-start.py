#!/usr/bin/env python3
"""
Desktop autostart, before Hudiy: everything Hudiy needs ready, in ONE quick program instead of three
(each Python start costs a few hundred milliseconds on the Pi, and Hudiy waits for all of them):
  - Hudiy's colors for the map skin (day / night) - only written if they changed (bin/hu-hudiy-theme.py)
  - Hudiy's first screen: the map (Settings > Driving > Start on the map) (bin/hu-hudiy-start.py)
  - a "desktop" mark for the start-up timeline (Settings > Developer)
"""
import importlib.util, sys, time
from pathlib import Path

BIN = Path(__file__).resolve().parent
sys.path.insert(0, str(BIN))

def load(name, file):
    spec = importlib.util.spec_from_file_location(name, BIN / file); m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m); return m

def touch_follows_screen(drm=Path("/sys/class/drm"), rc=Path.home() / ".config/labwc/rc.xml"):
    """Touch is mapped to the HDMI port the screen is set up on (setup.d/20-display.sh: HDMI-A-1); a
    screen plugged into the other port gets its touch mapped there, so taps land where the finger is.
    Returns the output now mapped to when it changed (labwc is told to read its settings again)."""
    import re, subprocess
    try: text = rc.read_text()
    except OSError: return None
    m = re.search(r'<touch[^>]*mapToOutput="(HDMI-A-[12])"', text)
    if not m: return None
    connected = sorted(p.name.split("-", 1)[1] for p in drm.glob("card*-HDMI-A-*")
                       if (p / "status").exists() and (p / "status").read_text().strip() == "connected")
    if len(connected) != 1 or connected[0] == m.group(1): return None
    rc.write_text(text.replace(f'mapToOutput="{m.group(1)}"', f'mapToOutput="{connected[0]}"'))
    subprocess.run(["labwc", "--reconfigure"], capture_output=True, timeout=10)
    return connected[0]

def main():
    import hu_boot
    hu_boot.mark("desktop")
    try:
        moved = touch_follows_screen()
        if moved: print("touch: mapped to", moved, "(the screen is on that HDMI port)")
    except Exception as e:
        print("touch:", e)
    try:
        th = load("hu_hudiy_theme", "hu-hudiy-theme.py")
        skin = th.current_skin()
        if skin:
            import json
            themes = json.loads((th.STYLES / "themes.json").read_text())
            if any(x["id"] == skin for x in themes):
                print("Hudiy skin:", "updated" if th.apply_config(th.plan(themes, skin)) else "unchanged")
    except Exception as e:
        print("Hudiy skin:", e)
    try:
        st = load("hu_hudiy_start", "hu-hudiy-start.py")
        print("Hudiy start screen:", "updated" if st.apply_config() else "unchanged")
    except Exception as e:
        print("Hudiy start screen:", e)

if __name__ == "__main__":
    main()
