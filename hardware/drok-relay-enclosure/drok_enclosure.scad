// Enclosure for the DROK LCD delay-off timer relay (XY-LJ02 style board,
// DC 6-30 V, LCD + 4 buttons, screw terminals for power, trigger and
// COM/NO/NC). Parametric: change the numbers in the MEASURE block to
// match your board, then export the base and lid.
//
// The board numbers below were read from photos of a real board with a
// ruler and calipers (80 x 38.3 mm, holes ~72 x 32 mm apart). Check yours
// with a test print of the base first: see README.
//
// Export:
//   openscad -D 'part="base"' -o base.stl drok_enclosure.scad
//   openscad -D 'part="lid"'  -o lid.stl  drok_enclosure.scad
// part = "base" | "lid" | "assembly" | "exploded" | "print" (both, laid out)
//
// Print: PETG or ASA, not PLA (a closed cab in summer sun gets well above
// PLA's ~55-60 C softening point). 0.2 mm layers, 3-4 walls, 20-30 % infill.
// Base prints open side up, lid prints outside face down. No supports.
//
// Hardware: 4x M3 x 10 self-tapping (or M3 machine screws into heat-set
// inserts, set use_inserts=true), plus 4x M2.5 x 6 self-tapping screws for the
// board if mount="screws". Back is flat for 3M Dual Lock.

part = "exploded";

/* ===================== MEASURE ===================== */
// Read from David's caliper + ruler photos of his board (Dec 2026).
// Good to about +/- 0.5 mm. Board coordinates: x along the length from
// the power end (5 terminals: +/- supply and trigger), y across from the
// button edge. The relay end has the 3 NO/COM/NC terminals.
board_l      = 80.0;   // board length (ruler)
board_w      = 38.3;   // board width (ruler)
board_t      = 1.6;    // PCB thickness
comp_h       = 17.5;   // tallest part above the PCB top: the SRD-05VDC relay (~15.3) + margin
under_h      = 2.5;    // solder-pin height under the PCB

// Mounting holes: centres ~72 mm apart lengthwise, ~32 mm across (caliper).
board_holes  = [[4, 3.15], [76, 3.15], [4, 35.15], [76, 35.15]];
board_hole_d = 3.0;

// LCD glass, lower-left corner and size.
lcd_pos      = [10.5, 13.0];
lcd_size     = [33.5, 18.5];
// Buttons STOP, SET, UP, DOWN (centres), along the y=0 edge.
buttons      = [[14.5, 4.6], [26.3, 4.6], [37.5, 4.6], [49.3, 4.6]];

/* ===================== OPTIONS ===================== */
mount        = "screws";  // "screws" = standoffs into board holes
                          // "rails"  = board rests on edge rails, lid posts clamp it
lid_style    = "window";  // "window" = opening + pocket for a clear sheet
                          // "solid"  = no window (print in clear PETG to see LCD)
window_margin = 2.0;      // window extra around the LCD
sheet_t      = 1.0;       // clear sheet thickness (PETG/acrylic/polycarbonate)
sheet_margin = 3.0;       // sheet overlap past the window edge on each side
button_holes = true;      // holes over the buttons (press with a pen or hex key)
button_hole_d = 5.0;
vents        = true;
zip_anchors  = true;      // zip-tie strain relief bridges at each wire end
mount_ears   = false;     // screw ears on the ends, as well as Dual Lock

// Wire slots: one per end wall, open from the top rim so pre-wired
// terminals drop in and the lid closes the slot.
// [enabled, centre offset from the board centreline, width, depth from rim]
// Left end: constant 12 V +/- and IGN trigger. Right end: COM / NO out.
slot_left    = [true, 0.8, 18, 7];   // power end: 12 V, ground, IGN trigger
slot_right   = [true, 3.6, 12, 7];   // relay end: COM and NO

/* ===================== SHELL ===================== */
wall      = 2.4;
floor_t   = 2.4;
lid_t     = 2.4;
clr       = 1.0;    // gap around the board
clr_usb   = 2.5;    // gap on the micro-USB / relay edge: the USB shell sits at or just past the PCB edge
boss_d    = 7.5;    // corner screw boss diameter
end_room  = 9.0;    // extra room at each end for wire bends + bosses
lid_gap   = 1.0;    // gap between tallest part and lid underside
corner_r  = 3.0;
use_inserts = false;
pilot_d   = use_inserts ? 4.0 : 2.6;   // M3 self-tap pilot or heat-set hole
lid_hole_d  = 3.4;
lid_head_d  = 6.2;
lip_h     = 2.0;    // locating lip on the lid
lip_clr   = 0.3;
fit_tol   = 0.25;

standoff_h  = mount == "screws" ? max(under_h + 1.5, 4.5) : max(under_h + 1.0, 4.0);
standoff_od = 6.0;
board_pilot = 2.1;  // M2.5 self-tap into PETG: leaves +/-0.25 mm slack in the 3 mm board holes

$fn = 48;

