// nabu Rev 1 Desktop Enclosure — Braun / Nothing Studio (Bambu AMS Multi-Color)
// Parametric OpenSCAD design for Bambu P2S + AMS — ZERO supports required.
//
// Proportions: 184 mm (W) x 62 mm (H) x 55 mm (D), leaning 12 deg BACKWARD toward your eyes.
// AMS Colorway (your spools): Matte Black, Matte White, Red, + Normal White (LED diffusers).
//
// How to slice the multi-color front bezel in Bambu Studio (zero painting needed!):
//   Select nabu_front_white.stl + nabu_front_black.stl + nabu_front_red.stl together,
//   drag onto the build plate, click "Yes" to load as a single multi-part object, and assign:
//     - nabu_front_white.stl -> Matte White PLA
//     - nabu_front_black.stl -> Matte Black PLA
//     - nabu_front_red.stl   -> Red PLA
//   All inlays are 0.8 mm (4 layers at 0.20 mm) flush face-down on the PEI bed -> only ~8 swaps!
//
// Separate single-color parts:
//   - nabu_back.stl        -> Matte Black PLA (rear shell + 12 deg foot + rear speaker + PCB standoffs)
//   - nabu_boot_button.stl -> Red PLA (captive clickable thumb button resting on Feather BOOT switch)
//   - nabu_diffuser.stl    -> Normal White PLA (4 press-fit translucent LED buttons)
//
// Fast fit-test prints (~5-10 min each):
//   - test_pcb_fit.stl     -> Perma-Proto left/right M3 standoffs + 2 center edge cradles
//   - test_speaker_fit.stl -> Rear speaker pill grille + oval sealing rim + 4 M3 bosses
//   - test_controls_leds.stl -> Left RESET/BOOT pill + red plunger + right 4-LED pill + 4 diffusers
//
// Right-handed board-aligned coordinates (exact match to holding Perma-Proto facing you):
//   +X = right (Row 1 / Feather / USB-C on LEFT; Row 60 / Red-Blue-Green-Yellow LEDs on RIGHT)
//   +Y = up    (LEDs & lower rail near bottom; 100 uF cap near top)
//   +Z = front (Z = 0 rear speaker face -> Z = outer_d = 55.0 mm front face)

/* [Render Mode] */
part = "desk"; // ["desk", "exploded", "section_x", "section_boot", "section_leds", "front_white", "front_black", "front_red", "back", "boot_button", "test_pcb", "test_speaker", "test_controls"]
print_orient = false; // Set true when exporting front_* STLs for bed-flat face-down AMS printing
show_hardware = true; // Ghost hardware preview in exploded / section views

/* [Outer Dimensions & Sculpting] */
outer_w = 184.0;
outer_h = 62.0;
outer_d = 55.0;     // Z = 0 rear speaker face .. Z = 55.0 minimal Braun front face
tilt_deg = 12.0;    // Backward tilt (front face angles 12 deg UP toward your eyes!)
wall = 2.6;
front_t = 2.6;
back_t = 2.6;
front_depth = 14.5; // Seam at Z = 40.5 -> entire left USB-C U-slot stays cleanly inside front bezel
seam_z = outer_d - front_depth;
corner_r = 9.0;     // Smooth Braun-style rounded corners
edge_bevel = 2.4;   // 45-deg sculpted chamfer on front & back edges (zero supports!)
lip_clear = 0.25;   // Bambu P2S interlocking seam clearance
inlay_d = 0.80;     // 4 layers @ 0.20 mm flush AMS face-down color inlay depth

/* [Speaker Specs — Centered on Inside of Rear Wall (Z = 0)] */
spk_w = 70.0;
spk_h = 31.0;
spk_d = 17.0;
spk_hole_dx = 63.5; // Fits 63.0-64.0 mm variants
spk_hole_dy = 24.0;
spk_cx = outer_w / 2; // Dead-center horizontally (X = 92.0)
spk_cy = outer_h / 2; // Dead-center vertically (Y = 31.0)
spk_standoff = 4.2;   // Boss depth inside rear wall so M3x6 or M3x8 never pokes through back

/* [Perma-Proto & Component Placement (exact Adafruit Eagle BRDs + caliper specs)] */
pcb_w = 157.48;
pcb_h = 50.80;
pcb_t = 1.70;
pcb_x0 = 13.0;                        // Leaves 10.4 mm left of PCB edge for Feather + USB-C overhang
pcb_y0 = (outer_h - pcb_h) / 2;       // Centered vertically (Y = 5.6 .. 56.4)
solder_gap = 5.2;                     // Generous clearance between speaker back & underside solder tails
pcb_z0 = back_t + spk_standoff + spk_d + solder_gap; // 29.0 mm
standoff_h = pcb_z0 - back_t;         // 26.4 mm

// Exact Eagle mounting holes (Ø3.2 mm) — left & right clear centered 70 mm speaker by 35+ mm
pcb_outer_holes_x = [3.81, 153.67];
pcb_center_x = 78.74;
pcb_holes_y = 25.40;

