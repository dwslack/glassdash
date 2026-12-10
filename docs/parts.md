# Parts list

What glassdash runs on, and what one truck install uses. Links go to the maker's page where there is one, otherwise to a search, because listings change. Any equivalent part works unless the note says otherwise.

Rough cost: about US$300 for the core and the install parts, plus a screen if you don't already have an iPad or tablet. Prices move, so check before you buy.

## Core

| Part | Why | Link |
|---|---|---|
| Raspberry Pi 5, 4 GB | Runs dashd, the maps and routing, and serves the dash over WiFi. 4 GB is plenty. | [raspberrypi.com](https://www.raspberrypi.com/products/raspberry-pi-5/) |
| Raspberry Pi Active Cooler | The Pi 5 throttles in a hot cab without it. | [raspberrypi.com](https://www.raspberrypi.com/products/active-cooler/) |
| Waveshare 2-CH CAN HAT+ | Two CAN channels: channel 1 on the OBD bus (500k), channel 2 listening to GM single-wire CAN for doors and lights. The setup script expects this board. | [waveshare.com](https://www.waveshare.com/2-ch-can-hat-plus.htm) |
| USB GPS, u-blox 7 or newer (VK-162 or similar) | Position for the map, nav and trip log. Works with gpsd. | [search](https://www.amazon.com/s?k=VK-162+USB+GPS+u-blox) |
| 64 GB high-endurance microSD (SanDisk High Endurance or similar) | Ordinary cards wear out fast under constant logging. | [search](https://www.amazon.com/s?k=SanDisk+High+Endurance+64GB+microSD) |
| Tall Pi 5 case with room for a HAT and the cooler (KKSB or similar) | The HAT has to sit on a stacking header above the Active Cooler. | [search](https://www.amazon.com/s?k=KKSB+Raspberry+Pi+5+case+HAT) |

## Screen (pick one)

| Part | Notes | Link |
|---|---|---|
| iPad or any tablet with a browser | Joins the Pi's WiFi hotspot and shows the dash in Safari or Chrome. Can be added to the home screen as an app. | Use what you have |
| Raspberry Pi Touch Display 2 | Runs the dash as a kiosk straight off the Pi (`setup.sh --kiosk`). | [raspberrypi.com](https://www.raspberrypi.com/products/touch-display-2/) |
| Old iPad (iOS 9 era) | Gauges-only page at `/legacy.html`. | Use what you have |
| Tablet mount (suction or vent) | | [search](https://www.amazon.com/s?k=tablet+car+mount+suction) |

## Power and wiring (truck install)

| Part | Why | Link |
|---|---|---|
| 12 V to 5 V 5 A USB-C buck converter | Powers the Pi from the truck. Without USB-PD the Pi needs `usb_max_current_enable=1`, which `setup.sh` sets. | [search](https://www.amazon.com/s?k=12V+to+5V+5A+USB-C+buck+converter) |
| Delay-off timer relay, 12 V (DROK or similar) | Keeps the Pi powered for a few minutes after key-off so it can shut down cleanly. A 3D-printable enclosure is in [hardware/](../hardware/). | [search](https://www.amazon.com/s?k=DROK+delay+off+timer+relay+12V) |
| Add-a-circuit fuse taps (mini and low-profile mini) | One constant and one ignition-switched feed from the fuse block. | [search](https://www.amazon.com/s?k=add+a+circuit+fuse+tap+mini+low+profile) |
| OBD-II Y splitter | Keeps the OBD port free for a scan tool. | [search](https://www.amazon.com/s?k=OBD2+Y+splitter+cable) |
| OBD-II male pigtail | Bare wires for CAN-H, CAN-L, single-wire CAN (pin 1) and ground into the HAT. | [search](https://www.amazon.com/s?k=OBD2+male+pigtail+cable) |
| 16 AWG two-conductor wire, heat-shrink, loom | | [search](https://www.amazon.com/s?k=16+AWG+2+conductor+automotive+wire) |

## Optional

| Part | What it adds | Link |
|---|---|---|
| USB speakerphone (Poly Sync 20 or similar) | Voice assistant on the Pi screen. | [search](https://www.amazon.com/s?k=Poly+Sync+20+speakerphone) |
| USB UVC camera, wide angle | Dashcam ([docs/dashcam.md](dashcam.md)). | [search](https://www.amazon.com/s?k=USB+UVC+camera+wide+angle+metal) |
| USB SSD | Where dashcam clips go, instead of the SD card. | [search](https://www.amazon.com/s?k=portable+USB+SSD+500GB) |
| 4G USB modem (Waveshare SIM7600 or similar) and a data SIM | Cloud sync and remote check-in away from home WiFi. | [search](https://www.amazon.com/s?k=Waveshare+SIM7600+USB+dongle) |

## Before you buy

- The software is tested on a 2011 GM full-size truck. Other vehicles need a profile ([CONTRIBUTING.md](../CONTRIBUTING.md)).
- Turn off the 120 Ω terminator on the HAT's channel 2 before it goes on the single-wire bus. See the README's Truck view section.
- Never put 12 V on the Pi's header pins. The Pi gets 5 V from the buck over USB-C only.
