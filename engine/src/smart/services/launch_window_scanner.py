"""Orbit timeline loader, precompiled batched scanner, window merger, and single-window diagnostics."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Any, Callable

import numpy as np

from smart.services.launch_window_config import (
    BURN_SUN_AXIS_PLUS_Z,
    CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE,
    CONSTRAINT_TYPE_GROUND_VISIBLE,
    CONSTRAINT_TYPE_INCLINATION,
    CONSTRAINT_TYPE_NO_SHADOW,
    CONSTRAINT_TYPE_RELAY_VISIBLE,
    CONSTRAINT_TYPE_THETA_S,
    EARTH_OBLATE_Z_SCALE,
    EARTH_RADIUS_M,
    LaunchWindowConfig,
    LaunchWindowResult,
    ManeuverInterval,
    SHADOW_MODEL_CYLINDRICAL,
    ShadowInterval,
    TrackingAsset,
    _SUPPORTED_TABLE_CONSTRAINT_TYPES,
    _constraint_row_chart_label,
    _constraint_time_parameters,
    _maneuver_intervals,
    _optional_float,
    _reference_t0_utc_from_strategy,
    _resolve_constraint_time_value,
    default_tracking_assets,
    tracking_asset_cn_label,
    tracking_assets_from_config,
)
from smart.services.launch_window_geometry import (
    _asset_matrix_any,
    _batch_sun_coeffs,
    _body_plus_z_ecef_for_attitude,
    _build_sun_chebyshev_basis,
    _ecef_from_geodetic_arrays,
    _effective_shadow_radius,
    _empty_los_matrix,
    _ground_elevation_matrix,
    _interpolated_shadow_boundary,
    _interpolated_shadow_spans,
    _julian_date,
    _los_unit_matrix,
    _merge_thrust_attitudes,
    _normalize,
    _pack_ecef_basis,
    _pack_eci_basis,
    _precompute_attitude_thrust,
    _reference_thrust_attitude,
    _relay_earth_occlusion_matrix,
    _relay_target_angles_matrix,
    _saved_thrust_attitude_arrays,
    _shadow_flags_and_margin,
    _spans_leading_duration,
    _spans_overlap_duration,
    _sun_unit_ecef_for_elapsed,
    _theta_s_deg_from_body_plus_z,
    _theta_st_matrix_from_los,
)
from smart.services.time_utils import format_utc, parse_utc

_BEIJING_TZ = timezone(timedelta(hours=8))


# ---------------------------------------------------------------------------
# Orbit History Loading & Timeline Precomputation
# ---------------------------------------------------------------------------


def load_orbit_history_rows(path: str | Path) -> list[dict[str, float | str]]:
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Maneuver orbit history not found: {file_path}")

    rows: list[dict[str, float | str]] = []
    with file_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for raw in reader:
            row: dict[str, float | str] = {}
            for key, value in raw.items():
                if key == "phase":
                    row[key] = str(value)
                elif value in (None, ""):
                    row[key] = float("nan")
                else:
                    row[key] = float(value)
            rows.append(row)
    if not rows:
        raise ValueError(f"Maneuver orbit history is empty: {file_path}")
    return rows


def _load_orbit_history_columns(path: str | Path) -> dict[str, Any]:
    """Fast columnar CSV loader reading only fields required by launch-window analysis."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Maneuver orbit history not found: {file_path}")

    with file_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if not header:
            raise ValueError(f"Maneuver orbit history is empty: {file_path}")
        col_idx = {name.strip(): i for i, name in enumerate(header)}

        def _req(name: str) -> int:
            if name not in col_idx:
                raise KeyError(name)
            return col_idx[name]

        i_elapsed = _req("elapsed_time_min")
        i_lon = _req("subsatellite_longitude_deg")
        i_lat = _req("subsatellite_latitude_deg")
        i_alt = _req("subsatellite_altitude_m")
        i_inc = _req("inclination_deg")
        i_px = _req("position_x_m")
        i_py = _req("position_y_m")
        i_pz = _req("position_z_m")
        i_vx = _req("velocity_x_m_s")
        i_vy = _req("velocity_y_m_s")
        i_vz = _req("velocity_z_m_s")
        i_phase = col_idx.get("phase")
        i_tlon = col_idx.get("thrust_longitude_deg")
        i_tlat = col_idx.get("thrust_latitude_deg")

        elapsed_list: list[float] = []
        lon_list: list[float] = []
        lat_list: list[float] = []
        alt_list: list[float] = []
        inc_list: list[float] = []
        state_list: list[tuple[float, float, float, float, float, float]] = []
        phases: list[str] = []
        tlon_list: list[float] = []
        tlat_list: list[float] = []
        has_thrust_cols = i_tlon is not None and i_tlat is not None
        nan = float("nan")

        for raw in reader:
            if not raw:
                continue
            elapsed_list.append(float(raw[i_elapsed]))
            lon_list.append(float(raw[i_lon]))
            lat_list.append(float(raw[i_lat]))
            alt_list.append(float(raw[i_alt]))
            inc_val = raw[i_inc]
            inc_list.append(nan if inc_val == "" else float(inc_val))
            state_list.append(
                (
                    float(raw[i_px]),
                    float(raw[i_py]),
                    float(raw[i_pz]),
                    float(raw[i_vx]),
                    float(raw[i_vy]),
                    float(raw[i_vz]),
                )
            )
            phases.append(str(raw[i_phase]) if i_phase is not None else "")
            if has_thrust_cols:
                v_lon = raw[i_tlon]  # type: ignore[index]
                v_lat = raw[i_tlat]  # type: ignore[index]
                tlon_list.append(nan if v_lon == "" else float(v_lon))
                tlat_list.append(nan if v_lat == "" else float(v_lat))

    if not elapsed_list:
        raise ValueError(f"Maneuver orbit history is empty: {file_path}")

    return {
        "elapsed_min": np.asarray(elapsed_list, dtype=np.float64),
        "sub_lon_deg": np.asarray(lon_list, dtype=np.float64),
        "sub_lat_deg": np.asarray(lat_list, dtype=np.float64),
        "sub_alt_m": np.asarray(alt_list, dtype=np.float64),
        "inclinations": np.asarray(inc_list, dtype=np.float64),
        "inertial_states": np.asarray(state_list, dtype=np.float64),
        "phases": phases,
        "thrust_lon_deg": np.asarray(tlon_list, dtype=np.float64) if has_thrust_cols else None,
        "thrust_lat_deg": np.asarray(tlat_list, dtype=np.float64) if has_thrust_cols else None,
    }