// Caliper heights measured from BOTTOM (back) of Perma-Proto toward front face (+Z)
mic_top_h = 16.0;    // Mic top at Z = 45.0
led_top_h = 13.2;    // LED tops at Z = 42.2
usbc_top_h = 17.8;   // USB-C top at Z = 46.8 -> center at 45.2
amp_top_h = 20.5;    // Amp terminal tip at Z = 49.5 (+2.9 mm clear of inner front wall 52.4)
boot_switch_h = 16.5; // Feather PCB top (~14.6) + KMR2 tactile switch (1.9) = 16.5 mm -> Z = 45.5

// Exact component XY positions (row r -> 3.81 + (r-1)*2.54)
mic_x = pcb_x0 + 69.85;       // Row 27 -> X = 82.85
mic_y = pcb_y0 + 25.40;       // Centerline -> Y = 31.00
led_xs = [for (r = [51, 53, 55, 57]) pcb_x0 + 3.81 + (r - 1) * 2.54]; // Red, Blue, Green, Yellow
led_y = pcb_y0 + 9.50;        // Y = 15.10

// Feather ESP32-S3 exact Eagle coords (pin 1 RST at row 1 col C -> X = 3.81, Y = 16.51)
feather_x0 = pcb_x0 - 2.54;
feather_y0 = pcb_y0 + 15.24;
usbc_y = feather_y0 + 11.43;  // Y = 32.27
usbc_z = pcb_z0 + usbc_top_h - 1.6; // Z = 45.2
reset_x = feather_x0 + 10.795; // X = 21.255
reset_y = feather_y0 + 5.144;  // Y = 25.984
boot_x = feather_x0 + 20.955;  // X = 31.415
boot_y = feather_y0 + 5.207;   // Y = 26.047

/* [Braun / Nothing Front Graphic Geometry] */
mic_ring_od = 24.0;
mic_ring_id = 17.0;
stripe_y = 32.2;    // Cleanly intersects Ø24 mm red ring while leaving 1.0 mm white gap above left pill!
stripe_h = 2.4;
rib_xs = [46.5, 49.5, 52.5, 55.5, 58.5, 61.5, 64.5]; // 7 vertical fluted ribs cleanly between nabu/BOOT & red ring

/* [Fasteners & Tolerances] */
m3_tap_d = 2.75;    // Self-tapping M3 pilot hole in PLA/PETG
m3_clear_d = 3.4;   // M3 shaft clearance
m3_head_d = 6.4;    // Recessed counterbore for M3 pan/socket head + Allen driver
boot_bore_d = 4.8;  // Front aperture for clickable Ø4.4 mm red BOOT plunger (clears STEMMA QT!)
boot_btn_d = 4.4;

// 4 corner case-closing screws (recessed from back so M3x10/M3x12 bridges seam_z = 40.5 cleanly)
case_screws = [
    [7.2, 7.5],
    [outer_w - 7.2, 7.5],
    [7.2, outer_h - 7.5],
    [outer_w - 7.2, outer_h - 7.5],
];

$fn = 48;

// ===================== 2D / 3D SHELL PRIMITIVES =====================
module rounded_rect_2d(w, h, r, inset = 0) {
    ri = max(0.8, r - inset);
    offset(r = ri) translate([inset + ri, inset + ri])
        square([w - 2 * (inset + ri), h - 2 * (inset + ri)]);
}

module body_solid(inset = 0, z0 = 0, z1 = outer_d, bevel_back = true, bevel_front = true) {
    bb = bevel_back  ? max(0, edge_bevel - inset * 0.5) : 0;
    bf = bevel_front ? max(0, edge_bevel - inset * 0.5) : 0;
    hull() {
        if (bb > 0 && z0 <= bb) {
            translate([0, 0, z0]) linear_extrude(0.01)
                rounded_rect_2d(outer_w, outer_h, corner_r, inset + bb);
            translate([0, 0, bb]) linear_extrude(0.01)
                rounded_rect_2d(outer_w, outer_h, corner_r, inset);
        } else {
            translate([0, 0, z0]) linear_extrude(0.01)
                rounded_rect_2d(outer_w, outer_h, corner_r, inset);
        }
        if (bf > 0 && z1 >= outer_d - bf) {
            translate([0, 0, outer_d - bf]) linear_extrude(0.01)
                rounded_rect_2d(outer_w, outer_h, corner_r, inset);
            translate([0, 0, z1 - 0.01]) linear_extrude(0.01)
                rounded_rect_2d(outer_w, outer_h, corner_r, inset + bf);
        } else {
            translate([0, 0, z1 - 0.01]) linear_extrude(0.01)
                rounded_rect_2d(outer_w, outer_h, corner_r, inset);
        }
    }
}

