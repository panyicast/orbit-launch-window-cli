from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import re
from typing import Any, Callable

import numpy as np

from smart.compat import zip_strict
from smart.services.time_utils import format_utc, parse_utc

EARTH_RADIUS_M = 6_378_140.0
EARTH_FLATTENING = 1.0 / 298.257223563
GEO_ALTITUDE_M = 35_786_000.0
SUN_ANGULAR_RADIUS_RAD = math.radians(0.2666)
SHADOW_MODEL_CYLINDRICAL = "cylindrical"
SHADOW_MODEL_CONICAL_UMBRA = "conical_umbra"
SHADOW_MODEL_CONICAL_PENUMBRA = "conical_penumbra"
_VALID_SHADOW_MODELS = {
    SHADOW_MODEL_CYLINDRICAL,
    SHADOW_MODEL_CONICAL_UMBRA,
    SHADOW_MODEL_CONICAL_PENUMBRA,
}
CONSTRAINT_TYPE_NO_SHADOW = "no_shadow"
CONSTRAINT_TYPE_GROUND_ELEVATION = "ground_elevation"
CONSTRAINT_TYPE_THETA_S = "theta_s"
CONSTRAINT_TYPE_THETA_ST = "theta_st"
CONSTRAINT_TYPE_RELAY_ALPHA_ABS = "relay_alpha_abs"
CONSTRAINT_TYPE_RELAY_BETA_ABS = "relay_beta_abs"
CONSTRAINT_TYPE_INCLINATION = "inclination"
CONSTRAINT_TYPE_GROUND_VISIBLE = "ground_visible"
CONSTRAINT_TYPE_RELAY_VISIBLE = "relay_visible"
CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE = "ground_or_relay_visible"
_SUPPORTED_TABLE_CONSTRAINT_TYPES = {
    CONSTRAINT_TYPE_NO_SHADOW,
    CONSTRAINT_TYPE_GROUND_VISIBLE,
    CONSTRAINT_TYPE_RELAY_VISIBLE,
    CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE,
    CONSTRAINT_TYPE_THETA_S,
    CONSTRAINT_TYPE_INCLINATION,
}

CONSTRAINT_SCOPE_ALL = "all"
CONSTRAINT_SCOPE_GROUND = "ground"
CONSTRAINT_SCOPE_RELAY = "relay"
BURN_SUN_AXIS_PLUS_Z = "plus_z"
BURN_SUN_AXIS_MINUS_Z = "minus_z"
_CONSTRAINT_TIME_TOKEN_RE = re.compile(
    r"\s*([+-]?)\s*([Tt]\d+_(?:start|end)|(?:\d+(?:\.\d*)?|\.\d+))\s*",
    flags=re.IGNORECASE,
)
_CONSTRAINT_TIME_VARIABLE_RE = re.compile(r"T(\d+)_(start|end)", flags=re.IGNORECASE)
_TRACKING_ASSET_NAME_ALIASES = {
    "厦门站": "Xiamen Station",
    "渭南站": "Weinan Station",
    "佳木斯站": "Jiamusi Station",
    "喀什站": "Kashi Station",
}


@dataclass(frozen=True)
class TrackingAsset:
    name: str
    longitude_deg: float
    latitude_deg: float
    altitude_m: float = 0.0
    asset_type: str = "ground"


@dataclass(frozen=True)
class LaunchWindowConfig:
    start_utc: str
    end_utc: str
    rocket_flight_time_s: float = 2134.4121
    sample_step_min: float = 10.0
    min_window_duration_min: float = 60.0
    ground_station_min_elevation_deg: float = 5.0
    ground_station_max_theta_st_deg: float = 70.0
    relay_alpha_abs_max_deg: float = 20.0
    relay_beta_abs_max_deg: float = 40.0
    relay_max_theta_st_deg: float = 80.0
    first_orbit_end_min: float = 500.0
    first_orbit_max_shadow_min: float = 45.0
    no_shadow_start_min: float = 45.0
    no_shadow_end_min: float = 500.0
    tracking_min_duration_min: float = 150.0
    tracking_off_nadir_max_deg: float = 80.0
    remote_track_pre_min: float = 180.0
    remote_track_post_min: float = 60.0
    separation_shadow_max_min: float = 15.0
    burn_sun_angle_max_deg: float = 90.0
    burn_sun_axis: str = BURN_SUN_AXIS_MINUS_Z
    inclination_max_deg: float = 6.0
    require_first_orbit_shadow: bool = True
    require_no_shadow_period: bool = True
    require_tracking_arc: bool = True
    require_remote_tracking: bool = True
    require_separation_shadow: bool = True
    require_burn_sun_angle: bool = True
    require_inclination_limit: bool = False
    refine_window_boundaries: bool = False
    boundary_refine_tol_s: float = 5.0
    shadow_model: str = SHADOW_MODEL_CYLINDRICAL
    use_geodetic_station_normal: bool = False
    check_relay_earth_occlusion: bool = False
    constraint_rows: list[dict[str, Any]] = field(default_factory=list)
    ground_station_presets: list[dict[str, Any]] = field(default_factory=list)
    relay_satellite_presets: list[dict[str, Any]] = field(default_factory=list)
    custom_ground_stations: list[dict[str, Any]] = field(default_factory=list)
    custom_relay_satellites: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class LaunchWindowResult:
    window_start_utc: str
    window_end_utc: str
    duration_min: float
    first_failure: str
    first_orbit_shadow_min: float
    no_shadow_period_shadow_min: float
    separation_shadow_min: float
    min_burn_sun_margin_deg: float
    max_tracking_gap_min: float
    inclination_deg: float
    window_start_longest_shadow_min: float = 0.0
    window_end_longest_shadow_min: float = 0.0
    window_start_constraint: str = ""
    window_end_constraint: str = ""


@dataclass(frozen=True)
class ShadowInterval:
    start_min: int
    end_min: int
    duration_min: int
    exact_start_min: float
    exact_end_min: float


@dataclass(frozen=True)
class ManeuverInterval:
    start_min: float
    end_min: float
    delta_deg: float
    dv_direction: int
    maneuver_index: int = 0


def default_ground_station_presets() -> list[dict[str, Any]]:
    return [
        {"enabled": True, "name": "Xiamen Station", "longitude_deg": 117.97, "latitude_deg": 24.64, "altitude_m": 0.0},
        {"enabled": True, "name": "Weinan Station", "longitude_deg": 109.50, "latitude_deg": 34.47, "altitude_m": 0.0},
        {"enabled": False, "name": "Jiamusi Station", "longitude_deg": 130.30, "latitude_deg": 46.80, "altitude_m": 0.0},
        {"enabled": False, "name": "Kashi Station", "longitude_deg": 75.99, "latitude_deg": 39.47, "altitude_m": 0.0},
    ]


