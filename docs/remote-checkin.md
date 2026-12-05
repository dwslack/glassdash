# Remote check-in

See where the truck is, its battery voltage and the last drive from your phone, away from the truck.

Everything here is **off by default**. Nothing leaves the Pi until you set it up.

## What you can and can't get

The Pi is powered from the ignition through a delay-off relay, so it's **off a few minutes after key-off**. It also has no internet of its own. That decides what's possible:

| You want | How | Works when |
|---|---|---|
| A note on your phone when the truck is parked: where, battery, how far it went | **Push notification** (ntfy) | Sent at the end of each drive, while the Pi still has internet (phone tethered). The note stays on your phone after the Pi is off. |
| A note when something goes wrong while someone is driving it (check engine, not charging, overheating) | **Push notification** (ntfy) | While driving, with internet |
| Live status page (location, speed, battery, fuel, problems) or the full dash | **Tailscale** to the Pi | Only while the Pi is on and online |

Battery voltage comes from the engine computer, so it's only known while the key is on. "Parked" reports the last reading before key-off. A low-battery warning while the truck sits for days would need a voltage sensor that runs with the Pi off; that's not part of this build.

## 1. Internet in the truck

Both parts need the Pi online. The Pi's WiFi is busy being the iPad's hotspot, so the internet comes in over USB:

- **iPhone:** turn on Settings > Personal Hotspot ("Allow Others to Join"), plug the phone into a Pi USB port, and tap **Trust** on the phone the first time. Needs `usbmuxd` on the Pi (`glassdash-remote setup` installs it).
- **Android:** plug in, then Settings > Network > Hotspot & tethering > **USB tethering**.
- An LTE USB modem works the same way, if you'd rather leave the phone out of it.

The Pi picks the link up by itself. Check with `glassdash-remote status` (the Internet line). Data use is small: a few kilobytes per notification, plus Tailscale's keep-alives (well under 1 MB an hour).

Plugging the phone into the Pi also charges it, slowly: the Pi 5's USB ports share 1.6 A between them (with `usb_max_current_enable=1`, which setup.sh sets), and the GPS takes a little of that. Charge the phone from the truck's own charger if it needs to fill up fast; tethering doesn't need a full battery.

## 2. Push notifications (ntfy)

[ntfy](https://ntfy.sh) is a free, open-source push service: the Pi posts a message to a "topic" address, and the ntfy app on your phone shows it.

1. Phone: install the **ntfy** app (App Store or Play Store).
2. Make up a topic name that nobody could guess, for example by running this on the Mac and copying the output:

   ```sh
   echo "truck-$(openssl rand -hex 12)"
   ```

3. In the ntfy app: **+** > subscribe to that topic on `ntfy.sh`.
4. On the dash: Settings > **Remote check-in**: put `https://ntfy.sh/` followed by the topic name into **ntfy topic address**, tick **Send notifications to my phone**, then tap **Send a test** (the Pi needs internet for this).

Trade-offs:

- On the public ntfy.sh server, **anyone who knows the topic name can read the messages**, and they include where the truck is parked. A long random name is effectively a password; don't post it anywhere. If that's not good enough, either turn off **Include the truck's location**, or use a protected topic (an ntfy.sh account with a reserved topic, or your own ntfy server) and put its access token in **ntfy access token**.
- ntfy.sh is a third-party service run by one developer. It's widely used and the server is open source, so you can self-host it later without changing anything on the Pi except the address.
- If there's no internet at the end of a drive, the Pi keeps trying for 15 minutes (or until it powers off), then drops the message rather than sending a stale "parked" note later.

## 3. Live status from anywhere (Tailscale)

[Tailscale](https://tailscale.com) joins your phone and the Pi into a private network (WireGuard, encrypted end to end). It works through the phone's mobile network and any NAT, and **nothing is opened to the public internet**. The free Personal plan covers this.

On the Pi, once (it needs internet, so do it on your home WiFi or Ethernet):

```sh
sudo glassdash-remote setup
```

It installs Tailscale and prints a sign-in link. Open it, sign in (Google, Apple, Microsoft or GitHub account), and approve the Pi. Then, once, in the Tailscale admin console at **login.tailscale.com/admin/dns**: turn on **MagicDNS** and **HTTPS Certificates**. Then:

```sh
sudo glassdash-remote on
glassdash-remote status
```

`status` prints the phone address, like `https://glassdash.tail1234.ts.net/checkin.html`.

On the phone: install the **Tailscale** app, sign in with the same account, leave it connected, and open that address. Add it to the Home Screen for one-tap access. The status page refreshes every 10 seconds; the full dash is at the same address without `/checkin.html`.

Trade-offs:

- It's live only while the Pi is on (driving, plus the relay's few minutes after key-off) and online. Outside that the page says "Truck not reachable"; the last "parked" notification is the answer then.
- Anyone on your tailnet gets the **whole dash**, including Settings and clearing trouble codes (only allowed when the truck is stopped). Keep the tailnet to your own devices.
- `setup` also turns on Tailscale SSH, so you can `ssh pi@glassdash` from your laptop anywhere on the tailnet. Turn it off with `sudo tailscale set --ssh=false`.
- Tailscale's coordination server is a third party that knows which of your devices exist (not what they send). Headscale is a self-hosted alternative if that ever matters.
- `sudo glassdash-remote off` stops serving the dash; `sudo tailscale down` takes the Pi off the tailnet entirely.

### Alternatives considered

- **Port forwarding / dynamic DNS:** doesn't work on phone networks (carrier NAT), and would put the dash on the public internet.
- **Cloudflare Tunnel or Tailscale Funnel:** public URLs; you'd have to add your own login in front of the dash. More to get wrong for no gain here.
- **A cloud relay that stores the last status** (so it's viewable with the Pi off): needs a server and an account somewhere, and holds your location history off the truck. ntfy notifications cover the main need (where is it parked) without that.
