"""Astronomical, coordinate, tracking visibility, attitude, and shadow geometry for Launch Window CLI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Any

import numpy as np

from smart.compat import zip_strict
from smart.services.launch_window_config import (
    BURN_SUN_AXIS_MINUS_Z,
    BURN_SUN_AXIS_PLUS_Z,
    EARTH_FLATTENING,
    EARTH_OBLATE_Z_SCALE,
    EARTH_RADIUS_M,
    ManeuverInterval,
    SHADOW_MODEL_CONICAL_PENUMBRA,
    SHADOW_MODEL_CONICAL_UMBRA,
    SHADOW_MODEL_CYLINDRICAL,
    SUN_ANGULAR_RADIUS_RAD,
    _optional_float,
)
from smart.services.time_utils import parse_utc


def _normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)


def _ecef_from_geodetic(longitude_deg: float, latitude_deg: float, altitude_m: float) -> np.ndarray:
    lon = math.radians(longitude_deg)
    lat = math.radians(latitude_deg)
    e2 = EARTH_FLATTENING * (2.0 - EARTH_FLATTENING)
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n = EARTH_RADIUS_M / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
    return np.asarray(
        [
            (n + altitude_m) * cos_lat * math.cos(lon),
            (n + altitude_m) * cos_lat * math.sin(lon),
            (n * (1.0 - e2) + altitude_m) * sin_lat,
        ],
        dtype=np.float64,
    )


def _ecef_from_geodetic_arrays(
    longitude_deg: np.ndarray,
    latitude_deg: np.ndarray,
    altitude_m: np.ndarray,
) -> np.ndarray:
    lon = np.deg2rad(longitude_deg)
    lat = np.deg2rad(latitude_deg)
    e2 = EARTH_FLATTENING * (2.0 - EARTH_FLATTENING)
    sin_lat = np.sin(lat)
    cos_lat = np.cos(lat)
    n = EARTH_RADIUS_M / np.sqrt(1.0 - e2 * sin_lat * sin_lat)
    return np.column_stack(
        (
            (n + altitude_m) * cos_lat * np.cos(lon),
            (n + altitude_m) * cos_lat * np.sin(lon),
            (n * (1.0 - e2) + altitude_m) * sin_lat,
        )
    )


def _unit_from_spherical_lon_lat(longitude_deg: float, latitude_deg: float) -> np.ndarray:
    longitude = math.radians(float(longitude_deg))
    latitude = math.radians(float(latitude_deg))
    cos_latitude = math.cos(latitude)
    return np.asarray(
        [
            cos_latitude * math.cos(longitude),
            cos_latitude * math.sin(longitude),
            math.sin(latitude),
        ],
        dtype=np.float64,
    )


def _julian_date(epoch_utc: datetime) -> float:
    utc = parse_utc(epoch_utc).astimezone(timezone.utc)
    year = utc.year
    month = utc.month
    day = utc.day
    hour = utc.hour + utc.minute / 60.0 + (utc.second + utc.microsecond / 1_000_000.0) / 3600.0
    if month <= 2:
        year -= 1
        month += 12
    a = year // 100
    b = 2 - a + a // 4
    return (
        math.floor(365.25 * (year + 4716))
        + math.floor(30.6001 * (month + 1))
        + day
        + b
        - 1524.5
        + hour / 24.0
    )


def _gmst_rad(epoch_utc: datetime) -> float:
    jd = _julian_date(epoch_utc)
    t = (jd - 2451545.0) / 36525.0
    gmst_deg = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * t * t
        - (t * t * t) / 38710000.0
    )
    return math.radians(gmst_deg % 360.0)


def _gmst_rad_array(t0_utc: datetime, elapsed_min: np.ndarray) -> np.ndarray:
    """Vectorized GMST in radians matching _gmst_rad."""
    jd = _julian_date(t0_utc) + elapsed_min / 1440.0
    t = (jd - 2451545.0) / 36525.0
    gmst_deg = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * t * t
        - (t * t * t) / 38710000.0
    )
    return np.deg2rad(np.mod(gmst_deg, 360.0))


def _eci_direction_to_ecef(direction_eci: np.ndarray, epoch_utc: datetime) -> np.ndarray:
    theta = _gmst_rad(epoch_utc)
    cos_theta = math.cos(theta)
    sin_theta = math.sin(theta)
    x, y, z = (float(value) for value in direction_eci)
    return np.asarray(
        [
            cos_theta * x + sin_theta * y,
            -sin_theta * x + cos_theta * y,
            z,
        ],
        dtype=np.float64,
    )


def _sun_unit_ecef_for_elapsed(t0_utc: datetime, elapsed_min: np.ndarray) -> np.ndarray:
    jd = _julian_date(t0_utc) + elapsed_min / 1440.0
    n = jd - 2451545.0
    mean_longitude = np.deg2rad((280.460 + 0.9856474 * n) % 360.0)
    mean_anomaly = np.deg2rad((357.528 + 0.9856003 * n) % 360.0)
    ecliptic_longitude = (
        mean_longitude
        + math.radians(1.915) * np.sin(mean_anomaly)
        + math.radians(0.020) * np.sin(2.0 * mean_anomaly)
    )
    obliquity = np.deg2rad(23.439 - 0.0000004 * n)
    sun_eci = np.column_stack(
        (
            np.cos(ecliptic_longitude),
            np.cos(obliquity) * np.sin(ecliptic_longitude),
            np.sin(obliquity) * np.sin(ecliptic_longitude),
        )
    )
    sun_eci = sun_eci / np.maximum(np.linalg.norm(sun_eci, axis=1, keepdims=True), 1e-12)

    t = (jd - 2451545.0) / 36525.0
    gmst = np.deg2rad(
        (
            280.46061837
            + 360.98564736629 * (jd - 2451545.0)
            + 0.000387933 * t * t
            - (t * t * t) / 38710000.0
        )
        % 360.0
    )
    cos_theta = np.cos(gmst)
    sin_theta = np.sin(gmst)
    x = sun_eci[:, 0]
    y = sun_eci[:, 1]
    z = sun_eci[:, 2]
    return np.column_stack((cos_theta * x + sin_theta * y, -sin_theta * x + cos_theta * y, z))


# ---------------------------------------------------------------------------
# Chebyshev + GMST Factorization for Batched BLAS Dot-Product Evaluation
# ---------------------------------------------------------------------------


def _build_sun_chebyshev_basis(
    elapsed_min: np.ndarray,
    jd_ref: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Precompute Chebyshev interpolation matrix for sun ECI and GMST delta trig arrays."""
    n_pts = int(elapsed_min.size)
    if n_pts == 0:
        empty1 = np.empty((0,), dtype=np.float64)
        return empty1, np.empty((0, 0), dtype=np.float64), empty1, empty1

    d = elapsed_min / 1440.0
    d_min = float(np.min(d))
    d_max = float(np.max(d))
    d_span = d_max - d_min
    if d_span <= 1e-12:
        d_nodes = np.asarray([d_min], dtype=np.float64)
        interp_l = np.ones((n_pts, 1), dtype=np.float64)
    else:
        num_nodes = max(5, min(15, int(math.ceil(d_span / 5.0)) + 3))
        k = np.arange(num_nodes, dtype=np.float64)
        theta = (2.0 * k + 1.0) * math.pi / (2.0 * num_nodes)
        x_nodes = np.cos(theta)
        d_nodes = 0.5 * (d_min + d_max) + 0.5 * d_span * x_nodes
        xi = np.clip(2.0 * (d - d_min) / d_span - 1.0, -1.0, 1.0)
        t_mat = np.empty((n_pts, num_nodes), dtype=np.float64)
        t_mat[:, 0] = 1.0
        if num_nodes > 1:
            t_mat[:, 1] = xi
            for j in range(2, num_nodes):
                t_mat[:, j] = 2.0 * xi * t_mat[:, j - 1] - t_mat[:, j - 2]
        j_idx = np.arange(num_nodes, dtype=np.float64)[:, np.newaxis]
        dct_mat = np.cos(j_idx * theta[np.newaxis, :]) * (2.0 / num_nodes)
        dct_mat[0, :] *= 0.5
        interp_l = t_mat @ dct_mat

    t_ref = (jd_ref - 2451545.0) / 36525.0
    dt_c = d / 36525.0
    delta_gmst_deg = (
        360.98564736629 * d
        + 0.000387933 * (2.0 * t_ref * dt_c + dt_c * dt_c)
        - (3.0 * t_ref * t_ref * dt_c + 3.0 * t_ref * dt_c * dt_c + dt_c * dt_c * dt_c) / 38710000.0
    )
    delta_gmst_rad = np.deg2rad(delta_gmst_deg)
    return d_nodes, interp_l, np.cos(delta_gmst_rad), np.sin(delta_gmst_rad)