def _build_timeline(
    rows: list[dict[str, float | str]],
    assets: list[TrackingAsset],
    *,
    maneuvers: list[ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
    use_geodetic_station_normal: bool = False,
    check_relay_earth_occlusion: bool = False,
    use_oblate_earth: bool = False,
) -> dict[str, Any]:
    elapsed_min = np.asarray([float(row["elapsed_time_min"]) for row in rows], dtype=np.float64)
    sub_lon_deg = np.asarray([float(row["subsatellite_longitude_deg"]) for row in rows], dtype=np.float64)
    sub_lat_deg = np.asarray([float(row["subsatellite_latitude_deg"]) for row in rows], dtype=np.float64)
    sub_alt_m = np.asarray([float(row["subsatellite_altitude_m"]) for row in rows], dtype=np.float64)
    phases = [str(row.get("phase", "")) for row in rows]
    inclinations = np.asarray([float(row["inclination_deg"]) for row in rows], dtype=np.float64)
    inertial_states = np.asarray(
        [
            [
                float(row["position_x_m"]),
                float(row["position_y_m"]),
                float(row["position_z_m"]),
                float(row["velocity_x_m_s"]),
                float(row["velocity_y_m_s"]),
                float(row["velocity_z_m_s"]),
            ]
            for row in rows
        ],
        dtype=np.float64,
    )
    has_thrust_cols = any(
        "thrust_longitude_deg" in row and "thrust_latitude_deg" in row for row in rows[:1]
    )
    if has_thrust_cols:
        nan = float("nan")
        thrust_lon_deg: np.ndarray | None = np.asarray(
            [
                nan if _optional_float(row.get("thrust_longitude_deg")) is None else float(row["thrust_longitude_deg"])
                for row in rows
            ],
            dtype=np.float64,
        )
        thrust_lat_deg: np.ndarray | None = np.asarray(
            [
                nan if _optional_float(row.get("thrust_latitude_deg")) is None else float(row["thrust_latitude_deg"])
                for row in rows
            ],
            dtype=np.float64,
        )
    else:
        thrust_lon_deg = None
        thrust_lat_deg = None

    return _build_timeline_from_columns(
        {
            "elapsed_min": elapsed_min,
            "sub_lon_deg": sub_lon_deg,
            "sub_lat_deg": sub_lat_deg,
            "sub_alt_m": sub_alt_m,
            "inclinations": inclinations,
            "inertial_states": inertial_states,
            "phases": phases,
            "thrust_lon_deg": thrust_lon_deg,
            "thrust_lat_deg": thrust_lat_deg,
        },
        assets,
        maneuvers=maneuvers,
        reference_t0_utc=reference_t0_utc,
        use_geodetic_station_normal=use_geodetic_station_normal,
        check_relay_earth_occlusion=check_relay_earth_occlusion,
        use_oblate_earth=use_oblate_earth,
    )


def _build_timeline_from_columns(
    columns: dict[str, Any],
    assets: list[TrackingAsset],
    *,
    maneuvers: list[ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
    use_geodetic_station_normal: bool = False,
    check_relay_earth_occlusion: bool = False,
    use_oblate_earth: bool = False,
) -> dict[str, Any]:
    elapsed_min: np.ndarray = columns["elapsed_min"]
    positions = _ecef_from_geodetic_arrays(
        columns["sub_lon_deg"],
        columns["sub_lat_deg"],
        columns["sub_alt_m"],
    )
    phases: list[str] = columns["phases"]
    inclinations: np.ndarray = columns["inclinations"]
    inertial_states: np.ndarray = columns["inertial_states"]

    if assets:
        asset_lon = np.asarray([asset.longitude_deg for asset in assets], dtype=np.float64)
        asset_lat = np.asarray([asset.latitude_deg for asset in assets], dtype=np.float64)
        asset_alt = np.asarray([asset.altitude_m for asset in assets], dtype=np.float64)
        asset_positions = _ecef_from_geodetic_arrays(asset_lon, asset_lat, asset_alt)
    else:
        asset_lon = np.empty((0,), dtype=np.float64)
        asset_lat = np.empty((0,), dtype=np.float64)
        asset_positions = np.empty((0, 3), dtype=np.float64)

    asset_types = [str(asset.asset_type).strip().lower() or "ground" for asset in assets]
    ground_indices = np.asarray([index for index, asset_type in enumerate(asset_types) if asset_type == "ground"], dtype=np.int64)
    relay_indices = np.asarray([index for index, asset_type in enumerate(asset_types) if asset_type == "relay"], dtype=np.int64)
    asset_los_unit = _los_unit_matrix(positions, asset_positions)
    ground_positions = asset_positions[ground_indices] if ground_indices.size else np.empty((0, 3), dtype=np.float64)
    relay_positions = asset_positions[relay_indices] if relay_indices.size else np.empty((0, 3), dtype=np.float64)
    ground_los_unit = asset_los_unit[:, ground_indices, :] if ground_indices.size else _empty_los_matrix(len(positions))
    relay_los_unit = asset_los_unit[:, relay_indices, :] if relay_indices.size else _empty_los_matrix(len(positions))

    ground_up_unit: np.ndarray | None = None
    if use_geodetic_station_normal and ground_indices.size:
        g_lon = np.deg2rad(asset_lon[ground_indices])
        g_lat = np.deg2rad(asset_lat[ground_indices])
        cos_g_lat = np.cos(g_lat)
        ground_up_unit = np.column_stack((cos_g_lat * np.cos(g_lon), cos_g_lat * np.sin(g_lon), np.sin(g_lat)))
    ground_elevation_deg = _ground_elevation_matrix(positions, ground_positions, ground_up_unit=ground_up_unit)
    relay_alpha_deg, relay_beta_deg = _relay_target_angles_matrix(positions, relay_positions)
    if check_relay_earth_occlusion and relay_positions.size:
        relay_occluded = _relay_earth_occlusion_matrix(
            positions,
            relay_positions,
            use_oblate_earth=use_oblate_earth,
        )
    else:
        relay_occluded = np.zeros((len(positions), len(relay_positions)), dtype=bool)

    saved_thrust_plus_z_ecef, saved_thrust_attitude_mask = _saved_thrust_attitude_arrays(
        columns.get("thrust_lon_deg"),
        columns.get("thrust_lat_deg"),
        len(elapsed_min),
    )
    reference_thrust_plus_z_ecef, reference_thrust_attitude_mask = _reference_thrust_attitude(
        elapsed_min,
        phases,
        inertial_states,
        maneuvers or [],
        reference_t0_utc,
    )
    thrust_plus_z_ecef, thrust_attitude_mask = _merge_thrust_attitudes(
        saved_thrust_plus_z_ecef,
        saved_thrust_attitude_mask,
        reference_thrust_plus_z_ecef,
        reference_thrust_attitude_mask,
    )
    attitude_active_mask, attitude_thrust_eci = _precompute_attitude_thrust(
        elapsed_min, phases, inertial_states, maneuvers or []
    )
    positions_norm2 = np.sum(positions * positions, axis=1)
    positions_norm2_minus_r2 = positions_norm2 - (EARTH_RADIUS_M * EARTH_RADIUS_M)
    kz2 = EARTH_OBLATE_Z_SCALE * EARTH_OBLATE_Z_SCALE
    positions_oblate_norm2 = (
        positions[:, 0] ** 2 + positions[:, 1] ** 2 + kz2 * (positions[:, 2] ** 2)
    )
    dt_min = np.diff(elapsed_min) if elapsed_min.size > 1 else np.empty((0,), dtype=np.float64)
    cum_dt_min = np.concatenate(([0.0], np.cumsum(dt_min))) if elapsed_min.size > 0 else np.empty((0,), dtype=np.float64)

    return {
        "elapsed_min": elapsed_min,
        "dt_min": dt_min,
        "cum_dt_min": cum_dt_min,
        "positions": positions,
        "positions_norm2": positions_norm2,
        "positions_norm2_minus_r2": positions_norm2_minus_r2,
        "positions_oblate_norm2": positions_oblate_norm2,
        "phases": phases,
        "inclinations": inclinations,
        "inertial_states": inertial_states,
        "asset_positions": asset_positions,
        "asset_types": asset_types,
        "ground_indices": ground_indices,
        "relay_indices": relay_indices,
        "asset_los_unit": asset_los_unit,
        "ground_los_unit": ground_los_unit,
        "relay_los_unit": relay_los_unit,
        "ground_elevation_deg": ground_elevation_deg,
        "relay_alpha_deg": relay_alpha_deg,
        "relay_beta_deg": relay_beta_deg,
        "relay_occluded": relay_occluded,
        "thrust_plus_z_ecef": thrust_plus_z_ecef,
        "thrust_attitude_mask": thrust_attitude_mask,
        "attitude_active_mask": attitude_active_mask,
        "attitude_thrust_eci": attitude_thrust_eci,
    }


def build_orbit_timeline(
    orbit_history_csv: str | Path,
    assets: list[TrackingAsset],
    *,
    maneuvers: list[ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
    use_geodetic_station_normal: bool = False,
    check_relay_earth_occlusion: bool = False,
    use_oblate_earth: bool = False,
) -> dict[str, Any]:
    """Load an orbit history CSV and precompute the ECEF/tracking/attitude timeline."""
    columns = _load_orbit_history_columns(orbit_history_csv)
    return _build_timeline_from_columns(
        columns,
        assets,
        maneuvers=maneuvers,
        reference_t0_utc=reference_t0_utc,
        use_geodetic_station_normal=use_geodetic_station_normal,
        check_relay_earth_occlusion=check_relay_earth_occlusion,
        use_oblate_earth=use_oblate_earth,
    )


# ---------------------------------------------------------------------------
# Precompiled Scan Plan & Batched Vectorized Evaluator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PreparedInterval:
    start_min: float
    end_min: float
    indices: np.ndarray
    dt_slice: np.ndarray


@dataclass(frozen=True)
class _PreparedConstraintRow:
    enabled: bool
    name: str
    label: str
    condition_type: str
    start_min: float
    end_min: float
    indices: np.ndarray
    dt_slice: np.ndarray
    theta_s_local_indices: np.ndarray | None = None
    threshold: float | None = None
    inclination_max_deg: float | None = None


@dataclass(frozen=True)
class PreparedScanPlan:
    timeline: dict[str, Any]
    maneuvers: list[ManeuverInterval]
    config: LaunchWindowConfig
    n_points: int
    d_nodes: np.ndarray
    interp_l: np.ndarray
    positions_basis: np.ndarray
    positions_norm2: np.ndarray
    positions_norm2_minus_r2: np.ndarray
    positions_oblate_basis: np.ndarray | None
    positions_oblate_norm2: np.ndarray | None
    cum_dt: np.ndarray
    first_orbit_interval: _PreparedInterval
    no_shadow_metric_intervals: list[_PreparedInterval]
    sep_indices: np.ndarray
    sep_times: np.ndarray
    needs_burn_sun_angle: bool
    needs_ground_coverage: bool
    needs_relay_coverage: bool
    uses_legacy_checks: bool
    cos_ground_theta_st: float
    cos_relay_theta_st: float
    ground_station_bases: list[tuple[np.ndarray, np.ndarray]]
    relay_satellite_bases: list[tuple[np.ndarray, np.ndarray]]
    theta_s_use_ecef: bool
    theta_s_union_indices: np.ndarray
    theta_s_active_local: np.ndarray
    theta_s_active_basis: np.ndarray
    theta_s_default_cos: float
    burn_theta_s_entries: list[tuple[int, np.ndarray]]
    remote_track_indices: list[np.ndarray]
    inclination_deg: float
    table_rows: list[_PreparedConstraintRow]
    check_meta: list[tuple[bool, str, str]]


def _candidate_constraint_plan(config: LaunchWindowConfig) -> tuple[set[str], bool]:
    enabled_types: set[str] = set()
    has_table_checks = False
    for row in config.constraint_rows:
        if not bool(row.get("enabled", True)):
            has_table_checks = True
            continue
        condition_type = str(row.get("condition_type", "")).strip()
        if condition_type in _SUPPORTED_TABLE_CONSTRAINT_TYPES:
            has_table_checks = True
            enabled_types.add(condition_type)
    return enabled_types, not has_table_checks


def _prepared_interval(elapsed_min: np.ndarray, start_min: float, end_min: float) -> _PreparedInterval:
    indices = np.flatnonzero((elapsed_min >= start_min) & (elapsed_min <= end_min))
    dt_slice = np.diff(elapsed_min[indices]) if indices.size > 1 else np.empty((0,), dtype=np.float64)
    return _PreparedInterval(start_min=start_min, end_min=end_min, indices=indices, dt_slice=dt_slice)


def _cos_upper_threshold(max_angle_deg: float) -> float:
    if max_angle_deg >= 180.0:
        return -1.0
    if max_angle_deg <= 0.0:
        return 1.0
    return math.cos(math.radians(max_angle_deg))


def prepare_scan_plan(
    timeline: dict[str, Any],
    maneuvers: list[ManeuverInterval],
    config: LaunchWindowConfig,
    *,
    jd_ref: float | None = None,
    force_burn_sun_angle: bool = False,
) -> PreparedScanPlan:
    """Precompile static masks, time slices, and Chebyshev sun bases for fast batched scanning."""
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    n_pts = int(elapsed_min.size)
    if jd_ref is None:
        jd_ref = _julian_date(parse_utc(config.start_utc))

    d_nodes, interp_l, cos_dg, sin_dg = _build_sun_chebyshev_basis(elapsed_min, jd_ref)
    positions: np.ndarray = timeline["positions"]
    positions_basis = _pack_ecef_basis(positions, interp_l, cos_dg, sin_dg)
    positions_norm2 = timeline.get("positions_norm2")
    if positions_norm2 is None:
        positions_norm2 = np.sum(positions * positions, axis=1)
    positions_norm2_minus_r2 = timeline.get("positions_norm2_minus_r2")
    if positions_norm2_minus_r2 is None:
        positions_norm2_minus_r2 = positions_norm2 - (EARTH_RADIUS_M * EARTH_RADIUS_M)

    positions_oblate_basis: np.ndarray | None = None
    positions_oblate_norm2: np.ndarray | None = None
    if config.use_oblate_earth_shadow and n_pts > 0:
        kz2 = EARTH_OBLATE_Z_SCALE * EARTH_OBLATE_Z_SCALE
        pos_d2 = np.column_stack((positions[:, 0], positions[:, 1], kz2 * positions[:, 2]))
        positions_oblate_basis = _pack_ecef_basis(pos_d2, interp_l, cos_dg, sin_dg)
        positions_oblate_norm2 = timeline.get("positions_oblate_norm2")
        if positions_oblate_norm2 is None:
            positions_oblate_norm2 = (
                positions[:, 0] ** 2 + positions[:, 1] ** 2 + kz2 * (positions[:, 2] ** 2)
            )

    cum_dt = timeline.get("cum_dt_min")
    if cum_dt is None:
        dt_min = np.diff(elapsed_min) if n_pts > 1 else np.empty((0,), dtype=np.float64)
        cum_dt = np.concatenate(([0.0], np.cumsum(dt_min))) if n_pts > 0 else np.empty((0,), dtype=np.float64)

    enabled_table_types, uses_legacy_checks = _candidate_constraint_plan(config)
    needs_burn_sun_angle = (
        force_burn_sun_angle
        or CONSTRAINT_TYPE_THETA_S in enabled_table_types
        or (uses_legacy_checks and config.require_burn_sun_angle)
    )
    needs_tracking_coverage = uses_legacy_checks and (config.require_tracking_arc or config.require_remote_tracking)
    needs_ground_coverage = (
        CONSTRAINT_TYPE_GROUND_VISIBLE in enabled_table_types
        or CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE in enabled_table_types
        or needs_tracking_coverage
    )
    needs_relay_coverage = (
        CONSTRAINT_TYPE_RELAY_VISIBLE in enabled_table_types
        or CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE in enabled_table_types
        or needs_tracking_coverage
    )

    cos_ground_theta_st = _cos_upper_threshold(config.ground_station_max_theta_st_deg)
    cos_relay_theta_st = _cos_upper_threshold(config.relay_max_theta_st_deg)

    ground_station_bases: list[tuple[np.ndarray, np.ndarray]] = []
    if needs_ground_coverage:
        ground_elev: np.ndarray = timeline["ground_elevation_deg"]
        ground_los: np.ndarray = timeline["ground_los_unit"]
        for col in range(ground_elev.shape[1]):
            valid_idx = np.flatnonzero(ground_elev[:, col] >= config.ground_station_min_elevation_deg)
            if valid_idx.size > 0:
                basis = _pack_ecef_basis(-ground_los[valid_idx, col, :], interp_l, cos_dg, sin_dg, valid_idx)
                ground_station_bases.append((valid_idx, basis))

    relay_satellite_bases: list[tuple[np.ndarray, np.ndarray]] = []
    if needs_relay_coverage:
        relay_alpha: np.ndarray = timeline["relay_alpha_deg"]
        relay_beta: np.ndarray = timeline["relay_beta_deg"]
        relay_los: np.ndarray = timeline["relay_los_unit"]
        relay_occluded: np.ndarray | None = timeline.get("relay_occluded")
        for col in range(relay_alpha.shape[1]):
            cond = (np.abs(relay_alpha[:, col]) <= config.relay_alpha_abs_max_deg) & (
                np.abs(relay_beta[:, col]) <= config.relay_beta_abs_max_deg
            )
            if relay_occluded is not None and relay_occluded.shape == relay_alpha.shape:
                cond = cond & (~relay_occluded[:, col])
            valid_idx = np.flatnonzero(cond)
            if valid_idx.size > 0:
                basis = _pack_ecef_basis(-relay_los[valid_idx, col, :], interp_l, cos_dg, sin_dg, valid_idx)
                relay_satellite_bases.append((valid_idx, basis))

    constraint_time_parameters = _constraint_time_parameters(maneuvers)
    first_orbit_interval = _prepared_interval(elapsed_min, 0.0, config.first_orbit_end_min)
    inclinations_arr: np.ndarray = timeline["inclinations"]

    no_shadow_row_spans: list[tuple[float, float]] = []
    raw_table_rows: list[tuple[bool, str, str, str, float, float, np.ndarray, np.ndarray, float | None]] = []
    for index, row in enumerate(config.constraint_rows):
        enabled = bool(row.get("enabled", True))
        name = str(row.get("name", f"constraint_{index + 1}")) or f"constraint_{index + 1}"
        label = _constraint_row_chart_label(row, name)
        ctype = str(row.get("condition_type", "")).strip()
        row_threshold = _optional_float(row.get("threshold"))
        if not enabled:
            raw_table_rows.append(
                (False, name, label, ctype, 0.0, 0.0, np.empty((0,), dtype=np.int64), np.empty((0,), dtype=np.float64), row_threshold)
            )
            continue
        try:
            start_min = _resolve_constraint_time_value(row.get("start_min", 0.0), constraint_time_parameters)
            end_min = _resolve_constraint_time_value(row.get("end_min", start_min), constraint_time_parameters)
        except ValueError as exc:
            raise ValueError(f"Invalid time expression in constraint {name!r}: {exc}") from exc
        if end_min < start_min:
            start_min, end_min = end_min, start_min
        if ctype == CONSTRAINT_TYPE_NO_SHADOW:
            no_shadow_row_spans.append((start_min, end_min))
        if ctype in _SUPPORTED_TABLE_CONSTRAINT_TYPES:
            iv = _prepared_interval(elapsed_min, start_min, end_min)
            raw_table_rows.append((True, name, label, ctype, start_min, end_min, iv.indices, iv.dt_slice, row_threshold))

    if no_shadow_row_spans:
        no_shadow_row_spans.sort()
        merged_spans: list[tuple[float, float]] = []
        for s_m, e_m in no_shadow_row_spans:
            if not merged_spans or s_m > merged_spans[-1][1]:
                merged_spans.append((s_m, e_m))
            else:
                merged_spans[-1] = (merged_spans[-1][0], max(merged_spans[-1][1], e_m))
        no_shadow_metric_intervals = [_prepared_interval(elapsed_min, s_m, e_m) for s_m, e_m in merged_spans]
    else:
        no_shadow_metric_intervals = [_prepared_interval(elapsed_min, config.no_shadow_start_min, config.no_shadow_end_min)]

    sep_indices = np.flatnonzero(elapsed_min >= 0.0)
    sep_times = elapsed_min[sep_indices]

    theta_s_index_chunks: list[np.ndarray] = []
    raw_burn_indices: list[tuple[int, np.ndarray]] = []
    if needs_burn_sun_angle:
        for mv in maneuvers:
            mv_idx = np.flatnonzero((elapsed_min >= mv.start_min) & (elapsed_min <= mv.end_min))
            raw_burn_indices.append((mv.maneuver_index, mv_idx))
            if mv_idx.size > 0:
                theta_s_index_chunks.append(mv_idx)
        for enabled, _name, _label, ctype, _s, _e, row_idx, _dt, _row_th in raw_table_rows:
            if enabled and ctype == CONSTRAINT_TYPE_THETA_S and row_idx.size > 0:
                theta_s_index_chunks.append(row_idx)

    if theta_s_index_chunks:
        theta_s_union_indices = np.unique(np.concatenate(theta_s_index_chunks))
    else:
        theta_s_union_indices = np.empty((0,), dtype=np.int64)

    burn_theta_s_entries: list[tuple[int, np.ndarray]] = []
    for mv_num, mv_idx in raw_burn_indices:
        local_idx = np.searchsorted(theta_s_union_indices, mv_idx) if mv_idx.size > 0 else np.empty((0,), dtype=np.int64)
        burn_theta_s_entries.append((mv_num, local_idx))

    table_rows: list[_PreparedConstraintRow] = []
    for enabled, name, label, ctype, s_m, e_m, row_idx, dt_slice, row_th in raw_table_rows:
        local_idx = None
        if enabled and ctype == CONSTRAINT_TYPE_THETA_S and row_idx.size > 0 and theta_s_union_indices.size > 0:
            local_idx = np.searchsorted(theta_s_union_indices, row_idx)
        row_inc_max: float | None = None
        if enabled and ctype == CONSTRAINT_TYPE_INCLINATION and row_idx.size > 0 and inclinations_arr.size > 0:
            inc_sub = inclinations_arr[row_idx]
            row_inc_max = float(np.nanmax(inc_sub)) if not np.all(np.isnan(inc_sub)) else 0.0
        table_rows.append(
            _PreparedConstraintRow(
                enabled=enabled,
                name=name,
                label=label,
                condition_type=ctype,
                start_min=s_m,
                end_min=e_m,
                indices=row_idx,
                dt_slice=dt_slice,
                theta_s_local_indices=local_idx,
                threshold=row_th,
                inclination_max_deg=row_inc_max,
            )
        )

    reference_plus_z: np.ndarray | None = timeline.get("thrust_plus_z_ecef")
    reference_mask: np.ndarray | None = timeline.get("thrust_attitude_mask")
    use_ecef_attitude = bool(
        reference_plus_z is not None and reference_mask is not None and bool(reference_mask.any())
    )
    sign_axis = 1.0 if config.burn_sun_axis == BURN_SUN_AXIS_PLUS_Z else -1.0
    theta_s_default_cos = -1.0 * sign_axis
    if theta_s_union_indices.size > 0:
        if use_ecef_attitude:
            assert reference_plus_z is not None and reference_mask is not None
            active_flags = reference_mask[theta_s_union_indices]
            theta_s_active_local = np.flatnonzero(active_flags)
            active_global = theta_s_union_indices[theta_s_active_local]
            if active_global.size > 0:
                vecs = _normalize(reference_plus_z[active_global]) * sign_axis
                theta_s_active_basis = _pack_ecef_basis(vecs, interp_l, cos_dg, sin_dg, active_global)
            else:
                theta_s_active_basis = np.empty((0, 3 * interp_l.shape[1]), dtype=np.float64)
        else:
            att_mask: np.ndarray | None = timeline.get("attitude_active_mask")
            att_eci: np.ndarray | None = timeline.get("attitude_thrust_eci")
            if att_mask is not None and att_eci is not None and bool(att_mask.any()):
                active_flags = att_mask[theta_s_union_indices]
                theta_s_active_local = np.flatnonzero(active_flags)
                active_global = theta_s_union_indices[theta_s_active_local]
                if active_global.size > 0:
                    vecs = _normalize(att_eci[active_global]) * sign_axis
                    theta_s_active_basis = _pack_eci_basis(vecs, interp_l, active_global)
                else:
                    theta_s_active_basis = np.empty((0, 3 * interp_l.shape[1]), dtype=np.float64)
            else:
                theta_s_active_local = np.empty((0,), dtype=np.int64)
                theta_s_active_basis = np.empty((0, 3 * interp_l.shape[1]), dtype=np.float64)
    else:
        theta_s_active_local = np.empty((0,), dtype=np.int64)
        theta_s_active_basis = np.empty((0, 3 * interp_l.shape[1]), dtype=np.float64)

    remote_track_indices: list[np.ndarray] = []
    if uses_legacy_checks and config.require_remote_tracking:
        for mv in maneuvers:
            r_idx = np.flatnonzero(
                (elapsed_min >= mv.start_min - config.remote_track_pre_min)
                & (elapsed_min <= mv.end_min + config.remote_track_post_min)
            )
            if r_idx.size > 0:
                remote_track_indices.append(r_idx)

    inclination_deg = float(np.nanmax(inclinations_arr)) if inclinations_arr.size else 0.0

    if table_rows:
        check_meta = [(r.enabled, r.name, r.label) for r in table_rows]
    else:
        check_meta = [
            (config.require_first_orbit_shadow, "first_orbit_shadow", "第一圈地影"),
            (config.require_no_shadow_period, "no_shadow_period", "无地影时段"),
            (config.require_tracking_arc, "tracking_arc", "测控连续弧段"),
            (config.require_remote_tracking, "remote_tracking", "远距离测控"),
            (config.require_separation_shadow, "separation_shadow", "分离地影"),
            (config.require_burn_sun_angle, "burn_sun_angle", "点火太阳角"),
            (config.require_inclination_limit, "inclination", "倾角限制"),
        ]

    return PreparedScanPlan(
        timeline=timeline,
        maneuvers=maneuvers,
        config=config,
        n_points=n_pts,
        d_nodes=d_nodes,
        interp_l=interp_l,
        positions_basis=positions_basis,
        positions_norm2=positions_norm2,
        positions_norm2_minus_r2=positions_norm2_minus_r2,
        positions_oblate_basis=positions_oblate_basis,
        positions_oblate_norm2=positions_oblate_norm2,
        cum_dt=cum_dt,
        first_orbit_interval=first_orbit_interval,
        no_shadow_metric_intervals=no_shadow_metric_intervals,
        sep_indices=sep_indices,
        sep_times=sep_times,
        needs_burn_sun_angle=needs_burn_sun_angle,
        needs_ground_coverage=needs_ground_coverage,
        needs_relay_coverage=needs_relay_coverage,
        uses_legacy_checks=uses_legacy_checks,
        cos_ground_theta_st=cos_ground_theta_st,
        cos_relay_theta_st=cos_relay_theta_st,
        ground_station_bases=ground_station_bases,
        relay_satellite_bases=relay_satellite_bases,
        theta_s_use_ecef=use_ecef_attitude,
        theta_s_union_indices=theta_s_union_indices,
        theta_s_active_local=theta_s_active_local,
        theta_s_active_basis=theta_s_active_basis,
        theta_s_default_cos=theta_s_default_cos,
        burn_theta_s_entries=burn_theta_s_entries,
        remote_track_indices=remote_track_indices,
        inclination_deg=inclination_deg,
        table_rows=table_rows,
        check_meta=check_meta,
    )


def _longest_true_duration_from_intervals(iv: np.ndarray, cum_dt: np.ndarray) -> float:
    n_iv = int(iv.size)
    if n_iv == 0 or not bool(iv.any()):
        return 0.0
    changes = np.flatnonzero(iv[1:] != iv[:-1]) + 1
    first_true = bool(iv[0])
    last_true = bool(iv[-1])
    if first_true:
        starts = np.concatenate(([0], changes[1::2]))
        ends = np.concatenate((changes[0::2], [n_iv])) if last_true else changes[0::2]
    else:
        starts = changes[0::2]
        ends = np.concatenate((changes[1::2], [n_iv])) if last_true else changes[1::2]
    return float(np.max(cum_dt[ends] - cum_dt[starts]))


def _longest_true_duration_batch(flags_2d: np.ndarray, cum_dt: np.ndarray) -> np.ndarray:
    batch_size = flags_2d.shape[1]
    out = np.zeros(batch_size, dtype=np.float64)
    if flags_2d.shape[0] <= 1:
        return out
    intervals_2d = flags_2d[:-1] & flags_2d[1:]
    has_any = np.any(intervals_2d, axis=0)
    for b in np.flatnonzero(has_any):
        out[b] = _longest_true_duration_from_intervals(intervals_2d[:, b], cum_dt)
    return out


def _batch_interval_duration(shadow_2d: np.ndarray, iv: _PreparedInterval) -> np.ndarray:
    batch_size = shadow_2d.shape[1]
    if iv.indices.size <= 1:
        return np.zeros(batch_size, dtype=np.float64)
    sh_sub = shadow_2d[iv.indices]
    seg_active = sh_sub[:-1] | sh_sub[1:]
    return iv.dt_slice @ seg_active.astype(np.float64)


def evaluate_epochs_batch(
    t0_epochs: list[datetime],
    *,
    plan: PreparedScanPlan,
    include_burn_thetas: bool = False,
) -> list[tuple[bool, dict[str, Any], str]]:
    """Evaluate a batch of candidate t0 UTC epochs using the precompiled scan plan."""
    batch_size = len(t0_epochs)
    if batch_size == 0:
        return []

    jd0_array = np.asarray([_julian_date(ep) for ep in t0_epochs], dtype=np.float64)
    c_ecef, c_eci = _batch_sun_coeffs(jd0_array, plan.d_nodes)
    n_pts = plan.n_points
    config = plan.config
    elapsed_min: np.ndarray = plan.timeline["elapsed_min"]

    # 1. Shadow flags (and signed margin when zero-crossing interpolation is enabled)
    proj = plan.positions_basis @ c_ecef
    need_margin = bool(config.interpolate_shadow_boundaries)
    signed_margin_2d: np.ndarray | None = None

    if config.use_oblate_earth_shadow and plan.positions_oblate_basis is not None and plan.positions_oblate_norm2 is not None:
        kz2 = EARTH_OBLATE_Z_SCALE * EARTH_OBLATE_Z_SCALE
        sun_z = plan.interp_l @ c_ecef[2::3, :]
        s_scale2 = 1.0 + (kz2 - 1.0) * (sun_z * sun_z)
        q_unnorm = plan.positions_oblate_basis @ c_ecef
        night_mask = q_unnorm < 0.0
        perp2 = np.maximum(0.0, plan.positions_oblate_norm2[:, np.newaxis] - (q_unnorm * q_unnorm) / s_scale2)
        r_eff = _effective_shadow_radius(np.maximum(-proj, 0.0), config.shadow_model)
        if need_margin:
            raw_margin = np.sqrt(perp2) - r_eff
            shadow = night_mask & (raw_margin <= 0.0)
            signed_margin_2d = np.where(night_mask, raw_margin, np.maximum(np.abs(raw_margin), 1.0))
        else:
            shadow = night_mask & (perp2 <= r_eff * r_eff)
    elif config.shadow_model == SHADOW_MODEL_CYLINDRICAL and not need_margin:
        shadow = (proj < 0.0) & (plan.positions_norm2_minus_r2[:, np.newaxis] <= proj * proj)
    else:
        night_mask = proj < 0.0
        perp2 = np.maximum(0.0, plan.positions_norm2[:, np.newaxis] - proj * proj)
        r_eff = _effective_shadow_radius(np.maximum(-proj, 0.0), config.shadow_model)
        if need_margin:
            raw_margin = np.sqrt(perp2) - r_eff
            shadow = night_mask & (raw_margin <= 0.0)
            signed_margin_2d = np.where(night_mask, raw_margin, np.maximum(np.abs(raw_margin), 1.0))
        else:
            shadow = night_mask & (perp2 <= r_eff * r_eff)

    interp_spans_per_candidate: list[list[tuple[float, float]]] | None = None
    if need_margin and signed_margin_2d is not None:
        interp_spans_per_candidate = [
            _interpolated_shadow_spans(elapsed_min, shadow[:, b], signed_margin_2d[:, b])
            for b in range(batch_size)
        ]
        first_orbit_shadow = np.asarray(
            [_spans_overlap_duration(spans, 0.0, config.first_orbit_end_min) for spans in interp_spans_per_candidate],
            dtype=np.float64,
        )
        longest_shadow = np.asarray(
            [max((b - a for a, b in spans), default=0.0) for spans in interp_spans_per_candidate],
            dtype=np.float64,
        )
        no_shadow_period_shadow = np.asarray(
            [
                sum(_spans_overlap_duration(spans, iv.start_min, iv.end_min) for iv in plan.no_shadow_metric_intervals)
                for spans in interp_spans_per_candidate
            ],
            dtype=np.float64,
        )
        sep_shadow = np.asarray(
            [_spans_leading_duration(spans, 0.0) for spans in interp_spans_per_candidate],
            dtype=np.float64,
        )
    else:
        first_orbit_shadow = _batch_interval_duration(shadow, plan.first_orbit_interval)
        longest_shadow = _longest_true_duration_batch(shadow, plan.cum_dt)
        no_shadow_period_shadow = np.zeros(batch_size, dtype=np.float64)
        for iv in plan.no_shadow_metric_intervals:
            no_shadow_period_shadow += _batch_interval_duration(shadow, iv)
        sep_shadow = np.zeros(batch_size, dtype=np.float64)
        if plan.sep_indices.size > 0:
            sh_sep_0 = shadow[plan.sep_indices[0]]
            for b in np.flatnonzero(sh_sep_0):
                vals = shadow[plan.sep_indices, b]
                false_idx = np.flatnonzero(~vals)
                end_i = int(false_idx[0]) if false_idx.size else plan.sep_times.size - 1
                sep_shadow[b] = float(plan.sep_times[end_i] - plan.sep_times[0])

    # 2. Ground & relay visibility coverage (cosine threshold, zero arccos)
    ground_covered = np.zeros((n_pts, batch_size), dtype=bool)
    if plan.needs_ground_coverage:
        cos_g = plan.cos_ground_theta_st
        for valid_idx, basis in plan.ground_station_bases:
            if cos_g <= -1.0:
                ground_covered[valid_idx] = True
            else:
                ground_covered[valid_idx] |= (basis @ c_ecef) >= cos_g

    relay_covered = np.zeros((n_pts, batch_size), dtype=bool)
    if plan.needs_relay_coverage:
        cos_r = plan.cos_relay_theta_st
        for valid_idx, basis in plan.relay_satellite_bases:
            if cos_r <= -1.0:
                relay_covered[valid_idx] = True
            else:
                relay_covered[valid_idx] |= (basis @ c_ecef) >= cos_r

    covered = ground_covered | relay_covered
    if plan.needs_ground_coverage or plan.needs_relay_coverage:
        max_tracking_gap = _longest_true_duration_batch(~covered, plan.cum_dt)
    else:
        max_tracking_gap = np.zeros(batch_size, dtype=np.float64)

    # 3. Burn sun angle theta_s strictly on union of burn & theta_s constraint indices
    min_burn_sun_margin = np.full(batch_size, float("inf"), dtype=np.float64)
    theta_s_union_deg: np.ndarray | None = None
    per_burn_max_theta: list[tuple[int, np.ndarray]] = []
    if plan.needs_burn_sun_angle and plan.theta_s_union_indices.size > 0:
        cos_s = np.full(
            (plan.theta_s_union_indices.size, batch_size),
            plan.theta_s_default_cos,
            dtype=np.float64,
        )
        if plan.theta_s_active_local.size > 0:
            c_mat = c_ecef if plan.theta_s_use_ecef else c_eci
            cos_s[plan.theta_s_active_local] = plan.theta_s_active_basis @ c_mat
        theta_s_union_deg = np.degrees(np.arccos(np.clip(cos_s, -1.0, 1.0)))

        burn_margins: list[np.ndarray] = []
        for mv_num, local_idx in plan.burn_theta_s_entries:
            if local_idx.size > 0:
                max_th = np.nanmax(theta_s_union_deg[local_idx], axis=0)
                burn_margins.append(config.burn_sun_angle_max_deg - max_th)
                if include_burn_thetas:
                    per_burn_max_theta.append((mv_num, max_th))
            elif include_burn_thetas:
                per_burn_max_theta.append((mv_num, np.zeros(batch_size, dtype=np.float64)))
        if burn_margins:
            min_burn_sun_margin = np.min(np.vstack(burn_margins), axis=0)

    # 4. Evaluate constraints across batch
    n_checks = len(plan.check_meta)
    checks_passed = np.ones((n_checks, batch_size), dtype=bool)
    if plan.table_rows:
        for ci, row in enumerate(plan.table_rows):
            if not row.enabled:
                continue
            ctype = row.condition_type
            if ctype == CONSTRAINT_TYPE_NO_SHADOW:
                if interp_spans_per_candidate is not None:
                    checks_passed[ci] = np.asarray(
                        [
                            _spans_overlap_duration(spans, row.start_min, row.end_min) <= 1e-9
                            for spans in interp_spans_per_candidate
                        ],
                        dtype=bool,
                    )
                elif row.indices.size > 1:
                    dur = row.dt_slice @ (shadow[row.indices][:-1] | shadow[row.indices][1:]).astype(np.float64)
                    checks_passed[ci] = dur <= 1e-9
            elif row.indices.size == 0:
                continue
            elif ctype == CONSTRAINT_TYPE_THETA_S:
                if theta_s_union_deg is not None and row.theta_s_local_indices is not None and row.theta_s_local_indices.size > 0:
                    th_limit = row.threshold if row.threshold is not None else config.burn_sun_angle_max_deg
                    checks_passed[ci] = np.nanmax(theta_s_union_deg[row.theta_s_local_indices], axis=0) <= th_limit
            elif ctype == CONSTRAINT_TYPE_INCLINATION:
                inc_limit = row.threshold if row.threshold is not None else config.inclination_max_deg
                inc_measured = row.inclination_max_deg if row.inclination_max_deg is not None else plan.inclination_deg
                checks_passed[ci] = inc_measured <= inc_limit
            elif ctype == CONSTRAINT_TYPE_GROUND_VISIBLE:
                checks_passed[ci] = np.all(ground_covered[row.indices], axis=0)
            elif ctype == CONSTRAINT_TYPE_RELAY_VISIBLE:
                checks_passed[ci] = np.all(relay_covered[row.indices], axis=0)
            elif ctype == CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE:
                checks_passed[ci] = np.all(covered[row.indices], axis=0)
    else:
        checks_passed[0] = first_orbit_shadow <= config.first_orbit_max_shadow_min
        checks_passed[1] = no_shadow_period_shadow <= 1e-9
        if config.require_tracking_arc:
            longest_cov = _longest_true_duration_batch(covered, plan.cum_dt)
            checks_passed[2] = (longest_cov + 1e-9) >= config.tracking_min_duration_min
        if config.require_remote_tracking and plan.remote_track_indices:
            rem_ok = np.ones(batch_size, dtype=bool)
            for r_idx in plan.remote_track_indices:
                rem_ok &= np.all(covered[r_idx], axis=0)
            checks_passed[3] = rem_ok
        checks_passed[4] = sep_shadow <= config.separation_shadow_max_min
        checks_passed[5] = min_burn_sun_margin >= 0.0
        checks_passed[6] = plan.inclination_deg <= config.inclination_max_deg

    # 5. Materialize per-candidate results
    results: list[tuple[bool, dict[str, Any], str]] = []
    check_meta = plan.check_meta
    inc_val = plan.inclination_deg
    for b in range(batch_size):
        cr_list: list[dict[str, Any]] = []
        failed_names: list[str] = []
        for ci, (en, cname, clabel) in enumerate(check_meta):
            p_flag = bool(checks_passed[ci, b])
            cr_list.append({"name": clabel, "passed": p_flag, "enabled": en})
            if en and not p_flag:
                failed_names.append(cname)
        all_ok = len(failed_names) == 0
        first_fail = failed_names[0] if failed_names else ""
        metrics: dict[str, Any] = {
            "first_orbit_shadow_min": float(first_orbit_shadow[b]),
            "no_shadow_period_shadow_min": float(no_shadow_period_shadow[b]),
            "separation_shadow_min": float(sep_shadow[b]),
            "min_burn_sun_margin_deg": float(min_burn_sun_margin[b]),
            "max_tracking_gap_min": float(max_tracking_gap[b]),
            "inclination_deg": inc_val,
            "longest_shadow_min": float(longest_shadow[b]),
            "failed_constraints": failed_names,
            "constraint_results": cr_list,
        }
        if include_burn_thetas:
            metrics["burn_max_theta"] = {
                f"T{mv_num}": round(float(arr[b]), 2) for mv_num, arr in per_burn_max_theta
            }
        results.append((all_ok, metrics, first_fail))
    return results


# ---------------------------------------------------------------------------
# Scalar Reference Evaluator & Duration Helpers
# ---------------------------------------------------------------------------


def _time_mask(elapsed_min: np.ndarray, start_min: float, end_min: float) -> np.ndarray:
    return (elapsed_min >= start_min) & (elapsed_min <= end_min)


def _flag_duration(times: np.ndarray, flags: np.ndarray) -> float:
    if times.size <= 1:
        return 0.0
    values = np.asarray(flags, dtype=bool)
    intervals = values[:-1] | values[1:]
    if not bool(intervals.any()):
        return 0.0
    return float(np.sum(np.diff(times)[intervals]))


def _duration_where(elapsed_min: np.ndarray, flags: np.ndarray, start_min: float, end_min: float) -> float:
    mask = (elapsed_min >= start_min) & (elapsed_min <= end_min)
    return _flag_duration(elapsed_min[mask], flags[mask])


def _leading_duration_where(elapsed_min: np.ndarray, flags: np.ndarray, start_min: float) -> float:
    mask = elapsed_min >= start_min
    times = elapsed_min[mask]
    values = flags[mask]
    if times.size == 0 or not bool(values[0]):
        return 0.0
    false_indices = np.flatnonzero(~values)
    end_index = int(false_indices[0]) if false_indices.size else times.size - 1
    return float(times[end_index] - times[0])


def _longest_true_duration(times: np.ndarray, flags: np.ndarray) -> float:
    if times.size <= 1:
        return 0.0
    values = np.asarray(flags, dtype=bool)
    intervals = values[:-1] & values[1:]
    if not bool(intervals.any()):
        return 0.0
    cumulative = np.concatenate(([0.0], np.cumsum(np.diff(times))))
    return _longest_true_duration_from_intervals(intervals, cumulative)


def _has_contiguous_coverage(times: np.ndarray, covered: np.ndarray, required_min: float) -> bool:
    return _longest_true_duration(times, covered) + 1e-9 >= required_min


def _max_gap_without_coverage(times: np.ndarray, covered: np.ndarray) -> float:
    return _longest_true_duration(times, ~covered)


def _remote_tracking_ok(
    elapsed_min: np.ndarray,
    covered: np.ndarray,
    maneuvers: list[ManeuverInterval],
    config: LaunchWindowConfig,
) -> bool:
    if not maneuvers:
        return True
    for maneuver in maneuvers:
        mask = (elapsed_min >= maneuver.start_min - config.remote_track_pre_min) & (
            elapsed_min <= maneuver.end_min + config.remote_track_post_min
        )
        if mask.any() and not bool(np.all(covered[mask])):
            return False
    return True


def _min_burn_sun_margin(
    elapsed_min: np.ndarray,
    panel_sun_angles_deg: np.ndarray,
    maneuvers: list[ManeuverInterval],
    max_angle_deg: float,
) -> float:
    margins: list[float] = []
    for maneuver in maneuvers:
        mask = (elapsed_min >= maneuver.start_min) & (elapsed_min <= maneuver.end_min)
        if mask.any():
            margins.append(float(max_angle_deg - np.nanmax(panel_sun_angles_deg[mask])))
    if not margins:
        return float("inf")
    return min(margins)


def _no_shadow_rows_shadow_duration(
    rows: list[dict[str, Any]],
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    *,
    constraint_time_parameters: dict[str, float],
    interpolated_spans: list[tuple[float, float]] | None = None,
) -> float | None:
    intervals: list[tuple[float, float]] = []
    for row in rows:
        if not bool(row.get("enabled", True)):
            continue
        if str(row.get("condition_type", "")).strip() != CONSTRAINT_TYPE_NO_SHADOW:
            continue
        name = str(row.get("name", "no_shadow")) or "no_shadow"
        try:
            start_min = _resolve_constraint_time_value(row.get("start_min", 0.0), constraint_time_parameters)
            end_min = _resolve_constraint_time_value(row.get("end_min", start_min), constraint_time_parameters)
        except ValueError as exc:
            raise ValueError(f"Invalid time expression in constraint {name!r}: {exc}") from exc
        if end_min < start_min:
            start_min, end_min = end_min, start_min
        intervals.append((start_min, end_min))
    if not intervals:
        return None

    intervals.sort()
    merged: list[tuple[float, float]] = []
    for start_min, end_min in intervals:
        if not merged or start_min > merged[-1][1]:
            merged.append((start_min, end_min))
            continue
        merged[-1] = (merged[-1][0], max(merged[-1][1], end_min))
    if interpolated_spans is not None:
        return sum(_spans_overlap_duration(interpolated_spans, s_m, e_m) for s_m, e_m in merged)
    return sum(_duration_where(elapsed_min, shadow, start_min, end_min) for start_min, end_min in merged)


def _constraint_check(enabled: bool, passed: bool, name: str, label: str | None = None) -> dict[str, Any]:
    return {
        "enabled": bool(enabled),
        "passed": bool(passed),
        "name": str(name),
        "label": str(label or name),
    }


def _evaluate_constraint_entry(
    row: dict[str, Any],
    *,
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    panel_sun_angles_deg: np.ndarray,
    ground_covered: np.ndarray,
    relay_covered: np.ndarray,
    covered: np.ndarray,
    inclination_deg: float,
    start_min: float,
    end_min: float,
    burn_sun_angle_max_deg: float,
    inclinations: np.ndarray | None = None,
    inclination_max_deg: float = 6.0,
    interpolated_spans: list[tuple[float, float]] | None = None,
) -> tuple[bool, bool]:
    condition_type = str(row.get("condition_type", "")).strip()
    row_threshold = _optional_float(row.get("threshold"))
    mask = _time_mask(elapsed_min, start_min, end_min)
    if condition_type == CONSTRAINT_TYPE_NO_SHADOW:
        if interpolated_spans is not None:
            return _spans_overlap_duration(interpolated_spans, start_min, end_min) <= 1e-9, True
        return _duration_where(elapsed_min, shadow, start_min, end_min) <= 1e-9, True
    if not mask.any():
        return True, True
    if condition_type == CONSTRAINT_TYPE_THETA_S:
        th_limit = row_threshold if row_threshold is not None else burn_sun_angle_max_deg
        return float(np.nanmax(panel_sun_angles_deg[mask])) <= th_limit, True
    if condition_type == CONSTRAINT_TYPE_INCLINATION:
        inc_limit = row_threshold if row_threshold is not None else inclination_max_deg
        if inclinations is not None and inclinations.size == elapsed_min.size:
            inc_sub = inclinations[mask]
            measured_inc = float(np.nanmax(inc_sub)) if not np.all(np.isnan(inc_sub)) else 0.0
        else:
            measured_inc = inclination_deg
        return measured_inc <= inc_limit, True
    if condition_type == CONSTRAINT_TYPE_GROUND_VISIBLE:
        return bool(np.all(ground_covered[mask])), True
    if condition_type == CONSTRAINT_TYPE_RELAY_VISIBLE:
        return bool(np.all(relay_covered[mask])), True
    if condition_type == CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE:
        return bool(np.all(covered[mask])), True
    return True, False


def _constraint_checks_from_rows(
    rows: list[dict[str, Any]],
    *,
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    panel_sun_angles_deg: np.ndarray,
    ground_covered: np.ndarray,
    relay_covered: np.ndarray,
    covered: np.ndarray,
    inclination_deg: float,
    burn_sun_angle_max_deg: float,
    constraint_time_parameters: dict[str, float],
    inclinations: np.ndarray | None = None,
    inclination_max_deg: float = 6.0,
    interpolated_spans: list[tuple[float, float]] | None = None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        enabled = bool(row.get("enabled", True))
        name = str(row.get("name", f"constraint_{index + 1}")) or f"constraint_{index + 1}"
        label = _constraint_row_chart_label(row, name)
        if not enabled:
            checks.append(_constraint_check(False, True, name, label))
            continue
        try:
            start_min = _resolve_constraint_time_value(row.get("start_min", 0.0), constraint_time_parameters)
            end_min = _resolve_constraint_time_value(row.get("end_min", start_min), constraint_time_parameters)
        except ValueError as exc:
            raise ValueError(f"Invalid time expression in constraint {name!r}: {exc}") from exc
        if end_min < start_min:
            start_min, end_min = end_min, start_min
        passed, supported = _evaluate_constraint_entry(
            row,
            elapsed_min=elapsed_min,
            shadow=shadow,
            panel_sun_angles_deg=panel_sun_angles_deg,
            ground_covered=ground_covered,
            relay_covered=relay_covered,
            covered=covered,
            inclination_deg=inclination_deg,
            inclinations=inclinations,
            inclination_max_deg=inclination_max_deg,
            start_min=start_min,
            end_min=end_min,
            burn_sun_angle_max_deg=burn_sun_angle_max_deg,
            interpolated_spans=interpolated_spans,
        )
        if supported:
            checks.append(_constraint_check(True, passed, name, label))
    return checks


def _evaluate_candidate(
    t0_utc: datetime,
    *,
    timeline: dict[str, Any],
    maneuvers: list[ManeuverInterval],
    config: LaunchWindowConfig,
) -> tuple[bool, dict[str, Any], str]:
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    inclinations: np.ndarray = timeline["inclinations"]

    sun_vectors = _sun_unit_ecef_for_elapsed(t0_utc, elapsed_min)
    shadow, shadow_margin_m = _shadow_flags_and_margin(
        t0_utc,
        timeline,
        sun_vectors=sun_vectors,
        shadow_model=config.shadow_model,
        use_oblate_earth_shadow=config.use_oblate_earth_shadow,
    )
    interpolated_spans: list[tuple[float, float]] | None = None
    if config.interpolate_shadow_boundaries:
        signed_margin = np.where(shadow | (shadow_margin_m > 0.0), shadow_margin_m, np.maximum(np.abs(shadow_margin_m), 1.0))
        interpolated_spans = _interpolated_shadow_spans(elapsed_min, shadow, signed_margin)

    enabled_table_types, uses_legacy_checks = _candidate_constraint_plan(config)
    needs_burn_sun_angle = CONSTRAINT_TYPE_THETA_S in enabled_table_types or (
        uses_legacy_checks and config.require_burn_sun_angle
    )
    needs_tracking_coverage = uses_legacy_checks and (config.require_tracking_arc or config.require_remote_tracking)
    needs_ground_coverage = (
        CONSTRAINT_TYPE_GROUND_VISIBLE in enabled_table_types
        or CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE in enabled_table_types
        or needs_tracking_coverage
    )
    needs_relay_coverage = (
        CONSTRAINT_TYPE_RELAY_VISIBLE in enabled_table_types
        or CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE in enabled_table_types
        or needs_tracking_coverage
    )

    theta_s_deg = np.full(elapsed_min.shape, np.nan, dtype=np.float64)
    if needs_burn_sun_angle:
        body_plus_z_ecef = _body_plus_z_ecef_for_attitude(t0_utc, timeline, maneuvers, sun_vectors)
        theta_s_deg = _theta_s_deg_from_body_plus_z(body_plus_z_ecef, sun_vectors, config.burn_sun_axis)

    theta_st_reference_ecef = -sun_vectors
    ground_elevation_deg = timeline["ground_elevation_deg"]
    ground_theta_st_deg = np.empty((len(elapsed_min), 0), dtype=np.float64)
    if needs_ground_coverage:
        ground_theta_st_deg = _theta_st_matrix_from_los(timeline["ground_los_unit"], theta_st_reference_ecef)
    relay_theta_st_deg = np.empty((len(elapsed_min), 0), dtype=np.float64)
    if needs_relay_coverage:
        relay_theta_st_deg = _theta_st_matrix_from_los(timeline["relay_los_unit"], theta_st_reference_ecef)
    relay_alpha_deg = timeline["relay_alpha_deg"]
    relay_beta_deg = timeline["relay_beta_deg"]

    ground_covered = np.zeros(len(elapsed_min), dtype=bool)
    if needs_ground_coverage:
        ground_covered = _asset_matrix_any(
            (ground_elevation_deg >= config.ground_station_min_elevation_deg)
            & (ground_theta_st_deg <= config.ground_station_max_theta_st_deg)
        )
    relay_covered = np.zeros(len(elapsed_min), dtype=bool)
    if needs_relay_coverage:
        relay_vis = (
            (np.abs(relay_alpha_deg) <= config.relay_alpha_abs_max_deg)
            & (np.abs(relay_beta_deg) <= config.relay_beta_abs_max_deg)
            & (relay_theta_st_deg <= config.relay_max_theta_st_deg)
        )
        relay_occluded: np.ndarray | None = timeline.get("relay_occluded")
        if relay_occluded is not None and relay_occluded.shape == relay_vis.shape:
            relay_vis = relay_vis & (~relay_occluded)
        relay_covered = _asset_matrix_any(relay_vis)
    covered = ground_covered | relay_covered

    constraint_time_parameters = _constraint_time_parameters(maneuvers)
    if interpolated_spans is not None:
        first_orbit_shadow_min = _spans_overlap_duration(interpolated_spans, 0.0, config.first_orbit_end_min)
        longest_shadow_min = max((b - a for a, b in interpolated_spans), default=0.0)
        no_shadow_period_shadow_min = _spans_overlap_duration(
            interpolated_spans, config.no_shadow_start_min, config.no_shadow_end_min
        )
        separation_shadow_min = _spans_leading_duration(interpolated_spans, 0.0)
    else:
        first_orbit_shadow_min = _duration_where(elapsed_min, shadow, 0.0, config.first_orbit_end_min)
        longest_shadow_min = _longest_true_duration(elapsed_min, shadow)
        no_shadow_period_shadow_min = _duration_where(
            elapsed_min, shadow, config.no_shadow_start_min, config.no_shadow_end_min
        )
        separation_shadow_min = _leading_duration_where(elapsed_min, shadow, 0.0)

    table_no_shadow_duration_min = _no_shadow_rows_shadow_duration(
        config.constraint_rows,
        elapsed_min,
        shadow,
        constraint_time_parameters=constraint_time_parameters,
        interpolated_spans=interpolated_spans,
    )
    if table_no_shadow_duration_min is not None:
        no_shadow_period_shadow_min = table_no_shadow_duration_min

    min_burn_sun_margin_deg = float("inf")
    if needs_burn_sun_angle:
        min_burn_sun_margin_deg = _min_burn_sun_margin(
            elapsed_min, theta_s_deg, maneuvers, config.burn_sun_angle_max_deg
        )
    max_tracking_gap_min = 0.0
    if needs_ground_coverage or needs_relay_coverage:
        max_tracking_gap_min = _max_gap_without_coverage(elapsed_min, covered)
    inclination_deg = float(np.nanmax(inclinations)) if inclinations.size else 0.0

    checks = _constraint_checks_from_rows(
        config.constraint_rows,
        elapsed_min=elapsed_min,
        shadow=shadow,
        panel_sun_angles_deg=theta_s_deg,
        ground_covered=ground_covered,
        relay_covered=relay_covered,
        covered=covered,
        inclination_deg=inclination_deg,
        inclinations=inclinations,
        inclination_max_deg=config.inclination_max_deg,
        burn_sun_angle_max_deg=config.burn_sun_angle_max_deg,
        constraint_time_parameters=constraint_time_parameters,
        interpolated_spans=interpolated_spans,
    )
    if not checks:
        checks = [
            _constraint_check(
                config.require_first_orbit_shadow,
                first_orbit_shadow_min <= config.first_orbit_max_shadow_min,
                "first_orbit_shadow",
                "第一圈地影",
            ),
            _constraint_check(
                config.require_no_shadow_period,
                no_shadow_period_shadow_min <= 1e-9,
                "no_shadow_period",
                "无地影时段",
            ),
            _constraint_check(
                config.require_tracking_arc,
                _has_contiguous_coverage(elapsed_min, covered, config.tracking_min_duration_min),
                "tracking_arc",
                "测控连续弧段",
            ),
            _constraint_check(
                config.require_remote_tracking,
                _remote_tracking_ok(elapsed_min, covered, maneuvers, config),
                "remote_tracking",
                "远距离测控",
            ),
            _constraint_check(
                config.require_separation_shadow,
                separation_shadow_min <= config.separation_shadow_max_min,
                "separation_shadow",
                "分离地影",
            ),
            _constraint_check(
                config.require_burn_sun_angle,
                min_burn_sun_margin_deg >= 0.0,
                "burn_sun_angle",
                "点火太阳角",
            ),
            _constraint_check(
                config.require_inclination_limit,
                inclination_deg <= config.inclination_max_deg,
                "inclination",
                "倾角限制",
            ),
        ]

    failed_names = [
        str(check["name"])
        for check in checks
        if bool(check["enabled"]) and not bool(check["passed"])
    ]
    metrics = {
        "first_orbit_shadow_min": first_orbit_shadow_min,
        "no_shadow_period_shadow_min": no_shadow_period_shadow_min,
        "separation_shadow_min": separation_shadow_min,
        "min_burn_sun_margin_deg": min_burn_sun_margin_deg,
        "max_tracking_gap_min": max_tracking_gap_min,
        "inclination_deg": inclination_deg,
        "longest_shadow_min": longest_shadow_min,
        "failed_constraints": failed_names,
        "constraint_results": [
            {
                "name": str(check["label"]),
                "passed": bool(check["passed"]),
                "enabled": bool(check["enabled"]),
            }
            for check in checks
        ],
    }

    if failed_names:
        return False, metrics, failed_names[0]
    return True, metrics, ""


# ---------------------------------------------------------------------------
# Window Merging & Boundary Bisection Refinement
# ---------------------------------------------------------------------------


def _bisect_window_boundary(
    t_left: datetime,
    t_right: datetime,
    *,
    left_is_ok: bool,
    rocket_delta: timedelta,
    plan: PreparedScanPlan,
    tol_s: float,
) -> tuple[datetime, dict[str, Any], dict[str, Any]]:
    """Binary-search exact pass/fail transition in (t_left, t_right) to within tol_s."""
    tol = max(float(tol_s), 0.5)
    lo = t_left
    hi = t_right
    ok_metrics: dict[str, Any] = {}
    fail_metrics: dict[str, Any] = {}
    for _ in range(24):
        span_s = (hi - lo).total_seconds()
        if span_s <= tol:
            break
        mid = lo + timedelta(seconds=span_s * 0.5)
        mid_ok, mid_m, mid_fail = evaluate_epochs_batch([mid + rocket_delta], plan=plan)[0]
        mid_record = {"ok": mid_ok, "failure": mid_fail, **mid_m}
        if mid_ok == left_is_ok:
            lo = mid
            if mid_ok:
                ok_metrics = mid_record
            else:
                fail_metrics = mid_record
        else:
            hi = mid
            if mid_ok:
                ok_metrics = mid_record
            else:
                fail_metrics = mid_record
    ok_epoch = lo if left_is_ok else hi
    if ok_epoch.microsecond:
        if left_is_ok:
            ok_epoch = ok_epoch.replace(microsecond=0)
        else:
            ok_epoch = ok_epoch.replace(microsecond=0) + timedelta(seconds=1)
    return ok_epoch, ok_metrics, fail_metrics


def _merge_pass_samples(
    samples: list[dict[str, Any]],
    config: LaunchWindowConfig,
    *,
    plan: PreparedScanPlan | None = None,
) -> list[LaunchWindowResult]:
    windows: list[LaunchWindowResult] = []
    step_min = max(config.sample_step_min, 0.1)
    min_dur_min = max(float(config.min_window_duration_min), 0.0)
    rocket_delta = timedelta(seconds=config.rocket_flight_time_s)
    do_refine = bool(config.refine_window_boundaries and plan is not None)
    tol_s = max(float(config.boundary_refine_tol_s), 0.5)

    parsed_launch_utc: list[datetime] = [parse_utc(str(sample["launch_utc"])) for sample in samples]

    def failure_label(sample: dict[str, Any] | None) -> str:
        if sample is None or bool(sample.get("ok")):
            return ""
        failed_list = sample.get("failed_constraints")
        if isinstance(failed_list, list) and len(failed_list) > 1:
            unique = list(dict.fromkeys(str(item) for item in failed_list if str(item)))
            if unique:
                return " / ".join(unique)
        return str(sample.get("failure") or "")

    def longest_shadow(sample: dict[str, Any] | None) -> float:
        if sample is None:
            return 0.0
        return float(sample.get("longest_shadow_min", sample.get("first_orbit_shadow_min", 0.0)))

    def append_window(
        active_indices: list[int],
        *,
        leading_index: int | None,
        trailing_index: int | None,
    ) -> None:
        active = [samples[i] for i in active_indices]
        leading_sample = samples[leading_index] if leading_index is not None else None
        trailing_sample = samples[trailing_index] if trailing_index is not None else None

        start = parsed_launch_utc[active_indices[0]]
        end = parsed_launch_utc[active_indices[-1]] + timedelta(minutes=step_min)
        start_shadow_sample: dict[str, Any] | None = active[0]
        end_shadow_sample: dict[str, Any] | None = trailing_sample if trailing_sample is not None else active[-1]
        leading_constraint = failure_label(leading_sample)
        trailing_constraint = failure_label(trailing_sample)

        if do_refine and plan is not None:
            if leading_index is not None and not bool(samples[leading_index].get("ok")):
                ref_start, ok_m, fail_m = _bisect_window_boundary(
                    parsed_launch_utc[leading_index],
                    parsed_launch_utc[active_indices[0]],
                    left_is_ok=False,
                    rocket_delta=rocket_delta,
                    plan=plan,
                    tol_s=tol_s,
                )
                start = ref_start
                if ok_m:
                    start_shadow_sample = ok_m
                if fail_m:
                    leading_constraint = failure_label(fail_m)
            if trailing_index is not None and not bool(samples[trailing_index].get("ok")):
                ref_end, ok_m, fail_m = _bisect_window_boundary(
                    parsed_launch_utc[active_indices[-1]],
                    parsed_launch_utc[trailing_index],
                    left_is_ok=True,
                    rocket_delta=rocket_delta,
                    plan=plan,
                    tol_s=tol_s,
                )
                end = ref_end
                if fail_m:
                    end_shadow_sample = fail_m
                    trailing_constraint = failure_label(fail_m)
                elif ok_m:
                    end_shadow_sample = ok_m
            else:
                end = parsed_launch_utc[active_indices[-1]]

        duration = (end - start).total_seconds() / 60.0
        if min_dur_min > 0.0 and duration + 1e-9 < min_dur_min:
            return

        windows.append(
            LaunchWindowResult(
                window_start_utc=format_utc(start),
                window_end_utc=format_utc(end),
                duration_min=duration,
                first_failure=leading_constraint,
                first_orbit_shadow_min=float(max(item["first_orbit_shadow_min"] for item in active)),
                no_shadow_period_shadow_min=float(max(item["no_shadow_period_shadow_min"] for item in active)),
                separation_shadow_min=float(max(item["separation_shadow_min"] for item in active)),
                min_burn_sun_margin_deg=float(min(item["min_burn_sun_margin_deg"] for item in active)),
                max_tracking_gap_min=float(max(item["max_tracking_gap_min"] for item in active)),
                inclination_deg=float(max(item["inclination_deg"] for item in active)),
                window_start_longest_shadow_min=longest_shadow(start_shadow_sample),
                window_end_longest_shadow_min=longest_shadow(end_shadow_sample),
                window_start_constraint=leading_constraint,
                window_end_constraint=trailing_constraint,
            )
        )

    index = 0
    while index < len(samples):
        if not samples[index]["ok"]:
            index += 1
            continue

        start_index = index
        active_indices = [index]
        index += 1
        while index < len(samples):
            previous_time = parsed_launch_utc[active_indices[-1]]
            sample_time = parsed_launch_utc[index]
            contiguous = abs((sample_time - previous_time).total_seconds() / 60.0 - step_min) < 1e-6
            if not samples[index]["ok"] or not contiguous:
                break
            active_indices.append(index)
            index += 1

        leading_idx = start_index - 1 if start_index > 0 else None
        trailing_idx = index if index < len(samples) else None
        append_window(active_indices, leading_index=leading_idx, trailing_index=trailing_idx)
    return windows


def merge_launch_window_samples(samples: list[dict[str, Any]], config: LaunchWindowConfig) -> list[LaunchWindowResult]:
    return _merge_pass_samples(samples, config)


# ---------------------------------------------------------------------------
# Public High-Level Entry Points
# ---------------------------------------------------------------------------


def compute_launch_windows(
    *,
    orbit_history_csv: str | Path,
    maneuver_strategy: dict[str, Any],
    config: LaunchWindowConfig,
    assets: list[TrackingAsset] | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[list[LaunchWindowResult], list[dict[str, Any]]]:
    if assets is not None:
        tracking_assets = assets
    else:
        tracking_assets = tracking_assets_from_config(config)
        has_configured_assets = bool(
            config.ground_station_presets
            or config.custom_ground_stations
            or config.relay_satellite_presets
            or config.custom_relay_satellites
        )
        if not tracking_assets and not has_configured_assets:
            tracking_assets = default_tracking_assets()
    maneuvers = _maneuver_intervals(maneuver_strategy)
    reference_t0_utc = _reference_t0_utc_from_strategy(maneuver_strategy)
    timeline = build_orbit_timeline(
        orbit_history_csv,
        tracking_assets,
        maneuvers=maneuvers,
        reference_t0_utc=reference_t0_utc,
        use_geodetic_station_normal=config.use_geodetic_station_normal,
        check_relay_earth_occlusion=config.check_relay_earth_occlusion,
        use_oblate_earth=config.use_oblate_earth_shadow,
    )

    start_utc = parse_utc(config.start_utc)
    end_utc = parse_utc(config.end_utc)
    step = timedelta(minutes=max(config.sample_step_min, 0.1))
    if end_utc <= start_utc:
        raise ValueError("Launch-window end time must be after start time.")

    candidate_count = int(math.floor((end_utc - start_utc).total_seconds() / step.total_seconds())) + 1
    launch_epochs = [start_utc + i * step for i in range(candidate_count)]
    rocket_delta = timedelta(seconds=config.rocket_flight_time_s)
    t0_epochs = [ep + rocket_delta for ep in launch_epochs]

    jd_mid = _julian_date(t0_epochs[len(t0_epochs) // 2]) if t0_epochs else 2451545.0
    plan = prepare_scan_plan(timeline, maneuvers, config, jd_ref=jd_mid)

    samples: list[dict[str, Any]] = []
    batch_size = 128
    for batch_start in range(0, candidate_count, batch_size):
        batch_end = min(batch_start + batch_size, candidate_count)
        batch_results = evaluate_epochs_batch(t0_epochs[batch_start:batch_end], plan=plan)
        for offset, (ok, metrics, failure) in enumerate(batch_results):
            idx = batch_start + offset
            samples.append(
                {
                    "launch_utc": format_utc(launch_epochs[idx]),
                    "t0_utc": format_utc(t0_epochs[idx]),
                    "ok": ok,
                    "failure": failure,
                    **metrics,
                }
            )
        if progress_callback is not None:
            progress_callback(batch_end, candidate_count)

    windows = _merge_pass_samples(samples, config, plan=plan)
    return windows, samples


def compute_shadow_intervals_for_launch(
    *,
    orbit_history_csv: str | Path,
    launch_utc: str | datetime,
    rocket_flight_time_s: float = 2134.4121,
    shadow_model: str = SHADOW_MODEL_CYLINDRICAL,
    use_oblate_earth_shadow: bool = False,
) -> list[ShadowInterval]:
    timeline = build_orbit_timeline(orbit_history_csv, [])
    t0_utc = parse_utc(launch_utc) + timedelta(seconds=float(rocket_flight_time_s))
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    shadow, shadow_margin_m = _shadow_flags_and_margin(
        t0_utc,
        timeline,
        shadow_model=shadow_model,
        use_oblate_earth_shadow=use_oblate_earth_shadow,
    )

    intervals: list[ShadowInterval] = []
    start_index: int | None = None
    for index, flag in enumerate(shadow):
        if flag and start_index is None:
            start_index = index
        if start_index is not None and (not flag or index == len(shadow) - 1):
            end_index = index - 1 if not flag else index
            exact_start = _interpolated_shadow_boundary(
                elapsed_min,
                shadow_margin_m,
                start_index - 1,
                start_index,
                fallback=float(elapsed_min[start_index]),
            )
            exact_end = _interpolated_shadow_boundary(
                elapsed_min,
                shadow_margin_m,
                end_index,
                end_index + 1,
                fallback=float(elapsed_min[end_index]),
            )
            start_min = int(round(float(elapsed_min[start_index])))
            end_sample_index = min(end_index + 1, len(elapsed_min) - 1)
            end_min = int(round(float(elapsed_min[end_sample_index])))
            intervals.append(
                ShadowInterval(
                    start_min=start_min,
                    end_min=end_min,
                    duration_min=end_min - start_min,
                    exact_start_min=exact_start,
                    exact_end_min=exact_end,
                )
            )
            start_index = None
    return intervals


def compute_window_diagnostics(
    *,
    timeline: dict[str, Any],
    maneuvers: list[ManeuverInterval],
    config: LaunchWindowConfig,
    assets: list[TrackingAsset],
    launch_utc: str | datetime,
    window_start_utc: str | datetime | None = None,
    window_end_utc: str | datetime | None = None,
) -> dict[str, Any]:
    """Compute single-window physical diagnostics, sensitivity curves, and pass schedule."""
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    ground_assets = [a for a in assets if a.asset_type == "ground"]
    relay_assets = [a for a in assets if a.asset_type == "relay"]
    ground_elev = timeline["ground_elevation_deg"]
    relay_alpha = timeline["relay_alpha_deg"]
    relay_beta = timeline["relay_beta_deg"]
    params = _constraint_time_parameters(maneuvers)

    launch_dt = parse_utc(launch_utc)
    win_start_dt = parse_utc(window_start_utc) if window_start_utc is not None else launch_dt
    win_end_dt = parse_utc(window_end_utc) if window_end_utc is not None else launch_dt
    rocket_delta = timedelta(seconds=float(config.rocket_flight_time_s))

    # 1. Sweep sensitivity curves around [win_start - 60m, win_end + 60m] using batched engine
    sweep_start = win_start_dt - timedelta(minutes=60)
    sweep_end = win_end_dt + timedelta(minutes=60)
    total_span_min = max(30.0, (sweep_end - sweep_start).total_seconds() / 60.0)
    sweep_step = max(2.0, round(total_span_min / 55.0))
    sweep_launch_epochs: list[datetime] = []
    cur = sweep_start
    while cur <= sweep_end + timedelta(seconds=1):
        sweep_launch_epochs.append(cur)
        cur += timedelta(minutes=sweep_step)

    sweep_t0_epochs = [ep + rocket_delta for ep in sweep_launch_epochs]
    jd_mid = _julian_date(sweep_t0_epochs[len(sweep_t0_epochs) // 2]) if sweep_t0_epochs else None
    diag_plan = prepare_scan_plan(
        timeline,
        maneuvers,
        config,
        jd_ref=jd_mid,
        force_burn_sun_angle=True,
    )
    sweep_evals = evaluate_epochs_batch(sweep_t0_epochs, plan=diag_plan, include_burn_thetas=True)
    sweep_points: list[dict[str, Any]] = []
    for ep, (ok_c, metrics_c, fail_c) in zip(sweep_launch_epochs, sweep_evals):
        sweep_points.append(
            {
                "launch_utc": format_utc(ep),
                "launch_bj": ep.astimezone(_BEIJING_TZ).strftime("%H:%M"),
                "launch_bj_full": ep.astimezone(_BEIJING_TZ).strftime("%Y-%m-%d %H:%M"),
                "ok": bool(ok_c),
                "failure": str(fail_c or ""),
                "first_orbit_shadow_min": round(float(metrics_c.get("first_orbit_shadow_min", 0.0)), 2),
                "longest_shadow_min": round(float(metrics_c.get("longest_shadow_min", 0.0)), 2),
                "burn_theta_s": dict(metrics_c.get("burn_max_theta") or {}),
            }
        )

    # 2. Detailed arc-by-arc physical audit for exact `launch_dt`
    t0_dt = launch_dt + rocket_delta
    sun_vecs = _sun_unit_ecef_for_elapsed(t0_dt, elapsed_min)
    shadow, shadow_margin_m = _shadow_flags_and_margin(
        t0_dt,
        timeline,
        sun_vectors=sun_vecs,
        shadow_model=config.shadow_model,
        use_oblate_earth_shadow=config.use_oblate_earth_shadow,
    )
    interpolated_spans: list[tuple[float, float]] | None = None
    if config.interpolate_shadow_boundaries:
        signed_margin = np.where(shadow | (shadow_margin_m > 0.0), shadow_margin_m, np.maximum(np.abs(shadow_margin_m), 1.0))
        interpolated_spans = _interpolated_shadow_spans(elapsed_min, shadow, signed_margin)

    body_z = _body_plus_z_ecef_for_attitude(t0_dt, timeline, maneuvers, sun_vecs)
    theta_s = _theta_s_deg_from_body_plus_z(body_z, sun_vecs, config.burn_sun_axis)
    theta_st_ref = -sun_vecs
    g_theta_st = _theta_st_matrix_from_los(timeline["ground_los_unit"], theta_st_ref)
    r_theta_st = _theta_st_matrix_from_los(timeline["relay_los_unit"], theta_st_ref)

    g_vis_mat = (ground_elev >= config.ground_station_min_elevation_deg) & (
        g_theta_st <= config.ground_station_max_theta_st_deg
    )
    r_vis_mat = (
        (np.abs(relay_alpha) <= config.relay_alpha_abs_max_deg)
        & (np.abs(relay_beta) <= config.relay_beta_abs_max_deg)
        & (r_theta_st <= config.relay_max_theta_st_deg)
    )
    r_occluded = timeline.get("relay_occluded")
    if r_occluded is not None and r_occluded.shape == r_vis_mat.shape:
        r_vis_mat = r_vis_mat & (~r_occluded)

    g_cov = _asset_matrix_any(g_vis_mat)
    r_cov = _asset_matrix_any(r_vis_mat)
    all_cov = g_cov | r_cov

    burn_max_theta: dict[str, float] = {}
    for mv in maneuvers:
        m = (elapsed_min >= mv.start_min) & (elapsed_min <= mv.end_min)
        val = float(np.nanmax(theta_s[m])) if m.any() and not np.all(np.isnan(theta_s[m])) else 0.0
        burn_max_theta[f"T{mv.maneuver_index}"] = round(val, 2)

    if interpolated_spans is not None:
        first_sh = _spans_overlap_duration(interpolated_spans, 0.0, config.first_orbit_end_min)
        longest_sh = max((b - a for a, b in interpolated_spans), default=0.0)
    else:
        first_sh = _duration_where(elapsed_min, shadow, 0.0, config.first_orbit_end_min)
        longest_sh = _longest_true_duration(elapsed_min, shadow)

    audit_rows: list[dict[str, Any]] = []
    tracking_passes: list[dict[str, Any]] = []

    for row in config.constraint_rows:
        if not row.get("enabled", True):
            continue
        name = str(row.get("name") or "").strip()
        ctype = str(row.get("condition_type") or "").strip()
        s_min = float(_resolve_constraint_time_value(row.get("start_min"), params))
        e_min = float(_resolve_constraint_time_value(row.get("end_min"), params))
        if e_min < s_min:
            s_min, e_min = e_min, s_min
        mask = (elapsed_min >= s_min) & (elapsed_min <= e_min)
        bj_start = (t0_dt + timedelta(minutes=s_min)).astimezone(_BEIJING_TZ).strftime("%m-%d %H:%M")
        bj_end = (t0_dt + timedelta(minutes=e_min)).astimezone(_BEIJING_TZ).strftime("%m-%d %H:%M")

        passed = True
        measured = "--"
        threshold = "--"
        margin = "--"
        status_kind = "pass"

        if ctype == CONSTRAINT_TYPE_NO_SHADOW:
            sh_dur = (
                _spans_overlap_duration(interpolated_spans, s_min, e_min)
                if interpolated_spans is not None
                else _duration_where(elapsed_min, shadow, s_min, e_min)
            )
            passed = sh_dur <= 1e-9
            measured = f"地影 {sh_dur:.1f} min"
            threshold = "无地影 (0 min)"
            margin = "满足" if passed else f"-{sh_dur:.1f} min"
            status_kind = "pass" if passed else "fail"
        elif ctype == CONSTRAINT_TYPE_THETA_S:
            th_slice = theta_s[mask]
            max_th = float(np.nanmax(th_slice)) if th_slice.size and not np.all(np.isnan(th_slice)) else 0.0
            row_th = _optional_float(row.get("threshold"))
            lim = float(row_th if row_th is not None else config.burn_sun_angle_max_deg)
            diff = lim - max_th
            passed = max_th <= lim
            axis_lbl = "+Z" if config.burn_sun_axis == BURN_SUN_AXIS_PLUS_Z else "-Z"
            measured = f"最大 θ_s = {max_th:.2f}° ({axis_lbl})"
            threshold = f"≤ {lim:.1f}°"
            margin = f"{diff:+.2f}°"
            status_kind = "fail" if not passed else ("boundary" if diff < 2.0 else "pass")
        elif ctype == CONSTRAINT_TYPE_INCLINATION:
            inc_arr: np.ndarray = timeline["inclinations"]
            inc_sub = inc_arr[mask] if mask.any() and inc_arr.size == elapsed_min.size else inc_arr
            max_inc = float(np.nanmax(inc_sub)) if inc_sub.size and not np.all(np.isnan(inc_sub)) else 0.0
            row_th = _optional_float(row.get("threshold"))
            lim = float(row_th if row_th is not None else config.inclination_max_deg)
            diff = lim - max_inc
            passed = max_inc <= lim
            measured = f"最大倾角 {max_inc:.2f}°"
            threshold = f"≤ {lim:.1f}°"
            margin = f"{diff:+.2f}°"
            status_kind = "fail" if not passed else ("boundary" if diff < 0.5 else "pass")
        elif ctype in (
            CONSTRAINT_TYPE_GROUND_VISIBLE,
            CONSTRAINT_TYPE_RELAY_VISIBLE,
            CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE,
        ):
            if ctype == CONSTRAINT_TYPE_GROUND_VISIBLE:
                cov_vec = g_cov
                mat = g_vis_mat
                alist = ground_assets
                threshold = f"地面站仰角 ≥ {config.ground_station_min_elevation_deg:.1f}°"
            elif ctype == CONSTRAINT_TYPE_RELAY_VISIBLE:
                cov_vec = r_cov
                mat = r_vis_mat
                alist = relay_assets
                threshold = f"中继星 |α|≤{config.relay_alpha_abs_max_deg:.0f}° / |β|≤{config.relay_beta_abs_max_deg:.0f}°"
            else:
                cov_vec = all_cov
                mat = (
                    np.concatenate([g_vis_mat, r_vis_mat], axis=1)
                    if (g_vis_mat.size and r_vis_mat.size)
                    else (g_vis_mat if g_vis_mat.size else r_vis_mat)
                )
                alist = ground_assets + relay_assets
                threshold = "地面站或中继星连续可见"

            passed = bool(np.all(cov_vec[mask])) if mask.any() else True
            cov_ratio = float(np.mean(cov_vec[mask]) * 100.0) if mask.any() else 100.0
            active_names = [
                tracking_asset_cn_label(asset.name)
                for col_i, asset in enumerate(alist)
                if col_i < mat.shape[1] and mask.any() and bool(np.any(mat[mask, col_i]))
            ]
            peak_metric = ""
            min_margin_deg = None
            if ctype == CONSTRAINT_TYPE_GROUND_VISIBLE and mask.any() and ground_elev.shape[1] > 0:
                g_sub_vis = g_vis_mat[mask]
                row_has_vis = np.any(g_sub_vis, axis=1)
                if bool(np.any(row_has_vis)):
                    masked_el = np.where(g_sub_vis[row_has_vis], ground_elev[mask][row_has_vis], -np.inf)
                    best_el_per_t = np.max(masked_el, axis=1)
                    min_el = float(np.min(best_el_per_t))
                    max_el = float(np.max(best_el_per_t))
                    peak_metric = f"仰角 {min_el:.1f}°~{max_el:.1f}°"
                    min_margin_deg = min_el - config.ground_station_min_elevation_deg
            elif ctype == CONSTRAINT_TYPE_RELAY_VISIBLE and mask.any() and r_theta_st.shape[1] > 0:
                r_sub_vis = r_vis_mat[mask]
                row_has_vis = np.any(r_sub_vis, axis=1)
                if bool(np.any(row_has_vis)):
                    masked_off = np.where(r_sub_vis[row_has_vis], r_theta_st[mask][row_has_vis], np.inf)
                    best_off = np.min(masked_off, axis=1)
                    peak_metric = f"偏角 {float(np.min(best_off)):.1f}°~{float(np.max(best_off)):.1f}°"

            stations_str = " / ".join(active_names) if active_names else "无可视站星"
            measured = f"{stations_str} ({peak_metric})" if peak_metric else f"{stations_str} · 覆盖 {cov_ratio:.0f}%"
            if not passed:
                uncovered_min = _duration_where(elapsed_min, ~cov_vec, s_min, e_min)
                margin = f"缺口 {uncovered_min:.1f} min"
                status_kind = "fail"
            elif min_margin_deg is not None and min_margin_deg < 1.5:
                margin = f"+{min_margin_deg:.2f}° (边界)"
                status_kind = "boundary"
            else:
                margin = f"覆盖 {cov_ratio:.0f}%"
                status_kind = "pass"

            tracking_passes.append(
                {
                    "stations": stations_str,
                    "phase": f"{name} ({s_min:.0f}–{e_min:.0f} min)",
                    "aos_bj": bj_start,
                    "los_bj": bj_end,
                    "metric": peak_metric or f"覆盖 {cov_ratio:.0f}%",
                    "duration_min": round(e_min - s_min, 1),
                    "status_kind": status_kind,
                }
            )

        audit_rows.append(
            {
                "name": name,
                "condition_type": ctype,
                "arc_range": f"{s_min:.0f}–{e_min:.0f} min",
                "bj_range": f"{bj_start} ~ {bj_end}",
                "measured": measured,
                "threshold": threshold,
                "margin": margin,
                "passed": passed,
                "status_kind": status_kind,
            }
        )

    max_t = float(elapsed_min[-1]) if elapsed_min.size else 10500.0

    def _bool_intervals(flag: np.ndarray) -> list[dict[str, float]]:
        out: list[dict[str, float]] = []
        in_seg = False
        s_t = 0.0
        for i, val in enumerate(flag):
            if val and not in_seg:
                in_seg = True
                s_t = float(elapsed_min[i])
            elif not val and in_seg:
                in_seg = False
                out.append({"start_min": round(s_t, 1), "end_min": round(float(elapsed_min[i - 1]), 1)})
        if in_seg:
            out.append({"start_min": round(s_t, 1), "end_min": round(float(elapsed_min[-1]), 1)})
        return out

    min_burn_margin = min(
        (config.burn_sun_angle_max_deg - v for v in burn_max_theta.values()),
        default=0.0,
    )

    return {
        "launch_utc": format_utc(launch_dt),
        "launch_bj": launch_dt.astimezone(_BEIJING_TZ).strftime("%Y-%m-%d %H:%M"),
        "t0_utc": format_utc(t0_dt),
        "t0_bj": t0_dt.astimezone(_BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "first_orbit_shadow_min": round(float(first_sh), 2),
        "longest_shadow_min": round(float(longest_sh), 2),
        "min_burn_sun_margin_deg": round(float(min_burn_margin), 2),
        "burn_sun_angle_max_deg": float(config.burn_sun_angle_max_deg),
        "burn_sun_axis": config.burn_sun_axis,
        "first_orbit_max_shadow_min": float(config.first_orbit_max_shadow_min),
        "passed_count": sum(1 for r in audit_rows if r["passed"]),
        "total_constraints": len(audit_rows),
        "sweep_points": sweep_points,
        "audit_rows": audit_rows,
        "tracking_passes": tracking_passes,
        "mission_timeline": {
            "max_min": round(max_t, 1),
            "burns": [
                {"label": f"T{m.maneuver_index}", "start_min": round(m.start_min, 1), "end_min": round(m.end_min, 1)}
                for m in maneuvers
            ],
            "shadows": _bool_intervals(shadow)[:40],
            "ground_arcs": _bool_intervals(g_cov)[:40],
            "relay_arcs": _bool_intervals(r_cov)[:40],
        },
    }