/* ===================== DERIVED ===================== */
in_l = board_l + 2*clr + 2*end_room;
in_w = board_w + clr + clr_usb;
in_h = standoff_h + board_t + comp_h + lid_gap;
out_l = in_l + 2*wall;
out_w = in_w + 2*wall;
out_h = floor_t + in_h;
// board origin inside the base
bx = wall + end_room + clr;
by = wall + clr;
bz = floor_t + standoff_h;

boss_xy = [[wall + boss_d/2, wall + boss_d/2],
           [out_l - wall - boss_d/2, wall + boss_d/2],
           [wall + boss_d/2, out_w - wall - boss_d/2],
           [out_l - wall - boss_d/2, out_w - wall - boss_d/2]];

/* ===================== HELPERS ===================== */
module rbox(l, w, h, r) {
  hull() for (x = [r, l-r], y = [r, w-r]) translate([x, y, 0]) cylinder(r=r, h=h);
}

/* ===================== BASE ===================== */
module base() {
  difference() {
    union() {
      difference() {
        rbox(out_l, out_w, out_h, corner_r);
        translate([wall, wall, floor_t]) cube([in_l, in_w, in_h + 1]);
      }
      // corner bosses, fused to the walls
      for (p = boss_xy) translate([p[0], p[1], 0]) {
        cylinder(d=boss_d, h=out_h);
        // fillet the boss into the corner
        translate([p[0] < out_l/2 ? -boss_d/2 : 0, p[1] < out_w/2 ? -boss_d/2 : 0, 0])
          cube([boss_d/2, boss_d/2, out_h]);
      }
      // board supports
      if (mount == "screws")
        for (h = board_holes) translate([bx + h[0], by + h[1], 0])
          cylinder(d=standoff_od, h=bz);
      else
        for (y = [by, by + board_w - 2]) translate([bx, y, 0])
          cube([board_l, 2, bz]);
      // end stops so a rails-mounted board cannot slide
      if (mount == "rails")
        for (x = [bx - 1.5, bx + board_l + clr*0.5]) translate([x, by + board_w/2 - 5, 0])
          cube([1.5, 10, bz + board_t + 2]);
      if (zip_anchors) zip_bridges();
      if (mount_ears) ears();
    }
    // lid screw holes
    for (p = boss_xy) translate([p[0], p[1], floor_t + 2]) cylinder(d=pilot_d, h=out_h);
    // board screw pilots
    if (mount == "screws")
      for (h = board_holes) translate([bx + h[0], by + h[1], floor_t * 0.5])
        cylinder(d=board_pilot, h=bz);
    // wire slots
    wire_slot(slot_left, 0);
    wire_slot(slot_right, 1);
    // side vents: low row lets air in, high row lets it out
    if (vents)
      for (y = [-1, out_w - wall - 1], z = [floor_t + 4, out_h - 8])
        for (i = [0 : 5]) translate([out_l/2 - 27.5 + i*11, y, z])
          cube([6, wall + 2, 2.4]);
  }
}

module wire_slot(s, side) {
  if (s[0]) {
    w = s[2]; d = s[3];
    x = side == 0 ? -1 : out_l - wall - 1;
    translate([x, by + board_w/2 + s[1] - w/2, out_h - d])
      union() {
        translate([0, 0, w > 2*2 ? 2 : 0]) cube([wall + 2, w, d + 1]);
        // rounded bottom so insulation is not cut
        translate([0, 2, 2]) rotate([0, 90, 0]) cylinder(r=2, h=wall + 2);
        translate([0, w - 2, 2]) rotate([0, 90, 0]) cylinder(r=2, h=wall + 2);
        translate([0, 2, 0]) cube([wall + 2, w - 4, 4]);
      }
  }
}

module zip_bridges() {
  // a bridge just inside each end; the tunnel runs across the box so a
  // 3.6 mm zip tie can loop round the wire bundle lying on top
  for (x = [wall + boss_d + 0.5, out_l - wall - boss_d - 0.5 - 8])
    translate([x, out_w/2 - 7, floor_t - 0.01])
      difference() {
        cube([8, 14, 4.4]);
        translate([2, -1, -0.01]) cube([4, 16, 2.4]);
      }
}

module ears() {
  // screw ears (M4 / #8) on each end, flush with the back
  for (x = [-11, out_l - 4]) translate([x, out_w/2 - 9, 0])
    difference() {
      rbox(15, 18, 3, 3);
      translate([x < 0 ? 5.5 : 9.5, 9, -1]) cylinder(d=4.5, h=5);
    }
}

/* ===================== LID ===================== */
// Built outside face down (z=0 is the outside face), ready to print.
win = [lcd_size[0] + 2*window_margin, lcd_size[1] + 2*window_margin];
// window centre in lid coordinates (lid is mirrored when flipped onto the base,
// so x is mirrored here: the lid prints face down)
function lidx(x) = out_l - x;
win_c = [lidx(bx + lcd_pos[0] + lcd_size[0]/2), by + lcd_pos[1] + lcd_size[1]/2];

