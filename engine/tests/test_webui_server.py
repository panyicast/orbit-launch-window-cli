"""Automated tests for the local Launch Window WebUI server APIs."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import warnings

import pytest

ENGINE_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = ENGINE_DIR.parent
PRESETS_F4 = PROJECT_ROOT / "presets" / "F4"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(ENGINE_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR / "src"))

from smart.services import launch_window as lw  # noqa: E402
from smart.services.time_utils import parse_utc  # noqa: E402
from webui import server as webui_server  # noqa: E402


@pytest.fixture(scope="module")
def live_webui_url() -> str:
    httpd = webui_server.ThreadingHTTPServer(("127.0.0.1", 0), webui_server.LaunchWindowWebHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        webui_server.ENGINE.shutdown()


_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get_json(url: str) -> tuple[int, dict]:
    req = urllib.request.Request(url, method="GET")
    with _NO_PROXY_OPENER.open(req, timeout=30) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post_json(url: str, payload: dict) -> tuple[int, dict]:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with _NO_PROXY_OPENER.open(req, timeout=60) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_webui_health_defaults_and_runs(live_webui_url: str) -> None:
    status, health_res = _get_json(f"{live_webui_url}/api/health")
    assert status == 200
    assert health_res["ok"] is True
    assert health_res["data"]["service"] == "launch_window_cli"

    status, defaults_res = _get_json(f"{live_webui_url}/api/defaults")
    assert status == 200
    assert defaults_res["ok"] is True
    assert defaults_res["data"]["f4_preset"] is not None

    status, runs_res = _get_json(f"{live_webui_url}/api/runs")
    assert status == 200
    assert runs_res["ok"] is True
    assert isinstance(runs_res["data"]["runs"], list)


def test_webui_diagnose_endpoint_and_cli_consistency(live_webui_url: str) -> None:
    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    orbit_csv = PRESETS_F4 / "full_orbit_history.csv"

    # Launch time inside F4 Window 1 (2026-05-15 15:14 - 17:04 BJT -> ~07:14 - 09:04 UTC)
    payload = {
        "orbit_history_csv": str(orbit_csv),
        "maneuver_strategy": f4_strategy,
        "launch_window_config": f4_lw,
        "launch_utc": "2026-05-15T08:00:00Z",
        "window_start_utc": "2026-05-15T07:14:00Z",
        "window_end_utc": "2026-05-15T09:04:00Z",
    }

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        status, res = _post_json(f"{live_webui_url}/api/diagnose", payload)

    assert status == 200
    assert res["ok"] is True
    data = res["data"]
    assert data["launch_utc"] == "2026-05-15T08:00:00Z"
    assert data["total_constraints"] == 11
    assert data["passed_count"] == 11
    assert len(data["audit_rows"]) == 11
    assert len(data["sweep_points"]) >= 20
    assert len(data["tracking_passes"]) >= 4
    assert len(data["mission_timeline"]["burns"]) == 5

    # Cross-check a sweep point directly against scalar CLI _evaluate_candidate
    cfg = lw.config_from_payload(f4_lw)
    assets = lw.tracking_assets_from_config(cfg)
    maneuvers = lw.parse_maneuver_intervals(f4_strategy)
    ref_t0 = lw.reference_t0_utc_from_strategy(f4_strategy)
    timeline = lw.build_orbit_timeline(orbit_csv, assets, maneuvers=maneuvers, reference_t0_utc=ref_t0)

    mid_pt = data["sweep_points"][len(data["sweep_points"]) // 2]
    t0_mid = parse_utc(mid_pt["launch_utc"]) + timedelta(seconds=cfg.rocket_flight_time_s)
    s_ok, s_metrics, _ = lw._evaluate_candidate(t0_mid, timeline=timeline, maneuvers=maneuvers, config=cfg)
    assert mid_pt["ok"] == s_ok
    assert abs(mid_pt["first_orbit_shadow_min"] - round(float(s_metrics["first_orbit_shadow_min"]), 2)) <= 0.02
    assert abs(mid_pt["longest_shadow_min"] - round(float(s_metrics["longest_shadow_min"]), 2)) <= 0.02

    # Also test an out-of-window failing epoch to ensure no RuntimeWarning on empty visibility slices
    fail_payload = {**payload, "launch_utc": "2026-05-15T12:00:00Z"}
    with warnings.catch_warnings(record=True) as caught_fail:
        warnings.simplefilter("always", RuntimeWarning)
        status_fail, res_fail = _post_json(f"{live_webui_url}/api/diagnose", fail_payload)
    assert status_fail == 200
    assert res_fail["ok"] is True
    assert res_fail["data"]["passed_count"] < res_fail["data"]["total_constraints"]
    assert not [w for w in caught + caught_fail if "All-NaN" in str(w.message)]


def test_webui_preview_rejects_outside_path(live_webui_url: str) -> None:
    bad_path = urllib.parse.quote(str(PROJECT_ROOT / "README.md"), safe="")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        _NO_PROXY_OPENER.open(f"{live_webui_url}/api/preview?path={bad_path}", timeout=10)
    assert exc_info.value.code == 403


def test_webui_static_fidelity_controls_and_hifi_diagnose(live_webui_url: str) -> None:
    with _NO_PROXY_OPENER.open(f"{live_webui_url}/", timeout=10) as resp:
        html = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "badge-fidelity" in html

    with _NO_PROXY_OPENER.open(f"{live_webui_url}/app.js", timeout=10) as resp:
        js = resp.read().decode("utf-8")
        assert resp.status == 200
        for key in (
            "card-fidelity-controls",
            "refine_window_boundaries",
            "use_oblate_earth_shadow",
            "interpolate_shadow_boundaries",
            "use_geodetic_station_normal",
            "check_relay_earth_occlusion",
            "conical_penumbra",
        ):
            assert key in js

    f4_lw = json.loads((PRESETS_F4 / "launch_window.json").read_text(encoding="utf-8"))
    f4_strategy = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    hifi_cfg = {
        **f4_lw,
        "refine_window_boundaries": True,
        "boundary_refine_tol_s": 5.0,
        "shadow_model": "conical_penumbra",
        "use_oblate_earth_shadow": True,
        "interpolate_shadow_boundaries": True,
        "use_geodetic_station_normal": True,
        "check_relay_earth_occlusion": True,
    }
    status, res = _post_json(
        f"{live_webui_url}/api/diagnose",
        {
            "orbit_history_csv": str(PRESETS_F4 / "full_orbit_history.csv"),
            "maneuver_strategy": f4_strategy,
            "launch_window_config": hifi_cfg,
            "launch_utc": "2026-05-15T08:00:00Z",
            "window_start_utc": "2026-05-15T07:18:00Z",
            "window_end_utc": "2026-05-15T09:06:00Z",
        },
    )
    assert status == 200
    assert res["ok"] is True
    assert res["data"]["passed_count"] == 11
    # Conical penumbra + interpolation should reflect > 31 min longest shadow and fractional first-orbit shadow
    assert res["data"]["longest_shadow_min"] > 31.0


def test_webui_security_validation_and_upload_discovery(live_webui_url: str) -> None:
    import shutil

    # 1. /api/run-stream must reject maneuver_strategy path outside allowed roots
    bad_strat = str(PROJECT_ROOT / "README.md")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        _post_json(
            f"{live_webui_url}/api/run-stream",
            {
                "command": "launch_window",
                "payload": {
                    "orbit_history_csv": str(PRESETS_F4 / "full_orbit_history.csv"),
                    "maneuver_strategy": bad_strat,
                },
            },
        )
    assert exc_info.value.code == 403

    # 2. run_id="." must be rejected by /api/download-zip and /api/runs/./load
    with pytest.raises(urllib.error.HTTPError) as exc_zip:
        _NO_PROXY_OPENER.open(f"{live_webui_url}/api/download-zip?run_id=.", timeout=10)
    assert exc_zip.value.code == 404

    with pytest.raises(urllib.error.HTTPError) as exc_load:
        _NO_PROXY_OPENER.open(f"{live_webui_url}/api/runs/./load", timeout=10)
    assert exc_load.value.code == 404

    # 3. Non-integer query param returns 400 rather than 500
    good_csv = urllib.parse.quote(str(PRESETS_F4 / "full_orbit_history.csv"), safe="")
    with pytest.raises(urllib.error.HTTPError) as exc_bad_int:
        _NO_PROXY_OPENER.open(f"{live_webui_url}/api/upstream/orbit-preview?path={good_csv}&max_points=abc", timeout=10)
    assert exc_bad_int.value.code == 400

    # 4. /api/upload-upstream creates upload_* dir discovered by /api/upstream/runs and excluded from /api/runs
    csv_text = (PRESETS_F4 / "full_orbit_history.csv").read_text(encoding="utf-8")
    strat_obj = json.loads((PRESETS_F4 / "maneuver_strategy.json").read_text(encoding="utf-8"))
    status, up_res = _post_json(
        f"{live_webui_url}/api/upload-upstream",
        {"orbit_history_csv_text": csv_text, "maneuver_strategy": strat_obj},
    )
    assert status == 200
    assert up_res["ok"] is True
    created_run_id = up_res["data"]["run_id"]
    created_dir = Path(up_res["data"]["dir"])
    assert created_run_id.startswith("upload_")
    try:
        _, up_list = _get_json(f"{live_webui_url}/api/upstream/runs")
        assert any(r["run_id"] == created_run_id for r in up_list["data"]["runs"])

        _, local_runs = _get_json(f"{live_webui_url}/api/runs")
        assert all(r["run_id"] != created_run_id for r in local_runs["data"]["runs"])
    finally:
        if created_dir.is_dir():
            shutil.rmtree(created_dir, ignore_errors=True)
