"""Tests for geospatial helpers."""

from __future__ import annotations

import pytest

from custom_components.railradar.geo import (
    bearing_deg,
    compass_direction,
    haversine_m,
    nearest_on_shape,
    normalize_shape,
    project_point_on_segment,
    shape_position,
)


def test_haversine_and_projection() -> None:
    """Distances and segment projections are plausible."""
    assert haversine_m(48.0, 11.0, 48.0, 11.0) == 0
    distance = haversine_m(48.0, 11.0, 48.0, 11.01)
    assert 700 < distance < 800
    dist, t = project_point_on_segment(48.0, 11.02, 48.0, 11.0, 48.0, 11.04)
    assert dist < 1.0
    assert t == pytest.approx(0.5, abs=0.01)


def test_compass_and_bearing() -> None:
    """Bearing and compass direction agree."""
    assert bearing_deg(48.0, 11.0, 49.0, 11.0) == pytest.approx(0.0, abs=0.5)
    assert bearing_deg(48.0, 11.0, 48.0, 12.0) == pytest.approx(90.0, abs=0.5)
    assert compass_direction(0) == "N"
    assert compass_direction(90) == "E"
    assert compass_direction(225) == "SW"
    assert compass_direction(359) == "N"


def test_shape_position_and_nearest() -> None:
    """Interpolation along a shape uses distance travelled."""
    points = normalize_shape([[48.0, 11.0, 0], [48.0, 11.01, 744], [48.0, 11.02, 1488]])
    assert points[-1] == (48.0, 11.02, 1488.0)
    pos = shape_position(points, 372.0)
    assert pos is not None
    lat, lon, bearing = pos
    assert lat == pytest.approx(48.0)
    assert lon == pytest.approx(11.005, abs=0.0005)
    assert bearing == pytest.approx(90.0, abs=1.0)
    nearest = nearest_on_shape(points, 48.001, 11.015)
    assert nearest is not None
    dist, nlat, nlon, along = nearest
    assert 100 < dist < 120
    assert nlat == pytest.approx(48.0, abs=0.0002)
    assert nlon == pytest.approx(11.015, abs=0.001)
    assert along == pytest.approx(1116, abs=5)


def test_shape_position_edges_and_empty() -> None:
    """Edge distances clamp and empty shapes return None."""
    assert shape_position([], 10) is None
    assert shape_position([(48.0, 11.0, 0.0)], 10) == (48.0, 11.0, 0.0)
    points = normalize_shape([[48.0, 11.0, 0], [48.0, 11.01, 744]])
    assert shape_position(points, -5) is not None
    assert shape_position(points, 9999) is not None


def test_geo_edge_cases() -> None:
    """Degenerate segments, empty shapes and non-monotonic distances are safe."""
    assert project_point_on_segment(48.0, 11.0, 48.0, 11.0, 48.0, 11.0) == (0.0, 0.0)
    assert nearest_on_shape([], 48.0, 11.0) is None
    single = nearest_on_shape([(48.0, 11.0, 5.0)], 48.001, 11.0)
    assert single is not None and single[0] > 100 and single[3] == 5.0
    # A segment far longer than the local approximation is rejected and the
    # nearest vertex is returned instead.
    far = nearest_on_shape([(10.0, 10.0, 0.0), (50.0, 50.0, 1000.0)], 48.0, 11.0)
    assert far is not None and far[3] in (0.0, 1000.0)
    # Zero-length distance step between two shape points.
    flat = shape_position([(48.0, 11.0, 0.0), (48.0, 11.01, 0.0), (48.0, 11.02, 0.0)], 0.0)
    assert flat is not None and flat[0] == 48.0
    fallback = shape_position([(48.0, 11.0, 0.0), (48.0, 11.01, 10.0)], 5.0)
    # Inconsistent distances produce a non-monotonic middle; normalize fixes it.
    normalized = normalize_shape([[48.0, 11.0, 0], [48.0, 11.01, 5], [48.0, 11.02, 2]])
    assert normalized[-1][2] > normalized[1][2]
    assert fallback is not None