// Integrated 12-deg BACKWARD-tilt desk foot (flush at back Z = edge_bevel, taller toward front seam)
module desk_foot_backward_tilt() {
    foot_inset = corner_r + 1.0;
    foot_w = outer_w - 2 * foot_inset;
    z_back = edge_bevel;
    z_front = seam_z - 0.5;
    y_back = 0.0;
    y_front = -(z_front - z_back) * tan(tilt_deg);
    difference() {
        translate([foot_inset, 0, 0]) rotate([0, 90, 0]) linear_extrude(foot_w)
            polygon([
                [-z_back,  2.5],
                [-z_front, 2.5],
                [-z_front, y_front],
                [-z_back,  y_back],
            ]);
        for (sx = [0, 1]) {
            x_edge = sx == 0 ? foot_inset : outer_w - foot_inset;
            translate([x_edge, -14, z_back - 1])
                rotate([0, 0, sx == 0 ? 45 : -45])
                    translate([-3, -3, 0]) cube([6, 20, outer_d]);
        }
    }
}

// ===================== AMS FRONT-FACE 2D GRAPHIC LAYERS (disjoint!) =====================

// Red layer: bold circular mic accent ring
module front_red_2d() {
    translate([mic_x, mic_y]) difference() {
        circle(d = mic_ring_od);
        circle(d = mic_ring_id);
    }
}

// Matte Black layer: midline stripe (minus red ring), left RESET/BOOT pill, right 4-LED pill, "nabu"
module front_black_2d() {
    difference() {
        union() {
            // Horizontal midline stripe with rounded ends
            hull() {
                translate([11.0, stripe_y]) circle(d = stripe_h);
                translate([outer_w - 11.0, stripe_y]) circle(d = stripe_h);
            }
            // Left RESET + BOOT mini pill (r = 4.0 -> Y = 22.0 .. 30.0, 1.0 mm clear below stripe!)
            hull() {
                translate([reset_x, reset_y]) circle(r = 4.0);
                translate([boot_x,  boot_y])  circle(r = 4.0);
            }
            // Right 4-LED pill (matches left pill height & radius!)
            hull() {
                translate([led_xs[0] - 0.8, led_y]) circle(r = 4.6);
                translate([led_xs[3] + 0.8, led_y]) circle(r = 4.6);
            }
            // Lower-left flush "nabu" wordmark (aligned cleanly below left pill & level with LEDs)
            translate([16.5, 13.8])
                text("nabu", size = 6.8, font = "DejaVu Sans:style=Bold", halign = "left", valign = "center", spacing = 1.08);
        }
        // Keep completely disjoint from the Red mic ring (0.01 mm/side margin prevents CGAL tangent slivers!)
        translate([mic_x, mic_y]) circle(d = mic_ring_od + 0.02);
        // Punch through RESET pinhole, BOOT plunger bore, and 4 LED diffuser pockets
        translate([reset_x, reset_y]) circle(d = 2.4);
        translate([boot_x,  boot_y])  circle(d = boot_bore_d);
        for (lx = led_xs) {
            translate([lx, led_y]) circle(d = 4.8);
        }
    }
}

// 7 crisp vertical fluted grooves in Matte White (between BOOT pill and Red mic ring)
module front_fluted_ribs_cutout() {
    groove_d = 0.65;
    translate([0, 0, outer_d - groove_d]) linear_extrude(groove_d + 0.5) difference() {
        union() {
            for (rx = rib_xs) {
                hull() {
                    translate([rx, 4.5]) circle(d = 1.2);
                    translate([rx, outer_h - 4.5]) circle(d = 1.2);
                }
            }
        }
        // Stop cleanly 1.0 mm above & below the black midline stripe so AMS inlay stays razor-flat
        translate([38, stripe_y - stripe_h / 2 - 1.0]) square([30, stripe_h + 2.0]);
    }
}

// ===================== PART 1 (AMS MULTI-PART): FRONT BEZEL =====================
// Base front shell geometry with all structural features & functional cutouts (before splitting colors)
module front_shell_base_upright() {
    inner_front = outer_d - front_t;
    mic_chimney_start = pcb_z0 + mic_top_h + 1.5;   // 46.5 (1.5 mm clear of mic)
    led_hood_start = pcb_z0 + led_top_h + 2.5;      // 44.7 (2.5 mm clear in front of tallest LED!)
    led_div_start = pcb_z0 + led_top_h + 3.0;       // 45.2 (3.0 mm clear of unevenly soldered LEDs)
    led_cx = (led_xs[0] + led_xs[3]) / 2;           // Center X of the 4 LEDs
    led_window_t = 0.60;                            // 3 layers @ 0.20 mm of built-in translucent white PLA!
    boot_guide_start = pcb_z0 + 20.2;               // 49.2 mm (clears white STEMMA QT jack cleanly!)
    reset_guide_start = pcb_z0 + 19.6;