def _pack_ecef_basis(
    vectors_ecef: np.ndarray,
    interp_l: np.ndarray,
    cos_dg: np.ndarray,
    sin_dg: np.ndarray,
    indices: np.ndarray | None = None,
) -> np.ndarray:
    num_nodes = interp_l.shape[1]
    if len(vectors_ecef) == 0 or num_nodes == 0:
        return np.empty((len(vectors_ecef), 3 * num_nodes), dtype=np.float64)
    c_dg = cos_dg if indices is None else cos_dg[indices]
    s_dg = sin_dg if indices is None else sin_dg[indices]
    l_sub = interp_l if indices is None else interp_l[indices]
    ux = vectors_ecef[:, 0]
    uy = vectors_ecef[:, 1]
    uz = vectors_ecef[:, 2]
    rot = np.column_stack((c_dg * ux - s_dg * uy, s_dg * ux + c_dg * uy, uz))
    return np.ascontiguousarray(
        (l_sub[:, :, np.newaxis] * rot[:, np.newaxis, :]).reshape(len(vectors_ecef), 3 * num_nodes)
    )


def _pack_eci_basis(
    vectors_eci: np.ndarray,
    interp_l: np.ndarray,
    indices: np.ndarray,
) -> np.ndarray:
    num_nodes = interp_l.shape[1]
    if len(vectors_eci) == 0 or num_nodes == 0:
        return np.empty((len(vectors_eci), 3 * num_nodes), dtype=np.float64)
    l_sub = interp_l[indices]
    return np.ascontiguousarray(
        (l_sub[:, :, np.newaxis] * vectors_eci[:, np.newaxis, :]).reshape(len(vectors_eci), 3 * num_nodes)
    )