def default_relay_satellite_presets() -> list[dict[str, Any]]:
    return [
        {"enabled": False, "name": "TL2-1", "longitude_deg": 77.0, "latitude_deg": 0.0, "altitude_m": GEO_ALTITUDE_M},
        {"enabled": True, "name": "TL2-2", "longitude_deg": 171.0, "latitude_deg": 0.0, "altitude_m": GEO_ALTITUDE_M},
        {"enabled": False, "name": "TL2-3", "longitude_deg": 10.6, "latitude_deg": 0.0, "altitude_m": GEO_ALTITUDE_M},
        {"enabled": False, "name": "TL2-4", "longitude_deg": 80.0, "latitude_deg": 0.0, "altitude_m": GEO_ALTITUDE_M},
        {"enabled": False, "name": "TL2-5", "longitude_deg": 20.4, "latitude_deg": 0.0, "altitude_m": GEO_ALTITUDE_M},
    ]


def default_launch_window_config() -> dict[str, Any]:
    return {
        "start_utc": "2026-05-15T00:00:00Z",
        "end_utc": "2026-06-15T15:59:59Z",
        "rocket_flight_time_s": 2134.4121,
        "sample_step_min": 10.0,
        "min_window_duration_min": 60.0,
        "ground_station_min_elevation_deg": 5.0,
        "ground_station_max_theta_st_deg": 70.0,
        "relay_alpha_abs_max_deg": 20.0,
        "relay_beta_abs_max_deg": 40.0,
        "relay_max_theta_st_deg": 80.0,
        "first_orbit_end_min": 500.0,
        "first_orbit_max_shadow_min": 45.0,
        "no_shadow_start_min": 45.0,
        "no_shadow_end_min": 500.0,
        "tracking_min_duration_min": 150.0,
        "tracking_off_nadir_max_deg": 80.0,
        "remote_track_pre_min": 180.0,
        "remote_track_post_min": 60.0,
        "separation_shadow_max_min": 15.0,
        "burn_sun_angle_max_deg": 90.0,
        "burn_sun_axis": BURN_SUN_AXIS_MINUS_Z,
        "inclination_max_deg": 6.0,
        "require_first_orbit_shadow": True,
        "require_no_shadow_period": True,
        "require_tracking_arc": True,
        "require_remote_tracking": True,
        "require_separation_shadow": True,
        "require_burn_sun_angle": True,
        "require_inclination_limit": False,
        "refine_window_boundaries": False,
        "boundary_refine_tol_s": 5.0,
        "shadow_model": SHADOW_MODEL_CYLINDRICAL,
        "use_geodetic_station_normal": False,
        "check_relay_earth_occlusion": False,
        "constraint_rows": default_constraint_rows(),
        "ground_station_presets": default_ground_station_presets(),
        "relay_satellite_presets": default_relay_satellite_presets(),
        "custom_ground_stations": [],
        "custom_relay_satellites": [],
    }


def default_constraint_rows() -> list[dict[str, Any]]:
    return [
        _structured_constraint_row("转移轨道", 15.0, 500.0, CONSTRAINT_TYPE_NO_SHADOW),
        _structured_constraint_row("一远点测控", 0.0, 150.0, CONSTRAINT_TYPE_RELAY_VISIBLE),
        _structured_constraint_row("第一次点火", 1074.0, 1387.0, CONSTRAINT_TYPE_GROUND_VISIBLE),
        _structured_constraint_row("第一次点火", 1255.0, 1327.0, CONSTRAINT_TYPE_THETA_S),
        _structured_constraint_row("第二次点火", 3758.0, 4053.0, CONSTRAINT_TYPE_GROUND_VISIBLE),
        _structured_constraint_row("第二次点火", 3938.0, 3993.0, CONSTRAINT_TYPE_THETA_S),
        _structured_constraint_row("第三次点火", 6830.0, 7142.0, CONSTRAINT_TYPE_GROUND_VISIBLE),
        _structured_constraint_row("第三次点火", 7011.0, 7082.0, CONSTRAINT_TYPE_THETA_S),
        _structured_constraint_row("第四次点火", 9336.0, 9641.0, CONSTRAINT_TYPE_GROUND_VISIBLE),
        _structured_constraint_row("第四次点火", 9516.0, 9581.0, CONSTRAINT_TYPE_THETA_S),
        _structured_constraint_row("第五次点火", 10383.0, 10409.0, CONSTRAINT_TYPE_THETA_S),
    ]


def _constraint_row(
    name: str,
    start_min: object,
    end_min: object,
    angles: str,
    rule: str,
    *,
    enabled: bool = True,
) -> dict[str, Any]:
    return {
        "enabled": bool(enabled),
        "name": name,
        "start_min": _normalize_constraint_time_value(start_min),
        "end_min": _normalize_constraint_time_value(end_min),
        "angles": angles,
        "rule": rule,
    }


def _structured_constraint_row(
    name: str,
    start_min: object,
    end_min: object,
    condition_type: str,
    *,
    enabled: bool = True,
    operator: str = "",
    threshold: float | None = None,
    asset_scope: str = CONSTRAINT_SCOPE_ALL,
) -> dict[str, Any]:
    return {
        "enabled": bool(enabled),
        "name": str(name),
        "start_min": _normalize_constraint_time_value(start_min),
        "end_min": _normalize_constraint_time_value(end_min),
        "condition_type": str(condition_type),
        "operator": str(operator),
        "threshold": None if threshold is None else float(threshold),
        "asset_scope": str(asset_scope or CONSTRAINT_SCOPE_ALL),
    }


def _normalize_constraint_time_value(value: object) -> float | str:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return text


def _constraint_time_parameters(maneuvers: list["ManeuverInterval"]) -> dict[str, float]:
    parameters: dict[str, float] = {}
    for fallback_index, maneuver in enumerate(maneuvers, start=1):
        maneuver_index = maneuver.maneuver_index if maneuver.maneuver_index > 0 else fallback_index
        parameters[f"T{maneuver_index}_start"] = float(maneuver.start_min)
        parameters[f"T{maneuver_index}_end"] = float(maneuver.end_min)
    return parameters


