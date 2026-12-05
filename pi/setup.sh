#!/usr/bin/env bash
# Turn a fresh Raspberry Pi OS (64-bit, Trixie or Bookworm) install into a running glass dash.
#
#   sudo ./pi/setup.sh                          # first run, and again after every update
#   sudo ./pi/setup.sh --ssid GlassDash --psk 'at least 8 chars'   # choose the hotspot name/password
#   sudo ./pi/setup.sh --skip-build             # don't rebuild the UI (it's already in frontend/dist)
#   sudo ./pi/setup.sh --kiosk                  # also show the dash full screen on the Pi's own screen
#   sudo ./pi/setup.sh --no-kiosk               # turn that off again (re-runs keep whichever you chose)
#   sudo ./pi/setup.sh --pi-voice               # voice assistant on the Pi through a USB speakerphone
#   sudo ./pi/setup.sh --no-pi-voice            # turn that off again (re-runs keep whichever you chose)
#
# Run it from the copy of the repo you rsynced to the Pi (see docs/pi-setup.md). It is safe to
# re-run: each step checks what's there first. What it does:
#   1. apt packages (python, node, can-utils, gpsd, chrony, mkcert, ffmpeg + camera tools for the dashcam)
#   2. /boot/firmware/config.txt: SPI + both MCP2515 channels of the Waveshare 2-CH CAN HAT+,
#      and full USB current (the 12 V buck has no USB-PD)
#   3. udev names pinned to the SPI chip select: hscan = HAT CAN_0 (OBD HS-CAN), swcan = HAT CAN_1 (GMLAN)
#   4. the app in /opt/glassdash (Python venv + built UI), data in /var/lib/glassdash
#   5. gpsd for the USB GPS, and chrony taking the time from GPS (no internet in the truck)
#   6. an HTTPS certificate for the Pi (the iPad mic needs HTTPS)
#   7. a WiFi hotspot for the iPad, created but NOT switched on (glassdash-wifi hotspot does that)
#   8. systemd: CAN bring-up + dashd at boot; the key-off auto shutdown is installed but disabled
#   (--kiosk) cage + Chromium showing the dash on the Touch Display, rotated to landscape
#   (--pi-voice) offline speech recognition (Whisper) + voice (Piper) on the Pi, through a USB speakerphone
set -euo pipefail

SSID="" PSK="" SKIP_BUILD=0 KIOSK="" PIVOICE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --ssid) SSID="$2"; shift 2 ;;
    --psk) PSK="$2"; shift 2 ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    --kiosk) KIOSK=1; shift ;;
    --no-kiosk) KIOSK=0; shift ;;
    --pi-voice) PIVOICE=1; shift ;;
    --no-pi-voice) PIVOICE=0; shift ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
done

APP=/opt/glassdash
DATA=/var/lib/glassdash
ETC=/etc/glassdash
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REBOOT=0

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo: sudo $0 $*"
[ -f "$SRC/backend/pyproject.toml" ] || die "run this from the glassdash repo (no backend/ next to $0)"
[ "$(uname -m)" = aarch64 ] || warn "expected 64-bit Pi OS (aarch64), got $(uname -m)"
# shellcheck disable=SC1091
. /etc/os-release
case "${VERSION_CODENAME:-}" in
  trixie) ;;
  bookworm) warn "Bookworm has Python 3.11: the dash runs, but offline navigation needs Trixie (Python 3.12+)" ;;
  *) warn "untested OS: ${PRETTY_NAME:-unknown}" ;;
esac
grep -q "Raspberry Pi 5" /proc/device-tree/model 2>/dev/null || warn "not a Pi 5: $(tr -d '\0' 2>/dev/null </proc/device-tree/model || echo unknown)"

# ---------------------------------------------------------------------------------------------
step "1/8 packages"
export DEBIAN_FRONTEND=noninteractive
# Wait (up to 5 min) for another apt run to finish instead of failing on the dpkg lock: a dropped
# ssh can leave an earlier setup's apt-get running, and Pi OS runs its own updates at boot.
apt_get() { apt-get -o DPkg::Lock::Timeout=300 "$@"; }
apt_get update -q
apt_get install -y -q --no-install-recommends \
  python3 python3-venv python3-dev build-essential git rsync curl jq \
  nodejs npm can-utils iproute2 gpsd gpsd-clients chrony mkcert libnss3-tools avahi-daemon network-manager ffmpeg