module lid() {
  difference() {
    union() {
      rbox(out_l, out_w, lid_t, corner_r);
      // locating lip that drops inside the walls, broken at bosses and slots
      difference() {
        translate([wall + lip_clr, wall + lip_clr, lid_t - 0.01])
          difference() {
            cube([in_l - 2*lip_clr, in_w - 2*lip_clr, lip_h]);
            translate([1.6, 1.6, -1]) cube([in_l - 2*lip_clr - 3.2, in_w - 2*lip_clr - 3.2, lip_h + 2]);
          }
        for (p = boss_xy) translate([lidx(p[0]), p[1], 0]) cylinder(d=boss_d + 1.2, h=20);
      }
      // hold-down posts for rails mount: press the board edges at the ends
      if (mount == "rails")
        for (x = [bx + 4, bx + board_l - 4], y = [by + 2, by + board_w - 2])
          translate([lidx(x) - 1.5, y - 1.5, lid_t - 0.01])
            cube([3, 3, in_h - (standoff_h + board_t) + 0.3]);
      if (lid_style == "window") {
        // frame lip round the sheet pocket, so the pocket can be deeper than the lid
        translate([win_c[0] - win[0]/2 - sheet_margin - 1.6, win_c[1] - win[1]/2 - sheet_margin - 1.6, lid_t - 0.01])
          difference() {
            cube([win[0] + 2*sheet_margin + 3.2, win[1] + 2*sheet_margin + 3.2, sheet_t + 0.4]);
            translate([1.6, 1.6, -1]) cube([win[0] + 2*sheet_margin, win[1] + 2*sheet_margin, 5]);
          }
      }
    }
    // screw holes with counterbore on the outside face
    for (p = boss_xy) translate([lidx(p[0]), p[1], -1]) {
      cylinder(d=lid_hole_d, h=lid_t + 5);
      cylinder(d=lid_head_d, h=1 + 1.2);
    }
    if (lid_style == "window") {
      // through window
      translate([win_c[0] - win[0]/2, win_c[1] - win[1]/2, -1]) cube([win[0], win[1], lid_t + 5]);
      // pocket on the inside for the clear sheet (glue or a drop of CA)
      translate([win_c[0] - win[0]/2 - sheet_margin - fit_tol, win_c[1] - win[1]/2 - sheet_margin - fit_tol, lid_t - 0.8])
        cube([win[0] + 2*sheet_margin + 2*fit_tol, win[1] + 2*sheet_margin + 2*fit_tol, 5]);
    }
    if (button_holes)
      for (b = buttons) translate([lidx(bx + b[0]), by + b[1], -1]) cylinder(d=button_hole_d, h=lid_t + 5);
    // label, debossed on the outside face
    // over the relay, clear of the window and button holes
    translate([lidx(bx + 61), by + 22, -0.01]) mirror([1, 0, 0]) linear_extrude(0.6)
      text("12V", size=7, halign="center", valign="center", font="Liberation Sans:style=Bold");
  }
}

/* ===================== GHOST BOARD ===================== */
module ghost_board() {
  translate([bx, by, bz]) {
    color("seagreen") difference() {
      cube([board_l, board_w, board_t]);
      for (h = board_holes) translate([h[0], h[1], -1]) cylinder(d=board_hole_d, h=5);
    }
    color("dimgray") translate([lcd_pos[0], lcd_pos[1], board_t]) cube([lcd_size[0], lcd_size[1], 6]);
    color("lightskyblue") translate([lcd_pos[0] + 1, lcd_pos[1] + 1, board_t + 6]) cube([lcd_size[0] - 2, lcd_size[1] - 2, 0.2]);
    color("royalblue") translate([51, 13, board_t]) cube([20, 19, 15.3]);  // relay
    color("limegreen") translate([0.5, 6.5, board_t]) cube([7.5, 27, 10]);   // 5-way power/trigger
    color("limegreen") translate([board_l - 8, 14.5, board_t]) cube([7.5, 16.5, 10]); // NO/COM/NC
    color("darkgreen") for (x = [65, 72]) translate([x, 5, board_t]) cylinder(d=6.3, h=11);  // caps
    color("black") for (b = buttons) translate([b[0], b[1], board_t]) cylinder(d=3.5, h=4);
  }
}

/* ===================== OUTPUT ===================== */
module lid_on_base(z = 0) {
  translate([out_l, 0, out_h + lid_t + z]) rotate([0, 180, 0]) lid();
}

if (part == "base") base();
else if (part == "lid") lid();
else if (part == "assembly") { color("darkorange") base(); ghost_board(); color("orange", 0.9) lid_on_base(); }
else if (part == "exploded") { color("darkorange") base(); ghost_board(); color("orange", 0.9) lid_on_base(25); }
else if (part == "print") { base(); translate([0, out_w + 8, 0]) lid(); }

echo(str("Outside size: ", out_l, " x ", out_w, " x ", out_h + lid_t, " mm"));