def _resolve_constraint_time_value(value: object, parameters: dict[str, float]) -> float:
    normalized = _normalize_constraint_time_value(value)
    if isinstance(normalized, float):
        return normalized

    text = normalized.strip()
    total = 0.0
    position = 0
    saw_token = False
    while position < len(text):
        match = _CONSTRAINT_TIME_TOKEN_RE.match(text, position)
        if match is None:
            raise ValueError(f"unsupported expression {text!r}")
        sign_text, token = match.groups()
        sign = -1.0 if sign_text == "-" else 1.0
        variable_match = _CONSTRAINT_TIME_VARIABLE_RE.fullmatch(token)
        if variable_match is not None:
            key = f"T{int(variable_match.group(1))}_{variable_match.group(2).lower()}"
            if key not in parameters:
                raise ValueError(f"unknown parameter {key}")
            amount = parameters[key]
        else:
            amount = float(token)
        total += sign * amount
        position = match.end()
        saw_token = True
    if not saw_token:
        return 0.0
    return total


def normalize_launch_window_config(payload: dict[str, Any] | None) -> dict[str, Any]:
    defaults = default_launch_window_config()
    source = payload if isinstance(payload, dict) else {}
    result = dict(defaults)
    for key in defaults:
        if key not in source:
            continue
        if key in {"start_utc", "end_utc"}:
            result[key] = format_utc(str(source[key]))
        elif key == "constraint_rows":
            result[key] = _normalize_constraint_rows(source.get(key))
        elif key in {"ground_station_presets", "custom_ground_stations"}:
            result[key] = _normalize_tracking_asset_rows(source.get(key), default_ground_station_presets(), asset_type="ground")
        elif key in {"relay_satellite_presets", "custom_relay_satellites"}:
            result[key] = _normalize_tracking_asset_rows(
                source.get(key),
                default_relay_satellite_presets(),
                asset_type="relay",
            )
        elif key == "burn_sun_axis":
            result[key] = _normalize_burn_sun_axis(source[key])
        elif key == "shadow_model":
            result[key] = _normalize_shadow_model(source[key])
        elif key.startswith("require_") or key in {
            "refine_window_boundaries",
            "use_geodetic_station_normal",
            "check_relay_earth_occlusion",
        }:
            result[key] = bool(source[key])
        else:
            result[key] = float(source[key])
    return result


def _normalize_shadow_model(value: object) -> str:
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text in _VALID_SHADOW_MODELS:
        return text
    return SHADOW_MODEL_CYLINDRICAL


def _normalize_burn_sun_axis(value: object) -> str:
    text = str(value).strip().lower().replace(" ", "").replace("-", "_")
    if text in {"plus_z", "+z", "z+", "satellite+z", "卫星+z轴", "卫星+z"}:
        return BURN_SUN_AXIS_PLUS_Z
    if text in {"minus_z", "_z", "-z", "z_", "satellite_z", "satellite-z", "卫星_z轴", "卫星-z轴", "卫星_z", "卫星-z"}:
        return BURN_SUN_AXIS_MINUS_Z
    return BURN_SUN_AXIS_MINUS_Z


def _normalize_constraint_rows(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return default_constraint_rows()
    rows: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        if "condition_type" in item:
            rows.append(
                _migrate_structured_constraint_row(
                    _structured_constraint_row(
                        str(item.get("name", "")),
                        item.get("start_min", 0.0),
                        item.get("end_min", 0.0),
                        str(item.get("condition_type", CONSTRAINT_TYPE_THETA_S)),
                        enabled=bool(item.get("enabled", True)),
                        operator=str(item.get("operator", "")),
                        threshold=None if item.get("threshold") in {None, ""} else float(item.get("threshold", 0.0)),
                        asset_scope=str(item.get("asset_scope", CONSTRAINT_SCOPE_ALL)),
                    )
                )
            )
            continue
        rows.extend(
            _legacy_constraint_row_to_structured_rows(
                _constraint_row(
                    str(item.get("name", "")),
                    item.get("start_min", 0.0),
                    item.get("end_min", 0.0),
                    str(item.get("angles", "")),
                    str(item.get("rule", "")),
                    enabled=bool(item.get("enabled", True)),
                )
            )
        )
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[object, ...]] = set()
    for row in rows:
        key = (
            bool(row.get("enabled", True)),
            str(row.get("name", "")),
            _normalize_constraint_time_value(row.get("start_min", 0.0)),
            _normalize_constraint_time_value(row.get("end_min", 0.0)),
            str(row.get("condition_type", "")),
            str(row.get("operator", "")),
            row.get("threshold"),
            str(row.get("asset_scope", "")),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def _migrate_structured_constraint_row(row: dict[str, Any]) -> dict[str, Any]:
    condition_type = str(row.get("condition_type", ""))
    asset_scope = str(row.get("asset_scope", CONSTRAINT_SCOPE_ALL))
    if condition_type in {CONSTRAINT_TYPE_GROUND_ELEVATION}:
        row["condition_type"] = CONSTRAINT_TYPE_GROUND_VISIBLE
        row["asset_scope"] = CONSTRAINT_SCOPE_GROUND
    elif condition_type in {CONSTRAINT_TYPE_RELAY_ALPHA_ABS, CONSTRAINT_TYPE_RELAY_BETA_ABS}:
        row["condition_type"] = CONSTRAINT_TYPE_RELAY_VISIBLE
        row["asset_scope"] = CONSTRAINT_SCOPE_RELAY
    elif condition_type == CONSTRAINT_TYPE_THETA_ST:
        if asset_scope == CONSTRAINT_SCOPE_RELAY:
            row["condition_type"] = CONSTRAINT_TYPE_RELAY_VISIBLE
        elif asset_scope == CONSTRAINT_SCOPE_GROUND:
            row["condition_type"] = CONSTRAINT_TYPE_GROUND_VISIBLE
        else:
            row["condition_type"] = CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE
    condition_type = str(row.get("condition_type", ""))
    if condition_type == CONSTRAINT_TYPE_GROUND_VISIBLE:
        row["asset_scope"] = CONSTRAINT_SCOPE_GROUND
    elif condition_type == CONSTRAINT_TYPE_RELAY_VISIBLE:
        row["asset_scope"] = CONSTRAINT_SCOPE_RELAY
    elif condition_type in {
        CONSTRAINT_TYPE_NO_SHADOW,
        CONSTRAINT_TYPE_THETA_S,
        CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE,
        CONSTRAINT_TYPE_INCLINATION,
    }:
        row["asset_scope"] = CONSTRAINT_SCOPE_ALL
    row["operator"] = str(row.get("operator") or "")
    raw_threshold = row.get("threshold")
    if raw_threshold in {None, ""}:
        row["threshold"] = None
    else:
        parsed_th = _optional_float(raw_threshold)
        row["threshold"] = parsed_th
    return row


def _legacy_constraint_row_to_structured_rows(item: dict[str, Any]) -> list[dict[str, Any]]:
    name = str(item.get("name", ""))
    start_min = _normalize_constraint_time_value(item.get("start_min", 0.0))
    end_min = _normalize_constraint_time_value(item.get("end_min", 0.0))
    enabled = bool(item.get("enabled", True))
    angles = str(item.get("angles", ""))
    rule = str(item.get("rule", ""))
    compact = rule.replace(" ", "").replace("≤", "<=").replace("≥", ">=")
    rows: list[dict[str, Any]] = []
    if "无地影" in compact:
        rows.append(_structured_constraint_row(name, start_min, end_min, CONSTRAINT_TYPE_NO_SHADOW, enabled=enabled))
    if _extract_angle_lower_limit(compact, ("E", "elevation", "仰角")) is not None:
        rows.append(_structured_constraint_row(name, start_min, end_min, CONSTRAINT_TYPE_GROUND_VISIBLE, enabled=enabled))
    theta_s_limit = _extract_angle_upper_limit(compact, ("θs", "theta_s", "thetas"))
    if theta_s_limit is not None:
        rows.append(
            _structured_constraint_row(
                name,
                start_min,
                end_min,
                CONSTRAINT_TYPE_THETA_S,
                enabled=enabled,
            )
        )
    has_theta_st = _extract_angle_upper_limit(compact, ("θst", "theta_st", "thetast")) is not None
    has_alpha = _extract_abs_angle_upper_limit(compact, ("α", "alpha")) is not None
    has_beta = _extract_abs_angle_upper_limit(compact, ("β", "beta")) is not None
    if has_alpha or has_beta or (has_theta_st and any(token in f"{angles} {rule}" for token in ("α", "β", "alpha", "beta"))):
        rows.append(_structured_constraint_row(name, start_min, end_min, CONSTRAINT_TYPE_RELAY_VISIBLE, enabled=enabled))
    elif has_theta_st:
        rows.append(_structured_constraint_row(name, start_min, end_min, CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE, enabled=enabled))
    inclination_limit = _extract_angle_upper_limit(compact, ("i", "I", "倾角"))
    if inclination_limit is not None:
        rows.append(
            _structured_constraint_row(
                name,
                start_min,
                end_min,
                CONSTRAINT_TYPE_INCLINATION,
                enabled=enabled,
                operator="<=",
                threshold=inclination_limit,
            )
        )
    return rows


def _normalize_tracking_asset_rows(
    value: object,
    defaults: list[dict[str, Any]],
    *,
    asset_type: str,
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return [dict(item) for item in defaults]
    rows: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "enabled": bool(item.get("enabled", True)),
                "name": _normalize_tracking_asset_name(str(item.get("name", "")).strip()),
                "longitude_deg": float(item.get("longitude_deg", 0.0)),
                "latitude_deg": float(item.get("latitude_deg", 0.0)),
                "altitude_m": float(item.get("altitude_m", 0.0 if asset_type == "ground" else GEO_ALTITUDE_M)),
                "asset_type": asset_type,
            }
        )
    return rows