def _batch_sun_coeffs(jd0_array: np.ndarray, d_nodes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    batch_size = int(jd0_array.size)
    num_nodes = int(d_nodes.size)
    if batch_size == 0 or num_nodes == 0:
        empty = np.empty((3 * num_nodes, batch_size), dtype=np.float64)
        return empty, empty

    jd_grid = jd0_array[:, np.newaxis] + d_nodes[np.newaxis, :]
    n = jd_grid - 2451545.0
    mean_longitude = np.deg2rad((280.460 + 0.9856474 * n) % 360.0)
    mean_anomaly = np.deg2rad((357.528 + 0.9856003 * n) % 360.0)
    ecliptic_longitude = (
        mean_longitude
        + math.radians(1.915) * np.sin(mean_anomaly)
        + math.radians(0.020) * np.sin(2.0 * mean_anomaly)
    )
    obliquity = np.deg2rad(23.439 - 0.0000004 * n)
    sin_ecl = np.sin(ecliptic_longitude)
    sx = np.cos(ecliptic_longitude)
    sy = np.cos(obliquity) * sin_ecl
    sz = np.sin(obliquity) * sin_ecl
    norm = np.maximum(np.sqrt(sx * sx + sy * sy + sz * sz), 1e-12)
    sx = sx / norm
    sy = sy / norm
    sz = sz / norm

    sun_eci = np.stack((sx, sy, sz), axis=2)
    c_eci = np.ascontiguousarray(sun_eci.reshape(batch_size, 3 * num_nodes).T)

    n0 = jd0_array - 2451545.0
    t0 = n0 / 36525.0
    gmst0 = np.deg2rad(
        (
            280.46061837
            + 360.98564736629 * n0
            + 0.000387933 * t0 * t0
            - (t0 * t0 * t0) / 38710000.0
        )
        % 360.0
    )
    cos_g0 = np.cos(gmst0)[:, np.newaxis]
    sin_g0 = np.sin(gmst0)[:, np.newaxis]
    sun_rot = np.stack((cos_g0 * sx + sin_g0 * sy, -sin_g0 * sx + cos_g0 * sy, sz), axis=2)
    c_ecef = np.ascontiguousarray(sun_rot.reshape(batch_size, 3 * num_nodes).T)
    return c_ecef, c_eci


# ---------------------------------------------------------------------------
# Tracking Asset Geometry & LOS Occlusion
# ---------------------------------------------------------------------------


def _empty_los_matrix(row_count: int) -> np.ndarray:
    return np.empty((row_count, 0, 3), dtype=np.float64)


def _los_unit_matrix(positions_ecef_m: np.ndarray, asset_positions_ecef_m: np.ndarray) -> np.ndarray:
    if len(asset_positions_ecef_m) == 0:
        return _empty_los_matrix(len(positions_ecef_m))
    return _normalize(asset_positions_ecef_m[np.newaxis, :, :] - positions_ecef_m[:, np.newaxis, :])


def _theta_st_matrix_from_los(los_unit: np.ndarray, reference_unit_ecef: np.ndarray) -> np.ndarray:
    if los_unit.ndim != 3 or los_unit.shape[1] == 0:
        return np.empty((len(reference_unit_ecef), 0), dtype=np.float64)
    cos_theta = np.sum(los_unit * reference_unit_ecef[:, np.newaxis, :], axis=2)
    return np.degrees(np.arccos(np.clip(cos_theta, -1.0, 1.0)))


def _theta_s_deg_from_body_plus_z(
    body_plus_z_ecef: np.ndarray,
    sun_vectors_ecef: np.ndarray,
    burn_sun_axis: str = BURN_SUN_AXIS_MINUS_Z,
) -> np.ndarray:
    reference_axis = body_plus_z_ecef if burn_sun_axis == BURN_SUN_AXIS_PLUS_Z else -body_plus_z_ecef
    cos_theta = np.clip(np.sum(reference_axis * sun_vectors_ecef, axis=1), -1.0, 1.0)
    return np.degrees(np.arccos(cos_theta))


def _asset_matrix_any(values: np.ndarray) -> np.ndarray:
    if values.ndim != 2 or values.shape[1] == 0:
        return np.zeros(values.shape[0] if values.ndim >= 1 else 0, dtype=bool)
    return np.any(values, axis=1)


def _ground_elevation_matrix(
    positions_ecef_m: np.ndarray,
    ground_positions_ecef_m: np.ndarray,
    *,
    ground_up_unit: np.ndarray | None = None,
) -> np.ndarray:
    if len(ground_positions_ecef_m) == 0:
        return np.empty((len(positions_ecef_m), 0), dtype=np.float64)
    los_unit = _normalize(positions_ecef_m[:, np.newaxis, :] - ground_positions_ecef_m[np.newaxis, :, :])
    up_unit = ground_up_unit if ground_up_unit is not None else _normalize(ground_positions_ecef_m)
    return np.degrees(np.arcsin(np.clip(np.sum(los_unit * up_unit[np.newaxis, :, :], axis=2), -1.0, 1.0)))


def _relay_earth_occlusion_matrix(
    positions_ecef_m: np.ndarray,
    relay_positions_ecef_m: np.ndarray,
    *,
    use_oblate_earth: bool = False,
) -> np.ndarray:
    """Return boolean matrix (N, M_relay) True where spacecraft-to-relay LOS intersects Earth."""
    if len(relay_positions_ecef_m) == 0 or len(positions_ecef_m) == 0:
        return np.zeros((len(positions_ecef_m), len(relay_positions_ecef_m)), dtype=bool)
    if use_oblate_earth:
        scale = np.asarray([1.0, 1.0, EARTH_OBLATE_Z_SCALE], dtype=np.float64)
        p = (positions_ecef_m * scale)[:, np.newaxis, :]
        q = (relay_positions_ecef_m * scale)[np.newaxis, :, :]
    else:
        p = positions_ecef_m[:, np.newaxis, :]
        q = relay_positions_ecef_m[np.newaxis, :, :]
    d = q - p
    d_norm2 = np.maximum(np.sum(d * d, axis=2), 1e-12)
    t = np.clip(-np.sum(p * d, axis=2) / d_norm2, 0.0, 1.0)
    closest = p + t[:, :, np.newaxis] * d
    return np.sum(closest * closest, axis=2) < (EARTH_RADIUS_M * EARTH_RADIUS_M)


def _relay_velocity_direction_ecef(relay_positions_ecef_m: np.ndarray) -> np.ndarray:
    radial = _normalize(relay_positions_ecef_m)
    earth_axis = np.tile(np.asarray([[0.0, 0.0, 1.0]], dtype=np.float64), (len(relay_positions_ecef_m), 1))
    east = np.cross(earth_axis, radial)
    norms = np.linalg.norm(east, axis=1, keepdims=True)
    fallback = np.cross(np.tile(np.asarray([[1.0, 0.0, 0.0]], dtype=np.float64), (len(relay_positions_ecef_m), 1)), radial)
    east = np.where(norms > 1e-12, east, fallback)
    return _normalize(east)


def _relay_target_angles_matrix(
    positions_ecef_m: np.ndarray,
    relay_positions_ecef_m: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    if len(relay_positions_ecef_m) == 0:
        empty = np.empty((len(positions_ecef_m), 0), dtype=np.float64)
        return empty, empty
    relay_plus_z = _normalize(-relay_positions_ecef_m)
    relay_plus_x = _relay_velocity_direction_ecef(relay_positions_ecef_m)
    relay_plus_y = _normalize(np.cross(relay_plus_z, relay_plus_x))
    los_unit = _normalize(positions_ecef_m[:, np.newaxis, :] - relay_positions_ecef_m[np.newaxis, :, :])
    x = np.sum(los_unit * relay_plus_x[np.newaxis, :, :], axis=2)
    y = np.sum(los_unit * relay_plus_y[np.newaxis, :, :], axis=2)
    z = np.sum(los_unit * relay_plus_z[np.newaxis, :, :], axis=2)
    alpha = np.degrees(np.arctan2(-y, np.sqrt(np.maximum(x * x + z * z, 1e-12))))
    beta = np.degrees(np.arctan2(x, z))
    return alpha, beta


# ---------------------------------------------------------------------------
# Thrust Attitude Geometry
# ---------------------------------------------------------------------------


def _maneuver_for_time(minute: float, maneuvers: list[ManeuverInterval]) -> ManeuverInterval | None:
    for maneuver in maneuvers:
        if maneuver.start_min - 1e-9 <= minute <= maneuver.end_min + 1e-9:
            return maneuver
    return None


def _solve_alpha_from_delta(
    position_eci_m: np.ndarray,
    velocity_eci_m_s: np.ndarray,
    delta_rad: float,
    *,
    dv_direction: int,
    tol: float = 1e-10,
) -> float:
    x, y, z = (float(value) for value in position_eci_m)
    cos_d = math.cos(delta_rad)
    if abs(cos_d) <= tol:
        if abs(z * math.sin(delta_rad)) > tol:
            raise ValueError("No alpha solution for this delta.")
        candidates = [math.atan2(y, x)]
    else:
        rho = math.hypot(x, y)
        if rho <= tol:
            raise ValueError("No alpha solution near the pole.")
        cos_term = -z * math.tan(delta_rad) / rho
        if cos_term > 1.0 + tol or cos_term < -1.0 - tol:
            raise ValueError("No real alpha solution.")
        cos_term = max(-1.0, min(1.0, cos_term))
        phase = math.atan2(y, x)
        offset = math.acos(cos_term)
        candidates = [phase + offset, phase - offset]

    best_alpha = candidates[0]
    best_score = -float("inf") if dv_direction == 1 else float("inf")
    for alpha in candidates:
        direction = np.asarray(
            [
                math.cos(alpha) * math.cos(delta_rad),
                math.sin(alpha) * math.cos(delta_rad),
                math.sin(delta_rad),
            ],
            dtype=np.float64,
        )
        score = float(np.dot(direction, velocity_eci_m_s))
        if (dv_direction == 1 and score > best_score) or (dv_direction == -1 and score < best_score):
            best_alpha = alpha
            best_score = score
    return best_alpha


def _thrust_direction_for_state(state_eci: np.ndarray, delta_deg: float, dv_direction: int) -> np.ndarray:
    position = np.asarray(state_eci[:3], dtype=np.float64)
    velocity = np.asarray(state_eci[3:6], dtype=np.float64)
    delta_rad = math.radians(float(delta_deg))
    try:
        alpha = _solve_alpha_from_delta(position, velocity, delta_rad, dv_direction=dv_direction)
        direction = np.asarray(
            [
                math.cos(alpha) * math.cos(delta_rad),
                math.sin(alpha) * math.cos(delta_rad),
                math.sin(delta_rad),
            ],
            dtype=np.float64,
        )
    except ValueError:
        direction = velocity
    return _normalize(np.asarray(direction, dtype=np.float64).reshape(1, 3))[0]


def _reference_thrust_attitude(
    elapsed_min: np.ndarray,
    phases: list[str],
    inertial_states: np.ndarray,
    maneuvers: list[ManeuverInterval],
    reference_t0_utc: datetime | None,
) -> tuple[np.ndarray | None, np.ndarray]:
    mask = np.zeros(len(elapsed_min), dtype=bool)
    if reference_t0_utc is None:
        return None, mask

    plus_z = np.zeros((len(elapsed_min), 3), dtype=np.float64)
    for index, (minute, phase) in enumerate(zip_strict(elapsed_min, phases)):
        maneuver = _maneuver_for_time(float(minute), maneuvers)
        if phase not in {"settle", "orbit_control"} and maneuver is None:
            continue
        if maneuver is None:
            maneuver = ManeuverInterval(float(minute), float(minute), 0.0, 1)
        direction_eci = _thrust_direction_for_state(
            inertial_states[index],
            maneuver.delta_deg,
            maneuver.dv_direction,
        )
        epoch = reference_t0_utc + timedelta(minutes=float(minute))
        plus_z[index] = _eci_direction_to_ecef(direction_eci, epoch)
        mask[index] = True
    if not bool(mask.any()):
        return None, mask
    plus_z[mask] = _normalize(plus_z[mask])
    return plus_z, mask


def _saved_thrust_attitude_arrays(
    thrust_lon_deg: np.ndarray | None,
    thrust_lat_deg: np.ndarray | None,
    length: int,
) -> tuple[np.ndarray | None, np.ndarray]:
    mask = np.zeros(length, dtype=bool)
    if thrust_lon_deg is None or thrust_lat_deg is None or length == 0:
        return None, mask
    valid = np.isfinite(thrust_lon_deg) & np.isfinite(thrust_lat_deg)
    if not bool(valid.any()):
        return None, mask
    plus_z = np.zeros((length, 3), dtype=np.float64)
    lon = np.deg2rad(thrust_lon_deg[valid])
    lat = np.deg2rad(thrust_lat_deg[valid])
    cos_lat = np.cos(lat)
    plus_z[valid, 0] = cos_lat * np.cos(lon)
    plus_z[valid, 1] = cos_lat * np.sin(lon)
    plus_z[valid, 2] = np.sin(lat)
    return plus_z, valid


def _saved_thrust_attitude(rows: list[dict[str, float | str]]) -> tuple[np.ndarray | None, np.ndarray]:
    mask = np.zeros(len(rows), dtype=bool)
    plus_z = np.zeros((len(rows), 3), dtype=np.float64)
    for index, row in enumerate(rows):
        longitude_deg = _optional_float(row.get("thrust_longitude_deg"))
        latitude_deg = _optional_float(row.get("thrust_latitude_deg"))
        if longitude_deg is None or latitude_deg is None:
            continue
        plus_z[index] = _unit_from_spherical_lon_lat(longitude_deg, latitude_deg)
        mask[index] = True
    if not bool(mask.any()):
        return None, mask
    return plus_z, mask


def _merge_thrust_attitudes(
    saved_plus_z: np.ndarray | None,
    saved_mask: np.ndarray,
    reference_plus_z: np.ndarray | None,
    reference_mask: np.ndarray,
) -> tuple[np.ndarray | None, np.ndarray]:
    if saved_plus_z is None:
        return reference_plus_z, reference_mask
    plus_z = saved_plus_z.copy()
    mask = saved_mask.copy()
    if reference_plus_z is not None and bool(reference_mask.any()):
        missing_reference_mask = reference_mask & ~mask
        plus_z[missing_reference_mask] = reference_plus_z[missing_reference_mask]
        mask |= reference_mask
    return plus_z, mask


def _precompute_attitude_thrust(
    elapsed_min: np.ndarray,
    phases: list[str],
    inertial_states: np.ndarray,
    maneuvers: list[ManeuverInterval],
) -> tuple[np.ndarray, np.ndarray]:
    n = int(elapsed_min.size)
    active = np.zeros(n, dtype=bool)
    thrust_eci = np.zeros((n, 3), dtype=np.float64)
    if n == 0:
        return active, thrust_eci

    phase_array = np.asarray(phases, dtype=object)
    needs_attitude_phase = np.isin(phase_array, np.asarray(["settle", "orbit_control"]))

    maneuver_idx = np.full(n, -1, dtype=np.int64)
    for j, maneuver in enumerate(maneuvers):
        in_range = (elapsed_min >= maneuver.start_min - 1e-9) & (elapsed_min <= maneuver.end_min + 1e-9)
        new_assignments = in_range & (maneuver_idx == -1)
        maneuver_idx[new_assignments] = j

    has_maneuver = maneuver_idx >= 0
    active = needs_attitude_phase | has_maneuver
    if not bool(active.any()):
        return active, thrust_eci

    for index in np.flatnonzero(active):
        midx = int(maneuver_idx[index])
        if midx >= 0:
            maneuver = maneuvers[midx]
            delta_deg = maneuver.delta_deg
            dv_direction = maneuver.dv_direction
        else:
            delta_deg = 0.0
            dv_direction = 1
        thrust_eci[index] = _thrust_direction_for_state(
            inertial_states[index],
            delta_deg,
            dv_direction,
        )
    return active, thrust_eci


def _body_plus_z_ecef_for_attitude(
    t0_utc: datetime,
    timeline: dict[str, Any],
    maneuvers: list[ManeuverInterval],
    sun_vectors_ecef: np.ndarray,
) -> np.ndarray:
    del maneuvers
    plus_z = -sun_vectors_ecef.copy()
    reference_plus_z: np.ndarray | None = timeline.get("thrust_plus_z_ecef")
    reference_mask: np.ndarray | None = timeline.get("thrust_attitude_mask")
    if reference_plus_z is not None and reference_mask is not None and bool(reference_mask.any()):
        plus_z[reference_mask] = reference_plus_z[reference_mask]
        return _normalize(plus_z)

    active_mask: np.ndarray | None = timeline.get("attitude_active_mask")
    if active_mask is None or not bool(active_mask.any()):
        return _normalize(plus_z)

    elapsed_min: np.ndarray = timeline["elapsed_min"]
    thrust_eci: np.ndarray = timeline["attitude_thrust_eci"]
    eci_active = thrust_eci[active_mask]
    minutes_active = elapsed_min[active_mask]
    gmst_active = _gmst_rad_array(t0_utc, minutes_active)
    cos_g = np.cos(gmst_active)
    sin_g = np.sin(gmst_active)
    x = eci_active[:, 0]
    y = eci_active[:, 1]
    z = eci_active[:, 2]
    plus_z[active_mask] = np.column_stack((cos_g * x + sin_g * y, -sin_g * x + cos_g * y, z))
    return _normalize(plus_z)


# ---------------------------------------------------------------------------
# Earth Shadow Geometry (Cylindrical / Conical / WGS84 Oblate + Interpolation)
# ---------------------------------------------------------------------------


def _effective_shadow_radius(anti_solar_dist_m: np.ndarray, shadow_model: str) -> np.ndarray | float:
    if shadow_model == SHADOW_MODEL_CONICAL_UMBRA:
        return np.maximum(0.0, EARTH_RADIUS_M - anti_solar_dist_m * math.tan(SUN_ANGULAR_RADIUS_RAD))
    if shadow_model == SHADOW_MODEL_CONICAL_PENUMBRA:
        return EARTH_RADIUS_M + anti_solar_dist_m * math.tan(SUN_ANGULAR_RADIUS_RAD)
    return EARTH_RADIUS_M


def _shadow_flags_and_margin(
    t0_utc: datetime,
    timeline: dict[str, Any],
    *,
    sun_vectors: np.ndarray | None = None,
    shadow_model: str = SHADOW_MODEL_CYLINDRICAL,
    use_oblate_earth_shadow: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    positions: np.ndarray = timeline["positions"]
    if sun_vectors is None:
        sun_vectors = _sun_unit_ecef_for_elapsed(t0_utc, elapsed_min)

    projections = np.sum(positions * sun_vectors, axis=1)
    r_eff = _effective_shadow_radius(np.maximum(-projections, 0.0), shadow_model)

    if use_oblate_earth_shadow:
        kz = EARTH_OBLATE_Z_SCALE
        kz2 = kz * kz
        p_norm2_oblate = timeline.get("positions_oblate_norm2")
        if p_norm2_oblate is None:
            p_norm2_oblate = (
                positions[:, 0] ** 2 + positions[:, 1] ** 2 + kz2 * (positions[:, 2] ** 2)
            )
        sun_z = sun_vectors[:, 2]
        s_scale2 = 1.0 + (kz2 - 1.0) * (sun_z * sun_z)
        q_unnorm = (
            positions[:, 0] * sun_vectors[:, 0]
            + positions[:, 1] * sun_vectors[:, 1]
            + kz2 * positions[:, 2] * sun_z
        )
        perp2 = np.maximum(0.0, p_norm2_oblate - (q_unnorm * q_unnorm) / s_scale2)
        night_mask = q_unnorm < 0.0
        shadow_margin_m = np.sqrt(perp2) - r_eff
        return night_mask & (shadow_margin_m <= 0.0), shadow_margin_m

    perpendicular = positions - projections[:, np.newaxis] * sun_vectors
    shadow_margin_m = np.linalg.norm(perpendicular, axis=1) - r_eff
    return (projections < 0.0) & (shadow_margin_m <= 0.0), shadow_margin_m


def _interpolated_shadow_boundary(
    times_min: np.ndarray,
    shadow_margin_m: np.ndarray,
    left_index: int,
    right_index: int,
    *,
    fallback: float,
) -> float:
    if left_index < 0 or right_index >= len(times_min):
        return fallback
    left_t = float(times_min[left_index])
    right_t = float(times_min[right_index])
    left_value = float(shadow_margin_m[left_index])
    right_value = float(shadow_margin_m[right_index])
    if abs(right_value - left_value) < 1e-12:
        return fallback
    fraction = (0.0 - left_value) / (right_value - left_value)
    fraction = max(0.0, min(1.0, fraction))
    return left_t + fraction * (right_t - left_t)


def _interpolated_shadow_spans(
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    signed_margin_m: np.ndarray,
) -> list[tuple[float, float]]:
    """Extract exact zero-crossing-interpolated (start_min, end_min) shadow spans."""
    n = int(shadow.size)
    if n == 0 or not bool(shadow.any()):
        return []
    changes = np.flatnonzero(shadow[1:] != shadow[:-1]) + 1
    first_true = bool(shadow[0])
    last_true = bool(shadow[-1])
    if first_true:
        starts = np.concatenate(([0], changes[1::2]))
        ends = np.concatenate((changes[0::2], [n])) if last_true else changes[0::2]
    else:
        starts = changes[0::2]
        ends = np.concatenate((changes[1::2], [n])) if last_true else changes[1::2]

    spans: list[tuple[float, float]] = []
    for s_idx, e_excl in zip(starts, ends):
        i_start = int(s_idx)
        i_end = int(e_excl) - 1
        exact_start = _interpolated_shadow_boundary(
            elapsed_min,
            signed_margin_m,
            i_start - 1,
            i_start,
            fallback=float(elapsed_min[i_start]),
        )
        exact_end = _interpolated_shadow_boundary(
            elapsed_min,
            signed_margin_m,
            i_end,
            i_end + 1,
            fallback=float(elapsed_min[i_end]),
        )
        if exact_end > exact_start:
            spans.append((exact_start, exact_end))
    return spans


def _spans_overlap_duration(spans: list[tuple[float, float]], start_min: float, end_min: float) -> float:
    total = 0.0
    for a, b in spans:
        if b <= start_min:
            continue
        if a >= end_min:
            break
        lo = a if a > start_min else start_min
        hi = b if b < end_min else end_min
        if hi > lo:
            total += hi - lo
    return total


def _spans_leading_duration(spans: list[tuple[float, float]], start_min: float = 0.0) -> float:
    for a, b in spans:
        if a <= start_min + 1e-9 and b >= start_min:
            return max(0.0, b - start_min)
        if a > start_min:
            break
    return 0.0
