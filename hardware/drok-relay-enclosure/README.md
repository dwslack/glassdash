# DROK delay-off relay enclosure

A two-part printed box (base + screw-on lid) for the DROK LCD delay-off timer
relay that switches 12 V to the Pi's buck converter. The board's screw
terminals carry constant 12 V, so under the dash it needs a cover: a loose
strand touching a metal bracket blows the fuse at best.

![Exploded view](img/exploded.png)

| Top view (window over the LCD) | Base, inside |
|---|---|
| ![Top](img/top.png) | ![Base](img/base-inside.png) |

## Board size

Read from photos of a real board with a ruler and Mitutoyo calipers
(Dec 2026), good to about +/- 0.5 mm:

| | |
|---|---|
| Board | 80 x 38.3 mm, 1.6 mm PCB |
| Mounting holes | 4x ~3 mm, centres ~72 mm apart lengthwise, ~32 mm across |
| Tallest part | SRD-05VDC relay, ~15.3 mm above the PCB |
| Power end | 5-way terminal: supply +/- and trigger |
| Relay end | 3-way terminal: NO / COM / NC |
| Buttons | STOP, SET, UP, DOWN along one long edge |
| Micro USB | on the other long edge, not used (box has no hole for it) |

The board is held with M2.5 self-tapping screws in 3 mm holes, which
leaves a little slack if the hole spacing is off by a fraction of a mm.
If your board differs, edit the MEASURE block in `drok_enclosure.scad`,
or set `mount = "rails"` (board rests on edge rails, lid posts clamp it,
holes not used).

Worth a quick check before the real print: print only the bottom 8 mm of
the base (most slicers can cut a model) and set the board on the
standoffs.

## Why not inside the Pi case

Stacking the DROK on the CAN HAT inside the KKSB case was tried on the
bench. It does not work well:

- The relay stands ~17 mm above the PCB and the board would sit above the
  HAT's stacking-header pins, so the KKSB lid cannot close.
- It puts constant-12 V screw terminals right over the 3.3 V GPIO header.
  One loose strand there kills the Pi.
- It covers the Active Cooler's air path and the HAT's CAN terminals.
- Anyone changing the delay or a fuse has to open the computer.

A separate box keeps 12 V wiring away from the Pi. To keep the two
together, Dual Lock this box to the side of the KKSB case, not its
vented top.

## Features

- Corner screw bosses for the lid: 4x M3 x 10 self-tapping, or M3 heat-set
  inserts with `use_inserts = true`.
- Board on four standoffs (M3 or M2.5 self-tapping), or on rails.
- Wire slots open from the top rim on each end, so a pre-wired board drops
  in and the lid closes over the wires. Rounded slot bottoms so insulation
  is not cut.
- Zip-tie bridge just inside each slot for strain relief, so a tug on the
  harness pulls on the box, not the screw terminals.
- Side vents (low row in, high row out). The relay coil and regulator make
  a little heat; the cab makes a lot more.
- LCD window with a pocket on the inside for a 1 mm clear sheet
  (PETG, acrylic or polycarbonate offcut, held with a drop of CA or
  silicone). Or `lid_style = "solid"` and print the lid in clear PETG.
- Button holes over STOP / SET / UP / DOWN, so the delay can be changed
  with a pen or hex key without opening the box (`button_holes = false`
  to close them).
- Flat back for 3M Dual Lock. Optional screw ears (`mount_ears = true`).
- "12V" debossed on the lid over the relay.

Outside size: about 105 x 47 x 29 mm. No hole for the micro USB (the board is powered from the 12 V terminals) and none for the relay: it has about 3 mm of headroom under the lid.

## Printing

- **Material: PETG or ASA. Not PLA.** A parked truck in summer sun gets
  the dash area well above PLA's 55-60 C softening point, and a sagging
  box around a 12 V terminal is the thing this is meant to prevent. ASA is
  best for heat and UV; PETG is easier to print and fine under the dash.
- 0.2 mm layers, 3-4 perimeters, 20-30 % infill. No supports.
- Base prints open side up. Lid prints outside face down (the STL is
  already oriented that way).
- Test-fit the board in the base before wiring. If the standoff holes are
  tight, run the screw in once by hand to cut the thread.

## Build the STLs and pictures

```
openscad -D 'part="base"' -o stl/base.stl drok_enclosure.scad
openscad -D 'part="lid"'  -o stl/lid.stl  drok_enclosure.scad
openscad -D 'part="exploded"' --colorscheme=Tomorrow --imgsize=1600,1100 \
  --autocenter --viewall --camera=0,0,0,55,0,35,0 -o img/exploded.png drok_enclosure.scad
```

`part` can also be `assembly` or `print` (both parts laid out together).
Any parameter can be overridden with `-D`, for example
`-D board_l=71 -D board_w=39 -D comp_h=20`.