    difference() {
        union() {
            // Sculpted outer front bezel (Z = seam_z .. outer_d)
            difference() {
                body_solid(inset = 0, z0 = seam_z, z1 = outer_d, bevel_back = false, bevel_front = true);
                body_solid(inset = wall, z0 = seam_z - 1.0, z1 = inner_front, bevel_back = false, bevel_front = false);
            }

            // Self-supporting 45-deg internal shoulder + 1.8 mm inner alignment lip (ZERO overhangs, clears USB-C & 4 corner bosses!)
            lip_outer = wall + lip_clear;
            lip_inner = wall + lip_clear + 1.4;
            difference() {
                body_solid(inset = wall - 0.5, z0 = seam_z, z1 = seam_z + 2.2, bevel_back = false, bevel_front = false);
                body_solid(inset = lip_inner, z0 = seam_z - 0.5, z1 = seam_z + 0.5, bevel_back = false, bevel_front = false);
                hull() {
                    translate([0, 0, seam_z + 0.49]) linear_extrude(0.01)
                        rounded_rect_2d(outer_w, outer_h, corner_r, lip_inner);
                    translate([0, 0, seam_z + 2.20]) linear_extrude(0.01)
                        rounded_rect_2d(outer_w, outer_h, corner_r, wall);
                }
                translate([-1, usbc_y - 11, seam_z - 1]) cube([10, 22, 5]);
            }
            difference() {
                body_solid(inset = lip_outer, z0 = seam_z - 1.8, z1 = seam_z + 0.3, bevel_back = false, bevel_front = false);
                body_solid(inset = lip_inner, z0 = seam_z - 3.0, z1 = seam_z + 1.0, bevel_back = false, bevel_front = false);
                translate([-1, usbc_y - 11, seam_z - 3]) cube([10, 22, 5]);
                // Clear all 4 Ø9.4 mm rear corner screw bosses in nabu_back with 0.4 mm radial clearance
                for (p = case_screws) {
                    translate([p[0], p[1], seam_z - 3.0]) cylinder(d = 10.2, h = 4.0);
                }
            }

            // 4 corner M3 receiving bosses
            for (p = case_screws) {
                translate([p[0], p[1], seam_z]) cylinder(d = 7.6, h = inner_front - seam_z + 0.3);
            }

            // Mic acoustic chimney
            translate([mic_x, mic_y, mic_chimney_start])
                cylinder(d = 8.4, h = inner_front - mic_chimney_start + 0.3);

            // Roomy rectangular LED light-box hood (handles uneven/tilted hand-soldered LEDs!)
            translate([led_cx, led_y, led_hood_start])
                linear_extrude(inner_front - led_hood_start + 0.3)
                    offset(r = 2.0) square([24.0, 9.0], center = true);

            // RESET paperclip guide tube
            translate([reset_x, reset_y, reset_guide_start])
                cylinder(d = 5.0, h = inner_front - reset_guide_start + 0.3);

            // BOOT clickable plunger guide cylinder (trimmed flat on +Y side to clear STEMMA QT!)
            translate([boot_x, boot_y, boot_guide_start]) intersection() {
                cylinder(d = 7.4, h = inner_front - boot_guide_start + 0.3);
                translate([-5, -5, -1]) cube([10, 7.6, 12]); // Clips at +2.6 mm toward STEMMA QT
            }
        }

        // --- CUTOUTS ---

        // 4 corner M3 self-tapping pilot holes (stopping 1.6 mm shy of front face)
        for (p = case_screws) {
            translate([p[0], p[1], seam_z - 0.5]) cylinder(d = m3_tap_d, h = front_depth - 1.1);
        }

        // Left wall USB-C U-slot (entirely inside front bezel -> zero bridging & lifts off cleanly!)
        translate([-1.0, usbc_y, usbc_z]) rotate([0, 90, 0]) hull() {
            translate([0, -3.5, 0]) cylinder(d = 10.5, h = wall + 4.0);
            translate([0,  3.5, 0]) cylinder(d = 10.5, h = wall + 4.0);
            translate([usbc_z - seam_z + 1.0, -4.5, 0]) cylinder(d = 8.5, h = wall + 4.0);
            translate([usbc_z - seam_z + 1.0,  4.5, 0]) cylinder(d = 8.5, h = wall + 4.0);
        }

        // Mic pinhole + subtle chamfer
        translate([mic_x, mic_y, mic_chimney_start - 1.0])
            cylinder(d = 3.8, h = outer_d - mic_chimney_start + 2.0);
        translate([mic_x, mic_y, outer_d - 0.8])
            cylinder(d1 = 3.4, d2 = 4.8, h = 1.0);

        // Hollow out the roomy rectangular LED cavity up to (outer_d - led_window_t),
        // leaving a built-in 0.60 mm (3-layer) translucent white diffuser skin flush across the 4 black-framed dots!
        translate([led_cx, led_y, led_hood_start - 1.0])
            linear_extrude((outer_d - led_window_t) - (led_hood_start - 1.0))
                offset(r = 1.2) square([22.0, 7.6], center = true);

        // RESET pinhole (Ø2.4 mm)
        translate([reset_x, reset_y, reset_guide_start - 1.0])
            cylinder(d = 2.4, h = outer_d - reset_guide_start + 2.0);

        // BOOT plunger bore (Ø5.4 mm straight through for smooth sliding of Ø5.0 mm red button!)
        translate([boot_x, boot_y, boot_guide_start - 1.0])
            cylinder(d = boot_bore_d, h = outer_d - boot_guide_start + 2.0);
    }

