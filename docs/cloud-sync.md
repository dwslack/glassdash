# Cloud sync

When the truck is parked at home (or any WiFi you list), and optionally over a USB LTE modem with
a small data plan, the Pi copies what's new to your own
[Supabase](https://supabase.com) project: drives, fill-ups, service history, engine starts, health
trends, check-engine codes and, if you want, saved dashcam clips. You then see it all from anywhere
in a small web dashboard (`cloud/dashboard.html`).

**Off by default.** Nothing leaves the Pi until you run `sudo glassdash-cloud setup`.

## How it works

- **When:** dashd checks every 30 s whether the Pi is on one of your listed WiFi networks. In the
  truck the Pi's WiFi is the iPad's hotspot, so `glassdash-cloudwifi` hops to your home WiFi
  30 s after the engine stops (if it's in range) and back to the hotspot if the engine starts again.
  The upload then runs in the minutes before key-off shutdown.
- **Order:** smallest and most useful first: codes, service due list, health and status snapshots,
  then fill-ups, service log and engine starts, then finished drives (with GPS track), then dashcam
  clips. Trip data is a few kB a drive, so it's done in seconds. Clips (about 35 MB a minute at
  1080p) take longer; one that's cut off is sent again next time.
- **Resumes:** the Pi keeps a ledger of what the cloud accepted (`cloud_sent` in trips.db), marked
  after every batch. Every cloud row is keyed by the Pi's name and a timestamp, so a row sent twice
  is simply ignored. Nothing is duplicated, and nothing is lost when the Pi powers off mid-upload.
- **What changes later:** the cloud copy is append-only (see Security). Things that change, like
  the service due list or a drive you tag as business days later, go up as a new row and the newest
  one wins. Deleting a drive or fill-up on the dash doesn't delete the cloud copy.
- **Time window:** the Pi powers off `IDLE_S` (180 s, `/etc/glassdash/power.env`) after the truck
  bus goes quiet, so the sync gets about 2.5 minutes each time you park at home. Raise `IDLE_S`
  only together with the delay-off relay's time (the relay must stay on at least 30 s longer).

## Security

- The Pi signs in as **its own Supabase user**, which can only **insert** new rows and upload clips.
  It can't read, change or delete anything, so a lost or stolen Pi can't read or wipe your history.
  It never has the project's service-role key.
- **You** read the data as a second user that can only **read**.
- Both rules are Row Level Security policies in `cloud/schema.sql`. A login that isn't in the
  `gd_members` table sees and changes nothing. The publishable (anon) key on its own reads nothing.
- The Pi's login lives in `/etc/glassdash/cloud.env`, readable only by root and dashd. Never in the
  repo, never shown in the dash's Settings.
- Dashcam clips go to a **private** bucket. The dashboard plays them through one-hour signed links.
- GPS tracks are included by default. Set `GLASSDASH_CLOUD_TRACKS=0` in cloud.env to leave them out.

## Set up

### 1. The Supabase project

Use a dedicated project for the truck (not one shared with other work).

1. Create a project (any name, e.g. `glassdash`; region `ca-central-1` is closest to BC).
2. **SQL Editor** > New query > paste all of [`cloud/schema.sql`](../cloud/schema.sql) > **Run**.
3. **Authentication** > Sign In / Providers > **Email**: turn **off** "Allow new users to sign up",
   so nobody else can make a login.
4. **Authentication** > Users > **Add user** > Create new user, twice, with "Auto Confirm User" on:
   - the Pi: an address you don't use elsewhere, like `truck-pi@<your domain>` (it never gets mail),
     and a long random password made only of letters and numbers (no quotes, `$` or `\`). On the Mac:
     `openssl rand -hex 24`
   - you: your own email and password, for the dashboard.
5. **SQL Editor**, with the two emails filled in:

   ```sql
   insert into gd_members (user_id, role) select id, 'device' from auth.users where email = 'PI-EMAIL';
   insert into gd_members (user_id, role) select id, 'viewer' from auth.users where email = 'YOUR-EMAIL';
   ```

6. **Project Settings** > API Keys: copy the **Project URL** and the **publishable** key
   (`sb_publishable_...`, or the legacy `anon` key).

### 2. The Pi

Update the Pi to the version with cloud sync (from the Mac, in `~/Claude/Projects/glassdash-public`):

```bash
git checkout main && git pull
just pi-push
ssh -t pi@glassdash.local 'sudo systemctl reset-failed gd-setup 2>/dev/null; sudo systemd-run --collect --wait --pipe --unit=gd-setup --working-directory=/home/pi/glassdash /home/pi/glassdash/pi/setup.sh --kiosk'
```

Then set up the sync. It asks for the URL, key, the Pi's email and password, the WiFi names and
whether to upload clips, checks the login, and restarts dashd:

```bash
ssh -t pi@glassdash.local 'sudo glassdash-cloud setup'
```

WiFi names are the exact network names (SSIDs), comma separated, e.g. `MyHomeWiFi,ShopWiFi`. Each one
must also be a WiFi the Pi has saved. Your home WiFi from Raspberry Pi Imager already is. To add
another (the shop):

```bash
ssh -t pi@glassdash.local "sudo nmcli connection add type wifi con-name shop ssid 'ShopWiFi' wifi-sec.key-mgmt wpa-psk wifi-sec.psk 'its-password' connection.autoconnect-priority 10"
```

On the bench, where the Pi is on ethernet, you can use `*` to mean "any network".

### 3. Check it

```bash
ssh -t pi@glassdash.local 'glassdash-cloud sync && glassdash-cloud status'
```

`glassdash-cloud sync` sends now, even off the listed WiFi. `sudo glassdash-selfcheck` also has a
Cloud sync section. dashd's log shows each sync: `journalctl -u glassdash | grep cloud`.

### 4. The dashboard

`cloud/dashboard.html` is one file. Open it in any browser (double-click it on the Mac). The first
time it asks for the project URL and publishable key (kept in that browser only), then your viewer
email and password. It shows: odometer and engine hours, the last 30 days, check-engine status and
codes, service due, health drift, where the truck was parked and battery at key-off, every drive
with its route on a map, fill-ups, service history, engine starts and dashcam clips.

To open it on the iPad or phone, host the file anywhere static (Netlify, GitHub Pages, your own
site). It holds no secrets. Bookmark it once as `dashboard.html#url=<Project URL>&key=<publishable key>`
to skip typing them.

## Cellular (optional)

With a USB LTE modem and a small data plan, the Pi also syncs the small data while it's away from
home: drives, fill-ups, service, engine starts, codes, health and the last-parked status. Dashcam
clips always wait for WiFi, and so do GPS tracks unless you allow them (about 1 kB per 10 km).

- **WiFi first:** when the Pi is on a listed WiFi, that's used, even with the modem connected.
  The modem's route has a higher metric than WiFi, so ordinary traffic prefers WiFi too.
- **Data cap:** `GLASSDASH_CLOUD_CELL_MB` (default 50) is the most the sync will use in a calendar
  month. It counts every request, including the TLS handshake (about 7 kB each), and stops when
  the next request would go over; the rest waits for WiFi or next month. A typical month (60 drives,
  daily snapshots) is about 3-5 MB.
- **How often:** over cellular it looks for new data every 5 minutes, not every 30 s, and sends
  nothing when nothing is new.
- **The cap covers the sync only.** Anything else that uses the internet also uses the plan:
  Tailscale (well under 1 MB an hour), ntfy notifications (a few kB each), clock sync. The modem is
  marked metered. `glassdash-cloud status` shows the modem's total since boot. Don't run
  `apt upgrade` in the truck.

Any modem that ModemManager supports works (most USB LTE sticks, and M.2 modules in a USB case).
Plug it into the Pi, put the SIM in, then (the APN comes with the plan; `50` is the monthly MB cap):

```bash
ssh -t pi@glassdash.local 'sudo glassdash-cloud cell YOUR-APN 50 && glassdash-cloud status'
```

That installs ModemManager, makes a NetworkManager connection `glassdash-lte` that connects by
itself whenever the modem is in, and turns cellular sync on. Settings in cloud.env:
`GLASSDASH_CLOUD_CELL=1`, `GLASSDASH_CLOUD_CELL_MB`, `GLASSDASH_CLOUD_CELL_TRACKS` (`1` = tracks too).
Turn it off with `sudo glassdash-cloud cell off`.

A modem also gives remote check-in (ntfy, Tailscale: docs/remote-checkin.md) an internet link
without tethering a phone.

## Turn it off

```bash
ssh -t pi@glassdash.local 'sudo glassdash-cloud off'
```

Keeps the settings as `/etc/glassdash/cloud.env.off`. `sudo glassdash-cloud setup` turns it back on.
The cloud copy stays in Supabase until you delete the project.

## Settings in /etc/glassdash/cloud.env

| Setting | Meaning |
|---|---|
| `GLASSDASH_CLOUD_URL` | Project URL, `https://<ref>.supabase.co` |
| `GLASSDASH_CLOUD_KEY` | Publishable (anon) key |
| `GLASSDASH_CLOUD_EMAIL`, `GLASSDASH_CLOUD_PASSWORD` | The Pi's own login (role `device`) |
| `GLASSDASH_CLOUD_SSIDS` | WiFi names to sync on, comma separated; `*` = any network |
| `GLASSDASH_CLOUD_CLIPS` | `1` = upload saved dashcam clips (not the loop recording). Free plan: 50 MB per file, 1 GB in all |
| `GLASSDASH_CLOUD_CLIP_MAX_MB` | Skip clips bigger than this (default 45) |
| `GLASSDASH_CLOUD_TRACKS` | `0` = leave GPS tracks out |
| `GLASSDASH_CLOUD_DEVICE` | Name on every row (default: the Pi's hostname) |
| `GLASSDASH_CLOUD_CELL` | `1` = also sync small data over a USB LTE modem |
| `GLASSDASH_CLOUD_CELL_MB` | Monthly cap for the sync over cellular, in MB (default 50) |
| `GLASSDASH_CLOUD_CELL_TRACKS` | `1` = send GPS tracks over cellular too |
| `CLOUD_WIFI_AFTER_S` | In the truck: seconds after the engine stops before trying home WiFi (default 30) |