# Camera tools for the optional dashcam (docs/dashcam.md); without a camera fitted they do nothing.
apt_get install -y -q --no-install-recommends rpicam-apps-lite \
  || warn "couldn't install rpicam-apps-lite: the dashcam won't work (everything else does)"

# ---------------------------------------------------------------------------------------------
step "2/8 boot config (CAN HAT + USB power)"
CFG=/boot/firmware/config.txt
[ -f "$CFG" ] || CFG=/boot/config.txt
[ -f "$CFG" ] || die "can't find config.txt in /boot/firmware or /boot"
BLOCK="# >>> glassdash (pi/setup.sh manages this block; edits inside it are replaced)
[all]
dtparam=spi=on
# Waveshare 2-CH CAN HAT+: two MCP2515s on SPI1, 16 MHz crystal. CAN_0 = CS1/INT GPIO22, CAN_1 = CS2/INT GPIO13
dtoverlay=spi1-3cs
dtoverlay=mcp2515,spi1-1,oscillator=16000000,interrupt=22
dtoverlay=mcp2515,spi1-2,oscillator=16000000,interrupt=13
# The 12 V to 5 V buck can supply 5 A but can't say so over USB-PD; without this the Pi caps USB at 600 mA.
usb_max_current_enable=1
# <<< glassdash"
current="$(sed -n '/^# >>> glassdash/,/^# <<< glassdash/p' "$CFG")"
if [ "$current" != "$BLOCK" ]; then
  cp -a "$CFG" "$CFG.glassdash-backup"
  sed -i '/^# >>> glassdash/,/^# <<< glassdash/d' "$CFG"
  printf '\n%s\n' "$BLOCK" >>"$CFG"
  echo "updated $CFG (backup: $CFG.glassdash-backup)"
  REBOOT=1
else
  echo "$CFG already set"
fi

# ---------------------------------------------------------------------------------------------
step "3/8 CAN interface names + settings"
install -d -m 755 "$ETC"
install -d /etc/udev/rules.d
cat >/etc/udev/rules.d/70-glassdash-can.rules <<'EOF'
# glassdash: name the HAT's CAN channels by SPI chip select so they can't swap between boots.
# A swap would put the body bus in normal mode at 500k and the OBD bus listen-only.
SUBSYSTEM=="net", ACTION=="add", KERNELS=="spi1.1", NAME="hscan"
SUBSYSTEM=="net", ACTION=="add", KERNELS=="spi1.2", NAME="swcan"
# Keep ModemManager (if installed) off the u-blox GPS.
SUBSYSTEM=="tty", ATTRS{idVendor}=="1546", ENV{ID_MM_DEVICE_IGNORE}="1"
EOF
if [ ! -f "$ETC/can.env" ]; then
  cat >"$ETC/can.env" <<'EOF'
# Read by glassdash-can-up and glassdash-powerwatch.
HS_IF=hscan
HS_BITRATE=500000
SW_IF=swcan
SW_BITRATE=33333
# 0 leaves the single-wire body bus down (no doors/lights, nothing on OBD pin 1)
SW_ENABLE=1
EOF
fi
[ -f "$ETC/power.env" ] || printf '# Seconds of CAN silence before the Pi powers off (relay delay must be longer)\nIDLE_S=180\n' >"$ETC/power.env"
[ -f "$ETC/dashd.env" ] || printf '# Extra dashd arguments, e.g. DASHD_ARGS="--port 8443"\nDASHD_ARGS=\n' >"$ETC/dashd.env"
udevadm control --reload-rules

# ---------------------------------------------------------------------------------------------
step "4/8 app in $APP, data in $DATA"
id glassdash >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin glassdash
usermod -aG video glassdash   # the camera, for the dashcam
# A USB drive for dashcam clips, if one is mounted (docs/dashcam.md): make it the dash's to write.
if mountpoint -q /mnt/dashcam; then chown glassdash:glassdash /mnt/dashcam; fi
install -d -o glassdash -g glassdash -m 755 "$DATA"
if [ "$SRC" != "$APP" ]; then
  rsync -a --delete --exclude /.git/ --exclude /.venv/ --exclude /data/ --exclude /frontend/node_modules/ \
    --exclude /frontend/dist/ "$SRC/" "$APP/"