    // 3 thin internal color-separator fins inside the roomy LED box (stop 3.0 mm clear of tallest LED!)
    for (i = [0 : 2]) {
        dx = (led_xs[i] + led_xs[i + 1]) / 2;
        translate([dx - 0.5, led_y - 4.8, led_div_start])
            cube([1.0, 9.6, (outer_d - led_window_t) - led_div_start + 0.1]);
    }
}

// Disjoint AMS Body 1A: Red inlay (flush on Z = outer_d - inlay_d .. outer_d)
module front_red_upright() {
    translate([0, 0, outer_d - inlay_d]) linear_extrude(inlay_d) front_red_2d();
}

// Disjoint AMS Body 1B: Matte Black inlays (flush on Z = outer_d - inlay_d .. outer_d)
module front_black_upright() {
    translate([0, 0, outer_d - inlay_d]) linear_extrude(inlay_d) front_black_2d();
}

// Disjoint AMS Body 1C: Matte White main bezel (exact boolean difference of Red + Black + ribs!)
module front_white_upright() {
    difference() {
        front_shell_base_upright();
        translate([0, 0, outer_d - inlay_d - 0.01]) linear_extrude(inlay_d + 0.5) front_red_2d();
        translate([0, 0, outer_d - inlay_d - 0.01]) linear_extrude(inlay_d + 0.5) front_black_2d();
        front_fluted_ribs_cutout();
    }
}

module orient_front() {
    if (print_orient) {
        // Flip face-down flat onto print bed (Z = outer_d -> Z = 0) — shared origin across all 3 AMS parts!
        translate([0, outer_h, outer_d]) rotate([180, 0, 0]) children();
    } else {
        children();
    }
}

// ===================== PART 2: REAR SHELL + SPEAKER + PCB STANDOFFS + 12-DEG FOOT =====================
// Flush Z = 0 perforated speaker grille (NO recessed dish -> every circle prints flat on the PEI bed!)
module speaker_grille_cutouts() {
    translate([spk_cx, spk_cy, 0]) {
        for (row = [-3 : 3]) {
            y = row * 3.0;
            x_off = (abs(row) % 2 == 1) ? 1.75 : 0;
            max_x = (abs(row) <= 1) ? 24.5 : (abs(row) == 2 ? 22.0 : 18.0);
            for (x = [-max_x + x_off : 3.5 : max_x]) {
                translate([x, y, -1.0]) cylinder(d = 2.2, h = back_t + 3.0);
            }
        }
    }
}

module speaker_mount_features() {
    translate([spk_cx, spk_cy, 0]) {
        for (sx = [-1, 1], sy = [-1, 1]) {
            bx = sx * spk_hole_dx / 2;
            by = sy * spk_hole_dy / 2;
            difference() {
                translate([bx, by, back_t - 0.5]) cylinder(d = 7.4, h = spk_standoff + 0.5);
                translate([bx, by, 1.1]) cylinder(d = m3_tap_d, h = back_t + spk_standoff);
            }
        }
        translate([0, 0, back_t - 0.5]) linear_extrude(spk_standoff + 0.5) difference() {
            hull() {
                translate([-21, 0]) circle(d = 25.2);
                translate([21, 0]) circle(d = 25.2);
            }
            hull() {
                translate([-21, 0]) circle(d = 21.8);
                translate([21, 0]) circle(d = 21.8);
            }
        }
    }
}

// Low-profile support-free zip-tie bridge anchor on inside of rear wall (5.0 x 3.2 mm pass-through, Z = 2.6..7.8 mm)
module ziptie_anchor() {
    post_w = 3.0;
    gap = 5.0;
    bar_w = 4.0;
    slot_h = 3.2;
    bar_t = 2.0;
    translate([0, 0, back_t - 0.3]) {
        for (sy = [-1, 1]) {
            translate([-bar_w / 2, sy * (gap / 2 + post_w / 2) - post_w / 2, 0])
                cube([bar_w, post_w, slot_h + 0.3]);
        }
        translate([-bar_w / 2, -(gap / 2 + post_w), slot_h + 0.3])
            cube([bar_w, gap + 2 * post_w, bar_t]);
    }
}

module back_part() {
    screw_seat_z = seam_z - 5.5;

