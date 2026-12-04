"""Configuration models, presets, normalization, and time-expression helpers for Launch Window CLI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import math
import re
from typing import Any

from smart.services.time_utils import format_utc, parse_utc

EARTH_RADIUS_M = 6_378_140.0
EARTH_FLATTENING = 1.0 / 298.257223563
EARTH_POLAR_RADIUS_M = EARTH_RADIUS_M * (1.0 - EARTH_FLATTENING)
EARTH_OBLATE_Z_SCALE = 1.0 / (1.0 - EARTH_FLATTENING)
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
_STATION_CN_LABELS = {v: k for k, v in _TRACKING_ASSET_NAME_ALIASES.items()}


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
    use_oblate_earth_shadow: bool = False
    interpolate_shadow_boundaries: bool = False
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
        "use_oblate_earth_shadow": False,
        "interpolate_shadow_boundaries": False,
        "use_geodetic_station_normal": False,
        "check_relay_earth_occlusion": False,
        "constraint_rows": default_constraint_rows(),
        "ground_station_presets": default_ground_station_presets(),
        "relay_satellite_presets": default_relay_satellite_presets(),
        "custom_ground_stations": [],
        "custom_relay_satellites": [],
    }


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


def _optional_float(value: object) -> float | None:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _constraint_time_parameters(maneuvers: list[ManeuverInterval]) -> dict[str, float]:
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
        if saw_token and not sign_text:
            raise ValueError(f"missing +/- operator in expression {text!r}")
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


def _normalize_burn_sun_axis(value: object) -> str:
    text = str(value).strip().lower().replace(" ", "").replace("-", "_")
    if text in {"plus_z", "+z", "z+", "satellite+z", "卫星+z轴", "卫星+z"}:
        return BURN_SUN_AXIS_PLUS_Z
    if text in {"minus_z", "_z", "-z", "z_", "satellite_z", "satellite-z", "卫星_z轴", "卫星-z轴", "卫星_z", "卫星-z"}:
        return BURN_SUN_AXIS_MINUS_Z
    return BURN_SUN_AXIS_MINUS_Z


def _normalize_shadow_model(value: object) -> str:
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text in _VALID_SHADOW_MODELS:
        return text
    return SHADOW_MODEL_CYLINDRICAL


def normalize_launch_window_config(payload: dict[str, Any] | None) -> dict[str, Any]:
    defaults = default_launch_window_config()
    source = payload if isinstance(payload, dict) else {}
    result = dict(defaults)
    bool_keys = {
        "refine_window_boundaries",
        "use_oblate_earth_shadow",
        "interpolate_shadow_boundaries",
        "use_geodetic_station_normal",
        "check_relay_earth_occlusion",
    }
    for key in defaults:
        if key not in source:
            continue
        if key in {"start_utc", "end_utc"}:
            result[key] = format_utc(str(source[key]))
        elif key == "constraint_rows":
            result[key] = _normalize_constraint_rows(source.get(key))
        elif key == "ground_station_presets":
            result[key] = _normalize_tracking_asset_rows(
                source.get(key),
                default_ground_station_presets(),
                asset_type="ground",
            )
        elif key == "custom_ground_stations":
            result[key] = _normalize_tracking_asset_rows(source.get(key), [], asset_type="ground")
        elif key == "relay_satellite_presets":
            result[key] = _normalize_tracking_asset_rows(
                source.get(key),
                default_relay_satellite_presets(),
                asset_type="relay",
            )
        elif key == "custom_relay_satellites":
            result[key] = _normalize_tracking_asset_rows(source.get(key), [], asset_type="relay")
        elif key == "burn_sun_axis":
            result[key] = _normalize_burn_sun_axis(source[key])
        elif key == "shadow_model":
            result[key] = _normalize_shadow_model(source[key])
        elif key.startswith("require_") or key in bool_keys:
            result[key] = bool(source[key])
        else:
            result[key] = float(source[key])
    return result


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
                        threshold=_optional_float(item.get("threshold")),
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
        row["threshold"] = _optional_float(raw_threshold)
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
        rows.append(_structured_constraint_row(name, start_min, end_min, CONSTRAINT_TYPE_THETA_S, enabled=enabled))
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
        for pattern in (
            rf"\|{re.escape(name)}\|<=(-?\d+(?:\.\d+)?)",
            rf"{re.escape(name)}<=(-?\d+(?:\.\d+)?)",
        ):
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return float(match.group(1))
    return None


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


def tracking_asset_cn_label(name: str) -> str:
    return _STATION_CN_LABELS.get(name, name)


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


def default_tracking_assets() -> list[TrackingAsset]:
    config = config_from_payload(default_launch_window_config())
    return tracking_assets_from_config(config)


def _coerce_dv_direction(value: object) -> int:
    try:
        parsed = int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1
    return parsed if parsed in {-1, 1} else 1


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


def parse_maneuver_intervals(strategy: dict[str, Any]) -> list[ManeuverInterval]:
    """Parse maneuver burn intervals from a maneuver strategy JSON object."""
    return _maneuver_intervals(strategy)


def _reference_t0_utc_from_strategy(strategy: dict[str, Any]) -> datetime | None:
    raw_epoch = strategy.get("t0_epoch") if isinstance(strategy, dict) else None
    if raw_epoch in (None, "") and isinstance(strategy, dict):
        raw_epoch = strategy.get("to_epoch")
    if raw_epoch in (None, ""):
        return None
    return parse_utc(str(raw_epoch))


def reference_t0_utc_from_strategy(strategy: dict[str, Any]) -> datetime | None:
    """Extract the reference t0 UTC epoch from a maneuver strategy JSON object."""
    return _reference_t0_utc_from_strategy(strategy)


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


def _constraint_row_chart_label(row: dict[str, Any], name: str) -> str:
    condition_label = _constraint_condition_label(str(row.get("condition_type", "")))
    return f"{name} - {condition_label}" if condition_label else name
