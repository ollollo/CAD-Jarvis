include <BOSL2/std.scad>

// CAD-Jarvis Stage 2 Benchmark Enclosure (OpenSCAD Manifold + BOSL2)
// Deterministic parametric part without minkowski() for FDM printability.
$fn = 48;

length = 80;
width = 50;
height = 24;
wall = 3.0;
floor_t = 2.6;
outer_rounding = 4.0;
cavity_chamfer = 1.5;
boss_d = 8.4;
hole_d = 3.4;       // M3 through-hole clearance for FDM
hole_inset = 7.0;
eps = 0.02;

module bench_enclosure() {
    inner_l = length - 2 * wall;
    inner_w = width - 2 * wall;
    inner_h = height - floor_t;
    hx = length / 2 - hole_inset;
    hy = width / 2 - hole_inset;

    difference() {
        union() {
            difference() {
                // Outer shell with vertical rounded edges
                cuboid(
                    [length, width, height],
                    rounding = outer_rounding,
                    edges = "Z",
                    anchor = BOTTOM
                );

                // Inner cavity with chamfered vertical corners and +eps top overlap
                up(floor_t)
                    cuboid(
                        [inner_l, inner_w, inner_h + eps],
                        chamfer = cavity_chamfer,
                        edges = "Z",
                        anchor = BOTTOM
                    );
            }

            // Four internal corner bosses for M3 through-bolts
            grid_copies(spacing = [2 * hx, 2 * hy], n = [2, 2])
                up(floor_t - eps)
                    cyl(
                        d = boss_d,
                        h = inner_h + eps,
                        chamfer2 = 0.6,
                        anchor = BOTTOM
                    );
        }

        // Four M3 through-holes with +-eps overlap to avoid coplanar artifacts
        grid_copies(spacing = [2 * hx, 2 * hy], n = [2, 2])
            down(eps)
                cyl(
                    d = hole_d,
                    h = height + 2 * eps,
                    anchor = BOTTOM
                );
    }
}

bench_enclosure();