    difference() {
        union() {
            difference() {
                body_solid(inset = 0, z0 = 0, z1 = seam_z, bevel_back = true, bevel_front = false);
                body_solid(inset = wall, z0 = back_t, z1 = seam_z + 1.0, bevel_back = false, bevel_front = false);
            }

            desk_foot_backward_tilt();

            for (p = case_screws) {
                intersection() {
                    body_solid(inset = 0.2, z0 = 0.2, z1 = seam_z, bevel_back = true, bevel_front = false);
                    translate([p[0], p[1], 0]) cylinder(d = 9.4, h = seam_z);
                }
            }

            speaker_mount_features();

            // 3 zip-tie anchors for routing & securing speaker cable slack (2 on amp/right side, 1 on left)
            for (p = [[145.0, 20.0], [145.0, 42.0], [40.0, 31.0]]) {
                translate([p[0], p[1], 0]) ziptie_anchor();
            }

            // 2 tall outer Perma-Proto M3 standoffs (left & right clear centered speaker by 35+ mm)
            for (hx = pcb_outer_holes_x) {
                translate([pcb_x0 + hx, pcb_y0 + pcb_holes_y, back_t - 0.2])
                    cylinder(d1 = 9.2, d2 = 6.6, h = standoff_h + 0.2);
            }

            // 2 tall center-edge PCB support pillars (+/- 10 mm clear above & below speaker)
            for (sy = [0, 1]) {
                ry = (sy == 0) ? (pcb_y0 + 1.5) : (pcb_y0 + pcb_h - 1.5);
                lip_y = (sy == 0) ? (pcb_y0 - 0.85) : (pcb_y0 + pcb_h + 0.85);
                translate([pcb_x0 + pcb_center_x - 5.0, ry - 1.5, back_t - 0.2])
                    cube([10.0, 3.0, standoff_h + 0.2]);
                // Self-supporting 45-deg gusseted retaining clip (0.15 mm slip clearance to PCB edge!)
                hull() {
                    translate([pcb_x0 + pcb_center_x - 4.0, ry - 1.0, pcb_z0 - 3.0])
                        cube([8.0, 2.0, 0.5]);
                    translate([pcb_x0 + pcb_center_x - 4.0, lip_y - 0.7, pcb_z0 - 0.8])
                        cube([8.0, 1.4, 0.5]);
                }
                translate([pcb_x0 + pcb_center_x - 4.0, lip_y - 0.7, pcb_z0 - 0.8])
                    cube([8.0, 1.4, 2.4]);
            }
        }

        speaker_grille_cutouts();

        for (hx = pcb_outer_holes_x) {
            translate([pcb_x0 + hx, pcb_y0 + pcb_holes_y, pcb_z0 - 8.5])
                cylinder(d = m3_tap_d, h = 9.5);
        }

        for (p = case_screws) {
            // Lower Ø6.4 mm counterbore up to flat screw seat (Z = 35.0 mm)
            translate([p[0], p[1], -1.0]) cylinder(d = m3_head_d, h = screw_seat_z + 1.0);
            // Sequential 2-layer bridge (0.20 mm each) so Ø3.4 mm shaft prints with ZERO floating rings!
            translate([p[0] - m3_clear_d / 2, p[1] - m3_head_d / 2, screw_seat_z - 0.05])
                cube([m3_clear_d, m3_head_d, 0.25]);
            translate([p[0] - m3_clear_d / 2, p[1] - m3_clear_d / 2, screw_seat_z + 0.15])
                cube([m3_clear_d, m3_clear_d, 0.25]);
            translate([p[0], p[1], screw_seat_z + 0.35]) cylinder(d = m3_clear_d, h = seam_z - screw_seat_z + 1.0);
        }
    }
}

// ===================== PART 3: CAPTIVE RED BOOT/TALK BUTTON PLUNGER =====================
// Slender Ø3.2 mm rear pin + D-cut retention flange clears the Feather's white STEMMA QT jack!
// Prints thumb-tip DOWN (Z = 0 on bed) with a 45-deg self-supporting flange flare -> ZERO supports!
module boot_button_shape_local() {
    switch_z = pcb_z0 + boot_switch_h;   // 45.5 mm (top of Feather BOOT tactile switch)
    rear_z = switch_z + 0.3;             // 45.8 mm (0.3 mm light pre-travel off switch dome)
    guide_back_z = pcb_z0 + 20.2;        // 49.2 mm (back end of front guide bore)
    tip_z = outer_d + 1.2;               // 56.2 mm (1.2 mm proud outside front face)
    // Local Z = 0 is at thumb tip (tip_z), growing +Z inward toward Feather switch (rear_z)!
    flange_z0 = tip_z - guide_back_z;    // 7.0 mm from thumb tip -> flange sits behind guide bore
    flange_flare = 1.2;                  // 45-deg conical flare from Ø4.4 barrel to Ø6.8 D-flange
    total_len = tip_z - rear_z;          // 10.4 mm overall length

    union() {
        // Thumb-tip barrel (Ø4.4 mm, flat on bed at Z = 0 for crisp tip finish!)
        cylinder(d = boot_btn_d, h = flange_z0 + 0.1);
        // 45-deg self-supporting flare + D-cut retention flange (cuts -Y local = +Y STEMMA-QT side when upright!)
        intersection() {
            union() {
                translate([0, 0, flange_z0]) cylinder(d1 = boot_btn_d, d2 = 6.8, h = flange_flare);
                translate([0, 0, flange_z0 + flange_flare - 0.05]) cylinder(d = 6.8, h = 0.8);
            }
            // Cut -Y local at -2.2 mm -> becomes +2.2 mm on +Y (STEMMA QT) side after rotate([180,0,0])!
            translate([-5, -2.2, flange_z0 - 1]) cube([10, 7.2, 4.0]);
        }
        // Slender Ø3.2 mm rear actuator pin reaching straight to the BOOT switch dome (clears STEMMA QT!)
        translate([0, 0, flange_z0 + flange_flare])
            cylinder(d = 3.2, h = total_len - (flange_z0 + flange_flare));
    }
}

