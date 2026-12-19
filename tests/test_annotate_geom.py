from __future__ import annotations

import math
import random

import pytest
from annotate_geom import (
    TimedPoint,
    chaikin_smooth,
    elliptical_arc,
    fit_subpaths_to_box,
    map_points,
    parse_svg_path,
    regular_polygon,
    sample_minimum_jerk,
    split_sharp_corners,
)
from compositor import WindowInfo


def test_parse_svg_path_commands_and_packed_arcs():
    subpaths = parse_svg_path("M 0 0 L 10 0 h 10 v 10 c 5 0 5 10 0 10 s -5 10 0 10 q 5 0 5 5 t 5 5 A 5 5 0 0120 35 Z m 2 2 l 4 4")
    assert len(subpaths) == 2
    assert subpaths[0][0] == (0.0, 0.0)
    assert (20.0, 0.0) in subpaths[0]
    assert (20.0, 10.0) in subpaths[0]
    assert subpaths[0][-1] == (0.0, 0.0)  # Z closes back to start
    # Second subpath uses relative m from closed (0,0) -> (2,2) then l 4 4 -> (6,6)
    assert subpaths[1] == [(2.0, 2.0), (6.0, 6.0)]

    # Out-of-range radii clamping (chord 100 > diameter 20) must not raise ValueError
    clamped = parse_svg_path("M 0 0 A 10 5 30 0 1 100 0")
    assert len(clamped) == 1 and len(clamped[0]) >= 3
    assert clamped[0][-1] == (100.0, 0.0)

    with pytest.raises(ValueError):
        parse_svg_path("invalid garbage")


def test_polygon_arc_chaikin_and_corner_splitting():
    tri = regular_polygon(100, 100, 50, 3)
    assert len(tri) == 4 and tri[0] == tri[-1]

    arc = elliptical_arc(50, 50, 40, 20, 0, 90)
    assert math.isclose(arc[0][0], 90.0, abs_tol=1e-6)
    assert math.isclose(arc[-1][1], 70.0, abs_tol=1e-6)

    smoothed = chaikin_smooth([(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)], iterations=2)
    assert smoothed[0] == (0.0, 0.0) and smoothed[-1] == (50.0, 50.0)
    assert len(smoothed) > 3

    segs = split_sharp_corners([(0.0, 0.0), (100.0, 0.0), (100.0, 100.0)], angle_threshold_deg=35.0)
    assert segs == [[(0.0, 0.0), (100.0, 0.0)], [(100.0, 0.0), (100.0, 100.0)]]


def test_minimum_jerk_velocity_profile_and_coordinate_mapping():
    pts = sample_minimum_jerk([(100.0, 200.0), (500.0, 200.0)], speed="fast", jitter_px=0.0, rng=random.Random(1))
    assert isinstance(pts[0], TimedPoint)
    assert (pts[0].x, pts[0].y) == (100, 200)
    assert (pts[-1].x, pts[-1].y) == (500, 200)
    # Center velocity must exceed start/end velocity (Minimum Jerk bell profile)
    step_dx = [pts[i].x - pts[i - 1].x for i in range(1, len(pts))]
    mid = len(step_dx) // 2
    assert step_dx[mid] > step_dx[0]
    assert step_dx[mid] > step_dx[-1]

    mapped = map_points([(0.5, 0.25)], coord_space="norm", anchor_box=(100, 200, 300, 600))
    assert mapped == [(200.0, 300.0)]

    win = WindowInfo("0x1", "kitty", "zsh", "1", True, 100, 50, 800, 600, 1.25)
    wpts = map_points([(500.0, 375.0)], coord_space="window_px", win=win, img_size=(1000, 750))
    assert wpts == [(500.0, 350.0)]

    fitted = fit_subpaths_to_box([[(0.0, 0.0), (100.0, 50.0)]], (200, 100, 400, 300))
    assert fitted[0][0] == (200.0, 150.0)
    assert fitted[0][1] == (400.0, 250.0)