fi
PYV=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "need Python 3.11+, have $PYV"
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' \
   && "$APP/.venv/bin/pip" install -q -e "$APP/backend[nav]"; then
  echo "dashd installed with offline navigation (Python $PYV)"
else
  warn "offline navigation engine didn't install (Python $PYV); installing the dash without it"
  "$APP/.venv/bin/pip" install -q -e "$APP/backend"
fi
"$APP/.venv/bin/python" -m dashd.vehicles >/dev/null || die "vehicle profiles don't validate"

if [ "$SKIP_BUILD" = 1 ] && [ -f "$SRC/frontend/dist/index.html" ]; then
  rsync -a --delete "$SRC/frontend/dist/" "$APP/frontend/dist/"
  echo "using the UI already built in $SRC/frontend/dist"
else
  echo "building the UI (a minute or two on a Pi 5)"
  (cd "$APP/frontend" && npm ci --no-fund --no-audit --loglevel=error && npm run build --silent)
fi

# Map, map fonts and nav data come from the Mac (they're big and not in git). Copy them in if the
# repo copy has them; never overwrite settings, saved places or trips already on the Pi.
if [ -d "$SRC/data" ]; then
  rsync -a --exclude tls/ --exclude 'trips*.db*' --exclude settings.json --exclude favorites.json \
    --exclude 'nav/*.osm.pbf' --exclude nav/osm/ "$SRC/data/" "$DATA/"
  # offline.pmtiles (any list of regions, `just map bc ab`) replaces the old BC-only bc.pmtiles
  [ -f "$DATA/maps/offline.pmtiles" ] && rm -f "$DATA/maps/bc.pmtiles" "$SRC/data/maps/bc.pmtiles"
  for f in settings.json favorites.json; do
    [ -f "$SRC/data/$f" ] && [ ! -f "$DATA/$f" ] && cp "$SRC/data/$f" "$DATA/$f"
  done
fi
chown -R glassdash:glassdash "$DATA"
[ -f "$DATA/maps/offline.pmtiles" ] || [ -f "$DATA/maps/bc.pmtiles" ] || warn "no $DATA/maps/offline.pmtiles: the map will show only the route (see docs/pi-setup.md)"
[ -f "$DATA/nav/tiles.tar" ] || warn "no $DATA/nav/tiles.tar: Navigate will say routing data is missing"