module boot_button_upright() {
    tip_z = outer_d + 1.2;
    translate([boot_x, boot_y, tip_z]) rotate([180, 0, 0]) boot_button_shape_local();
}

module boot_button_print() {
    // Already oriented thumb-tip DOWN on Z = 0 with 45-deg flare -> ZERO supports!
    boot_button_shape_local();
}

// ===================== PART 4: 4 PRESS-FIT NORMAL WHITE LED DIFFUSER BUTTONS =====================
module diffuser_part(spaced_for_print = false) {
    for (i = [0 : 3]) {
        px = spaced_for_print ? i * 9.0 : led_xs[i];
        py = spaced_for_print ? 0 : led_y;
        translate([px, py, 0]) {
            cylinder(d = 4.55, h = 1.9);
            translate([0, 0, 1.85]) cylinder(d1 = 4.55, d2 = 3.9, h = 0.45);
        }
    }
}

// ===================== FAST FIT-TEST PRINTS (5-10 min each on Bambu P2S!) =====================

// Test 1: Shortened Perma-Proto mounting jig (left/right M3 standoffs + 2 center cradles, ~6 min)
module test_pcb_part() {
    test_h = 6.0;
    difference() {
        union() {
            translate([pcb_x0 - 2, pcb_y0 - 2, 0]) cube([pcb_w + 4, pcb_h + 4, 2.2]);
            for (hx = pcb_outer_holes_x) {
                translate([pcb_x0 + hx, pcb_y0 + pcb_holes_y, 2.0])
                    cylinder(d1 = 8.4, d2 = 6.6, h = test_h);
            }
            for (sy = [0, 1]) {
                ry = (sy == 0) ? (pcb_y0 + 1.5) : (pcb_y0 + pcb_h - 1.5);
                lip_y = (sy == 0) ? (pcb_y0 - 0.6) : (pcb_y0 + pcb_h + 0.6);
                translate([pcb_x0 + pcb_center_x - 5.0, ry - 1.5, 2.0]) cube([10.0, 3.0, test_h]);
                translate([pcb_x0 + pcb_center_x - 4.0, lip_y - 0.7, 2.0 + test_h - 1.0]) cube([8.0, 1.4, 2.6]);
            }
        }
        for (hx = pcb_outer_holes_x) {
            translate([pcb_x0 + hx, pcb_y0 + pcb_holes_y, 1.0])
                cylinder(d = m3_tap_d, h = test_h + 2.0);
        }
    }
}

// Test 2: Rear speaker pill grille + oval sealing rim + 4 M3 speaker bosses (~10 min)
module test_speaker_part() {
    intersection() {
        back_part();
        translate([spk_cx - spk_w / 2 - 4, spk_cy - spk_h / 2 - 3, -1])
            cube([spk_w + 8, spk_h + 6, back_t + spk_standoff + 2]);
    }
}

// Test 3: Left RESET/BOOT patch + Red plunger + Right roomy LED light-box patch (~5 min!)
module test_controls_part() {
    // Left RESET + BOOT test patch (face-down, placed near origin)
    translate([-(reset_x - 7), -(outer_h - boot_y - 8), 0]) intersection() {
        translate([0, outer_h, outer_d]) rotate([180, 0, 0]) front_shell_base_upright();
        translate([reset_x - 7, outer_h - boot_y - 8, -1])
            cube([(boot_x - reset_x) + 14, 16, 10]);
    }
    // Right roomy LED light-box patch (with built-in 0.60 mm diffuser window & 3 dividers!)
    translate([32 - (led_xs[0] - 8), -(outer_h - led_y - 9), 0]) intersection() {
        translate([0, outer_h, outer_d]) rotate([180, 0, 0]) front_shell_base_upright();
        translate([led_xs[0] - 8, outer_h - led_y - 9, -1])
            cube([(led_xs[3] - led_xs[0]) + 16, 18, 12]);
    }
    // Captive BOOT button plunger placed cleanly in front
    translate([10, -12, 0]) boot_button_print();
}

