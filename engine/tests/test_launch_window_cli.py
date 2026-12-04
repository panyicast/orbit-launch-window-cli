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