# ---------------------------------------------------------------------------------------------
step "5/8 GPS (gpsd) + clock from GPS (chrony)"
# shellcheck disable=SC2012
GPSDEV=$(ls /dev/serial/by-id/*u-blox* 2>/dev/null | head -1 || true)
if [ -z "$GPSDEV" ]; then
  GPSDEV=/dev/ttyACM0
  [ -e "$GPSDEV" ] || warn "GPS not plugged in? using $GPSDEV; re-run setup after plugging it in to pin it by id"
fi
cat >/etc/default/gpsd <<EOF
# glassdash: VK-162 (u-blox 7) USB GPS. -n = keep reading without a client, so chrony gets the time.
START_DAEMON="true"
DEVICES="$GPSDEV"
GPSD_OPTIONS="-n"
USBAUTO="true"
EOF
install -d /etc/chrony/conf.d
cat >/etc/chrony/conf.d/glassdash-gps.conf <<'EOF'
# glassdash: the truck has no internet, so take time from the GPS via gpsd's shared memory.
# USB GPS without PPS is good to about 0.1 s, plenty for trip logs. Internet NTP still wins when present.
refclock SHM 0 refid GPS poll 4 precision 1e-1 offset 0.1 delay 0.5
# The Pi 5 RTC has no battery fitted, so the clock can be far off at boot: step it any time.
makestep 1 -1
EOF
systemctl enable gpsd.socket gpsd.service chrony.service >/dev/null 2>&1 || true
systemctl restart gpsd.service chrony.service || warn "gpsd/chrony didn't restart; the self-check will say more"

# ---------------------------------------------------------------------------------------------
step "6/8 HTTPS certificate (iPad mic needs HTTPS)"
TLS="$DATA/tls"
CA="$ETC/ca"   # outside DATA, which gets chowned to the glassdash user
install -d -o root -g glassdash -m 750 "$TLS"
install -d -o root -g root -m 700 "$CA"
HOST="$(hostname)"
NAMES="$HOST.local $HOST localhost 127.0.0.1 10.42.0.1 $(hostname -I 2>/dev/null | tr ' ' '\n' | grep -v ':' | xargs || true)"
if [ ! -f "$TLS/cert.pem" ] || [ "$(cat "$TLS/names" 2>/dev/null)" != "$NAMES" ]; then
  # shellcheck disable=SC2086
  CAROOT="$CA" mkcert -cert-file "$TLS/cert.pem" -key-file "$TLS/key.pem" $NAMES
  cp "$CA/rootCA.pem" "$TLS/glassdash-ca.crt"   # public half only; rootCA-key.pem stays in $CA, root only
  echo "$NAMES" >"$TLS/names"
  echo "made a certificate for: $NAMES"
else
  echo "certificate already covers: $NAMES"
fi
chown root:glassdash "$TLS/cert.pem" "$TLS/key.pem" "$TLS/glassdash-ca.crt" "$TLS/names"
chmod 640 "$TLS/cert.pem" "$TLS/key.pem"
chmod 644 "$TLS/glassdash-ca.crt"

# ---------------------------------------------------------------------------------------------
step "7/8 WiFi hotspot for the iPad (created, not switched on)"
if command -v raspi-config >/dev/null && [ -z "$(raspi-config nonint get_wifi_country 2>/dev/null)" ]; then
  raspi-config nonint do_wifi_country CA && echo "WiFi country set to CA"
fi
if ! systemctl is-active -q NetworkManager; then
  warn "NetworkManager isn't running; skipping the hotspot"
else
  if [ -n "$SSID" ] || [ -n "$PSK" ] || ! nmcli -t -f NAME connection show | grep -qx glassdash-ap; then
    # Recreating it keeps the old name and password unless new ones were given, so the iPad stays paired.
    # (On a fresh install hotspot.txt does not exist yet; `|| true` stops set -e killing the script there.)
    [ -n "$SSID" ] || SSID="$(sed -n 's/^SSID=//p' "$ETC/hotspot.txt" 2>/dev/null || true)"
    [ -n "$PSK" ] || PSK="$(sed -n 's/^PSK=//p' "$ETC/hotspot.txt" 2>/dev/null || true)"
    SSID="${SSID:-GlassDash}"
    [ -n "$PSK" ] || PSK="$(python3 -c 'import secrets; print("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(12)))')"
    [ ${#PSK} -ge 8 ] || die "--psk must be at least 8 characters"
    nmcli connection delete glassdash-ap >/dev/null 2>&1 || true
    # ipv4.method shared: NetworkManager runs DHCP for the iPad, and NATs to eth0/USB tether if the
    # Pi has internet (needed for Satellite, Street photos and the Claude part of the voice assistant).
    nmcli connection add type wifi ifname wlan0 con-name glassdash-ap autoconnect no ssid "$SSID" \
      802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
      ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled \
      wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp \
      wifi-sec.psk "$PSK" >/dev/null
    printf 'SSID=%s\nPSK=%s\n' "$SSID" "$PSK" >"$ETC/hotspot.txt"
    chmod 600 "$ETC/hotspot.txt"
    echo "hotspot '$SSID' created (password in $ETC/hotspot.txt)"
  else
    echo "hotspot already set up: $(grep SSID= "$ETC/hotspot.txt" 2>/dev/null || echo glassdash-ap)"
  fi
fi

# ---------------------------------------------------------------------------------------------
# Optional: voice on the Pi itself through a USB speakerphone (the kiosk's mic button uses it).
# Re-runs keep the last choice. Turning it off leaves the packages and models in place.
VOICE_ENV="$ETC/voice.env"
if [ -z "$PIVOICE" ]; then
  PIVOICE=0
  grep -qx 'GLASSDASH_PI_VOICE=1' "$VOICE_ENV" 2>/dev/null && PIVOICE=1
fi
if [ "$PIVOICE" = 1 ]; then
  step "pi voice: speech recognition + voice through a USB speakerphone"
  apt_get install -y -q --no-install-recommends alsa-utils
  usermod -aG audio glassdash
  "$APP/.venv/bin/pip" install -q "faster-whisper>=1.1" "piper-tts>=1.3"
  VDIR="$DATA/voice"
  install -d -o glassdash -g glassdash -m 755 "$VDIR"
  # Models are downloaded once, here, so voice works later in the truck with no internet.
  PIPER=en_US-lessac-medium
  for f in "$PIPER.onnx" "$PIPER.onnx.json"; do
    [ -s "$VDIR/$f" ] && continue
    curl -fsSL --retry 3 -o "$VDIR/$f.part" "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/$f" \
      && mv "$VDIR/$f.part" "$VDIR/$f" || warn "couldn't download the Piper voice $f (needs internet; re-run setup)"
  done
  [ -f "$VOICE_ENV" ] || cat >"$VOICE_ENV" <<'EOF2'
# Voice on the Pi through a USB speakerphone (pi/setup.sh --pi-voice / --no-pi-voice).
GLASSDASH_PI_VOICE=1
# ALSA device; auto = the first USB audio device. List them with: arecord -l
GLASSDASH_AUDIO_DEVICE=auto
# Speech recognition model: tiny.en (fastest), base.en (default), small.en (most accurate, slow on a Pi)
GLASSDASH_WHISPER_MODEL=base.en
EOF2
  sed -i 's/^GLASSDASH_PI_VOICE=.*/GLASSDASH_PI_VOICE=1/' "$VOICE_ENV"
  # dashd only uses the models fetched here: never look for them online (the truck has no internet).
  grep -q '^HF_HUB_OFFLINE=' "$VOICE_ENV" || echo 'HF_HUB_OFFLINE=1' >>"$VOICE_ENV"
  WMODEL="$(sed -n 's/^GLASSDASH_WHISPER_MODEL=//p' "$VOICE_ENV")"
  echo "fetching the Whisper ${WMODEL:-base.en} model (first time only, ~150 MB)"
  runuser -u glassdash -- env HOME="$DATA" HF_HUB_OFFLINE=0 "$APP/.venv/bin/python" -c \
    "import sys; from faster_whisper import WhisperModel; WhisperModel(sys.argv[1], device='cpu', compute_type='int8', download_root=sys.argv[2])" \
    "${WMODEL:-base.en}" "$VDIR/whisper" >/dev/null || warn "couldn't fetch the Whisper model (needs internet; re-run setup)"
  chown -R glassdash:glassdash "$VDIR"
  grep -l "USB-Audio" /proc/asound/cards >/dev/null 2>&1 && echo "USB audio: $(awk '/USB-Audio/{sub(/.*USB-Audio - /,""); print; exit}' /proc/asound/cards)" \
    || warn "no USB speakerphone plugged in yet (dashd finds it when it is)"
  echo "pi voice on (settings in $VOICE_ENV; turn off with --no-pi-voice)"
elif [ -f "$VOICE_ENV" ]; then
  sed -i 's/^GLASSDASH_PI_VOICE=.*/GLASSDASH_PI_VOICE=0/' "$VOICE_ENV"
fi

# ---------------------------------------------------------------------------------------------
step "8/8 services"
install -m 755 "$APP/pi/bin/glassdash-can-up" "$APP/pi/bin/glassdash-wifi" "$APP/pi/bin/glassdash-powerwatch" "$APP/pi/bin/glassdash-mode" "$APP/pi/bin/glassdash-remote" "$APP/pi/bin/glassdash-cloud" "$APP/pi/bin/glassdash-cloudwifi" /usr/local/bin/
install -m 755 "$APP/pi/selfcheck.sh" /usr/local/bin/glassdash-selfcheck
install -m 644 "$APP"/pi/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable glassdash-can.service glassdash.service >/dev/null
# Key-off shutdown stays off on the bench; enable it at truck install (docs/pi-setup.md).
if [ "$REBOOT" = 0 ]; then
  systemctl restart glassdash-can.service || warn "CAN bring-up failed: journalctl -u glassdash-can"
  systemctl restart glassdash.service
fi

# ---------------------------------------------------------------------------------------------
# Optional: the dash on the Pi's own screen. Re-runs keep the last choice.
if [ -z "$KIOSK" ]; then
  KIOSK=0
  systemctl is-enabled -q glassdash-kiosk.service 2>/dev/null && KIOSK=1
fi
if [ "$KIOSK" = 1 ]; then
  step "kiosk: dash full screen on the Pi's own screen"
  apt_get install -y -q --no-install-recommends cage chromium wlr-randr fonts-dejavu-core
  id kiosk >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/kiosk --shell /bin/bash kiosk   # no password: nobody can log in as it
  usermod -aG video,render,input kiosk
  [ -f "$ETC/kiosk.env" ] || printf '# 0, 90, 180 or 270 (Touch Display 2 is portrait; 90 or 270 = landscape)\nKIOSK_ROTATE=270\nKIOSK_URL=https://localhost:8000\n' >"$ETC/kiosk.env"
  # Chromium checks certificates against the kiosk user's own NSS store: add the Pi's CA there.
  NSS=/home/kiosk/.pki/nssdb
  install -d -o kiosk -g kiosk -m 700 /home/kiosk/.pki "$NSS"
  [ -f "$NSS/cert9.db" ] || runuser -u kiosk -- certutil -d "sql:$NSS" -N --empty-password
  runuser -u kiosk -- certutil -d "sql:$NSS" -D -n glassdash-ca >/dev/null 2>&1 || true
  # $TLS is root:glassdash 750, so hand the kiosk user its own copy of the (public) CA cert.
  install -o kiosk -g kiosk -m 644 "$TLS/glassdash-ca.crt" /home/kiosk/.pki/glassdash-ca.crt
  runuser -u kiosk -- certutil -d "sql:$NSS" -A -t "C,," -n glassdash-ca -i /home/kiosk/.pki/glassdash-ca.crt
  # Touch doesn't follow the screen rotation under cage: rotate it to match with a libinput
  # calibration matrix (270 checked on a Touch Display 2; the others follow from it).
  ROT="$(sed -n 's/^KIOSK_ROTATE=//p' "$ETC/kiosk.env")"
  case "$ROT" in
    90) MATRIX="0 -1 1 1 0 0" ;;
    180) MATRIX="-1 0 1 0 -1 1" ;;
    270) MATRIX="0 1 0 -1 0 1" ;;
    *) MATRIX="1 0 0 0 1 0" ;;
  esac
  TOUCH_RULE="ENV{ID_INPUT_TOUCHSCREEN}==\"1\", ENV{LIBINPUT_CALIBRATION_MATRIX}=\"$MATRIX\""
  if [ "$(cat /etc/udev/rules.d/99-glassdash-touch.rules 2>/dev/null)" != "$TOUCH_RULE" ]; then
    echo "$TOUCH_RULE" >/etc/udev/rules.d/99-glassdash-touch.rules
    udevadm control --reload && udevadm trigger --subsystem-match=input || true
    echo "touch rotated to match the screen (KIOSK_ROTATE=$ROT)"
  fi
  install -m 755 "$APP/pi/bin/glassdash-kiosk" /usr/local/bin/
  systemctl daemon-reload
  systemctl enable glassdash-kiosk.service >/dev/null
  if [ "$REBOOT" = 0 ]; then
    systemctl restart glassdash-kiosk.service
  fi
  echo "kiosk on (rotation in $ETC/kiosk.env; turn off with --no-kiosk)"
elif systemctl is-enabled -q glassdash-kiosk.service 2>/dev/null; then
  step "kiosk: turning it off"
  systemctl disable --now glassdash-kiosk.service >/dev/null
  systemctl start getty@tty1.service || true
  echo "kiosk off (packages left installed)"
fi

step "done"
SCHEME=https
echo "Dash:       $SCHEME://$HOST.local:8000   (on the hotspot: $SCHEME://10.42.0.1:8000)"
echo "iPad cert:  $SCHEME://$HOST.local:8000/glassdash-ca.crt  (steps in docs/pi-setup.md)"
echo "Hotspot:    sudo glassdash-wifi hotspot   (sudo glassdash-wifi home to go back)"
echo "Check:      sudo glassdash-selfcheck"
if [ "$REBOOT" = 1 ]; then
  printf '\n\033[1mReboot now so the CAN HAT is detected:\033[0m sudo reboot\n'
  echo "then: sudo glassdash-selfcheck"
fi
