# Roadmap

Planned work, in priority order. Nothing here is built yet unless it says so. The first group makes the existing gauges trustworthy; the second adds features for a heavy truck; the third is polish.

Hardware and install items (cranking dips, ignition sense wiring) are tracked here only where they need software.

## 1. Make what exists trustworthy

### 1.1 Calibrate fuel economy from fill-ups
**Built** (PR #13): see README, "How trips work", "Odometer, engine hours and service" and "Logbook export".
Fuel used comes from MAF at a stoichiometric mix, so it reads low under load. Today the only fix is a manual calibration factor in Settings.
- Add a fill-up log: litres pumped, price (optional), and whether the tank was filled to full. Odometer and dash-logged litres are recorded automatically.
- Compute the calibration factor from full-to-full fills and apply it automatically, with a rolling average over the last few fills. Keep the manual override.
- Show logged vs. pumped litres per fill on the Trips page.

### 1.2 Verify GM-specific PIDs on the truck
Oil pressure (22 115C), oil temp (22 1154), trans temp (22 1940) and fuel level are taken from forum lists. The oil pressure formula is a guess.
- Read each one live and compare against the cluster gauge or a scan tool.
- Fix formulas, then mark each profile entry `verified: {by, date}`.
- Until verified, the oil pressure alert stays advisory.

### 1.3 Map the real body signals
Doors, locks, lights, belt and parking brake use placeholder frame ids in `vehicles/gm/gmt900.yaml`.
- On the truck, use Settings › Vehicle › Map a signal (record, toggle, find the bit) for each signal.
- Add `verified:` to each mapped frame. The Truck page drops its "sim demo" label once the core signals are verified.

### 1.4 Close the key-off power gap
The delay-off relay keeps the Pi powered for a few minutes after key-off, and the Pi halts cleanly before the relay cuts. If the key comes back on after the halt but before the cut, the Pi stays off until the next cycle.
- Wire a divided ignition signal (or an opto-isolator) to a free GPIO.
- `glassdash-powerwatch`: cancel the pending shutdown if ignition returns, and only halt once ignition has been off for the full wait.
- Optional: use the Pi 5's power button pad to wake it from halt when ignition returns.

### 1.5 Measure cranking dips
**Partly built** (PR #16): each start logs resting and lowest cranking voltage plus the Pi's under-voltage flags (Health page, Engine starts). Not yet: detecting a reboot during the crank.
Starter cranking can pull the battery to 8–9 V, which may drop the 12 V to 5 V buck out and reboot the Pi.
- Log `vcgencmd get_throttled` and battery voltage around each start.
- Show "rebooted during crank" in Diagnostics, so it's obvious whether extra hardware (a hold-up UPS) is needed.

## 2. New features for a heavy truck

### 2.1 Deeper towing mode (built, PR #15)
A Tow view already existed (trans temp first, auto-switch when the trans heats). Now also:
- Trailer profiles: name, loaded weight, length, height, width, axles, top speed, brake gain note. Pick one in Settings, on the Tow view or in Navigate; trips record it.
- Grade warnings from map elevation: the route's profile and hills ahead, a spoken warning before steep descents and long climbs while towing, and a live grade gauge (`just nav-elevation`).
- Truck-aware routing: Valhalla's truck costing with the combined height, weight, length and axles, so routes avoid low clearances, weight limits and (where tiles have elevation) steep grades where OSM has the data.
- Tow-specific economy, kept apart from unloaded economy on the Trips page.
- Still to do: check the truck's dimensions against the door sticker, and try it on real BC data and on the Pi.

### 2.2 Engine and transmission health trends
**Built** (PR #16): see README, "How health trends work".
- Trend trans temp, coolant, fuel trims (short and long term, per bank), misfire counts per cylinder (Mode 06 / GM Mode 22) and battery voltage, per drive.
- Compare each drive with the truck's own baseline and raise an early warning when something drifts (for example trans temp creeping up for the same load and ambient).
- Health page with the trends and a short list of what's drifting.

### 2.3 Maintenance tracker
**Built** (PR #13): see README, "How trips work", "Odometer, engine hours and service" and "Logbook export".
- Service items with distance, engine hours and time intervals: oil, trans fluid, front and rear diff, transfer case, coolant, tire rotation, air filter.
- Driven by the logged odometer and engine hours. Standard OBD doesn't report the odometer on a 2011 truck, so start from a one-time entry unless a GM Mode 22 PID turns up.
- Due-soon reminders on the Home page; log each service with date, distance and notes.

### 2.4 Trip log export
**Built** (PR #13): see README, "How trips work", "Odometer, engine hours and service" and "Logbook export".
- Export trips as CSV and PDF for a date range.
- Business mileage logbook format: date, start and end location, purpose, distance, odometer start and end. Tag each trip business or personal.
- Locations come from offline reverse geocoding of start and end points.

### 2.5 Dashcam
- Pi Camera Module on the Pi 5's camera port, loop recording to the SD card or a USB drive with a size cap.
- Save and lock a clip on hard braking (OBD speed or an accelerometer), or from a button.
- Browse and download clips from the iPad.
- Check first: SD card wear and write load alongside dashd.

### 2.6 Remote check-in
- When the Pi has internet (phone tether or LTE), push a small status: location, battery voltage, last trip, active alerts.
- View it from a phone away from the truck. Needs a small relay or push service, since the Pi is behind NAT. Must be opt-in and off by default.
- Low-voltage alert while parked, if the Pi is awake.

### 2.7 Cloud sync
**Built** (this PR): see [docs/cloud-sync.md](cloud-sync.md).
- On a listed WiFi (home, the shop), copy new drives, fill-ups, service, engine starts, health, codes and saved dashcam clips to a dedicated Supabase project. A ledger on the Pi makes cut-off uploads resume with no duplicates.
- In the truck, hop from the iPad hotspot to home WiFi after key-off (`glassdash-cloudwifi`).
- Optional USB LTE modem: small data over cellular under a monthly cap; clips and tracks wait for WiFi.
- The Pi's login can only insert (Row Level Security); a read-only login for the dashboard (`cloud/dashboard.html`).
- Still to do: try it on the Pi and in the truck; check how long a sync takes in the key-off window; pick the modem and plan.

## 3. Polish

### 3.1 iPad web app
Today: the page has `apple-mobile-web-app-capable` and the WebSocket reconnects every second.
- Add a web app manifest and icons so "Add to Home Screen" opens full screen.
- Handle the Pi's WiFi coming up late: a clear "waiting for truck" screen, then reconnect without a reload.
- Make trusting the Pi's HTTPS certificate on the iPad a documented one-time step.

### 3.2 Offline maps for more regions
- `just map-region` and `just nav-data` for any province, state or list of regions, not only BC.
- Merged or multiple PMTiles and routing tiles, with a size check against the SD card.

### 3.3 Driving score
**Built** (PR #16), except time over the speed limit: hard stops, hard starts and idling per drive, weekly summary on the Trips page.
- Count harsh braking and acceleration (from OBD speed), idle time and time over the speed limit where OSM has it.
- Per-drive score and a weekly summary on the Trips page. Feedback after the drive, never during it.
