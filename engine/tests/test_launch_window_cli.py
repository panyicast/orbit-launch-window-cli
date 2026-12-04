"""Unit and F4 regression tests for the standalone Launch Window CLI."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ENGINE_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = ENGINE_DIR.parent
PRESETS_F4 = PROJECT_ROOT / "presets" / "F4"

if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import engine_cli  # noqa: E402


def _run_cli_subprocess(tmp_path: Path, command: str, payload: dict) -> tuple[list[dict], dict]:
    req_file = tmp_path / f"req_{command}.json"
    req_file.write_text(json.dumps({"command": command, "payload": payload}, ensure_ascii=False), encoding="utf-8")
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    proc = subprocess.run(
        [sys.executable, str(ENGINE_DIR / "engine_cli.py"), "--request-file", str(req_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(tmp_path),
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    progress: list[dict] = []
    result: dict | None = None
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        evt = json.loads(line)
        if evt.get("type") == "progress":
            progress.append(evt)
        elif evt.get("type") == "result":
            result = evt
    assert result is not None and result.get("ok") is True, f"stdout={proc.stdout}"
    return progress, result["data"]


def test_health_and_defaults(tmp_path: Path) -> None:
    _, health = _run_cli_subprocess(tmp_path, "health", {})
    assert health["service"] == "launch_window_cli"
    assert health["numpy_version"]
    assert health["presets_available"] is True

    _, defaults = _run_cli_subprocess(tmp_path, "defaults", {})
    assert "launch_window" in defaults
    assert defaults["f4_preset"] is not None
    assert "launch_window" in defaults["f4_preset"]
    assert "maneuver_strategy" in defaults["f4_preset"]
    assert Path(defaults["f4_preset"]["orbit_history_csv"]).is_file()


def test_f4_launch_window_scan_and_artifacts(tmp_path: Path) -> None:
    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"
    assert orbit_csv.is_file()

    lw_dir = tmp_path / "lw_out"
    progress, lw_res = _run_cli_subprocess(
        tmp_path,
        "launch_window",
        {
            "orbit_history_csv": str(orbit_csv),
            "maneuver_strategy": f4_strategy,
            "launch_window_config": f4_lw,
            "output_dir": str(lw_dir),
        },
    )
    assert len(progress) >= 2
    windows = lw_res["windows"]
    assert len(windows) == 4
    assert windows[0]["window_start_bj"].startswith("2026-05-15 15:1")
    assert windows[0]["window_end_bj"].startswith("2026-05-15 17:")
    assert 100.0 <= windows[0]["duration_min"] <= 125.0
    assert windows[0]["first_orbit_shadow_min"] > 0.0

    results_csv = Path(lw_res["results_csv"])
    samples_csv = Path(lw_res["samples_csv"])
    assert results_csv.is_file()
    assert samples_csv.is_file()
    with results_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        csv_rows = list(csv.reader(handle))
    assert csv_rows[0] == engine_cli.LAUNCH_WINDOW_RESULT_HEADERS
    assert len(csv_rows) == 5

    assert len(lw_res["gantt_rows"]) >= 2
    assert lw_res["gantt_rows"][0]["label"] == "发射窗口计算结果"
    assert len(lw_res["gantt_rows"][0]["segments"]) == 4


def test_maneuver_strategy_path_input_and_invalid_command(tmp_path: Path) -> None:
    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    # Short 6-hour scan window to quickly verify path-based maneuver_strategy loading
    short_lw = dict(f4_lw)
    short_lw["start_utc"] = "2026-05-15T07:00:00Z"
    short_lw["end_utc"] = "2026-05-15T13:00:00Z"

    res = engine_cli.dispatch_request(
        {
            "command": "launch_window",
            "payload": {
                "orbit_history_csv": str(PRESETS_F4 / "full_orbit_history.csv"),
                "maneuver_strategy": str(PRESETS_F4 / "maneuver_strategy.json"),
                "launch_window_config": short_lw,
                "output_dir": str(tmp_path / "short_lw"),
            },
        }
    )
    assert len(res["windows"]) == 1
    assert res["samples_count"] > 100

    with pytest.raises(ValueError, match="Unsupported launch-window engine command"):
        engine_cli.dispatch_request({"command": "maneuver_plan", "payload": {}})


def test_serve_mode_persistent_ndjson(tmp_path: Path) -> None:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    proc = subprocess.Popen(
        [sys.executable, str(ENGINE_DIR / "engine_cli.py"), "--serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(tmp_path),
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for req in (
            {"id": "req-1", "command": "health", "payload": {}},
            {"id": "req-2", "command": "defaults", "payload": {}},
            {"id": "req-3", "command": "shutdown", "payload": {}},
        ):
            proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        lines = [json.loads(line) for line in proc.stdout.read().splitlines() if line.strip()]
        proc.wait(timeout=15)
        assert proc.returncode == 0
        results = [item for item in lines if item.get("type") == "result"]
        assert [r["id"] for r in results] == ["req-1", "req-2", "req-3"]
        assert all(r["ok"] is True for r in results)
        assert results[0]["data"]["service"] == "launch_window_cli"
        assert "launch_window" in results[1]["data"]
        assert results[2]["data"]["shutdown"] is True
    finally:
        if proc.poll() is None:
            proc.kill()


def test_batch_evaluator_matches_scalar_across_modes() -> None:
    from datetime import timedelta
    from smart.services import launch_window as lw
    from smart.services.time_utils import parse_utc

    f4_lw_dict = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"

    cfg = lw.config_from_payload(f4_lw_dict)
    assets = lw.tracking_assets_from_config(cfg)
    maneuvers = lw.parse_maneuver_intervals(f4_strategy)
    ref_t0 = lw.reference_t0_utc_from_strategy(f4_strategy)

    base_t0 = parse_utc("2026-05-15T07:35:00Z")
    t0_epochs = [base_t0 + timedelta(minutes=37 * i) for i in range(12)]

    # 1. Standard F4 table mode with reference ECEF thrust attitude
    timeline_ref = lw.build_orbit_timeline(orbit_csv, assets, maneuvers=maneuvers, reference_t0_utc=ref_t0)
    plan_ref = lw.prepare_scan_plan(timeline_ref, maneuvers, cfg, jd_ref=lw._julian_date(t0_epochs[len(t0_epochs) // 2]))
    batch_ref = lw.evaluate_epochs_batch(t0_epochs, plan=plan_ref)

    for ep, (b_ok, b_metrics, b_fail) in zip(t0_epochs, batch_ref):
        s_ok, s_metrics, s_fail = lw._evaluate_candidate(ep, timeline=timeline_ref, maneuvers=maneuvers, config=cfg)
        assert b_ok == s_ok
        assert b_fail == s_fail
        assert b_metrics["constraint_results"] == s_metrics["constraint_results"]
        for key in (
            "first_orbit_shadow_min",
            "no_shadow_period_shadow_min",
            "separation_shadow_min",
            "longest_shadow_min",
            "max_tracking_gap_min",
            "min_burn_sun_margin_deg",
        ):
            assert abs(float(b_metrics[key]) - float(s_metrics[key])) <= 1e-5, f"mismatch on {key} at {ep}"

    # 2. Fallback ECI thrust attitude mode (no saved/reference thrust_plus_z_ecef) + minus_z axis
    timeline_eci = dict(timeline_ref)
    timeline_eci["thrust_plus_z_ecef"] = None
    timeline_eci["thrust_attitude_mask"] = timeline_ref["thrust_attitude_mask"] & False
    cfg_minus = lw.config_from_payload({**f4_lw_dict, "burn_sun_axis": "minus_z"})
    plan_eci = lw.prepare_scan_plan(timeline_eci, maneuvers, cfg_minus, jd_ref=lw._julian_date(t0_epochs[0]))
    batch_eci = lw.evaluate_epochs_batch(t0_epochs[:6], plan=plan_eci)
    for ep, (b_ok, b_metrics, b_fail) in zip(t0_epochs[:6], batch_eci):
        s_ok, s_metrics, s_fail = lw._evaluate_candidate(ep, timeline=timeline_eci, maneuvers=maneuvers, config=cfg_minus)
        assert b_ok == s_ok
        assert b_fail == s_fail
        assert abs(float(b_metrics["min_burn_sun_margin_deg"]) - float(s_metrics["min_burn_sun_margin_deg"])) <= 1e-5

    # 3. Legacy check mode (empty constraint_rows)
    cfg_legacy = lw.config_from_payload({**f4_lw_dict, "constraint_rows": []})
    plan_legacy = lw.prepare_scan_plan(timeline_ref, maneuvers, cfg_legacy, jd_ref=lw._julian_date(t0_epochs[0]))
    batch_legacy = lw.evaluate_epochs_batch(t0_epochs[:6], plan=plan_legacy)
    for ep, (b_ok, b_metrics, b_fail) in zip(t0_epochs[:6], batch_legacy):
        s_ok, s_metrics, s_fail = lw._evaluate_candidate(ep, timeline=timeline_ref, maneuvers=maneuvers, config=cfg_legacy)
        assert b_ok == s_ok
        assert b_fail == s_fail
        assert b_metrics["constraint_results"] == s_metrics["constraint_results"]


def test_merge_gantt_rows_single_pass() -> None:
    samples = [
        {
            "launch_utc": "2026-05-15T07:00:00Z",
            "ok": True,
            "constraint_results": [
                {"name": "C1", "passed": True, "enabled": True},
                {"name": "C2", "passed": False, "enabled": False},
            ],
        },
        {
            "launch_utc": "2026-05-15T07:10:00Z",
            "ok": False,
            "constraint_results": [
                {"name": "C1", "passed": True, "enabled": True},
                {"name": "C3", "passed": True, "enabled": True},
            ],
        },
        {
            "launch_utc": "2026-05-15T07:20:00Z",
            "ok": True,
            "constraint_results": [
                {"name": "C1", "passed": False, "enabled": True},
                {"name": "C3", "passed": True, "enabled": True},
            ],
        },
    ]
    rows = engine_cli._merge_gantt_rows(samples)
    assert [r["label"] for r in rows] == ["发射窗口计算结果", "C1", "C3"]
    assert len(rows[0]["segments"]) == 2
    assert rows[0]["segments"][0]["duration_min"] == 10.0
    assert rows[1]["segments"][0]["duration_min"] == 20.0
    assert rows[2]["segments"][0]["duration_min"] == 20.0
    assert engine_cli._merge_gantt_rows([]) == []


def test_min_window_duration_and_boundary_bisection() -> None:
    from datetime import timedelta
    from smart.services import launch_window as lw
    from smart.services.time_utils import parse_utc

    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"

    base_short = {
        **f4_lw,
        "start_utc": "2026-05-15T07:00:00Z",
        "end_utc": "2026-05-15T10:00:00Z",
    }

    # 1. min_window_duration_min filters out windows shorter than threshold
    wins_filtered, _ = lw.compute_launch_windows(
        orbit_history_csv=orbit_csv,
        maneuver_strategy=f4_strategy,
        config=lw.config_from_payload({**base_short, "sample_step_min": 5.0, "min_window_duration_min": 130.0}),
    )
    assert len(wins_filtered) == 0

    # 2. Coarse 10-min scan + boundary bisection matches fine 0.5-min scan closely
    cfg_coarse_ref = lw.config_from_payload(
        {
            **base_short,
            "sample_step_min": 10.0,
            "min_window_duration_min": 60.0,
            "refine_window_boundaries": True,
            "boundary_refine_tol_s": 2.0,
        }
    )
    wins_ref, _ = lw.compute_launch_windows(
        orbit_history_csv=orbit_csv,
        maneuver_strategy=f4_strategy,
        config=cfg_coarse_ref,
    )
    assert len(wins_ref) == 1
    w_ref = wins_ref[0]

    cfg_fine = lw.config_from_payload({**base_short, "sample_step_min": 0.5, "min_window_duration_min": 60.0})
    wins_fine, _ = lw.compute_launch_windows(
        orbit_history_csv=orbit_csv,
        maneuver_strategy=f4_strategy,
        config=cfg_fine,
    )
    assert len(wins_fine) == 1
    w_fine = wins_fine[0]

    ref_start = parse_utc(w_ref.window_start_utc)
    ref_end = parse_utc(w_ref.window_end_utc)
    fine_start = parse_utc(w_fine.window_start_utc)
    fine_end = parse_utc(w_fine.window_end_utc)
    assert abs((ref_start - fine_start).total_seconds()) <= 45.0
    assert abs((ref_end - fine_end).total_seconds()) <= 45.0

    # Check exact pass/fail transition around refined boundaries
    assets = lw.tracking_assets_from_config(cfg_coarse_ref)
    maneuvers = lw.parse_maneuver_intervals(f4_strategy)
    ref_t0 = lw.reference_t0_utc_from_strategy(f4_strategy)
    timeline = lw.build_orbit_timeline(orbit_csv, assets, maneuvers=maneuvers, reference_t0_utc=ref_t0)
    plan = lw.prepare_scan_plan(timeline, maneuvers, cfg_coarse_ref)
    rd = timedelta(seconds=cfg_coarse_ref.rocket_flight_time_s)
    probe = lw.evaluate_epochs_batch(
        [
            ref_start - timedelta(seconds=5) + rd,
            ref_start + rd,
            ref_end + rd,
            ref_end + timedelta(seconds=5) + rd,
        ],
        plan=plan,
    )
    assert [item[0] for item in probe] == [False, True, True, False]


def test_high_fidelity_models_and_custom_constraints() -> None:
    from datetime import timedelta
    import numpy as np
    from smart.services import launch_window as lw
    from smart.services.time_utils import parse_utc

    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"
    maneuvers = lw.parse_maneuver_intervals(f4_strategy)
    ref_t0 = lw.reference_t0_utc_from_strategy(f4_strategy)

    # 1. Relay Earth occlusion geometric unit check
    relay_pos = np.asarray([[42_164_000.0, 0.0, 0.0]], dtype=np.float64)
    sc_positions = np.asarray(
        [
            [7_000_000.0, 0.0, 0.0],    # same side as relay -> visible
            [-7_000_000.0, 0.0, 0.0],   # opposite side behind Earth -> occluded
        ],
        dtype=np.float64,
    )
    occ = lw._relay_earth_occlusion_matrix(sc_positions, relay_pos)
    assert occ.tolist() == [[False], [True]]

    # 2. Geodetic station normal vs geocentric normal produces expected ~0.1-0.2 deg difference at mid-latitude
    cfg_geo = lw.config_from_payload(
        {
            **f4_lw,
            "use_geodetic_station_normal": True,
            "check_relay_earth_occlusion": True,
        }
    )
    assets = lw.tracking_assets_from_config(cfg_geo)
    tl_default = lw.build_orbit_timeline(orbit_csv, assets, maneuvers=maneuvers, reference_t0_utc=ref_t0)
    tl_geo = lw.build_orbit_timeline(
        orbit_csv,
        assets,
        maneuvers=maneuvers,
        reference_t0_utc=ref_t0,
        use_geodetic_station_normal=True,
        check_relay_earth_occlusion=True,
    )
    elev_diff = np.max(np.abs(tl_geo["ground_elevation_deg"] - tl_default["ground_elevation_deg"]))
    assert 0.05 <= float(elev_diff) <= 0.30

    # 3. Conical umbra <= cylindrical <= conical penumbra shadow duration, and batch matches scalar
    t0_probe = parse_utc("2026-05-15T07:35:00Z")
    durations = {}
    for model in (lw.SHADOW_MODEL_CONICAL_UMBRA, lw.SHADOW_MODEL_CYLINDRICAL, lw.SHADOW_MODEL_CONICAL_PENUMBRA):
        cfg_m = lw.config_from_payload({**f4_lw, "shadow_model": model})
        plan_m = lw.prepare_scan_plan(tl_geo, maneuvers, cfg_m, jd_ref=lw._julian_date(t0_probe))
        b_ok, b_metrics, b_fail = lw.evaluate_epochs_batch([t0_probe], plan=plan_m)[0]
        s_ok, s_metrics, s_fail = lw._evaluate_candidate(t0_probe, timeline=tl_geo, maneuvers=maneuvers, config=cfg_m)
        assert b_ok == s_ok and b_fail == s_fail
        assert abs(b_metrics["longest_shadow_min"] - s_metrics["longest_shadow_min"]) <= 1e-6
        assert abs(b_metrics["first_orbit_shadow_min"] - s_metrics["first_orbit_shadow_min"]) <= 1e-6
        durations[model] = b_metrics["longest_shadow_min"]
    assert durations[lw.SHADOW_MODEL_CONICAL_UMBRA] <= durations[lw.SHADOW_MODEL_CYLINDRICAL] <= durations[lw.SHADOW_MODEL_CONICAL_PENUMBRA]

    # 4. Inclination table constraint + per-row custom threshold + multi-failure list
    custom_rows = list(f4_lw["constraint_rows"]) + [
        {
            "enabled": True,
            "name": "最大倾角限制",
            "start_min": 0.0,
            "end_min": 500.0,
            "condition_type": lw.CONSTRAINT_TYPE_INCLINATION,
            "operator": "<=",
            "threshold": 10.0,
            "asset_scope": "all",
        }
    ]
    cfg_custom = lw.config_from_payload({**f4_lw, "constraint_rows": custom_rows})
    assert cfg_custom.constraint_rows[-1]["threshold"] == 10.0
    plan_c = lw.prepare_scan_plan(tl_default, maneuvers, cfg_custom, jd_ref=lw._julian_date(t0_probe))
    b_ok, b_m, b_fail = lw.evaluate_epochs_batch([t0_probe + timedelta(minutes=30)], plan=plan_c)[0]
    s_ok, s_m, s_fail = lw._evaluate_candidate(t0_probe + timedelta(minutes=30), timeline=tl_default, maneuvers=maneuvers, config=cfg_custom)
    assert b_ok is False and s_ok is False
    assert b_fail == s_fail == "最大倾角限制"
    assert "最大倾角限制" in b_m["failed_constraints"]
    assert b_m["failed_constraints"] == s_m["failed_constraints"]


def test_oblate_earth_shadow_and_interpolated_boundaries() -> None:
    import numpy as np
    from smart.services import launch_window as lw
    from smart.services.time_utils import parse_utc

    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"
    maneuvers = lw.parse_maneuver_intervals(f4_strategy)
    ref_t0 = lw.reference_t0_utc_from_strategy(f4_strategy)
    assets = lw.tracking_assets_from_config(lw.config_from_payload(f4_lw))

    # 1. Exact geometric verification of WGS84 oblate Earth shadow vs spherical Earth
    # Polar point 10 km above polar radius (b + 10 km < a): inside spherical cylinder, outside WGS84 ellipsoid!
    polar_point = np.asarray([[-10_000_000.0, 0.0, lw.EARTH_POLAR_RADIUS_M + 10_000.0]], dtype=np.float64)
    sun_x = np.asarray([[1.0, 0.0, 0.0]], dtype=np.float64)
    dummy_tl = {"elapsed_min": np.asarray([0.0]), "positions": polar_point}
    t0_probe = parse_utc("2026-05-15T07:35:00Z")

    sh_sphere, margin_sphere = lw._shadow_flags_and_margin(
        t0_probe, dummy_tl, sun_vectors=sun_x, use_oblate_earth_shadow=False
    )
    sh_oblate, margin_oblate = lw._shadow_flags_and_margin(
        t0_probe, dummy_tl, sun_vectors=sun_x, use_oblate_earth_shadow=True
    )
    assert bool(sh_sphere[0]) is True and float(margin_sphere[0]) < 0.0
    assert bool(sh_oblate[0]) is False and float(margin_oblate[0]) > 0.0

    # 2. Batch vs scalar equivalence with oblate + conical + zero-crossing interpolation enabled together
    cfg_hi_fi = lw.config_from_payload(
        {
            **f4_lw,
            "shadow_model": lw.SHADOW_MODEL_CONICAL_PENUMBRA,
            "use_oblate_earth_shadow": True,
            "interpolate_shadow_boundaries": True,
            "use_geodetic_station_normal": True,
            "check_relay_earth_occlusion": True,
        }
    )
    tl = lw.build_orbit_timeline(
        orbit_csv,
        assets,
        maneuvers=maneuvers,
        reference_t0_utc=ref_t0,
        use_geodetic_station_normal=True,
        check_relay_earth_occlusion=True,
        use_oblate_earth=True,
    )
    plan = lw.prepare_scan_plan(tl, maneuvers, cfg_hi_fi, jd_ref=lw._julian_date(t0_probe))
    b_ok, b_m, b_fail = lw.evaluate_epochs_batch([t0_probe], plan=plan)[0]
    s_ok, s_m, s_fail = lw._evaluate_candidate(t0_probe, timeline=tl, maneuvers=maneuvers, config=cfg_hi_fi)
    assert b_ok == s_ok and b_fail == s_fail
    for key in ("first_orbit_shadow_min", "no_shadow_period_shadow_min", "separation_shadow_min", "longest_shadow_min"):
        assert abs(float(b_m[key]) - float(s_m[key])) <= 1e-5, f"mismatch on {key}"
    # Zero-crossing interpolated longest shadow should have sub-minute fractional precision
    assert abs(b_m["longest_shadow_min"] - round(b_m["longest_shadow_min"])) > 1e-3

    # 3. Verify webui/server.py has zero private lw_svc._ couplings
    server_src = (PROJECT_ROOT / "webui" / "server.py").read_text(encoding="utf-8")
    assert "lw_svc._" not in server_src


def test_config_normalization_disabled_assets_and_fine_step_scan_end(tmp_path: Path) -> None:
    from smart.services import launch_window as lw
    from smart.services.time_utils import parse_utc

    # 1. custom_* = None must normalize to [], not default presets
    norm = lw.normalize_launch_window_config(
        {
            "custom_ground_stations": None,
            "custom_relay_satellites": None,
            "constraint_rows": [
                {
                    "enabled": True,
                    "name": "bad_th",
                    "start_min": 0.0,
                    "end_min": 10.0,
                    "condition_type": lw.CONSTRAINT_TYPE_THETA_S,
                    "threshold": "not_a_number",
                }
            ],
        }
    )
    assert norm["custom_ground_stations"] == []
    assert norm["custom_relay_satellites"] == []
    assert norm["constraint_rows"][0]["threshold"] is None

    # 2. Missing +/- operator in constraint time expression raises ValueError
    with pytest.raises(ValueError, match="missing"):
        lw._resolve_constraint_time_value("T1_start T2_start", {"T1_start": 10.0, "T2_start": 20.0})
    with pytest.raises(ValueError, match="missing"):
        lw._resolve_constraint_time_value("10 20", {})

    # 3. Explicitly disabling all ground & relay assets must not silently fall back to defaults
    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"

    all_disabled_cfg = lw.config_from_payload(
        {
            **f4_lw,
            "start_utc": "2026-05-15T07:55:00Z",
            "end_utc": "2026-05-15T08:05:00Z",
            "sample_step_min": 5.0,
            "ground_station_presets": [{**r, "enabled": False} for r in f4_lw["ground_station_presets"]],
            "relay_satellite_presets": [{**r, "enabled": False} for r in f4_lw["relay_satellite_presets"]],
            "custom_ground_stations": [],
            "custom_relay_satellites": [],
        }
    )
    wins_disabled, samples_disabled = lw.compute_launch_windows(
        orbit_history_csv=orbit_csv,
        maneuver_strategy=f4_strategy,
        config=all_disabled_cfg,
    )
    assert wins_disabled == []
    assert samples_disabled and all(not s["ok"] for s in samples_disabled)

    # 4. Fine step (< 1 min) preserves exact step in scan_end_utc
    res_fine = engine_cli.dispatch_request(
        {
            "command": "launch_window",
            "payload": {
                "orbit_history_csv": str(orbit_csv),
                "maneuver_strategy": f4_strategy,
                "launch_window_config": {
                    **f4_lw,
                    "start_utc": "2026-05-15T08:00:00Z",
                    "end_utc": "2026-05-15T08:01:00Z",
                    "sample_step_min": 0.5,
                },
                "output_dir": str(tmp_path / "fine_step"),
            },
        }
    )
    assert parse_utc(res_fine["scan_end_utc"]) == parse_utc("2026-05-15T08:01:30Z")
