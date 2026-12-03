#!/usr/bin/env bash
# Stage 47: the cooling fan (a 4-pin PWM fan, e.g. the Noctua NF-A6x25 PWM; wiring: the Miata harness guide).
#   - the Pi's PWM hardware on FAN_GPIO (default GPIO19, pin 35) at 25 kHz for the fan's blue PWM wire
#   - bin/hu-fan.py (headunit-fan.service): speed from the Pi's temperature, real speed from the green
#     tach wire on FAN_TACH_GPIO (default GPIO6, pin 31)
# FAN=0 turns it off. With no fan wired nothing happens (a PWM signal on a pin nothing listens to).
source "$(dirname "$(readlink -f "$0")")/../lib/common.sh"
R=${HU_SYSROOT:-}
FAN=$(conf_get FAN 1); GPIO=$(conf_get FAN_GPIO 19)
case "$GPIO" in 18|19) FUNC=2;; 12|13) FUNC=4;; *) warn "FAN_GPIO=$GPIO has no PWM channel (use 12, 13, 18 or 19): fan off"; FAN=0;; esac
if [ "$FAN" = 1 ]; then
  put_block "$BOOT_CFG" fan "dtoverlay=pwm,pin=$GPIO,func=$FUNC"
  install -d "$R/etc/systemd/system" && install -m 644 "$HU_ROOT/systemd/headunit-fan.service" "$R/etc/systemd/system/"
  systemctl daemon-reload 2>/dev/null || true
  systemctl enable headunit-fan.service >/dev/null 2>&1 || warn "couldn't enable the fan service"
  say "fan: PWM on GPIO$GPIO (25 kHz), tach on GPIO$(conf_get FAN_TACH_GPIO 6); $(conf_get FAN_MIN 30)% up to $(conf_get FAN_START_AT 50) C, full at $(conf_get FAN_FULL_AT 70) C (from the next start)"
else
  put_block "$BOOT_CFG" fan "# no cooling fan (FAN=0)"
  systemctl disable --now headunit-fan.service >/dev/null 2>&1 || true
  say "fan: off"
fi
