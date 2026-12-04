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