// ===================== GHOST HARDWARE (visual verification) =====================
module ghost_hardware() {
    color("#303030", 0.85) translate([spk_cx - spk_w / 2, spk_cy - spk_h / 2, back_t + spk_standoff])
        cube([spk_w, spk_h, spk_d]);
    color("#f5f5f5", 0.92) translate([pcb_x0, pcb_y0, pcb_z0])
        difference() {
            cube([pcb_w, pcb_h, pcb_t]);
            for (hx = [3.81, 78.74, 153.67])
                translate([hx, pcb_holes_y, -1]) cylinder(d = 3.2, h = pcb_t + 2);
        }
    color("#222222", 0.88) translate([feather_x0, feather_y0, pcb_z0 + 10.5])
        cube([50.8, 22.86, 4.0]);
    // Feather RESET & BOOT tactile switches + white STEMMA QT (JST-SH4) jack!
    color("#888888") translate([reset_x - 2.3, reset_y - 1.4, pcb_z0 + 14.5]) cube([4.6, 2.8, 2.0]);
    color("#888888") translate([boot_x  - 2.3, boot_y  - 1.4, pcb_z0 + 14.5]) cube([4.6, 2.8, 2.0]);
    color("#f8fafc") translate([feather_x0 + 22.35 - 3.0, feather_y0 + 11.43 - 3.5, pcb_z0 + 14.5]) cube([6.0, 7.0, 4.5]);
    color("#c0c0c0") translate([feather_x0 - 3.0, usbc_y - 4.5, pcb_z0 + usbc_top_h - 3.2])
        cube([9.0, 9.0, 3.2]);
    color("#2a2a2a") translate([mic_x, mic_y, pcb_z0 + 10.0]) cylinder(d = 14.0, h = 6.0);
    color("#1a1a1a") translate([pcb_x0 + 93.0, pcb_y0 + 45.5, pcb_z0 + pcb_t]) cylinder(d = 6.5, h = 11.5);
    color("#1d4ed8") translate([pcb_x0 + 101.0, pcb_y0 + 17.0, pcb_z0 + 10.0]) cube([19.0, 18.0, 3.5]);
    color("#22c55e") translate([pcb_x0 + 105.0, pcb_y0 + 17.5, pcb_z0 + 13.5]) cube([10.5, 8.0, 7.0]);
    led_colors = ["#ef4444", "#3b82f6", "#22c55e", "#eab308"];
    for (i = [0 : 3]) {
        color(led_colors[i]) translate([led_xs[i], led_y, pcb_z0 + 4.5])
            cylinder(d = 5.0, h = led_top_h - 4.5);
    }
}

module on_desk() {
    translate([0, 0, -edge_bevel * sin(tilt_deg)])
        rotate([90 - tilt_deg, 0, 0])
            children();
}

module full_front_colored() {
    color("#f4f4f0") front_white_upright();
    color("#1e242b") front_black_upright();
    color("#dc2626") front_red_upright();
    color("#dc2626") boot_button_upright();
}

// ===================== SCENE DISPATCH =====================
if (part == "front_white") {
    color("#f4f4f0") orient_front() front_white_upright();
} else if (part == "front_black") {
    color("#1e242b") orient_front() front_black_upright();
} else if (part == "front_red") {
    color("#dc2626") orient_front() front_red_upright();
} else if (part == "back") {
    color("#1e242b") back_part();
} else if (part == "boot_button") {
    color("#dc2626") boot_button_print();
} else if (part == "test_pcb") {
    color("#1e242b") test_pcb_part();
} else if (part == "test_speaker") {
    color("#1e242b") test_speaker_part();
} else if (part == "test_controls") {
    color("#f4f4f0") test_controls_part();
} else if (part == "section_leds") {
    // Horizontal cross-section right through the roomy LED light-box & 4 uneven LEDs!
    difference() {
        union() {
            color("#f4f4f0") front_white_upright();
            color("#1e242b") front_black_upright();
            color("#1e242b") back_part();
        }
        translate([-5, led_y, -5]) cube([outer_w + 10, outer_h + 10, outer_d + 10]);
    }
    if (show_hardware) difference() {
        ghost_hardware();
        translate([-5, led_y, -5]) cube([outer_w + 10, outer_h + 10, outer_d + 10]);
    }
} else if (part == "desk") {
    on_desk() {
        full_front_colored();
        color("#1e242b") back_part();
    }
} else if (part == "exploded") {
    on_desk() {
        color("#1e242b") translate([0, 0, -24]) back_part();
        if (show_hardware) translate([0, 0, -4]) ghost_hardware();
        translate([0, 0, 18]) full_front_colored();
    }
} else if (part == "section_boot") {
    // Orthographic cross-section right through the BOOT button plunger & Feather switch!
    difference() {
        union() {
            color("#f4f4f0") front_white_upright();
            color("#1e242b") front_black_upright();
            color("#1e242b") back_part();
        }
        translate([-5, -20, -5]) cube([boot_x + 0.1, outer_h + 30, outer_d + 10]);
    }
    color("#dc2626") difference() {
        boot_button_upright();
        translate([-5, -20, -5]) cube([boot_x + 0.1, outer_h + 30, outer_d + 10]);
    }
    if (show_hardware) difference() {
        ghost_hardware();
        translate([-5, -20, -5]) cube([boot_x + 0.1, outer_h + 30, outer_d + 10]);
    }
} else { // "section_x"
    difference() {
        union() {
            color("#f4f4f0") front_white_upright();
            color("#1e242b") front_black_upright();
            color("#dc2626") front_red_upright();
            color("#1e242b") back_part();
        }
        translate([-5, -20, -5]) cube([mic_x + 0.1, outer_h + 30, outer_d + 10]);
    }
    if (show_hardware) difference() {
        ghost_hardware();
        translate([-5, -20, -5]) cube([mic_x + 0.1, outer_h + 30, outer_d + 10]);
    }
}