def _normalize_tracking_asset_name(name: str) -> str:
    return _TRACKING_ASSET_NAME_ALIASES.get(name, name)


def config_from_payload(payload: dict[str, Any]) -> LaunchWindowConfig:
    normalized = normalize_launch_window_config(payload)
    return LaunchWindowConfig(**normalized)


def tracking_assets_from_config(config: LaunchWindowConfig) -> list[TrackingAsset]:
    assets: list[TrackingAsset] = []
    seen: set[tuple[str, float, float, float, str]] = set()
    for row in (
        *config.ground_station_presets,
        *config.custom_ground_stations,
        *config.relay_satellite_presets,
        *config.custom_relay_satellites,
    ):
        if not bool(row.get("enabled", True)):
            continue
        name = str(row.get("name", "")).strip()
        if not name:
            continue
        asset_type = str(row.get("asset_type", "ground")).strip().lower() or "ground"
        longitude_deg = float(row.get("longitude_deg", 0.0))
        latitude_deg = float(row.get("latitude_deg", 0.0))
        altitude_m = float(row.get("altitude_m", 0.0 if asset_type == "ground" else GEO_ALTITUDE_M))
        key = (name, round(longitude_deg, 6), round(latitude_deg, 6), round(altitude_m, 3), asset_type)
        if key in seen:
            continue
        seen.add(key)
        assets.append(
            TrackingAsset(
                name=name,
                longitude_deg=longitude_deg,
                latitude_deg=latitude_deg,
                altitude_m=altitude_m,
                asset_type=asset_type,
            )
        )
    return assets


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


def parse_maneuver_intervals(strategy: dict[str, Any]) -> list[ManeuverInterval]:
    """Public helper to parse maneuver burn intervals from a maneuver strategy JSON object."""
    return _maneuver_intervals(strategy)


def reference_t0_utc_from_strategy(strategy: dict[str, Any]) -> datetime | None:
    """Public helper to extract the reference t0 UTC epoch from a maneuver strategy JSON object."""
    return _reference_t0_utc_from_strategy(strategy)


