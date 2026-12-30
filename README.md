# Pi4B Headunit

A car head unit on a Raspberry Pi 4B: CarPlay and Android Auto (Hudiy), themed **offline navigation** for the
whole US, iPod / USB music, AM/FM radio, voice commands, and a **track mode** for circuit laps, autocross,
RallyCross, stage rally with pace notes and TSD rallies. Built for a 1997 Mazda Miata, a 1997 Ford F-250 and a
2017 Nissan Frontier; updated over the air from GitHub with signed releases, and its diagnostics and track
sessions upload, encrypted, to a private repo.

**What it does**

| | |
|---|---|
| **Phones** | CarPlay (wired / wireless, Carlinkit dongle) and Android Auto (Hudiy). The map stays in front with the phone behind it: the phone's next turn, now playing and calls show on the map, and the caller is named from the phone's contacts |
| **Navigation** | Offline map (four game-inspired skins, day / night switching at sunset), offline routing and search (places, streets, house numbers, gas stations with diesel), route choices side by side, *Less stops* for a stick shift (with hill starts), *Scenic* routes, avoiding license-plate cameras, live traffic (TomTom, TxDOT closures) with predictions offline, a precise GPS mode with an external antenna |
| **While driving** | **Focus mode** (bigger turn and speed-limit display, nothing that needs reading), a **g-force meter**, **voice commands** ("traffic ahead, avoid major roads", "how long until I get there", "track mode"), search and every setting available while moving |
| **Track mode** (Miata) | Every US road course and kart track on the map. Circuit laps with splits and a live delta, autocross, RallyCross with cone penalties, **stage rally** with pace notes worked out from the road and your own voice notes, **TSD rally** with CAST, odometer and checkpoints. GPS at 10 fixes a second; sessions export to RaceChrono, VBOX, RaceRender and others |
| **Media** | iPod Nano / USB music by its tags, AM/FM radio (RTL-SDR), Bluetooth speakers |
| **Car** | Ignition-safe power (CarPiHAT, or a relay latch), amp turn-on without a pop, power antenna, screen dimming with the dash lights, cooling fan, backup camera and steering-wheel controls (Frontier) |
| **Looking after it** | Signed over-the-air updates with automatic rollback, diagnostics and usage logs, an **upload queue** that sends diagnostics and track sessions to your private GitHub repo (encrypted for your Mac) once the car is on Wi-Fi |

![Map skins](docs/Map_Skins_Preview.png)

Parts lists (with links and wiring pinouts):
- F-250 and Miata, three budget tiers: [`docs/Pi_HeadUnit_Parts_List.xlsx`](docs/Pi_HeadUnit_Parts_List.xlsx)
- 2017 Nissan Frontier SV, double-DIN + factory backup camera, three budget tiers: [`docs/Frontier_2DIN_Parts_List.xlsx`](docs/Frontier_2DIN_Parts_List.xlsx)

| Vehicle | Profile | Screen | Extras |
|---|---|---|---|
| 1997 Ford F-250 7.3L (crew cab) | `f250` | Waveshare 7.9" 1280×400 over the single-DIN opening | 60 s key-off delay for the diesel |
| 1997 Mazda Miata | `miata` | Waveshare 7.9" 1280×400 over the single-DIN opening | 2 speakers, power antenna |
| 2017 Nissan Frontier SV | `frontier` | Tier 3: 7" 1024×600 900-nit Orient Display. Tiers 1–2: Raspberry Pi Touch Display 2. Double-DIN | **factory backup camera** (tiers 2–3), steering-wheel controls (tier 3) |

All run on a Raspberry Pi 4B (4 GB).

| Piece | What does it |
|---|---|
| CarPlay (wired and wireless) | Hudiy + Carlinkit CPC200-CCPA dongle |
| Android Auto (wired and wireless) | Hudiy, built in (your passengers' Android phones) |
| Themed offline navigation, four map skins | `apps/nav`: MapLibre + Protomaps map tiles + Valhalla routing |
| iPod Nano (1st gen and later) / USB music | `apps/music`: MPD reads the song tags, so scrambled iPod file names never show |
| AM/FM radio | `apps/radio` (AM + FM via RTL-SDR Blog V4), plus Hudiy's own FM player with RDS |
| Settings: skin, display, driving, region & language, maps, updates, developer (terminal, SSH), test logs | `apps/theme`, `bin/hu-system.sh` |
| Ignition-safe power (no SD card corruption) | `bin/hu-power.py` + relay latch, or CarPiHAT |

The four skins are **original designs** inspired by the mood of driving-game maps. They copy no
game artwork, logos or fonts: Neon Overdrive (cyberpunk neon), Sunset Junction (sunny open-world),
Street Heat (underground street racing), After Midnight (deep-blue night city).

---

## 0. Your Mac: set up once

Everything is driven from the project folder on the Mac. **Run every `tools/...` command from inside it**
(`cd ~/Documents/Pi4B_HeadUnit` first; from anywhere else you get *No such file or directory*).

| What | How | Needed for |
|---|---|---|
| Python 3 and git | Xcode command line tools: `xcode-select --install` | everything |
| Homebrew tools | `brew install age gh` | encrypted diagnostics / track uploads (`age`); optional GitHub CLI (`gh`) |
| Your **GitHub SSH key** | `ls ~/.ssh/*.pub` (have one?) or `ssh-keygen -t ed25519 -C "macbook"`; `pbcopy < ~/.ssh/id_ed25519.pub`; add it at github.com/settings/keys (*New SSH key*, type *Authentication*); check: `ssh -T git@github.com` | pushing releases, reading uploaded diagnostics (`--github`) |
| Your **release key** | `ssh-keygen -t ed25519 -C "headunit-release" -f ~/.ssh/headunit_release`; its `.pub` line goes in `config/release-signers` (section 6) | publishing updates |
| A key for each head unit | `python3 tools/push-maps.py --setup-key --host miata-headunit.local` (SSH login over Wi-Fi turned on in the car first) | no password prompts for every push |
| The map tools | section 2 (`python3 -m venv hu-maps`, `pip install pyvalhalla==3.9.1 osmium`) | building routing, search and tracks |

## 1. Install: pick one way

### A. Ready-to-flash image (recommended)
**Which file.** `tools/build-images.sh <version> [--hudiy ~/Downloads/hudiy_installer.tar.gz]` builds every
vehicle's card from the signed release `v<version>` into `out/` (about a minute each; details under
*Building the images* below):

| Vehicle | Card | What it's set up for |
|---|---|---|
| 1997 Mazda Miata | `out/headunit-miata-<version>.img.xz` | tier 3: CarPiHAT, radio, whole-US maps, Waveshare 7.9" |
| 1997 Ford F-250 | `out/headunit-f250-<version>.img.xz` | tier 3: CarPiHAT, radio, whole-US maps, Waveshare 7.9", diesel first at gas stations, 60 s key-off delay |
| 2017 Nissan Frontier | `out/headunit-frontier-<version>.img.xz` | tier 3: 7" 1024x600 Orient Display, backup camera, steering-wheel controls, Texas + neighbours maps |

Each comes in two kinds: the plain one (fine to share; you add the Hudiy installer) and
`...-with-hudiy.img.xz`, which already holds your licensed Hudiy installer - **keep that one private**,
never upload it. Each card carries its own step list in `bootfs/headunit/README-FIRST.txt` (the same
steps as here, for that vehicle and kind of card).

1. **Flash** with **Raspberry Pi Imager**: *Choose OS → Use custom*. When Imager offers **OS
   customisation, choose No**. The image sets everything itself, and Raspberry Pi's setup wizard never appears:
   - user **headunit**, desktop logged in automatically
   - United States, American English (`en_US.UTF-8`), time zone America/Chicago, US keyboard
   - network name `<vehicle>-headunit` (for example `miata-headunit.local`)
