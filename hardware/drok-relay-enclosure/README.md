# DROK delay-off relay enclosure

A two-part printed box (base + screw-on lid) for the DROK LCD delay-off timer
relay that switches 12 V to the Pi's buck converter. The board's screw
terminals carry constant 12 V, so under the dash it needs a cover: a loose
strand touching a metal bracket blows the fuse at best.

![Exploded view](img/exploded.png)

| Top view (window over the LCD) | Base, inside |
|---|---|
| ![Top](img/top.png) | ![Base](img/base-inside.png) |

## Board size is NOT verified

The default numbers are placeholders. Seller listings for this board (an
XY-LJ02-style DC 6-30 V timer relay with LCD and four buttons) disagree:
one says 80 x 38.3 x 19 mm, another 71 x 39 x 25 mm, and none publish hole
positions or a terminal drawing. **Measure your board and edit the MEASURE
block in `drok_enclosure.scad` before printing.** You need:

1. Board length and width (`board_l`, `board_w`)
2. Height of the tallest part above the PCB, usually the relay or the
   terminal blocks (`comp_h`), and solder-pin height below it (`under_h`)
3. Mounting hole centres from the lower-left corner, and hole diameter
   (`board_holes`, `board_hole_d`). If there are no usable holes, set
   `mount = "rails"`: the board rests on edge rails and posts on the lid
   clamp it down.
4. LCD glass position and size (`lcd_pos`, `lcd_size`)
5. Which ends the terminals are on (`slot_left`, `slot_right`; turn off or
   move a slot if one end has no wires)

The STLs in `stl/` are built from the placeholder numbers. They are there
to look at, not to print blind.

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
- Optional button holes (`button_holes = true`) once you have measured the
  button positions. Otherwise take the lid off to change the delay; it is
  set once.
- Flat back for 3M Dual Lock. Optional screw ears (`mount_ears = true`).
- "12V RELAY" debossed on the lid.

Outside size with the placeholder numbers: about 105 x 45 x 29 mm.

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