def build_orbit_timeline(
    orbit_history_csv: str | Path,
    assets: list[TrackingAsset],
    *,
    maneuvers: list[ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
    use_geodetic_station_normal: bool = False,
    check_relay_earth_occlusion: bool = False,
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
    )


def compute_launch_windows(
    *,
    orbit_history_csv: str | Path,
    maneuver_strategy: dict[str, Any],
    config: LaunchWindowConfig,
    assets: list[TrackingAsset] | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[list[LaunchWindowResult], list[dict[str, Any]]]:
    tracking_assets = assets if assets is not None else tracking_assets_from_config(config)
    if not tracking_assets:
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
        batch_results = evaluate_epochs_batch(
            t0_epochs[batch_start:batch_end],
            plan=plan,
        )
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
) -> list[ShadowInterval]:
    timeline = build_orbit_timeline(orbit_history_csv, [])
    t0_utc = parse_utc(launch_utc) + timedelta(seconds=float(rocket_flight_time_s))
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    shadow, shadow_margin_m = _shadow_flags_and_margin(t0_utc, timeline)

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


def default_tracking_assets() -> list[TrackingAsset]:
    config = config_from_payload(default_launch_window_config())
    return tracking_assets_from_config(config)


def _build_timeline(
    rows: list[dict[str, float | str]],
    assets: list[TrackingAsset],
    *,
    maneuvers: list[ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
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
    )


def _build_timeline_from_columns(
    columns: dict[str, Any],
    assets: list[TrackingAsset],
    *,
    maneuvers: list[ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
    use_geodetic_station_normal: bool = False,
    check_relay_earth_occlusion: bool = False,
) -> dict[str, Any]:
    elapsed_min: np.ndarray = columns["elapsed_min"]
    positions = _ecef_from_geodetic_arrays(
        columns["sub_lon_deg"],
        columns["sub_lat_deg"],
        columns["sub_alt_m"],
    )
    radial_unit = _normalize(positions)
    body_z_unit = -radial_unit
    phases: list[str] = columns["phases"]
    inclinations: np.ndarray = columns["inclinations"]
    inertial_states: np.ndarray = columns["inertial_states"]

    # Tracking assets are modeled as fixed ECEF points during launch-window analysis.
    # For relay satellites, the configured longitude/latitude/altitude are treated as
    # fixed geodetic coordinates instead of propagating a time-varying orbit.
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
        relay_occluded = _relay_earth_occlusion_matrix(positions, relay_positions)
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
    dt_min = np.diff(elapsed_min) if elapsed_min.size > 1 else np.empty((0,), dtype=np.float64)
    cum_dt_min = np.concatenate(([0.0], np.cumsum(dt_min))) if elapsed_min.size > 0 else np.empty((0,), dtype=np.float64)

    return {
        "elapsed_min": elapsed_min,
        "dt_min": dt_min,
        "cum_dt_min": cum_dt_min,
        "positions": positions,
        "positions_norm2": positions_norm2,
        "positions_norm2_minus_r2": positions_norm2_minus_r2,
        "body_z_unit": body_z_unit,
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


@dataclass(frozen=True)
class _PreparedInterval:
    indices: np.ndarray
    dt_slice: np.ndarray


@dataclass(frozen=True)
class _PreparedConstraintRow:
    enabled: bool
    name: str
    label: str
    condition_type: str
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
    positions_basis: np.ndarray
    positions_norm2: np.ndarray
    positions_norm2_minus_r2: np.ndarray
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


def _prepared_interval(elapsed_min: np.ndarray, start_min: float, end_min: float) -> _PreparedInterval:
    indices = np.flatnonzero((elapsed_min >= start_min) & (elapsed_min <= end_min))
    dt_slice = np.diff(elapsed_min[indices]) if indices.size > 1 else np.empty((0,), dtype=np.float64)
    return _PreparedInterval(indices=indices, dt_slice=dt_slice)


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
    raw_table_rows: list[tuple[bool, str, str, str, np.ndarray, np.ndarray, float | None]] = []
    for index, row in enumerate(config.constraint_rows):
        enabled = bool(row.get("enabled", True))
        name = str(row.get("name", f"constraint_{index + 1}")) or f"constraint_{index + 1}"
        label = _constraint_row_chart_label(row, name)
        ctype = str(row.get("condition_type", "")).strip()
        row_threshold = _optional_float(row.get("threshold"))
        if not enabled:
            raw_table_rows.append(
                (False, name, label, ctype, np.empty((0,), dtype=np.int64), np.empty((0,), dtype=np.float64), row_threshold)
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
            raw_table_rows.append((True, name, label, ctype, iv.indices, iv.dt_slice, row_threshold))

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

    # Collect union of timeline indices where theta_s is ever evaluated
    theta_s_index_chunks: list[np.ndarray] = []
    raw_burn_indices: list[tuple[int, np.ndarray]] = []
    if needs_burn_sun_angle:
        for mv in maneuvers:
            mv_idx = np.flatnonzero((elapsed_min >= mv.start_min) & (elapsed_min <= mv.end_min))
            raw_burn_indices.append((mv.maneuver_index, mv_idx))
            if mv_idx.size > 0:
                theta_s_index_chunks.append(mv_idx)
        for enabled, _name, _label, ctype, row_idx, _dt, _row_th in raw_table_rows:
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
    for enabled, name, label, ctype, row_idx, dt_slice, row_th in raw_table_rows:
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
                indices=row_idx,
                dt_slice=dt_slice,
                theta_s_local_indices=local_idx,
                threshold=row_th,
                inclination_max_deg=row_inc_max,
            )
        )

    # Precompute attitude basis strictly on theta_s_union_indices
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

    inclinations: np.ndarray = timeline["inclinations"]
    inclination_deg = float(np.nanmax(inclinations)) if inclinations.size else 0.0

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
        positions_basis=positions_basis,
        positions_norm2=positions_norm2,
        positions_norm2_minus_r2=positions_norm2_minus_r2,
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

    # 1. Shadow flags for all N points x B candidates
    proj = plan.positions_basis @ c_ecef
    if config.shadow_model == SHADOW_MODEL_CYLINDRICAL:
        shadow = (proj < 0.0) & (plan.positions_norm2_minus_r2[:, np.newaxis] <= proj * proj)
    else:
        r_eff = _effective_shadow_radius(np.maximum(-proj, 0.0), config.shadow_model)
        perp2 = plan.positions_norm2[:, np.newaxis] - proj * proj
        shadow = (proj < 0.0) & (perp2 <= r_eff * r_eff)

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
                if row.indices.size > 1:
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
    shadow, _shadow_margin_m = _shadow_flags_and_margin(
        t0_utc,
        timeline,
        sun_vectors=sun_vectors,
        shadow_model=config.shadow_model,
    )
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
    all_theta_st_deg = np.empty((len(elapsed_min), 0), dtype=np.float64)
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

    first_orbit_shadow_min = _duration_where(elapsed_min, shadow, 0.0, config.first_orbit_end_min)
    longest_shadow_min = _longest_true_duration(elapsed_min, shadow)
    no_shadow_period_shadow_min = _duration_where(
        elapsed_min,
        shadow,
        config.no_shadow_start_min,
        config.no_shadow_end_min,
    )
    constraint_time_parameters = _constraint_time_parameters(maneuvers)
    table_no_shadow_duration_min = _no_shadow_rows_shadow_duration(
        config.constraint_rows,
        elapsed_min,
        shadow,
        constraint_time_parameters=constraint_time_parameters,
    )
    if table_no_shadow_duration_min is not None:
        no_shadow_period_shadow_min = table_no_shadow_duration_min
    separation_shadow_min = _leading_duration_where(elapsed_min, shadow, 0.0)
    min_burn_sun_margin_deg = float("inf")
    if needs_burn_sun_angle:
        min_burn_sun_margin_deg = _min_burn_sun_margin(
            elapsed_min,
            theta_s_deg,
            maneuvers,
            config.burn_sun_angle_max_deg,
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
        all_theta_st_deg=all_theta_st_deg,
        ground_elevation_deg=ground_elevation_deg,
        ground_theta_st_deg=ground_theta_st_deg,
        relay_theta_st_deg=relay_theta_st_deg,
        relay_alpha_deg=relay_alpha_deg,
        relay_beta_deg=relay_beta_deg,
        ground_covered=ground_covered,
        relay_covered=relay_covered,
        covered=covered,
        inclination_deg=inclination_deg,
        inclinations=inclinations,
        inclination_max_deg=config.inclination_max_deg,
        burn_sun_angle_max_deg=config.burn_sun_angle_max_deg,
        constraint_time_parameters=constraint_time_parameters,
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
                _has_contiguous_coverage(
                    elapsed_min,
                    covered,
                    config.tracking_min_duration_min,
                ),
                "tracking_arc",
                "测控连续弧段",
            ),
            _constraint_check(
                config.require_remote_tracking,
                _remote_tracking_ok(
                    elapsed_min,
                    covered,
                    maneuvers,
                    config,
                ),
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


def _constraint_checks_from_rows(
    rows: list[dict[str, Any]],
    *,
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    panel_sun_angles_deg: np.ndarray,
    all_theta_st_deg: np.ndarray,
    ground_elevation_deg: np.ndarray,
    ground_theta_st_deg: np.ndarray,
    relay_theta_st_deg: np.ndarray,
    relay_alpha_deg: np.ndarray,
    relay_beta_deg: np.ndarray,
    ground_covered: np.ndarray,
    relay_covered: np.ndarray,
    covered: np.ndarray,
    inclination_deg: float,
    burn_sun_angle_max_deg: float,
    constraint_time_parameters: dict[str, float],
    inclinations: np.ndarray | None = None,
    inclination_max_deg: float = 6.0,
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
            all_theta_st_deg=all_theta_st_deg,
            ground_elevation_deg=ground_elevation_deg,
            ground_theta_st_deg=ground_theta_st_deg,
            relay_theta_st_deg=relay_theta_st_deg,
            relay_alpha_deg=relay_alpha_deg,
            relay_beta_deg=relay_beta_deg,
            ground_covered=ground_covered,
            relay_covered=relay_covered,
            covered=covered,
            inclination_deg=inclination_deg,
            inclinations=inclinations,
            inclination_max_deg=inclination_max_deg,
            start_min=start_min,
            end_min=end_min,
            burn_sun_angle_max_deg=burn_sun_angle_max_deg,
        )
        if supported:
            checks.append(_constraint_check(True, passed, name, label))
    return checks


def _constraint_check(enabled: bool, passed: bool, name: str, label: str | None = None) -> dict[str, Any]:
    return {
        "enabled": bool(enabled),
        "passed": bool(passed),
        "name": str(name),
        "label": str(label or name),
    }


def _constraint_row_chart_label(row: dict[str, Any], name: str) -> str:
    condition_label = _constraint_condition_label(str(row.get("condition_type", "")))
    return f"{name} - {condition_label}" if condition_label else name


def _constraint_condition_label(condition_type: str) -> str:
    return {
        CONSTRAINT_TYPE_NO_SHADOW: "无地影",
        CONSTRAINT_TYPE_GROUND_VISIBLE: "地面站可见",
        CONSTRAINT_TYPE_RELAY_VISIBLE: "中继星可见",
        CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE: "地面站或中继星可见",
        CONSTRAINT_TYPE_THETA_S: "太阳角",
        CONSTRAINT_TYPE_INCLINATION: "倾角",
        CONSTRAINT_TYPE_GROUND_ELEVATION: "地面站可见",
        CONSTRAINT_TYPE_THETA_ST: "天线覆盖角",
        CONSTRAINT_TYPE_RELAY_ALPHA_ABS: "中继 alpha",
        CONSTRAINT_TYPE_RELAY_BETA_ABS: "中继 beta",
    }.get(condition_type, "")


def _evaluate_constraint_entry(
    row: dict[str, Any],
    *,
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    panel_sun_angles_deg: np.ndarray,
    all_theta_st_deg: np.ndarray,
    ground_elevation_deg: np.ndarray,
    ground_theta_st_deg: np.ndarray,
    relay_theta_st_deg: np.ndarray,
    relay_alpha_deg: np.ndarray,
    relay_beta_deg: np.ndarray,
    ground_covered: np.ndarray,
    relay_covered: np.ndarray,
    covered: np.ndarray,
    inclination_deg: float,
    start_min: float,
    end_min: float,
    burn_sun_angle_max_deg: float,
    inclinations: np.ndarray | None = None,
    inclination_max_deg: float = 6.0,
) -> tuple[bool, bool]:
    condition_type = str(row.get("condition_type", "")).strip()
    row_threshold = _optional_float(row.get("threshold"))
    mask = _time_mask(elapsed_min, start_min, end_min)
    if condition_type == CONSTRAINT_TYPE_NO_SHADOW:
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


def _compare_series(value: float, operator: str, threshold: float) -> bool:
    if operator == "<=":
        return float(value) <= threshold
    if operator == ">=":
        return float(value) >= threshold
    return False


def _time_mask(elapsed_min: np.ndarray, start_min: float, end_min: float) -> np.ndarray:
    return (elapsed_min >= start_min) & (elapsed_min <= end_min)


def _extract_angle_upper_limit(text: str, names: tuple[str, ...]) -> float | None:
    for name in names:
        match = re.search(rf"{re.escape(name)}<=(-?\d+(?:\.\d+)?)", text, flags=re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def _extract_angle_lower_limit(text: str, names: tuple[str, ...]) -> float | None:
    for name in names:
        match = re.search(rf"{re.escape(name)}>=(-?\d+(?:\.\d+)?)", text, flags=re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def _extract_abs_angle_upper_limit(text: str, names: tuple[str, ...]) -> float | None:
    for name in names:
        patterns = (
            rf"\|{re.escape(name)}\|<=(-?\d+(?:\.\d+)?)",
            rf"{re.escape(name)}<=(-?\d+(?:\.\d+)?)",
        )
        for pattern in patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return float(match.group(1))
    return None


def merge_launch_window_samples(samples: list[dict[str, Any]], config: LaunchWindowConfig) -> list[LaunchWindowResult]:
    return _merge_pass_samples(samples, config)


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

    # 把所有 launch_utc 一次性解析，避免内层循环重复解析造成 O(N²) 行为。
    parsed_launch_utc: list[datetime] = [
        parse_utc(str(sample["launch_utc"])) for sample in samples
    ]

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
        append_window(
            active_indices,
            leading_index=leading_idx,
            trailing_index=trailing_idx,
        )
    return windows


def _maneuver_intervals(strategy: dict[str, Any]) -> list[ManeuverInterval]:
    intervals: list[ManeuverInterval] = []
    maneuvers = strategy.get("maneuvers", [])
    if not isinstance(maneuvers, list):
        return intervals
    for item in maneuvers:
        if not isinstance(item, dict):
            continue
        start_min = float(item.get("Tn_start_min", 0.0))
        duration_min = float(item.get("burn_duration_min", 0.0))
        if duration_min > 0.0:
            maneuver_index = int(item.get("maneuver_index", len(intervals) + 1))
            intervals.append(
                ManeuverInterval(
                    start_min=start_min,
                    end_min=start_min + duration_min,
                    delta_deg=float(item.get("delta_deg", 0.0)),
                    dv_direction=_coerce_dv_direction(item.get("dv_direction", 1)),
                    maneuver_index=maneuver_index,
                )
            )
    return intervals


def _reference_t0_utc_from_strategy(strategy: dict[str, Any]) -> datetime | None:
    raw_epoch = strategy.get("t0_epoch") if isinstance(strategy, dict) else None
    if raw_epoch in (None, "") and isinstance(strategy, dict):
        raw_epoch = strategy.get("to_epoch")
    if raw_epoch in (None, ""):
        return None
    return parse_utc(str(raw_epoch))


def _coerce_dv_direction(value: object) -> int:
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return 1
    return parsed if parsed in {-1, 1} else 1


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


def _optional_float(value: object) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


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


def _body_plus_z_ecef_for_attitude(
    t0_utc: datetime,
    timeline: dict[str, Any],
    maneuvers: list[ManeuverInterval],
    sun_vectors_ecef: np.ndarray,
) -> np.ndarray:
    plus_z = -sun_vectors_ecef.copy()
    reference_plus_z: np.ndarray | None = timeline.get("thrust_plus_z_ecef")
    reference_mask: np.ndarray | None = timeline.get("thrust_attitude_mask")
    if reference_plus_z is not None and reference_mask is not None and bool(reference_mask.any()):
        plus_z[reference_mask] = reference_plus_z[reference_mask]
        return _normalize(plus_z)

    active_mask: np.ndarray | None = timeline.get("attitude_active_mask")
    if active_mask is None or not bool(active_mask.any()):
        # 无变轨/姿态需求 → 默认即指向反阳方向。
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
    plus_z[active_mask] = np.column_stack(
        (cos_g * x + sin_g * y, -sin_g * x + cos_g * y, z)
    )
    return _normalize(plus_z)


def _precompute_attitude_thrust(
    elapsed_min: np.ndarray,
    phases: list[str],
    inertial_states: np.ndarray,
    maneuvers: list[ManeuverInterval],
) -> tuple[np.ndarray, np.ndarray]:
    """在 timeline 构建阶段一次性算出每个采样点的姿态推力方向（ECI）。

    返回 ``(active_mask, thrust_eci)``，其中 ``thrust_eci`` 仅在 ``active_mask``
    位置上有效；非激活位置由 ``_body_plus_z_ecef_for_attitude`` 的反阳默认值
    填充。
    """

    n = int(elapsed_min.size)
    active = np.zeros(n, dtype=bool)
    thrust_eci = np.zeros((n, 3), dtype=np.float64)
    if n == 0:
        return active, thrust_eci

    # 阶段过滤：与原 _maneuver_for_time + 阶段判定保持完全一致语义。
    phase_array = np.asarray(phases, dtype=object)
    needs_attitude_phase = np.isin(phase_array, np.asarray(["settle", "orbit_control"]))

    # 把 maneuver 列表向量化成区间映射；保留首匹配语义。
    maneuver_idx = np.full(n, -1, dtype=np.int64)
    for j, maneuver in enumerate(maneuvers):
        in_range = (elapsed_min >= maneuver.start_min - 1e-9) & (
            elapsed_min <= maneuver.end_min + 1e-9
        )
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


def _gmst_rad_array(t0_utc: datetime, elapsed_min: np.ndarray) -> np.ndarray:
    """向量化版 GMST：与 ``_gmst_rad`` 数学公式严格一致，但接受 elapsed_min 数组。"""

    jd = _julian_date(t0_utc) + elapsed_min / 1440.0
    t = (jd - 2451545.0) / 36525.0
    gmst_deg = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * t * t
        - (t * t * t) / 38710000.0
    )
    return np.deg2rad(np.mod(gmst_deg, 360.0))


def _maneuver_for_time(minute: float, maneuvers: list[ManeuverInterval]) -> ManeuverInterval | None:
    for maneuver in maneuvers:
        if maneuver.start_min - 1e-9 <= minute <= maneuver.end_min + 1e-9:
            return maneuver
    return None


def _theta_st_matrix(
    positions_ecef_m: np.ndarray,
    plus_z_ecef: np.ndarray,
    asset_positions_ecef_m: np.ndarray,
) -> np.ndarray:
    return _theta_st_matrix_from_los(_los_unit_matrix(positions_ecef_m, asset_positions_ecef_m), plus_z_ecef)


def _los_unit_matrix(positions_ecef_m: np.ndarray, asset_positions_ecef_m: np.ndarray) -> np.ndarray:
    if len(asset_positions_ecef_m) == 0:
        return _empty_los_matrix(len(positions_ecef_m))
    return _normalize(asset_positions_ecef_m[np.newaxis, :, :] - positions_ecef_m[:, np.newaxis, :])


def _empty_los_matrix(row_count: int) -> np.ndarray:
    return np.empty((row_count, 0, 3), dtype=np.float64)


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


def _best_theta_st_deg(theta_st_deg: np.ndarray) -> np.ndarray:
    if theta_st_deg.size == 0:
        return np.full(theta_st_deg.shape[0] if theta_st_deg.ndim == 2 else 0, 180.0, dtype=np.float64)
    return np.nanmin(theta_st_deg, axis=1)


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
) -> np.ndarray:
    """Return boolean matrix (N, M_relay) True where spacecraft-to-relay LOS intersects Earth."""
    if len(relay_positions_ecef_m) == 0 or len(positions_ecef_m) == 0:
        return np.zeros((len(positions_ecef_m), len(relay_positions_ecef_m)), dtype=bool)
    p = positions_ecef_m[:, np.newaxis, :]
    d = relay_positions_ecef_m[np.newaxis, :, :] - p
    d_norm2 = np.maximum(np.sum(d * d, axis=2), 1e-12)
    t = np.clip(-np.sum(p * d, axis=2) / d_norm2, 0.0, 1.0)
    closest = p + t[:, :, np.newaxis] * d
    return np.sum(closest * closest, axis=2) < (EARTH_RADIUS_M * EARTH_RADIUS_M)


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


def _relay_velocity_direction_ecef(relay_positions_ecef_m: np.ndarray) -> np.ndarray:
    radial = _normalize(relay_positions_ecef_m)
    earth_axis = np.tile(np.asarray([[0.0, 0.0, 1.0]], dtype=np.float64), (len(relay_positions_ecef_m), 1))
    east = np.cross(earth_axis, radial)
    norms = np.linalg.norm(east, axis=1, keepdims=True)
    fallback = np.cross(np.tile(np.asarray([[1.0, 0.0, 0.0]], dtype=np.float64), (len(relay_positions_ecef_m), 1)), radial)
    east = np.where(norms > 1e-12, east, fallback)
    return _normalize(east)


def _asset_window_rule_ok(
    mask: np.ndarray,
    *,
    theta_st_deg: np.ndarray,
    elevation_deg: np.ndarray | None,
    alpha_deg: np.ndarray | None,
    beta_deg: np.ndarray | None,
    theta_st_limit: float | None,
    elevation_limit: float | None,
    alpha_limit: float | None,
    beta_limit: float | None,
) -> bool:
    if not mask.any():
        return True
    if theta_st_deg.ndim != 2 or theta_st_deg.shape[1] == 0:
        return False
    valid = np.ones(theta_st_deg.shape, dtype=bool)
    if theta_st_limit is not None:
        valid &= theta_st_deg <= theta_st_limit
    if elevation_limit is not None:
        if elevation_deg is None or elevation_deg.shape != theta_st_deg.shape:
            return False
        valid &= elevation_deg >= elevation_limit
    if alpha_limit is not None:
        if alpha_deg is None or alpha_deg.shape != theta_st_deg.shape:
            return False
        valid &= np.abs(alpha_deg) <= alpha_limit
    if beta_limit is not None:
        if beta_deg is None or beta_deg.shape != theta_st_deg.shape:
            return False
        valid &= np.abs(beta_deg) <= beta_limit
    return bool(np.all(np.any(valid[mask], axis=1)))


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
) -> tuple[np.ndarray, np.ndarray]:
    elapsed_min: np.ndarray = timeline["elapsed_min"]
    positions: np.ndarray = timeline["positions"]
    if sun_vectors is None:
        sun_vectors = _sun_unit_ecef_for_elapsed(t0_utc, elapsed_min)
    projections = np.sum(positions * sun_vectors, axis=1)
    perpendicular = positions - projections[:, np.newaxis] * sun_vectors
    r_eff = _effective_shadow_radius(np.maximum(-projections, 0.0), shadow_model)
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
    return left_t + fraction * (right_t - left_t)


def _duration_where(elapsed_min: np.ndarray, flags: np.ndarray, start_min: float, end_min: float) -> float:
    mask = (elapsed_min >= start_min) & (elapsed_min <= end_min)
    return _flag_duration(elapsed_min[mask], flags[mask])


def _no_shadow_rows_shadow_duration(
    rows: list[dict[str, Any]],
    elapsed_min: np.ndarray,
    shadow: np.ndarray,
    *,
    constraint_time_parameters: dict[str, float],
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
    return sum(_duration_where(elapsed_min, shadow, start_min, end_min) for start_min, end_min in merged)


def _leading_duration_where(elapsed_min: np.ndarray, flags: np.ndarray, start_min: float) -> float:
    mask = elapsed_min >= start_min
    times = elapsed_min[mask]
    values = flags[mask]
    if times.size == 0 or not bool(values[0]):
        return 0.0
    false_indices = np.flatnonzero(~values)
    end_index = int(false_indices[0]) if false_indices.size else times.size - 1
    return float(times[end_index] - times[0])


def _flag_duration(times: np.ndarray, flags: np.ndarray) -> float:
    if times.size <= 1:
        return 0.0
    values = np.asarray(flags, dtype=bool)
    intervals = values[:-1] | values[1:]
    if not bool(intervals.any()):
        return 0.0
    return float(np.sum(np.diff(times)[intervals]))


def _has_contiguous_coverage(times: np.ndarray, covered: np.ndarray, required_min: float) -> bool:
    return _longest_true_duration(times, covered) + 1e-9 >= required_min


def _max_gap_without_coverage(times: np.ndarray, covered: np.ndarray) -> float:
    return _longest_true_duration(times, ~covered)


def _longest_true_duration(times: np.ndarray, flags: np.ndarray) -> float:
    if times.size <= 1:
        return 0.0
    values = np.asarray(flags, dtype=bool)
    intervals = values[:-1] & values[1:]
    if not bool(intervals.any()):
        return 0.0
    padded = np.concatenate(([False], intervals, [False]))
    change_indices = np.flatnonzero(padded[1:] != padded[:-1])
    starts = change_indices[0::2]
    ends = change_indices[1::2]
    cumulative = np.concatenate(([0.0], np.cumsum(np.diff(times))))
    return float(np.max(cumulative[ends] - cumulative[starts]))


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


def _normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)


def _in_earth_shadow(position_ecef_m: np.ndarray, sun_unit_ecef: np.ndarray) -> bool:
    projection = float(np.dot(position_ecef_m, sun_unit_ecef))
    if projection >= 0.0:
        return False
    perpendicular = position_ecef_m - projection * sun_unit_ecef
    return float(np.linalg.norm(perpendicular)) <= EARTH_RADIUS_M


def _sun_unit_ecef(epoch_utc: datetime) -> np.ndarray:
    sun_eci = _sun_unit_eci(epoch_utc)
    theta = _gmst_rad(epoch_utc)
    cos_theta = math.cos(theta)
    sin_theta = math.sin(theta)
    x, y, z = sun_eci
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


def _sun_unit_eci(epoch_utc: datetime) -> np.ndarray:
    jd = _julian_date(epoch_utc)
    n = jd - 2451545.0
    mean_longitude = math.radians((280.460 + 0.9856474 * n) % 360.0)
    mean_anomaly = math.radians((357.528 + 0.9856003 * n) % 360.0)
    ecliptic_longitude = mean_longitude + math.radians(1.915) * math.sin(mean_anomaly) + math.radians(0.020) * math.sin(2.0 * mean_anomaly)
    obliquity = math.radians(23.439 - 0.0000004 * n)
    vector = np.asarray(
        [
            math.cos(ecliptic_longitude),
            math.cos(obliquity) * math.sin(ecliptic_longitude),
            math.sin(obliquity) * math.sin(ecliptic_longitude),
        ],
        dtype=np.float64,
    )
    return vector / np.linalg.norm(vector)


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