2. **Before you eject**, open the **bootfs** drive → `headunit/headunit.conf` and set:
   - `HU_PASSWORD` - **your own password** (otherwise it's `headunit`; first boot warns about that in its log)
   - `WIFI_SSID` / `WIFI_PSK` - home Wi-Fi for the first boot
   - `HOTSPOT_SSID` / `HOTSPOT_PSK` - your phone's hotspot (optional: updates and live traffic away from home)
   - `HUDIY_ORDER="#…"` - your Hudiy order number. Hudiy's installer asks for it and checks it online (its
     license check); first boot answers that for you. Without it Hudiy (CarPlay / Android Auto) isn't installed.
   - plain card only: put `hudiy_installer.tar.gz` from your order email (not unpacked) in `headunit/hudiy/`
   - bench monitor instead of the car's screen: `DISPLAY_TYPE=monitor`

   Every password and the order number are erased from the card once they're used.
3. **Boot the Pi on the bench**, within range of Wi-Fi. The first power-up sets up the user and region, then
   reboots. The second boot installs Hudiy, then the add-ons, and reboots into Hudiy; the map picture downloads
   in the background afterwards (CarPlay / Android Auto starts by itself). This takes **15–45 minutes**. The
   log is `bootfs/headunit/firstboot.log`.
4. **Routing and search** (`valhalla_tiles.tar` + `search.sqlite`: about 20 GB for the whole US, a few GB
   for Texas + neighbours) are built on your computer and don't download by themselves - until they're on
   the head unit there's no search and no routes. Either:
   - over Wi-Fi: *Settings → Developer → SSH login over Wi-Fi: On*, then
     `python3 tools/push-maps.py HEADUNIT_MAPS --host <vehicle>-headunit.local` (see section 2), or
   - a USB stick formatted **exFAT** (FAT32 can't hold the 20 GB routing file) with the `HEADUNIT_MAPS`
     folder at its top: plug it in and it's imported by itself (*Settings → Maps* shows it).
5. **Optional, any time:**
   - live traffic: *Settings → Driving → Traffic → TomTom key* (free at developer.tomtom.com); a head start
     from your past drives: `traffic-seed.json` at the top of a USB stick (see *Traffic* in section 3)
   - GPS (Adafruit Ultimate GPS): a **CR1220 coin cell** in its holder keeps its clock and satellite data
     while parked, so it finds itself in seconds and sets the Pi's clock right at the start; mounted inside
     the dash, an **external active antenna** (Adafruit 960 + the 851 SMA-to-u.FL adapter) on top of the
     dash makes the position far steadier. The receiver reports the antenna, and with it (and a good fix) the
     map believes the GPS sooner: leaving the highway for the frontage road shows on the next fix or two
     instead of the arrow staying on the highway, and the reroute starts from the right road. WAAS
     corrections are turned on too (`SBAS_OFF=1` in headunit.conf to leave them off)
   - Frontier: teach it the steering-wheel buttons (*Steering-wheel controls* in section 3); the backup
     camera needs nothing - it shows in reverse with the key on
6. **Miata / F-250 before the CarPiHAT is fitted.** Their cards are set up for it (tier 3), and the head unit
   works without it too, with the Pi on a switched (key-on) USB-C supply:
   - it runs while the key is on and loses power at key-off - safe: settings are written whole or not at all,
     everything reaches the SD card within ~3 s, and the file system repairs itself (`23-power-safe`)
   - it restarts if cranking the engine drops the power
   - the clock comes from the GPS (its coin cell) or internet time, since there's no clock chip yet
   - the screen dims at sunset instead of with the headlights
   Fitting the CarPiHAT later needs no setting changes: the card already expects it (Miata wiring:
   `docs/Miata_CDX-F5710_Harness_to_CarPiHAT.pdf`).
7. Password later: *Settings → Developer → Open terminal*, then `passwd`.
8. **After the first boot** (car and Mac on the same Wi-Fi, *Settings → Developer → SSH login over Wi-Fi: On*):

   | Step | Command or place |
   |---|---|
   | Routing, search and (Miata) the race tracks | `python3 tools/push-maps.py HEADUNIT_MAPS --host miata-headunit.local` (only the tracks: `--only tracks`) |
   | Diagnostics and track uploads to your private repo | `tools/get-diag.sh --setup-upload miata-headunit.local`, then the deploy key on GitHub (section 5) |
   | Live traffic | *Settings → Driving → Traffic → TomTom key* |
   | A TSD rally route (Miata) | `python3 tools/push-tsd.py my-rally.csv --host miata-headunit.local` (section 3, *Track mode*) |
   | Check everything | *Settings → Developer → Collect diagnostics*, then `tools/get-diag.sh miata-headunit.local` |

**Building the images.** `tools/build-images.sh <version>` (above) is the normal way. By hand:
download *Raspberry Pi OS (64-bit) with desktop* (`.img.xz`) into `out/cache/`, then
```bash
python3 -m pip install pyfatfs
python3 image/make-image.py --base out/cache/<raspios file>.img.xz --vehicle miata --tier 3 --release <version> [--hudiy <installer>] [--splash private/boot-splash.png]
```
(No Python? `./image/build-image.sh` takes the same options and runs it in Docker.)
Only the FAT boot partition is edited: the project goes to `bootfs/headunit/package`, along with a
one-time `firstrun.sh` hook in `cmdline.txt`, `headunit.conf` and `README-FIRST.txt`.

**Hudiy and CarPlay follow the map skin:** with *Settings → Driving → Skin Hudiy with the map skin* on
(the default), Hudiy's own screens take the skin's colors and a matching background picture, and CarPlay /
Android Auto switch to their night look for the dark skins and day look for Sunset Junction. It's applied
every time Hudiy starts and right away when you pick a skin (backgrounds at Hudiy's next start).
CarPlay's own screens are drawn by the iPhone, so beyond day/night they can't be restyled.

**Your own boot picture:** `make-image.py --splash my-picture.png` shows it (centered on black) instead of
the Raspberry Pi logo and rainbow screen. It's stored only on the card (`bootfs/headunit/boot-splash.png`),
never in the project. To change it later, replace that file and run `sudo /opt/headunit/setup.sh --only 25-bootsplash`.

**Blank screen or something not working?** Put the SD card in your computer and open
`bootfs/headunit/diag.txt`: about 90 s after every boot the Pi writes a report there (screens, what's
running, failed services, recent errors). Passwords and the Hudiy order number are left out. Delete
`bootfs/headunit/collect-diagnostics` to stop the reports; create an empty file with that name to turn them
back on. While first-boot setup runs, a terminal window on the desktop shows its progress. The offline map
download starts in the background after setup (Settings → Maps shows progress), so Hudiy doesn't wait for it. Desk monitors larger than 1920×1080 (Hudiy's limit) are switched to a mode that fits when
`DISPLAY_TYPE=monitor`.

Country, language (10 languages: English, Spanish, Chinese, Tagalog, Vietnamese, Arabic, French,
Korean, Portuguese, Hindi) and time zone can be changed any time in *Head Unit Settings → Region &
language*. The head-unit screens and spoken directions switch right away; the Raspberry Pi desktop and
Hudiy pick up the language at the next start. Translations are in `apps/common/i18n.json`.

### B. Stock Raspberry Pi OS + setup script (to see each step)
1. Flash **Raspberry Pi OS (64-bit) with desktop** using Imager (here, do use Imager's OS customisation for user, Wi-Fi and region).
2. Install Hudiy following its email instructions.
3. Copy this folder to the Pi and run:
```bash
sudo ./setup.sh --vehicle f250 --tier 2          # or: --vehicle miata, --tier 1|2|3, --region us
```
`setup.sh` runs the short, commented stages in `setup.d/` in order:

| Stage | What it changes |
|---|---|
| `10-packages` | apt packages (mpd, gpsd, espeak-ng, hfsplus…) and a Python venv with pyvalhalla |
| `20-display` | screen setup: the Waveshare 7.9" uses the panel's own timing (EDID; `DISPLAY_FORCE_MODE=1` forces 400x1280), rotation (console + kanshi) on either HDMI port, touch mapped to the port the screen is on, no blanking, desktop autologin; `display.txt` in the SD card's headunit folder switches the screen type when nothing shows; *Settings → Display → Screen rotation* turns it 0 / 90 / 180 / 270° (touch follows, kept). Touch is turned with the picture by libinput's calibration matrix in labwc's settings (labwc turns only the picture); *Settings → Developer → Touch test* checks it with five taps and fixes a turned, mirrored or shifted touch (`DISPLAY_TOUCH_MATRIX`) |
| `23-power-safe` | for a key-off that cuts the power without a shutdown (no CarPiHAT yet, or its constant 12 V lost): written data reaches the SD card within ~3 s (default up to 30 s), the system log is flushed every 15 s, the file system repairs itself at the next start; the head unit's own settings, Hudiy's and the desktop's are written whole or not at all (`bin/hu_safe.py`), the usage log is flushed every 2 s, and the boot-time diagnostics report goes onto the SD card's boot partition in one quick copy |
| `25-bootsplash` | your boot picture as the Plymouth boot screen (if you supplied one), no rainbow screen |
| `30-power` | `gpio-poweroff` hold pin, I2C off (GPIO3 is the ignition sense), power daemon; optional screen-on output (`SCREEN_GPIO`: on at boot and key ON, off at key OFF) |
| `40-audio` | USB audio output preferred over HDMI (WirePlumber rule) |
| `45-dimmer` | screen dimmer service (backlight, HDMI DDC/CI, or overlay), backlight permissions, i2c-dev |
| `47-fan` | the cooling fan (4-pin PWM, e.g. Noctua NF-A6x25 PWM on the switched 12 V): the Pi's PWM hardware at 25 kHz on GPIO19 (pin 35), the tach on GPIO6 (pin 31); `bin/hu-fan.py` runs it at 30 % (always moving the air in the enclosure) up to 50 °C, faster to 100 % at 70 °C, and checks it really spins; `FAN=0` turns it off |
| `50-gps` | gpsd with USB auto-detect: the VK-162 (u-blox), the Adafruit Ultimate GPS USB (CP210x, missing from Debian's list), PL2303 pucks and any receiver named GPS; another one: `GPS_USB=1234:abcd` (its id from `lsusb`); each receiver set to GPS + GLONASS + Galileo when plugged in (`GPS_SYSTEMS`; the VK-162 can only use one, so it stays on GPS) |
| `60-media` | iPod/USB auto-mount (read-only) + MPD as a user service |
| `70-radio` | RTL-SDR (tier 3 only) |
| `80-nav` | data folders, bridge service, map updater, a two-line sudoers rule |
| `85-updates` | signed software updates from GitHub: check timer, Wi-Fi hook, install-at-key-on + rollback services |
| `75-camera` | backup camera (Frontier): v4l/GStreamer, `/dev/hu-rearcam` for the USB capture stick, set to NTSC |
| `77-swc` | steering-wheel controls (Frontier): SPI on, `python3-spidev`, `headunit-swc` service |
| `90-hudiy` | adds a **Drive** menu to Hudiy (Map, Music, Radio, Head Unit Settings); Android Auto GPS → gpsd; Hudiy starts on the offline map (and its home button goes back to it); *Settings → Driving → Start on the map* switches that off. When a phone connects (CarPlay / Android Auto), the map stays in front with the phone running behind it, the phone's next turn (while Apple Maps / Google Maps / Waze guides on the phone), now playing and calls shown on the map (the caller named from the phone's own contacts by the exact number), and a phone button to bring CarPlay up (*Settings → Driving → When a phone connects*); Hudiy reads the phone's contacts through a small clean-up (`lib/hu-vcf-filter.c`): contacts with neither a number nor an address left out and blank numbers taken off, so its call screen names the right caller (`HUDIY_CONTACTS_FILTER=0` turns it off) |

Every stage can be run again safely: system files are only edited inside `# >>> headunit:` blocks.
To redo one stage: `sudo /opt/headunit/setup.sh --only 20-display`.
To change settings later: edit `/etc/headunit/headunit.conf`, then re-run `sudo /opt/headunit/setup.sh`.

---

**Day and night skins:** *Settings → Map skin → Day and night skins* picks one skin for daylight and one
for after dark. The head unit works out sunrise and sunset itself from the GPS position and the clock
(no internet needed) and switches the map, the head-unit screens and Hudiy (and with it CarPlay /
Android Auto's day or night look) at those times. The change glides over about 2 seconds instead of
blinking: the map's colours slide to the other skin's while the menus fade along, and the labels and icons
fade out and back in with the other skin's fonts (the map isn't reloaded). Hudiy and CarPlay switch at once.

## 2. Maps (whole US or Texas + neighbors; update any time)

There are two kinds of map data:

| Data | Made where | How to update |
|---|---|---|
| **Map display** (the themed picture) | Downloaded by the Pi from the daily OpenStreetMap build at Protomaps, cut to your region | *Settings → Maps → Update maps now* on Wi-Fi, or `sudo systemctl start headunit-update-maps` |
| **Routing + search** | Built on your Mac or PC (too heavy for the Pi) | `maps/build-routing.py`, then `tools/push-maps.py` over Wi-Fi (or a USB stick) |

Building routing + search on a computer:
```bash
python3 -m venv hu-maps && source hu-maps/bin/activate      # Windows: hu-maps\Scripts\activate
pip install pyvalhalla==3.9.1 osmium
python3 maps/build-routing.py --region texas-plus           # TX, LA, OK, NM, AR (about 30-60 min)
python3 maps/build-routing.py --region us                  # whole US: use the Windows PC (16 GB+ RAM, a few hours)
```
The routing data has the **ground's height along every road** built in (for *Less stops* and hills, below): the
first build downloads the terrain (SRTM, about 10 GB for the whole US, 2-3 GB for texas-plus) into
`hu-maps-work/heights` and keeps it for the next builds. A dropped download: run the same command again - it
continues, without building the routing graph again. `--no-heights` builds without (routing as before, no hills).

**Land cover for scenic routes** (once, then kept): from https://www.mrlc.gov/data download *Annual NLCD → Land
Cover (LndCov) → CONUS*, the newest year (a GeoTIFF, about 1-2 GB, or its .zip), put it in `hu-maps-work/landcover/`,
and `pip install tifffile imagecodecs numpy` in the map environment. The next `build-routing.py` run makes
`HEADUNIT_MAPS/landcover.bin` from it, cut to the region (a few hundred MB for the whole US), and it goes to the head
unit with the rest (`tools/push-maps.py ... --only landcover` sends just it). Only the lower 48 states are covered.
**Search near you:** a name search ("heb", "walmart") lists the closest matches around the car (or the city /
ZIP typed: "walmart conroe"): it starts 5 miles out and widens (10, 15, 20, ...) until it finds one, up to
*Settings → Maps → Search radius* (5–50 miles, 20 unless changed); a place whose name has the words
typed comes before a closer partial match; nothing within the radius: the closest farther away, marked.
"heb" also finds H-E-B (stored as the letters h e b). The head unit makes a small side index of places per
~3-mile square once, in the background, so this stays quick on the whole-US search data.

Search finds places and businesses by name, streets, and street addresses ("1234 N Main St, Conroe"):
house numbers mapped in OpenStreetMap exactly, others estimated between their neighbors, otherwise
the street. `--no-addresses` leaves addresses out for a smaller download. A run that stops after the
routing graph is built reuses it next time, so adding addresses later only rebuilds search.

**Route choices:** after Go, every way there is drawn on the map at once - the fastest, the map's other
routes, *Less stops* and, with plate-camera data, the one with the fewest cameras - each with its time
on its line and a card on the left (time, distance, stops, cameras, minutes longer than the fastest).
The one your saved settings prefer is picked; tap a line, its time or its card to pick another, then
**Start**. While the car is moving, Start goes by itself after 10 seconds. Routes that turn out the same
are shown once with both names, and reroutes keep to the kind of route you picked.
*Settings → Driving → Route choices* off makes Go start right away, as before.

**Route style:** the Go sheet has a **Fastest / Less stops** button (it's remembered, and reroutes keep
it). *Less stops* is for a stick shift: it compares the fastest route and its alternatives with routes
that avoid turns and prefer highways, counts the traffic lights, the likely stops (entering or crossing
a bigger road) and the turns on each, and takes the one with the fewest, as long as it's at most 50 %
longer. After you press Go it says how it compares, e.g. "8 fewer stops, 3 min longer". To make
*Less stops* the default for a car, add `ROUTE_STYLE=manual` to `/etc/headunit/headunit.conf`.

**Less stops and hills:** with routing data that has heights (above), *Less stops* also looks at the slope you'd
wait on at each stop - the last 50 m before a stop sign, a traffic light, or a left turn where you may wait for
a gap - in the direction you drive. A stop on a climb (a hill start) costs extra: 10 s for every % above 4 %
(40 s at 8 %, at most 80 s from 12 %); a stop you come *down* to (3 % or more) counts half. Lights count half
of that (green about half the time), left turns without a sign or light 30 %. When the best route still has a
hill start, the head unit asks again with that approach left out, so a way round it can be found. After Go it
says e.g. "Less stops: 1 fewer hill starts, 1 min longer". This is the *Balanced* strength; `HILL_STOPS=light`
(hills only break ties), `strong` (steep hill starts, 8 % and more, avoided whenever a route within the 50 %
exists) or `off` in `/etc/headunit/headunit.conf` change it. *Fastest* is never changed by hills.

**Scenic routes:** the style button on the Go sheet goes **Fastest → Less stops → Scenic** (remembered, and
reroutes keep it). *Scenic* takes the prettier way, at most 50 % longer than the fastest. Every 50 m of a route
gets a score from four things:

| | Balanced (F-250, Frontier) | Driver's roads (Miata) | From |
|---|---|---|---|
| Curves | 35 | 45 | the road's shape: bends of 175 m radius and tighter, tight ones count more (like roadcurvature.com); turns onto another road don't count |
| Nature | 30 | 10 | the USGS land-cover map: water within ~150 m counts most, then woods / brush / prairie / rock, then fields and parks |
| Road character | 20 | 20 | no freeway, not built up, no traffic light close by |
| Hills | 15 | 25 | climbing and descending, from the heights in the routing data |

The head unit compares the fastest route and its alternatives, the same with freeways avoided, the shortest,
and routes bent through points to either side of the straight line (so a lake road a few miles off is found),
and takes the best score - a little less for every extra minute. After Go it says e.g. "Scenic: 18 mi of scenic
road, 12 min longer"; in the route choices the Scenic card shows its scenic miles. `SCENIC_STYLE=balanced` or
`driver` in `/etc/headunit/headunit.conf` picks the weights. Without the land-cover file (below) nature is left
out and the rest counts for its share; without heights in the routing data, the same for hills.

**Privacy: avoid license-plate cameras.** The Go sheet also has **Avoid Flock**: routes then go around
the known Flock Safety cameras (or every plate reader: *Settings → Maps → Avoid license-plate cameras*,
which cycles Off / Flock only / All plate cameras), and the cameras show on the map. The cameras come
from OpenStreetMap, where volunteers (mostly the DeFlock project) map them: the head unit downloads
the list for your map region itself over Wi-Fi (*Update* in that setting, and once a week while it's
on), or it comes with the search data (`maps/build-routing.py`, `maps/add-fuel.py`). A route passing
a camera is asked for again with that spot left out, a few times, as long as it stays at most twice as
long; after Go it says how many it avoided, and if one can't be avoided (at the start or destination,
or the only road) it says that too. A camera nobody has mapped yet can't be avoided, so treat it as
"fewer known cameras", not a guarantee.

**Gas stations** come from the same search data: every gas station is an icon on the map (from zoom 11,
in the skin's own colours; a small **D** = known to sell diesel). Tap one for Go. *Places → Gas* (or
typing *gas* in Search) lists the ones along the route ahead, then the nearest; going to one while on a
route offers *Continue to …* when you get there. The F-250 profile has `FUEL=diesel`, which lists
stations known to sell diesel first. Search data built before this has only the *named* stations
(they work right away). To get every station with its brand and diesel without rebuilding search,
inside the map-building environment (`source hu-maps/bin/activate`, `pip install osmium`):
`python3 maps/add-fuel.py HEADUNIT_MAPS`, then `python3 tools/push-maps.py HEADUNIT_MAPS --only search --host ...`.

Send the resulting `HEADUNIT_MAPS` folder to the head unit over Wi-Fi (same network as the computer;
on the head unit turn on *Settings → Developer → SSH login over Wi-Fi* first):
```bash
python3 tools/push-maps.py --setup-key --host miata-headunit.local     # once: no password prompts after this
python3 tools/push-maps.py HEADUNIT_MAPS --host miata-headunit.local   # f250-headunit.local, frontier-headunit.local, or an IP
```
It shows percent, speed and time left, continues where it stopped if Wi-Fi drops (or if you run it
again later), and installs the files when they're all there; routing and search work right away.
Windows: same commands with `python` (uses the ssh built into Windows 10/11; Python 3.12 or newer).
To build on the Windows PC while the project stays on the Mac: turn on File Sharing on the Mac (share the
project folder over SMB), map it on Windows (e.g. `net use Z: \\<mac-name>.local\Pi4B_HeadUnit`), and run
`python Z:\maps\build-routing.py ...` and `python Z:\tools\push-maps.py ...` from a folder on the PC's
own drive (the build is much faster on a local disk); copy the finished folder back with
`robocopy HEADUNIT_MAPS Z:\HEADUNIT_MAPS /E /Z`.
Or copy the folder onto any USB stick and plug it into the head unit: it imports by itself. Sizes (estimates): texas-plus is about 3–6 GB in total, and the whole US is about
30–45 GB (the 256 GB card in tier 3). Regions are defined in `maps/regions.json`.

---

## 3. Wiring

Full harness pinouts and the parts for each tier are in the parts-list spreadsheet (tabs *Wiring F-250* and
*Wiring Miata*). Car screens connect to **HDMI 0**, the micro-HDMI port next to the USB-C power socket
(`DISPLAY_TYPE=monitor` works on either port). Before connecting anything, **meter every factory wire** with the key
off, the key on, and the lights on.

**Tiers 1–2 (relay module)**

| Pi pin | Use |
|---|---|
| GPIO3 (pin 5) | ACC / ignition sense from the optocoupler (active low). It also wakes a halted Pi |
| GPIO4 (pin 7) | Dash-light sense (night dimming) |
| GPIO26 (pin 37) | Power hold → relay module CH1 (`gpio-poweroff`; drops only after a clean halt) |
| GPIO27 (pin 13) | Amp remote turn-on → relay CH2 |
| GPIO22 (pin 15) | Power antenna → relay CH3 (raised only while the radio plays) |
| GPIO5 (pin 29) | Reverse sense (Frontier) → shows the backup camera through Hudiy's API |

**Tier 3 (TJD CarPiHAT)** uses the HAT's own pins (from its
[Quick Start Guide](https://github.com/gecko242/CarPiHat/wiki/Quick-Start-Guide)), already set for tier 3 in
`config/tiers.conf`: ignition sense GPIO12 (high = key on), power latch GPIO25, illumination GPIO13, 12 V outputs
OUT_0 = GPIO27 (amp remote) and OUT_1 = GPIO22 (power antenna), reverse GPIO7, and its real-time clock on I2C
(DS1307 on boards v0.4–0.6; `RTC=ds3231` for a v0.3 board, `RTC=none` without one). The ignition wire switches the
HAT's 12 V supply on by itself, and the Pi keeps the latch until it has shut down.

The Miata's plugs, from its Sony CDX-F5710 harness (the full guide with fuses, order and checks:
`docs/Miata_CDX-F5710_Harness_to_CarPiHAT.pdf`; the plug drawing: `docs/CarPiHAT_Main_Loom_Miata.png`). **Match the
numbers moulded on each plug and printed on the board**, not left / right:

| Plug | Pin | CarPiHAT | Wire (Sony pin) |
|---|---|---|---|
| Main loom (6-pin) | 1 | Ground | Black (8) - connect first |
| | 2 | Illumination (GPIO13) | Orange / white (14) |
| | 3 | 12 V constant | Yellow (16), 5 A inline fuse |
| | 4 | Ground | the fan's black (its own ground pin) |
| | 5 | 12 V switched (GPIO12) | Red (7), 1 A inline fuse; the fan's yellow spliced into it after the fuse |
| | 6 | Reverse (GPIO7) | not used (the reverse-light wire, for a camera later) |
| AUX OUT (4-pin) | 2 | OUT_0 (GPIO27) | Blue / white (5) → the amp's REM |
| | 4 | OUT_1 (GPIO22) | Blue (6) → power antenna (relay if it draws over 1 A) |

The cooling fan (Noctua NF-A6x25 PWM) is power only, all from the main loom: black to pin 4, yellow spliced into the
red wire after its 1 A fuse (so it runs only with the key, and the fuse covers it), green and blue insulated and
left unconnected (with no speed signal a Noctua runs at full speed). Two fans: both yellows into the same splice,
both blacks joined into one wire to pin 4. For speed control later: blue to the Pi's pin 35 (GPIO19), green to
pin 31 (GPIO6) through a 1 kΩ resistor; the head unit is already set for it.

Speakers don't go to the CarPiHAT (it has no amplifier): Pi USB → Behringer UCA202 → BOSS R1002 → door speakers
(white and grey pairs; the black-striped wire is −). Cap and tape the rear pairs (green, violet) and the light-blue
phone-mute wire. The amp gets its own fused feed from the battery and its own chassis ground.

How the power sequence works:
- Key on: the relay latches (or the CarPiHAT switches on) and the Pi boots. The amp switches on 6 seconds later, so
  there's no pop.
- Key off: the amp cuts out right away, then a countdown starts. It's **60 s on the F-250**, so a stall, restart or
  long glow-plug wait doesn't power-cycle the head unit, and **20 s on the Miata**. When the countdown ends, the Pi
  shuts down cleanly and then releases its own power.
- The power daemon only arms after it has seen the key **on** once, so a Pi on the bench never shuts itself off.
- **Bench testing without the ignition wire:** set `POWER_MODE=none`.

---

### Screen dimming (all vehicles)
Head Unit Settings → **Display**: a brightness slider, or auto-dim with separate **Day** and **Night**
levels that switch on the dash-light (headlight) wire - or, until that wire has been seen on once (no
CarPiHAT yet, or it isn't connected), at sunset and sunrise where the car last had a GPS fix. The switch
eases over 2.5 seconds instead of jumping (backlight and overlay; over HDMI DDC it changes in one step);
moving the slider applies at once.
`hu-dimmer` picks the best method each screen supports:

| Screen | Method | What it changes |
|---|---|---|
| Raspberry Pi Touch Display 2 | backlight (`/sys/class/backlight`) | the real backlight |
| HDMI screen that answers DDC/CI (likely the Orient Display; checked at startup) | `ddcutil setvcp 10` | the screen's own backlight |
| Anything else (Waveshare 7.9") | click-through black overlay above all apps, including Hudiy and CarPlay | the picture (taps pass through) |

Backlight methods go down to 5%; the overlay stops at 20% so the screen never goes unreadably black.

### Traffic (all vehicles)
Head Unit Settings → **Driving → Traffic** (on by default). Routes, route choices and arrival times use
traffic, from the best source there is right now (`bin/hu_traffic.py`):

| When | Speeds used |
|---|---|
| Internet during the drive (phone hotspot; home / work Wi-Fi at the start) | **Live**: TomTom's traffic flow along the route ahead, and TxDOT DriveTexas closures |
| No internet | **Predicted** for this hour of the week, from every speed seen before: each TomTom answer and the car's own GPS speed on the roads it drives |
| Always | DriveTexas closures downloaded earlier, until their end time |

Live wins over the prediction for 15 minutes after it's fetched. Every 5 minutes on the way the route is
worked out again: a way at least 2 minutes (and 8 %) faster is taken and announced; otherwise the arrival
time follows the traffic. The speeds go into `traffic.tar` (Valhalla's live-traffic file, one speed per road
direction, made sparse beside the routing data in `/var/lib/headunit/traffic`), so no map rebuild is needed.

- **TomTom key** (free at developer.tomtom.com): Settings → Driving → Traffic → *TomTom key*. Kept in its own
  file, never in the settings, the API or the diagnostics. Without one: closures and predictions only.
  At most 15,000 TomTom questions a month and 600 a day (`TRAFFIC_TOMTOM_MONTH` / `TRAFFIC_TOMTOM_DAY` in
  headunit.conf); one question covers a whole road segment.
- **What's kept**: an average speed per road and hour of the week (no trips). *Forget history* clears it.
- **A head start from Google Maps Timeline** (your past drives): export it on the phone (Google Maps >
  Settings > Personal content > Export Timeline data), then on your computer
  `python3 tools/timeline-traffic.py Timeline.json HEADUNIT_MAPS/valhalla_tiles.tar -o traffic-seed.json` and
  `python3 tools/push-traffic.py traffic-seed.json --host miata-headunit.local` (or copy traffic-seed.json to
  the top of a USB stick and plug it in). Only per-road, per-hour speeds leave your computer.

### Focus mode (all vehicles)
*Settings → Driving → Focus mode while driving* (on unless `FOCUS_MODE=0`). After about 5 seconds above 10 mph the
map keeps only what helps while moving: the next turns, the speed with the road's speed limit (from the map data),
the arrival time, music and call buttons. Search and every setting stay available. Dropping a pin, the phone's
address book, changing saved places and Hudiy's call screen say *Available when stopped* (or tap the mic). It goes
back to normal after 30 s stopped. Why: what distracts on a car screen is reading and typing, not a glance at a map.

### G-force meter (all vehicles; on by default in the Miata)
*Settings → Driving → G-force meter*: a dot on the map for the force you feel in the seat (braking pushes it up,
speeding up down, a corner to the side), with a 6-second fading trail so a corner draws its shape; rings at 0.25,
0.5 and 0.75 g, green, then amber past 0.5 g and red past 0.7 g. It's worked out from the GPS (speed change ahead, speed × turning rate sideways), so it runs about a
second behind and needs no extra sensor. While it's switched on it stays on screen; with no GPS fix it waits, grey,
in the middle.

### GPS
The head unit uses any USB GPS (section 1, `50-gps`). With the **Adafruit Ultimate GPS** and its **external antenna**
(Adafruit 960 + the 851 adapter, on top of the dash) it switches to a **precise mode** once the fix is good (6+
satellites, accuracy within 15 m): the map trusts it sooner and tighter, so a frontage road or a feeder shows on the
next fix or two; WAAS corrections are on (`SBAS_OFF=1` to leave them off). A **CR1220 coin cell** keeps its clock
and satellites while parked. Fix rate: **1 a second** for driving, **10 a second in track mode** (the most this
receiver does; WAAS only works at 5 a second or slower, so it's off while track mode runs). The track screen's chip
shows the rate really arriving (amber below 4). A faster receiver (u-blox NEO-M9N, up to 25 a second, four satellite
systems) isn't supported yet.

### Track mode (Miata: `TRACK_MODE=1`)
Lap timing on a circuit, run timing at an autocross or a RallyCross, stage rally with pace notes, and TSD rally,
with the GPS at its fastest (the Adafruit at 10 fixes a second while track mode is on). Start it from the card that
comes up when you drive slowly into a road course or kart track on the map, by saying "track mode" / "autocross" /
"rallycross" / "stage rally" / "road rally", or from Settings → Driving → Track mode. Every screen:
[`docs/screenshots`](docs/screenshots/README.md).

- **Circuit**: the start/finish line is set once per track and kept - parked on it, *Set it here*; or tap where
  it crosses the track's outline. Then: the lap clock, the **live delta** against your best lap at the same spot
  on the track (a green / red bar) and your **speed there against the best lap's**, split times against the last
  and the best lap, **mile splits** (each mile against the same mile last lap), last / best / all-time laps, the
  lap time big for 4 s at the line, and lap and split times said out loud. Split points are put at the end of the
  big straights after the first lap (*Splits* moves them). *Pit / pause* skips timing until the next time over the line.
- **Autocross**: stop at the start lights, *Set start*; the timer starts when you go. The first run is kept when
  you stop: tap where the finish lights were on your own line (or tap *Finish* / say "finish" as you cross them)
  and its time is worked out from the recording. Runs after that are timed start to finish.
- **RallyCross** (SCCA-style: autocross on dirt or grass): start and finish set the same way as autocross. After
  each run, add its **cones** (+2 s each; Settings → *RallyCross penalty per cone*) or mark it **off course (DNF)**,
  then *Save run*: the runs are listed raw / penalty / total and ranked by the total, which is what's said out loud.
- **Stage rally** (point-to-point stages on closed roads): make a stage **from the map** (tap its start, then its
  finish: the road between them, from the routing) or **by driving it** once slowly (*New by driving*). Its **pace
  notes** are worked out from the road's shape (`bin/hu_pacenotes.py`): corners graded **1 (slowest) to 6
  (fastest)** by their radius, hairpins and squares, *tightens* / *opens* / *long*, and the distance to the next
  corner the way co-drivers call it ("100", "into"). A **recce** (drive it slowly) improves them with your actual
  line; on a recce, **hold the mic button** and say a note at its spot ("caution, ruts") - your own recording is
  played there on every run, after the auto note or in its place (*Notes*: play, delete, grade a corner up or down).
  A **timed run** starts as you cross the start line and ends at the flying finish: stage time, live delta, splits
  and progress on the left, the next note big on the right, each note spoken about 4 s before its corner at your
  speed (Settings → *Pace notes*, *Call notes*). Before the first timed run of a session you confirm the stage is
  **closed to traffic** - on open roads use TSD instead. Voice notes stay on the head unit: never uploaded, never
  in the diagnostics.
- **TSD rally** (time-speed-distance, public roads at legal speeds): how many seconds **early or late** you are
  against the ideal time at the CAST (set average speed), with how much faster or slower to drive, a calibrated
  **odometer**, a GPS **rally clock** to the second, **checkpoints** (button, or say "checkpoint") and **free zones**.
  Three ways: a **route file** switches CAST, free zones and known checkpoints at their mileage by itself (type the
  route book into a spreadsheet like `tools/tsd-route-example.csv`, then `python3 tools/push-tsd.py my-rally.csv
  --host miata-headunit.local`, or put it in a `tsd` folder on a USB stick); the **keypad** sets CAST as you go
  (and overrides a route file); or **no CAST**, just for fun - the odometer, the clock and checkpoint times. An
  **odometer check** (*Odometer / clock* → enter the official mileage at a known spot) calibrates the odometer and
  is kept for the next rally (Settings → *TSD odometer*). The checkpoints and their deltas are in the session's README.
- **While it's on**: no spoken directions, rerouting or traffic checks; calls and phone alerts are hidden and
  silent except from your **emergency contacts** (Settings → Driving → Track mode).
- **The tracks**: every road course and kart track in OpenStreetMap (`maps/build-tracks.py`, made with the maps;
  `tools/push-maps.py HEADUNIT_MAPS --only tracks` sends just them). Many have no name in the map: they show as
  "Race track". Your lines, split points and best laps are kept on the head unit.
- **Sessions**: every fix is saved as it comes; at the end, files for your analysis app - `.vbo` (RaceChrono, VBOX
  Circuit Tools), `.csv` (RaceRender, spreadsheets), `.gpx`, `.nmea` and the laps (`.json`); pick your app in
  Settings and the README in each session says which file to open. Uploaded to your private repo, encrypted for
  your Mac (the diagnostics' set-up), and copied to a HUEXPORT stick. On the Mac: `tools/get-track.sh --github`,
  `tools/get-track.sh --usb /Volumes/HUEXPORT` or `tools/get-track.sh miata-headunit.local` → `track-sessions/`.
- **How exact**: the moment the line is crossed is worked out between fixes, so laps are good to a few hundredths
  of a second with 10 fixes a second and a clear sky. It's informal timing - an autocross's own lights decide.

### Voice commands (all vehicles)
The **mic button** at the top of the map's right-hand buttons: tap it, wait for the beep, say it. It stops by
itself when you stop talking (tap again to stop sooner). Music and CarPlay audio dip while it listens.

| Say | It does |
|---|---|
| "There's traffic ahead, avoid all major roads" | a new route around the next ~2 miles of this one, off the big roads |
| "Traffic ahead" / "There's a wreck ahead" / "Find another way" | a new route around the next ~2 miles |
| "Avoid major roads" / "highways" / "tolls" / "dirt roads" / "ferries" | keeps off them for the rest of this trip (reroutes too) |
| "Stop avoiding highways" / "Use all roads" | takes them off the list (all of them: back to normal) |
| "Switch to scenic" / "Less stops" / "Fastest route" | the route style, now (no route going: for the next one) |
| "Reroute" / "Cancel the route" / "Undo" | Undo puts the route back as it was before the last command |
| "How long until I get there?" / "What time will I get there?" / "How far is it?" | said out loud and shown |
| "What's my next turn?" / "What road is this?" | the same |

After a route change it says what it did and what it costs ("Avoiding major roads, 4 min longer"), with
**Undo** on screen for 10 seconds (saying "undo" works for 2 minutes). *Highways* are freeways and divided
highways; *major roads* are those plus the other big through roads (US and state highways): the head unit
compares a few ways there and takes the one with the least of them, at most 60 % longer
(`bin/hu_route_avoid.py`). When there's no other way around the road ahead, it says so and keeps the route.

- **Offline**: recognition runs on the Pi (Vosk, `bin/hu_listen.py`). Its English model (~40 MB) is downloaded
  once on Wi-Fi into `/var/lib/headunit/listen` and kept across updates. Commands are in English whatever the
  screen language; the answers are in the screen language.
- **Accurate**: by default it only listens for the command phrases (`LISTEN_ENGINE=commands`), so it can't
  mistake a word for one it doesn't know. `LISTEN_ENGINE=free` hears any wording (less accurate with the small
  model; the place a bigger engine can go later).
- **Private**: it only listens while the button is lit. The sound goes straight from the microphone into the
  recognizer and is never kept; the usage log keeps the command (and, with the command list, the words).
- **Microphone**: the one picked in Settings → Sound → Microphone, the same one CarPlay / Android Auto use.
  `LISTEN=0` in headunit.conf hides the button.

### Backup camera (Frontier)
Factory Nissan camera → Axxess AXBUCS-NI326V (powers the camera with 6 V) → RCA → USB capture stick
(UTV007/STK1160) → Hudiy's reverse-camera view. When reverse is selected, `hu-power` tells Hudiy to show
the camera right away (`SetReverseCameraStatus` over Hudiy's local API, port 44405). It hides the camera
2 s after you leave reverse, so a three-point turn doesn't flicker. The camera only shows while the key is on.

### Steering-wheel controls (Frontier)
The wheel buttons are a resistor ladder: each button connects a key wire to ground through a
different resistor. Each key wire gets a 1 kΩ pull-up to 3.3 V, so every button produces its own
voltage, which an MCP3008 ADC on the SPI bus reads.

Think of it like a dimmer switch with fixed clicks: the Pi doesn't see "which button", only "how much
voltage", so it learns the click positions for your wheel once instead of trusting a generic table.
That's also why it works on other cars with resistive wheel controls.

```bash
sudo /opt/headunit/bin/hu-swc.py --raw      # wiring check: live values; each button should move one channel
sudo /opt/headunit/bin/hu-swc.py --learn    # key ON; press and hold each button when asked
sudo systemctl restart headunit-swc
```
Default actions: volume up/down (repeat while held), next/previous track, mode → home screen,
mute, answer, hang up. Change any of them in `/etc/headunit/headunit.conf`, for example
`SWC_ACTION_MODE=applications_menu`.

## 4. 3D-printed mount (`cad/`)

`python cad/headunit_mount.py` builds the single-DIN set (F-250, Miata) into `cad/print/1din-waveshare79/`.
`python cad/headunit_mount.py 2din-7in` builds the Frontier double-DIN set for the Orient Display into `cad/print/2din-7in/`.
`python cad/headunit_mount.py 2din-pitouch2` builds the Frontier set for the Pi Touch Display 2 (tiers 1–2).

All four parts print **without supports** on the P1S in ASA:

| Part | Orientation | Notes |
|---|---|---|
| `1_bezel` | Face **down** on the textured PEI plate | The visible finish. Six M3 heat-set inserts in the back |
| `2_spacer_ring` | Flat | Room for the screen's driver board; clamps the glass |
| `3_back_and_sled` | Plate down, tube straight up | Add a 5 mm brim (tall ASA part). M5 slots for your dash bracket. Six M3 screws from the back into the bezel's inserts, heads in counterbores: M3 x 16 single-DIN, M3 x 14 double-DIN (printed when you run the script) |
| `4_pi_tray` | Flat | Pi 4 standoffs (M2.5), strap slots for an armor case, M3 grid for the relay/converter modules |

Print settings: Bambu ASA profile, 0.2 mm layers, 6 walls (2.4 mm), 25% gyroid infill, enclosure
closed, aux fan off, and let the part cool in the chamber. Put the inserts in at about 245 °C.

**Measure your screen with calipers first.** The screen numbers at the top of
`cad/headunit_mount.py` are estimates from comparable panels. Change them and re-run
`python headunit_mount.py`, or edit the STEP files in Inventor.

**Dimensioned drawings** (for checking a print, reverse engineering or changes) are in
`cad/drawings/<profile>/`: `<profile>_drawings.pdf` (A3 sheets: stack-up with the parameter table, then
every part in third-angle views with sections, dimensions and hole / slot tables) and `dxf/<part>.dxf`
(every view at 1:1 in mm with real, editable dimensions, to import into Inventor / Fusion and sketch over).
They're made from the same model as the STEP files: after changing `headunit_mount.py`, re-run it and
then `python cad/make_drawings.py` (needs `pip install cadquery ezdxf matplotlib`).

---

## 5. Test drives and tuning

Everything is logged to `~/headunit-data/usage/*.jsonl`: taps, routes, reroutes, skin changes,
map frame rate, errors, and power events, plus the Pi's **temperature every 5 minutes** (the highest of
those minutes, read every 30 s, with the fan's speed; the diagnostics report sums it up per day). To collect the logs, plug in a USB stick **named
HUEXPORT**; the logs copy onto it within a few seconds. Wait 10 seconds before you unplug it.

Bench-test the navigation without driving: open
`http://127.0.0.1:8765/apps/nav/index.html?sim=15`, long-press the map, and tap **Go**. The car
then drives the route by itself at about 35 mph.

### Diagnostics from anywhere (a private GitHub repo, readable only on your Mac)
Every diagnostics bundle (Settings → Developer, the automatic one after a slow start, `tools/get-diag.sh`)
and every track session goes into an **upload queue** and is uploaded once the head unit is on Wi-Fi,
encrypted so that only your Mac can open it (`bin/hu_diag_upload.py`). Collect them wherever you are; they
wait on the head unit through key-offs. Read them from anywhere with `tools/get-diag.sh --github [miata|f250|frontier]`
(track sessions: `tools/get-track.sh --github`): the newest 10 are decrypted and unpacked into `diag/`, just
like over Wi-Fi.

The queue is in Settings → Developer → **Uploads**: what's waiting, what's gone up, **Upload now**, and
**Don't upload** / **Upload** per file (a skipped file stays on the head unit). A count on the map's Settings
button shows how many are waiting. The head unit checks every minute, and right after a new bundle or track
session. Nothing waiting is pruned away (the newest 10 bundles are kept, plus any not uploaded yet, up to 30).

**Set it up once** (car and Mac on the same Wi-Fi, *Settings → Developer → SSH login over Wi-Fi: On*; every command
from the project folder: `cd ~/Documents/Pi4B_HeadUnit`):

1. **On the Mac:** `brew install age`, and your Mac's SSH key on your GitHub account (section 0: github.com/settings/keys).
2. **On GitHub:** create a **private** repo, e.g. `frozenframework/headunit-diag` - empty (no README, .gitignore or
   license). In its *Settings → Actions → General*, choose *Disable actions*.
3. **Link the car:** `tools/get-diag.sh --setup-upload miata-headunit.local` (another repo: add `owner/repo` at the
   end). The first time, it makes the Mac's key `~/.config/headunit/diag-age-key.txt` - **back it up** (a password
   manager or an encrypted backup): the bundles open only with it. It gives the car that key's public half, where to
   upload and GitHub's host keys, and prints the car's own deploy key (a line starting `ssh-ed25519`). (age 1.4 on
   the Mac makes post-quantum keys by default, which the car's age can't use yet: the script makes a classic key,
   `age-keygen -pq=false`, and keeps an unused post-quantum one aside as `diag-age-key.pq-unused.txt`.)
4. **Add the car's key to the repo:** the repo → *Settings → Deploy keys → Add deploy key*, title `miata`, paste
   the `ssh-ed25519 …` line, **tick Allow write access**, *Add key*. To print it again:
   `ssh headunit@miata-headunit.local python3 /opt/headunit/bin/hu_diag_upload.py pubkey`.
5. **Test the three links**, then the whole way round:
   ```bash
   # Mac -> car
   ssh headunit@miata-headunit.local 'echo "car OK: $(hostname), version $(cat /opt/headunit/VERSION)"'
   # car -> GitHub (with its deploy key): "Hi frozenframework/headunit-diag!", a commit hash, and "on": true
   ssh headunit@miata-headunit.local 'D=/var/lib/headunit/diag-upload; S="ssh -F /dev/null -i $D/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=$D/known_hosts -o StrictHostKeyChecking=yes"; $S -T git@github.com 2>&1 | head -1; GIT_SSH_COMMAND="$S" git ls-remote git@github.com:frozenframework/headunit-diag.git HEAD; python3 /opt/headunit/bin/hu_diag_upload.py status'
   # Mac -> GitHub (with your own key): "Hi frozenframework!" and a commit hash
   ssh -T git@github.com; git ls-remote git@github.com:frozenframework/headunit-diag.git HEAD
   # all the way: a fresh bundle on the car, uploaded, pulled and opened on the Mac
   ssh headunit@miata-headunit.local 'sudo -n /opt/headunit/bin/hu-diag.sh --bundle linktest >/dev/null && python3 /opt/headunit/bin/hu_diag_upload.py now | tail -1' && tools/get-diag.sh --github miata
   ```
6. **The F-250 and the Frontier:** steps 3–5 with `f250-headunit.local` / `frontier-headunit.local`, each with its
   own deploy key (title `f250`, `frontier`). Each car uploads into its own folder of the same repo.

**Reading them** from anywhere: `tools/get-diag.sh --github [miata|f250|frontier]` (the newest 10, decrypted into
`diag/<bundle>/report.txt`; age 1.4 may warn that the key isn't post-quantum - that's expected), track sessions
`tools/get-track.sh --github` (into `track-sessions/`). Over Wi-Fi, without GitHub: `tools/get-diag.sh
miata-headunit.local` makes and fetches a bundle there and then.

**If something fails:**

| Message | Where | Fix |
|---|---|---|
| `can't open file '/Users/…/tools/…'` | Mac | Run it from the project folder: `cd ~/Documents/Pi4B_HeadUnit` |
| `recipient must be an age public key` | `--setup-upload` | An older project copy with age 1.4: update the project, run it again (a classic key is made) |
| `Could not resolve hostname` | Mac → car | The car isn't on the same Wi-Fi yet, or still starting |
| `Permission denied (publickey)` | car → GitHub | The car's deploy key isn't in the repo's Deploy keys |
| `key … marked as read only` | car → GitHub | Edit the deploy key: tick *Allow write access* |
| `Host key verification failed` | car → GitHub | Run `--setup-upload` again (it refreshes GitHub's host keys) |
| `Permission denied (publickey)` | Mac → GitHub | Your Mac's key isn't on your account: github.com/settings/keys |
| `Write access to repository not granted` / 403 | Mac → GitHub (https) | The saved GitHub login on the Mac doesn't cover this repo: use SSH (`unset HU_DIAG_REPO_URL`) or give that token the repo |

- **Only you can read them**: the repo is private, and each bundle is encrypted with age to the Mac's key,
  so neither GitHub nor anyone holding a head unit (whose key can read the repo) can open one.
- **Only adding**: each bundle is one new file (`<vehicle>/<bundle>.tar.gz.age`) in one new commit; the head
  unit never rewrites or deletes. With GitHub Pro (or a public repo), a rule blocking force pushes and
  deletion on `main` makes that a guarantee.
- **No token on the head unit**: its deploy key is made on the Pi and opens that one repo only. Remove it
  from Deploy keys to cut a head unit off.
- **Wi-Fi, not the phone**: on a phone's hotspot the queue waits, to save mobile data (a bundle or track
  session is a few MB). A hotspot is told by NetworkManager's metered flag (Android phones send it), an
  iPhone's 172.20.10.x network, or Bluetooth / USB tethering. Settings → Developer → **Upload on the phone's
  hotspot** allows it (`DIAG_UPLOAD_METERED=1` in headunit.conf makes that the default); **Upload now** always
  uses whatever connection there is. Bundles over 50 MB stay on the head unit.

---

## 6. Software updates (push from your Mac, the cars pick it up)

**Publish an update** from your Mac:
```bash
cd ~/Documents/Pi4B_HeadUnit
tools/release.sh 1.2.0 "Bigger turn arrows, faster search"
```
This sets `VERSION`, commits, creates the tag `v1.2.0` signed with your release key, checks the
signature the same way the Pi will, and pushes to GitHub.

**What each head unit does:**
1. Every 30 minutes, and whenever Wi-Fi connects (home Wi-Fi first, your phone's hotspot as the
   backup), it asks GitHub for tags newer than the version it runs. A check costs a few KB and a
   download is about 4 MB.
2. It accepts a tag only if it is signed by a key in `config/release-signers`. Unsigned tags,
   other keys, renamed old tags, and releases whose `VERSION` file disagrees with the tag are
   refused, and refused versions are never fetched again.
3. It downloads the release into `/opt/headunit-releases/X.Y.Z` (and any new Debian packages, so
   installing later doesn't need internet). Nothing changes while you drive.
4. At the next key-on, before the screen starts, it points `/opt/headunit` at the new folder and
   re-runs `setup.sh`. This adds about a minute to that one startup.
5. Once the desktop is up, it checks that the head-unit apps answer and report the new version.
   If they don't come up within 4 minutes, or the Pi loses power three times before they do, it
   goes back to the previous version and blacklists the new one.

Settings → **Updates** shows the version, the last check and any download waiting to install, and
has a *Check now* button. The log is `/var/log/headunit-update.log`. `UPDATES=0` in
`/etc/headunit/headunit.conf` turns the checks off.

**Your release key:** create it once with
`ssh-keygen -t ed25519 -C "headunit-release" -f ~/.ssh/headunit_release`. Its `.pub` line goes in
`config/release-signers`. The private key never leaves your Mac. To change keys, add the new key in
a release signed with the old one. Pis trust the key list of the last version that started correctly.

**Wi-Fi:** set `HOTSPOT_SSID` and `HOTSPOT_PSK` in `headunit/headunit.conf` before the first boot. To
add or change a network later, use
`sudo nmcli con add type wifi con-name hu-phone-hotspot ssid "NAME" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "PASSWORD" connection.autoconnect-priority -10`.
The Pi's Wi-Fi joins networks as a client (`PI_WIFI=client`), so Hudiy's own hotspot for wireless
Android Auto stays off. CarPlay uses the Carlinkit dongle's Wi-Fi, and Android phones work over a
USB cable. `PI_WIFI=hudiy-hotspot` turns Hudiy's hotspot back on, but then updates can't use Wi-Fi.

**What isn't updated this way:** Hudiy (it has its own updates), Raspberry Pi OS (`sudo apt full-upgrade`
when you choose), and maps (Settings → Maps).

---

### Going back to an earlier version
- **One head unit:** *Settings → Updates → Go back to X.Y.Z* (the version it ran before is kept). It
  restarts on that version, and the version you left is never installed again; newer ones still are.
- **Every head unit:** `tools/rerelease.sh 1.2.7 1.2.9` publishes v1.2.7's files as version 1.2.9
  (head units only install newer numbers). The later work stays in git history.
- After any update or going back, Hudiy's built-in browser drops its cached copies of the apps at the
  next start (`bin/hu-clear-webcache.sh`), and the bridge tells it not to cache them, so the screens
  always match the installed version.

## 7. Security notes
- The bridge listens on **127.0.0.1 only**, so nothing on Wi-Fi can reach it.
- Software updates install only if they are signed by your release key. The updater and the key list
  run from a known-good copy in `/usr/local/lib/headunit` that is replaced only after a new version
  has started correctly, so a broken release can't disable rollback.
- Wi-Fi passwords in `headunit.conf` are erased from the card's boot partition after first boot.
- The head-unit apps get root only through `/etc/sudoers.d/headunit`: start the map updater, start an
  update check, import a map pack from `/media/hu/*/HEADUNIT_MAPS`, and `bin/hu-system.sh` (country,
  time zone, language, SSH on/off; every argument is checked against a fixed list or the system's tables).
- The image's default login is `headunit` / `headunit`, like Raspberry Pi OS's own first user it has
  `sudo` without a password. SSH is **off** by default; Settings → Developer warns while the default
  password is still in use. Change it with `passwd` before turning SSH on.
- USB drives mount **read-only** with `noexec,nosuid,nodev`. The one exception is a stick labeled
  HUEXPORT, which is used to export logs.
- Hudiy is closed source. Everything in this folder is plain text you can read.
- **Diagnostics and track sessions** leave the car only encrypted for your Mac's key (age), into your private repo,
  over SSH with a deploy key made on the car for that one repo (no GitHub token anywhere on the car; GitHub's host
  keys are pinned). Diagnostics leave out passwords, Wi-Fi keys, the Hudiy order number, contacts, saved places and
  positions; Bluetooth addresses are masked. Track sessions do hold positions (the laps themselves), so they're never
  in the usage log or the diagnostics.
- **Voice**: a voice command's sound goes straight into the recognizer and is never kept. Stage rally's voice notes
  are recordings you make on purpose; they stay on the head unit (never uploaded, never in the diagnostics) and go
  when you delete the note or the stage.
- The **TomTom key** is kept in its own file, never in the settings, the API or the diagnostics.

## 8. Rebuilding the web assets (only if you change themes)
```bash
cd tools && npm install && npm run build      # fonts, styles, sprites, maplibre/pmtiles
```
Skin colors live in `tools/themes.json`.

## 9. Handy commands (from the Mac, in the project folder)

| To | Run |
|---|---|
| Publish an update | `tools/release.sh 1.2.86 "What changed"` |
| Send routing + search (+ tracks) | `python3 tools/push-maps.py HEADUNIT_MAPS --host miata-headunit.local` |
| Send only the race tracks / search / land cover | `... --only tracks` / `--only search` / `--only landcover` |
| Stop typing the car's password | `python3 tools/push-maps.py --setup-key --host miata-headunit.local` |
| Diagnostics now, over Wi-Fi | `tools/get-diag.sh miata-headunit.local` (the ones already there: add `--saved`) |
| Diagnostics from anywhere | `tools/get-diag.sh --github miata` |
| Track sessions | `tools/get-track.sh --github`, `tools/get-track.sh --usb /Volumes/HUEXPORT`, `tools/get-track.sh miata-headunit.local` |
| Upload what's waiting, now | `ssh headunit@miata-headunit.local python3 /opt/headunit/bin/hu_diag_upload.py now` |
| A TSD rally route | `python3 tools/push-tsd.py my-rally.csv --host miata-headunit.local` (`--check` only checks it) |
| Traffic head start from Google Timeline | `python3 tools/timeline-traffic.py ...` then `python3 tools/push-traffic.py ...` (section 3, *Traffic*) |
| Log in to the car | `ssh headunit@miata-headunit.local` |
| Rebuild the CAD parts / reference models | `python cad/headunit_mount.py`, `python cad/parts/make_parts.py` |

## Credits and licenses
Map data © OpenStreetMap contributors (ODbL), tiles via Protomaps. Routing: Valhalla (MIT).
Voice commands: Vosk and its small English model (Apache-2.0).
Map rendering: MapLibre GL JS (BSD-3). Fonts: Rajdhani, Barlow Condensed, Saira Condensed, Exo 2,
Orbitron (SIL OFL). Hudiy is a separate commercial product (wiboma).
