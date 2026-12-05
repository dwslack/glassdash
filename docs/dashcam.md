# Dashcam

Loop recording through the windshield while the Pi is on, with the clips around a hard stop kept automatically. Off until you fit a camera and turn it on in Settings › Dashcam.

## What it does

- Records 1-minute clips (MP4, H.264, no sound) while the Pi is on, so from key-on until the Pi shuts down after key-off.
- **Loop:** the rolling recording, capped at **Loop size** (16 GB by default, about 7 hours at 1080p). The oldest clip is deleted when it's full.
- **Saved:** clips that are never deleted automatically. A clip is saved when:
  - the truck slows harder than **0.45 g** (a hard stop; set in Settings), from OBD speed, or
  - you tap **● REC** in the footer, or **Keep this clip** / **Keep** on the Dashcam page.
  It keeps the clip being recorded, the one before, and the next one too if the event was near the end of a clip: at least 30 s either side.
- The **Dashcam** page (Home › Dashcam) plays clips on the iPad and downloads them (Download, then Save to Files or Photos).
- If the disk gets down to 3 GB free, it deletes loop clips first and stops recording if it still can't make room, so trips and settings never run out of space.
- A power cut mid-clip loses only the last second or so of that clip (fragmented MP4).

## What to buy

Where the Pi ends up decides the camera, because the camera has to be at the top of the windshield, behind the mirror.

**If the Pi will be within about 40 cm of the camera spot** (say, on top of the dash or behind the headliner): a **Raspberry Pi camera** on the Pi's camera port. Best picture, no CPU spent decoding.

- **Raspberry Pi Camera Module 3 Wide** (SC0874): 12 MP, 120° view, autofocus. About US$35 list (check Canadian stores: PiShop.ca, CanaKit, Best Buy). Get the Wide one; the standard 75° view misses the lanes either side.
- **Raspberry Pi 5 camera cable, 500 mm** (22-pin to 15-pin). The Pi 5 has the smaller 22-pin connector, so the cable in the camera box doesn't fit. A few dollars; 200 mm and 300 mm also exist.
- A small case or mount for the camera board. The windshield gets very hot in summer; leave air around the board and keep it out of direct sun behind the mirror's shade if you can.

**If the Pi is under the dash or behind the knee bolster** (the likely spot): a ribbon cable won't reach, and long ribbons through a truck are fragile. Use a **USB camera** instead and set Settings › Dashcam › Camera to **USB camera**:

- Any UVC webcam that does **MJPEG at 1920×1080 30 fps** (most do; check the listing). A wide lens (100° or more) is best. Small "USB camera module" boards from ELP or Arducam mount behind the mirror more neatly than a desk webcam.
- A USB 2.0 extension to reach the Pi. Up to about 3 m passive is fine; route it up the A-pillar under the trim.
- The Pi decodes MJPEG and encodes H.264 in software for this, roughly 1 to 1.5 CPU cores at 1080p. Use **720p** if the dash ever feels slow.

Either way, recording to a **USB flash drive or small SSD** instead of the SD card is strongly recommended (next section).

## Storage: why not the SD card

The SD card already holds the OS, and it was corrupted once by power cuts. A dashcam writes continuously: about **2.2 GB an hour at 1080p** (1.3 GB at 720p). A high-endurance card is rated for that, but every write on the OS card is one more chance of trouble at a power cut, and a full card would stop the dash.

So: put clips on a **USB drive** of their own. A 64 GB or 128 GB USB 3 flash drive (SanDisk Ultra Fit or similar, sits flush in the port) is enough; a small USB SSD is more durable. Format it **ext4** on the Pi (it can't be read on a Mac/Windows directly, but you get clips off it through the iPad anyway, and ext4 handles power cuts better than exFAT).

Set it up once, on the Pi, with the drive plugged in. **This erases the drive.** Check the device name in the `lsblk` output first: it's the one with the drive's size, usually `sda`.

```sh
lsblk -o NAME,SIZE,MODEL,MOUNTPOINT
```

Then, replacing `sda` only if `lsblk` showed a different name:

```sh
sudo wipefs -a /dev/sda && sudo parted -s /dev/sda mklabel gpt mkpart dashcam ext4 0% 100% && sudo mkfs.ext4 -F -L dashcam /dev/sda1
sudo mkdir -p /mnt/dashcam
echo 'LABEL=dashcam /mnt/dashcam ext4 defaults,noatime,nofail,x-systemd.device-timeout=10s 0 2' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload && sudo mount /mnt/dashcam && sudo chown glassdash:glassdash /mnt/dashcam
sudo systemctl restart glassdash
```

`nofail` means the Pi still boots if the drive is missing; the dash then falls back to the SD card. Settings › Dashcam › Status says which one it's using.

Without a USB drive, clips go to `/var/lib/glassdash/dashcam` on the SD card. If you do that, keep Loop size modest (8 to 16 GB on the 64 GB card).

## Fitting the Pi camera

Power off first. Pi 5 camera port: **CAM/DISP 0** (either works; the code uses the first camera found). Lift the connector's latch, slide the narrow end of the cable in with the contacts facing the latch side as printed on the board, close the latch. Wide end into the camera with the contacts toward the board.

Then on the Pi:

```sh
rpicam-hello --list-cameras
glassdash-selfcheck
```

You should see `0 : imx708_wide` and "camera found". Turn on Settings › Dashcam › Record, open Home › Dashcam, and check the picture after the first clip (a minute). If it's upside down, tick **Camera is upside down**.

## Load on the Pi

The Pi 5 has no hardware video encoder, so encoding takes about one of its four cores at 1080p30 (Raspberry Pi's own measurements), less than half a core at 720p. The dash, CAN polling and navigation use little, so 1080p is fine, but the Pi runs warmer: the Active Cooler handles it on the bench; check `vcgencmd measure_temp` in a hot parked truck before trusting it in July.

## Trying it without a camera

The whole recording path (clips, loop, saving, the Dashcam page) runs with a test pattern instead of a camera:

```sh
GLASSDASH_FAKE_CAMERA=1 just sim
```

Then Settings › Dashcam › Record on, and wait a minute. On the Pi: add `GLASSDASH_FAKE_CAMERA=1` as a line in `/etc/glassdash/dashd.env` and `sudo systemctl restart glassdash` (remove it again before fitting the real camera).

## Not done yet

- Speed and GPS position burned into the video. (Clip times match the trip log, which has both.)
- Saving on a bump while parked: the Pi is off when the truck is parked.
- Night quality depends on the camera; the Pi camera's HDR mode (better with headlights) isn't wired up yet.
