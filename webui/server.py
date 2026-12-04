"""Local WebUI HTTP/SSE bridge server for SMART Launch Window CLI.

Zero external web framework dependencies (uses Python stdlib http.server + subprocess).
Manages a persistent `engine/engine_cli.py --serve` worker process, streams real-time
NDJSON progress events over Server-Sent Events (SSE), auto-discovers the latest
maneuver calculation results from `1.变轨策略CLI`, and exposes fast physical
single-window diagnostics and archive management APIs.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import math
import mimetypes
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent
ENGINE_DIR = ROOT_DIR / "engine"
ENGINE_SRC = ENGINE_DIR / "src"
ENGINE_CLI = ENGINE_DIR / "engine_cli.py"
STATIC_DIR = Path(__file__).resolve().parent / "static"
RUNS_DIR = Path(__file__).resolve().parent / "runs"
PRESETS_DIR = ROOT_DIR / "presets"

if ENGINE_SRC.is_dir() and str(ENGINE_SRC) not in sys.path:
    sys.path.insert(0, str(ENGINE_SRC))

import numpy as np  # noqa: E402

from smart.services import launch_window as lw_svc  # noqa: E402
from smart.services.time_utils import format_utc, parse_utc  # noqa: E402

BEIJING_TZ = timezone(timedelta(hours=8))
_MAX_JSON_BODY_BYTES = 48 * 1024 * 1024


def _resolve_upstream_project_dir() -> Path:
    env_dir = os.environ.get("UPSTREAM_MANEUVER_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    sibling = ROOT_DIR.parent / "1.变轨策略CLI"
    if sibling.is_dir():
        return sibling.resolve()
    return sibling


UPSTREAM_PROJECT_DIR = _resolve_upstream_project_dir()
UPSTREAM_RUNS_DIR = UPSTREAM_PROJECT_DIR / "webui" / "runs"


class PayloadTooLargeError(ValueError):
    """Raised when an HTTP request body exceeds _MAX_JSON_BODY_BYTES."""


class EngineCallError(RuntimeError):
    def __init__(
        self,
        message: str,
        traceback_text: str = "",
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.traceback_text = traceback_text
        self.diagnostics = diagnostics


def _find_python_exe() -> str:
    for candidate in (
        ROOT_DIR / ".venv" / "Scripts" / "python.exe",
        ROOT_DIR / ".venv" / "bin" / "python",
        ROOT_DIR / ".venv" / "bin" / "python3",
    ):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


class EngineBridge:
    """Thread-safe persistent client for `engine/engine_cli.py --serve`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._req_seq = 0

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [_find_python_exe(), "-u", str(ENGINE_CLI), "--serve"]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT_DIR),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        def _drain_stderr(pipe: Any) -> None:
            if pipe is None:
                return
            for line in pipe:
                sys.stderr.write(f"[lw-engine] {line}")
            try:
                pipe.close()
            except Exception:
                pass

        t = threading.Thread(target=_drain_stderr, args=(self._proc.stderr,), daemon=True)
        t.start()
        return self._proc

    def execute(
        self,
        command: str,
        payload: dict[str, Any] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._req_seq += 1
            req_id = f"lw-web-{self._req_seq}"
            proc = self._ensure_started()
            assert proc.stdin is not None and proc.stdout is not None

            request_obj = {
                "id": req_id,
                "command": command,
                "payload": payload or {},
            }
            try:
                proc.stdin.write(json.dumps(request_obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception:
                self._restart()
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps(request_obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            while True:
                line = proc.stdout.readline()
                if not line:
                    rc = proc.poll()
                    self._restart()
                    raise RuntimeError(f"发射窗口计算引擎意外退出 (code={rc})，已自动重启，请重试。")
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg_type = msg.get("type")
                if msg_type == "progress":
                    if on_progress is not None:
                        on_progress(msg)
                    continue
                if msg_type == "result":
                    if msg.get("ok"):
                        return msg.get("data") or {}
                    err = msg.get("error") or "未知计算错误"
                    tb = msg.get("traceback") or ""
                    raise EngineCallError(str(err), str(tb))

    @staticmethod
    def _close_proc_pipes(proc: subprocess.Popen[str]) -> None:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass

    def _restart(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
            except Exception:
                pass
            finally:
                self._close_proc_pipes(proc)

    def shutdown(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    if proc.poll() is None:
                        assert proc.stdin is not None
                        proc.stdin.write(json.dumps({"command": "shutdown", "payload": {}}) + "\n")
                        proc.stdin.flush()
                        proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        pass
                finally:
                    self._close_proc_pipes(proc)


ENGINE = EngineBridge()

# Simple in-memory cache for fast physical single-window diagnostics
_TIMELINE_CACHE_LOCK = threading.Lock()
_TIMELINE_CACHE: dict[str, Any] = {"key": None, "timeline": None, "orbit_rows": None}


def _is_path_within(target: Path, root: Path) -> bool:
    try:
        norm_target = os.path.normcase(str(target.expanduser().resolve()))
        norm_root = os.path.normcase(str(root.expanduser().resolve()))
        return os.path.commonpath([norm_target, norm_root]) == norm_root
    except (OSError, ValueError):
        return False


def _is_safe_readable_path(target: Path) -> bool:
    allowed_roots = [RUNS_DIR, PRESETS_DIR]
    if UPSTREAM_RUNS_DIR.is_dir():
        allowed_roots.append(UPSTREAM_RUNS_DIR)
    if UPSTREAM_PROJECT_DIR.is_dir():
        up_presets = UPSTREAM_PROJECT_DIR / "presets"
        if up_presets.is_dir():
            allowed_roots.append(up_presets)
    return any(_is_path_within(target, r) for r in allowed_roots)


def _create_run_dir(prefix: str = "launch_window") -> Path:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
    safe_prefix = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in prefix)[:32]
    out_dir = (RUNS_DIR / f"{stamp}_{safe_prefix}").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def _build_content_disposition(filename: str) -> str:
    clean = str(filename or "download").replace("\r", "").replace("\n", "").strip() or "download"
    ascii_fallback = "".join(
        ch if (32 <= ord(ch) < 127 and ch not in ('"', "\\", ";", "/")) else "_"
        for ch in clean
    ).strip(" .") or "download"
    encoded_utf8 = quote(clean, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_utf8}"


def _fmt_bj(utc_str: str | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not utc_str:
        return "--"
    try:
        return parse_utc(str(utc_str)).astimezone(BEIJING_TZ).strftime(fmt)
    except Exception:
        return str(utc_str)


def _parse_upstream_run_dir(run_dir: Path, source_kind: str = "upstream") -> dict[str, Any] | None:
    orbit_csv = run_dir / "full_orbit_history.csv"
    strat_json = run_dir / "maneuver_strategy.json"
    if not (orbit_csv.is_file() and strat_json.is_file()):
        return None
    try:
        strategy = json.loads(strat_json.read_text(encoding="utf-8"))
    except Exception:
        return None

    source_info = strategy.get("source") if isinstance(strategy.get("source"), dict) else {}
    t0_orbit = strategy.get("t0_orbit") if isinstance(strategy.get("t0_orbit"), dict) else {}
    maneuvers = strategy.get("maneuvers") if isinstance(strategy.get("maneuvers"), list) else []

    files: list[dict[str, Any]] = []
    for f in sorted(run_dir.iterdir()):
        if f.is_file():
            files.append(
                {
                    "name": f.name,
                    "path": str(f.resolve()),
                    "size_bytes": f.stat().st_size,
                    "ext": f.suffix.lower(),
                }
            )

    mtime_dt = datetime.fromtimestamp(strat_json.stat().st_mtime)
    gen_utc = str(source_info.get("generated_utc") or "")
    gen_bj = _fmt_bj(gen_utc, "%Y-%m-%d %H:%M:%S") if gen_utc else mtime_dt.strftime("%Y-%m-%d %H:%M:%S")

    maneuver_anchors = []
    for idx, mv in enumerate(maneuvers, start=1):
        m_idx = int(mv.get("maneuver_index", idx))
        t_start = float(mv.get("Tn_start_min", 0.0))
        dur = float(mv.get("burn_duration_min", 0.0))
        maneuver_anchors.append(
            {
                "index": m_idx,
                "start_min": round(t_start, 3),
                "end_min": round(t_start + dur, 3),
                "duration_min": round(dur, 3),
                "yaw_angle_deg": round(float(mv.get("yaw_angle_deg", 0.0)), 3),
                "delta_deg": round(float(mv.get("delta_deg", 0.0)), 3),
                "dv_direction": int(mv.get("dv_direction", 1)),
                "thrust_n": float(mv.get("orbit_control_thrust_n", 490.0)),
                "isp_s": float(mv.get("orbit_control_isp_s", 314.1)),
            }
        )

    return {
        "run_id": run_dir.name,
        "source_kind": source_kind,
        "dir": str(run_dir.resolve()),
        "modified": mtime_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "modified_ts": strat_json.stat().st_mtime,
        "generated_utc": gen_utc,
        "generated_bj": gen_bj,
        "source_type": str(source_info.get("type") or "maneuver_strategy"),
        "hard_constraint_passed": bool(source_info.get("hard_constraint_passed", True)),
        "t0_epoch": str(strategy.get("t0_epoch") or ""),
        "launch_mass_kg": float(strategy.get("launch_mass_kg", 0.0)),
        "t0_orbit": {
            "a_km": round(float(t0_orbit.get("semi_major_axis_m", 0.0)) / 1000.0, 3),
            "e": round(float(t0_orbit.get("eccentricity", 0.0)), 6),
            "i_deg": round(float(t0_orbit.get("inclination_deg", 0.0)), 4),
            "argp_deg": round(float(t0_orbit.get("argument_of_perigee_deg", 0.0)), 4),
            "raan_deg": round(float(t0_orbit.get("raan_deg", 0.0)), 4),
            "ma_deg": round(float(t0_orbit.get("mean_anomaly_deg", 0.0)), 4),
        },
        "maneuver_count": int(strategy.get("maneuver_count", len(maneuvers))),
        "maneuver_anchors": maneuver_anchors,
        "orbit_history_csv": str(orbit_csv.resolve()),
        "maneuver_strategy_json": str(strat_json.resolve()),
        "maneuver_strategy": strategy,
        "files": files,
    }


def _discover_upstream_runs(limit: int = 40) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    if UPSTREAM_RUNS_DIR.is_dir():
        candidates = sorted(
            (p for p in UPSTREAM_RUNS_DIR.iterdir() if p.is_dir()),
            key=lambda p: (p.name, p.stat().st_mtime),
            reverse=True,
        )
        for d in candidates:
            parsed = _parse_upstream_run_dir(d, source_kind="upstream")
            if parsed is not None:
                runs.append(parsed)
                if len(runs) >= limit:
                    break

    # Also include any user-uploaded upstream pairs under webui/runs/upload_*
    if RUNS_DIR.is_dir():
        for d in sorted(
            (p for p in RUNS_DIR.iterdir() if p.is_dir() and p.name.startswith("upload_")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            parsed = _parse_upstream_run_dir(d, source_kind="uploaded")
            if parsed is not None:
                runs.append(parsed)

    # Include local F4 preset fallback at the end
    f4_dir = PRESETS_DIR / "F4"
    f4_parsed = _parse_upstream_run_dir(f4_dir, source_kind="preset") if f4_dir.is_dir() else None
    if f4_parsed is not None:
        f4_parsed["run_id"] = "presets/F4 (内置基准算例)"
        runs.append(f4_parsed)

    latest = runs[0] if runs else None
    return {
        "upstream_project_dir": str(UPSTREAM_PROJECT_DIR),
        "upstream_runs_dir": str(UPSTREAM_RUNS_DIR),
        "upstream_available": any(r["source_kind"] == "upstream" for r in runs),
        "latest": latest,
        "runs": runs,
    }


def _read_orbit_preview(csv_path: Path, max_points: int = 900) -> dict[str, Any]:
    if not csv_path.is_file():
        raise FileNotFoundError(f"轨道历史 CSV 不存在: {csv_path}")
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)

    total = len(rows)
    if total == 0:
        return {"total_rows": 0, "points": [], "burns": []}

    keep: set[int] = {0, total - 1}
    coast_idx: list[int] = []
    burn_points: dict[int, list[dict[str, float]]] = {}
    in_burn = False
    burn_seq = 0

    def _flt(r: dict[str, str], k: str, scale: float = 1.0) -> float:
        try:
            v = float(r.get(k) or 0.0)
            return v * scale if math.isfinite(v) else 0.0
        except (TypeError, ValueError):
            return 0.0

    for idx, r in enumerate(rows):
        phase = str(r.get("phase") or "coast").strip().lower()
        is_burn = "burn" in phase or "thrust" in phase or phase not in ("coast", "")
        if is_burn:
            if not in_burn:
                burn_seq += 1
                in_burn = True
                burn_points[burn_seq] = []
            burn_points[burn_seq].append(
                {
                    "t_min": _flt(r, "elapsed_time_min"),
                    "lon": _flt(r, "subsatellite_longitude_deg"),
                    "lat": _flt(r, "subsatellite_latitude_deg"),
                    "alt_km": _flt(r, "subsatellite_altitude_m", 1e-3),
                }
            )
            keep.add(idx)
        else:
            in_burn = False
            coast_idx.append(idx)

    budget = max(200, int(max_points))
    if len(keep) > budget // 2:
        sorted_k = sorted(keep)
        step = max(1, len(sorted_k) // (budget // 2))
        keep = {sorted_k[i] for i in range(0, len(sorted_k), step)}
        keep.add(0)
        keep.add(total - 1)
    rem = max(120, budget - len(keep))
    if coast_idx:
        stride = max(1, len(coast_idx) // rem)
        for i in range(0, len(coast_idx), stride):
            keep.add(coast_idx[i])

    points = []
    for idx in sorted(keep):
        r = rows[idx]
        points.append(
            {
                "t_min": round(_flt(r, "elapsed_time_min"), 2),
                "phase": str(r.get("phase") or "coast"),
                "lon": round(_flt(r, "subsatellite_longitude_deg"), 3),
                "lat": round(_flt(r, "subsatellite_latitude_deg"), 3),
                "alt_km": round(_flt(r, "subsatellite_altitude_m", 1e-3), 1),
            }
        )

    burns_summary = []
    for b_idx, pts in sorted(burn_points.items()):
        mid = pts[len(pts) // 2]
        burns_summary.append(
            {
                "index": b_idx,
                "start_min": round(pts[0]["t_min"], 2),
                "end_min": round(pts[-1]["t_min"], 2),
                "lon": round(mid["lon"], 2),
                "lat": round(mid["lat"], 2),
                "alt_km": round(mid["alt_km"], 1),
            }
        )

    return {
        "total_rows": total,
        "returned_rows": len(points),
        "points": points,
        "burns": burns_summary,
    }


def _read_samples_csv(
    csv_path: Path,
    *,
    start_utc: str = "",
    end_utc: str = "",
    limit: int = 4000,
) -> dict[str, Any]:
    if not csv_path.is_file():
        raise FileNotFoundError(f"采样明细 CSV 不存在: {csv_path}")

    t_start = parse_utc(start_utc) if start_utc else None
    t_end = parse_utc(end_utc) if end_utc else None

    samples: list[dict[str, Any]] = []
    failure_counts: dict[str, int] = {}
    total_rows = 0

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_rows += 1
            l_utc = str(row.get("launch_utc") or "")
            ok = str(row.get("ok") or "").strip().lower() in ("true", "1", "yes")
            failure = str(row.get("failure") or "").strip()
            if not ok and failure:
                failure_counts[failure] = failure_counts.get(failure, 0) + 1

            if t_start or t_end:
                try:
                    dt = parse_utc(l_utc)
                    if t_start and dt < t_start:
                        continue
                    if t_end and dt > t_end:
                        continue
                except Exception:
                    pass

            if len(samples) < limit:
                raw_cr = row.get("constraint_results") or "[]"
                try:
                    cr_list = json.loads(raw_cr) if isinstance(raw_cr, str) else raw_cr
                except Exception:
                    cr_list = []
                samples.append(
                    {
                        "launch_utc": l_utc,
                        "launch_bj": _fmt_bj(l_utc),
                        "t0_utc": str(row.get("t0_utc") or ""),
                        "t0_bj": _fmt_bj(row.get("t0_utc")),
                        "ok": ok,
                        "failure": failure,
                        "first_orbit_shadow_min": round(float(row.get("first_orbit_shadow_min") or 0.0), 3),
                        "longest_shadow_min": round(float(row.get("longest_shadow_min") or 0.0), 3),
                        "constraint_results": cr_list,
                    }
                )

    bottlenecks = [
        {"name": k, "count": v, "ratio_pct": round(v * 100.0 / max(1, total_rows), 2)}
        for k, v in sorted(failure_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    return {
        "total_rows": total_rows,
        "returned_rows": len(samples),
        "samples": samples,
        "bottlenecks": bottlenecks,
    }


def _get_cached_timeline(
    orbit_csv: Path,
    assets: list[lw_svc.TrackingAsset],
    *,
    maneuvers: list[lw_svc.ManeuverInterval] | None = None,
    reference_t0_utc: datetime | None = None,
    use_geodetic_station_normal: bool = False,
    check_relay_earth_occlusion: bool = False,
) -> dict[str, Any]:
    stat = orbit_csv.stat()
    assets_key = tuple(
        (a.name, round(a.longitude_deg, 5), round(a.latitude_deg, 5), round(a.altitude_m, 2), a.asset_type)
        for a in assets
    )
    maneuvers_key = tuple(
        (m.maneuver_index, round(m.start_min, 6), round(m.end_min, 6), round(m.delta_deg, 6), m.dv_direction)
        for m in (maneuvers or [])
    )
    ref_t0_key = format_utc(reference_t0_utc) if reference_t0_utc is not None else ""
    cache_key = (
        str(orbit_csv.resolve()),
        stat.st_mtime_ns,
        stat.st_size,
        assets_key,
        maneuvers_key,
        ref_t0_key,
        bool(use_geodetic_station_normal),
        bool(check_relay_earth_occlusion),
    )
    with _TIMELINE_CACHE_LOCK:
        if _TIMELINE_CACHE["key"] == cache_key and _TIMELINE_CACHE["timeline"] is not None:
            return _TIMELINE_CACHE["timeline"]

    timeline = lw_svc.build_orbit_timeline(
        orbit_csv,
        assets,
        maneuvers=maneuvers,
        reference_t0_utc=reference_t0_utc,
        use_geodetic_station_normal=use_geodetic_station_normal,
        check_relay_earth_occlusion=check_relay_earth_occlusion,
    )
    with _TIMELINE_CACHE_LOCK:
        _TIMELINE_CACHE["key"] = cache_key
        _TIMELINE_CACHE["timeline"] = timeline
        _TIMELINE_CACHE["orbit_rows"] = None
    return timeline


def _compute_single_window_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    """Compute real physical single-window diagnostics using smart.services.launch_window.

    Returns:
      - Eclipse sensitivity & per-burn theta_s evolution curves across [window_start - 60m, window_end + 60m]
      - Detailed arc-by-arc constraint audit for `launch_utc`
      - Tracking station & relay satellite pass schedule for `launch_utc`
      - Full-mission timeline blocks (burns, shadows, ground/relay coverage)
    """
    orbit_csv = Path(payload["orbit_history_csv"]).expanduser().resolve()
    if not _is_safe_readable_path(orbit_csv) or not orbit_csv.is_file():
        raise FileNotFoundError(f"轨道历史文件不可用: {orbit_csv}")

    raw_strategy = payload.get("maneuver_strategy")
    if isinstance(raw_strategy, (str, Path)):
        sp = Path(raw_strategy).expanduser().resolve()
        if not _is_safe_readable_path(sp) or not sp.is_file():
            raise FileNotFoundError(f"变轨策略文件不可用: {sp}")
        maneuver_strategy = json.loads(sp.read_text(encoding="utf-8"))
    elif isinstance(raw_strategy, dict):
        maneuver_strategy = raw_strategy
    else:
        raise ValueError("maneuver_strategy is required.")

    cfg_dict = lw_svc.normalize_launch_window_config(payload.get("launch_window_config"))
    lw_cfg = lw_svc.config_from_payload(cfg_dict)
    assets = lw_svc.tracking_assets_from_config(lw_cfg)
    if not assets:
        assets = lw_svc.default_tracking_assets()
    maneuvers = lw_svc.parse_maneuver_intervals(maneuver_strategy)
    reference_t0_utc = lw_svc.reference_t0_utc_from_strategy(maneuver_strategy)
    timeline = _get_cached_timeline(
        orbit_csv,
        assets,
        maneuvers=maneuvers,
        reference_t0_utc=reference_t0_utc,
        use_geodetic_station_normal=lw_cfg.use_geodetic_station_normal,
        check_relay_earth_occlusion=lw_cfg.check_relay_earth_occlusion,
    )
    params = lw_svc._constraint_time_parameters(maneuvers)

    elapsed_min: np.ndarray = timeline["elapsed_min"]
    ground_assets = [a for a in assets if a.asset_type == "ground"]
    relay_assets = [a for a in assets if a.asset_type == "relay"]
    ground_elev = timeline["ground_elevation_deg"]
    relay_alpha = timeline["relay_alpha_deg"]
    relay_beta = timeline["relay_beta_deg"]

    launch_dt = parse_utc(str(payload["launch_utc"]))
    win_start_dt = parse_utc(str(payload.get("window_start_utc") or payload["launch_utc"]))
    win_end_dt = parse_utc(str(payload.get("window_end_utc") or payload["launch_utc"]))
    rocket_s = float(lw_cfg.rocket_flight_time_s)

    def _eval_epoch_details(l_dt: datetime) -> dict[str, Any]:
        t0_dt = l_dt + timedelta(seconds=rocket_s)
        sun_vecs = lw_svc._sun_unit_ecef_for_elapsed(t0_dt, elapsed_min)
        shadow, _ = lw_svc._shadow_flags_and_margin(
            t0_dt,
            timeline,
            sun_vectors=sun_vecs,
            shadow_model=lw_cfg.shadow_model,
        )
        body_z = lw_svc._body_plus_z_ecef_for_attitude(t0_dt, timeline, maneuvers, sun_vecs)
        theta_s = lw_svc._theta_s_deg_from_body_plus_z(body_z, sun_vecs, lw_cfg.burn_sun_axis)
        theta_st_ref = -sun_vecs
        g_theta_st = lw_svc._theta_st_matrix_from_los(timeline["ground_los_unit"], theta_st_ref)
        r_theta_st = lw_svc._theta_st_matrix_from_los(timeline["relay_los_unit"], theta_st_ref)

        g_vis_mat = (ground_elev >= lw_cfg.ground_station_min_elevation_deg) & (
            g_theta_st <= lw_cfg.ground_station_max_theta_st_deg
        )
        r_vis_mat = (
            (np.abs(relay_alpha) <= lw_cfg.relay_alpha_abs_max_deg)
            & (np.abs(relay_beta) <= lw_cfg.relay_beta_abs_max_deg)
            & (r_theta_st <= lw_cfg.relay_max_theta_st_deg)
        )
        r_occluded = timeline.get("relay_occluded")
        if r_occluded is not None and r_occluded.shape == r_vis_mat.shape:
            r_vis_mat = r_vis_mat & (~r_occluded)
        g_cov = lw_svc._asset_matrix_any(g_vis_mat)
        r_cov = lw_svc._asset_matrix_any(r_vis_mat)
        all_cov = g_cov | r_cov

        burn_max_theta: dict[str, float] = {}
        for mv in maneuvers:
            m = (elapsed_min >= mv.start_min) & (elapsed_min <= mv.end_min)
            val = float(np.nanmax(theta_s[m])) if m.any() and not np.all(np.isnan(theta_s[m])) else 0.0
            burn_max_theta[f"T{mv.maneuver_index}"] = round(val, 2)

        first_sh = lw_svc._duration_where(elapsed_min, shadow, 0.0, lw_cfg.first_orbit_end_min)
        longest_sh = lw_svc._longest_true_duration(elapsed_min, shadow)
        return {
            "t0_dt": t0_dt,
            "shadow": shadow,
            "theta_s": theta_s,
            "g_theta_st": g_theta_st,
            "r_theta_st": r_theta_st,
            "g_vis_mat": g_vis_mat,
            "r_vis_mat": r_vis_mat,
            "g_cov": g_cov,
            "r_cov": r_cov,
            "all_cov": all_cov,
            "first_orbit_shadow_min": round(float(first_sh), 2),
            "longest_shadow_min": round(float(longest_sh), 2),
            "burn_max_theta": burn_max_theta,
        }

    # 1. Sweep sensitivity curves around window: [win_start - 60m, win_end + 60m]
    sweep_start = win_start_dt - timedelta(minutes=60)
    sweep_end = win_end_dt + timedelta(minutes=60)
    total_span_min = max(30.0, (sweep_end - sweep_start).total_seconds() / 60.0)
    sweep_step = max(2.0, round(total_span_min / 55.0))
    sweep_launch_epochs: list[datetime] = []
    cur = sweep_start
    while cur <= sweep_end + timedelta(seconds=1):
        sweep_launch_epochs.append(cur)
        cur += timedelta(minutes=sweep_step)

    rocket_delta = timedelta(seconds=rocket_s)
    sweep_t0_epochs = [ep + rocket_delta for ep in sweep_launch_epochs]
    jd_mid = lw_svc._julian_date(sweep_t0_epochs[len(sweep_t0_epochs) // 2]) if sweep_t0_epochs else None
    diag_plan = lw_svc.prepare_scan_plan(
        timeline,
        maneuvers,
        lw_cfg,
        jd_ref=jd_mid,
        force_burn_sun_angle=True,
    )
    sweep_evals = lw_svc.evaluate_epochs_batch(
        sweep_t0_epochs,
        plan=diag_plan,
        include_burn_thetas=True,
    )
    sweep_points: list[dict[str, Any]] = []
    for ep, (ok_c, metrics_c, fail_c) in zip(sweep_launch_epochs, sweep_evals):
        sweep_points.append(
            {
                "launch_utc": format_utc(ep),
                "launch_bj": ep.astimezone(BEIJING_TZ).strftime("%H:%M"),
                "launch_bj_full": ep.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M"),
                "ok": bool(ok_c),
                "failure": str(fail_c or ""),
                "first_orbit_shadow_min": round(float(metrics_c.get("first_orbit_shadow_min", 0.0)), 2),
                "longest_shadow_min": round(float(metrics_c.get("longest_shadow_min", 0.0)), 2),
                "burn_theta_s": dict(metrics_c.get("burn_max_theta") or {}),
            }
        )

    # 2. Detailed audit for the exact selected `launch_dt`
    det = _eval_epoch_details(launch_dt)
    t0_dt = det["t0_dt"]
    shadow = det["shadow"]
    theta_s = det["theta_s"]
    g_vis_mat = det["g_vis_mat"]
    r_vis_mat = det["r_vis_mat"]
    g_cov = det["g_cov"]
    r_cov = det["r_cov"]
    all_cov = det["all_cov"]

    def _cn_station(name: str) -> str:
        alias = {
            "Xiamen Station": "厦门站",
            "Weinan Station": "渭南站",
            "Jiamusi Station": "佳木斯站",
            "Kashi Station": "喀什站",
        }
        return alias.get(name, name)

    audit_rows: list[dict[str, Any]] = []
    tracking_passes: list[dict[str, Any]] = []

    for row in lw_cfg.constraint_rows:
        if not row.get("enabled", True):
            continue
        name = str(row.get("name") or "").strip()
        ctype = str(row.get("condition_type") or "").strip()
        s_min = float(lw_svc._resolve_constraint_time_value(row.get("start_min"), params))
        e_min = float(lw_svc._resolve_constraint_time_value(row.get("end_min"), params))
        if e_min < s_min:
            s_min, e_min = e_min, s_min
        mask = (elapsed_min >= s_min) & (elapsed_min <= e_min)
        bj_start = (t0_dt + timedelta(minutes=s_min)).astimezone(BEIJING_TZ).strftime("%m-%d %H:%M")
        bj_end = (t0_dt + timedelta(minutes=e_min)).astimezone(BEIJING_TZ).strftime("%m-%d %H:%M")

        passed = True
        measured = "--"
        threshold = "--"
        margin = "--"
        status_kind = "pass"

        if ctype == lw_svc.CONSTRAINT_TYPE_NO_SHADOW:
            sh_dur = lw_svc._duration_where(elapsed_min, shadow, s_min, e_min)
            passed = sh_dur <= 1e-9
            measured = f"地影 {sh_dur:.1f} min"
            threshold = "无地影 (0 min)"
            margin = "满足" if passed else f"-{sh_dur:.1f} min"
            status_kind = "pass" if passed else "fail"
        elif ctype == lw_svc.CONSTRAINT_TYPE_THETA_S:
            th_slice = theta_s[mask]
            max_th = float(np.nanmax(th_slice)) if th_slice.size and not np.all(np.isnan(th_slice)) else 0.0
            row_th = lw_svc._optional_float(row.get("threshold"))
            lim = float(row_th if row_th is not None else lw_cfg.burn_sun_angle_max_deg)
            diff = lim - max_th
            passed = max_th <= lim
            axis_lbl = "+Z" if lw_cfg.burn_sun_axis == "plus_z" else "-Z"
            measured = f"最大 θ_s = {max_th:.2f}° ({axis_lbl})"
            threshold = f"≤ {lim:.1f}°"
            margin = f"{diff:+.2f}°"
            status_kind = "fail" if not passed else ("boundary" if diff < 2.0 else "pass")
        elif ctype == lw_svc.CONSTRAINT_TYPE_INCLINATION:
            inc_arr: np.ndarray = timeline["inclinations"]
            inc_sub = inc_arr[mask] if mask.any() and inc_arr.size == elapsed_min.size else inc_arr
            max_inc = float(np.nanmax(inc_sub)) if inc_sub.size and not np.all(np.isnan(inc_sub)) else 0.0
            row_th = lw_svc._optional_float(row.get("threshold"))
            lim = float(row_th if row_th is not None else lw_cfg.inclination_max_deg)
            diff = lim - max_inc
            passed = max_inc <= lim
            measured = f"最大倾角 {max_inc:.2f}°"
            threshold = f"≤ {lim:.1f}°"
            margin = f"{diff:+.2f}°"
            status_kind = "fail" if not passed else ("boundary" if diff < 0.5 else "pass")
        elif ctype in (
            lw_svc.CONSTRAINT_TYPE_GROUND_VISIBLE,
            lw_svc.CONSTRAINT_TYPE_RELAY_VISIBLE,
            lw_svc.CONSTRAINT_TYPE_GROUND_OR_RELAY_VISIBLE,
        ):
            if ctype == lw_svc.CONSTRAINT_TYPE_GROUND_VISIBLE:
                cov_vec = g_cov
                mat = g_vis_mat
                alist = ground_assets
                threshold = f"地面站仰角 ≥ {lw_cfg.ground_station_min_elevation_deg:.1f}°"
            elif ctype == lw_svc.CONSTRAINT_TYPE_RELAY_VISIBLE:
                cov_vec = r_cov
                mat = r_vis_mat
                alist = relay_assets
                threshold = f"中继星 |α|≤{lw_cfg.relay_alpha_abs_max_deg:.0f}° / |β|≤{lw_cfg.relay_beta_abs_max_deg:.0f}°"
            else:
                cov_vec = all_cov
                mat = np.concatenate([g_vis_mat, r_vis_mat], axis=1) if (g_vis_mat.size and r_vis_mat.size) else (g_vis_mat if g_vis_mat.size else r_vis_mat)
                alist = ground_assets + relay_assets
                threshold = "地面站或中继星连续可见"

            passed = bool(np.all(cov_vec[mask])) if mask.any() else True
            cov_ratio = float(np.mean(cov_vec[mask]) * 100.0) if mask.any() else 100.0
            active_names = []
            peak_metric = ""
            min_margin_deg = None
            for col_i, asset in enumerate(alist):
                if col_i < mat.shape[1] and mask.any() and bool(np.any(mat[mask, col_i])):
                    active_names.append(_cn_station(asset.name))
            if ctype == lw_svc.CONSTRAINT_TYPE_GROUND_VISIBLE and mask.any() and ground_elev.shape[1] > 0:
                g_sub_vis = g_vis_mat[mask]
                row_has_vis = np.any(g_sub_vis, axis=1)
                if bool(np.any(row_has_vis)):
                    masked_el = np.where(g_sub_vis[row_has_vis], ground_elev[mask][row_has_vis], -np.inf)
                    best_el_per_t = np.max(masked_el, axis=1)
                    min_el = float(np.min(best_el_per_t))
                    max_el = float(np.max(best_el_per_t))
                    peak_metric = f"仰角 {min_el:.1f}°~{max_el:.1f}°"
                    min_margin_deg = min_el - lw_cfg.ground_station_min_elevation_deg
            elif ctype == lw_svc.CONSTRAINT_TYPE_RELAY_VISIBLE and mask.any() and det["r_theta_st"].shape[1] > 0:
                r_sub_vis = r_vis_mat[mask]
                row_has_vis = np.any(r_sub_vis, axis=1)
                if bool(np.any(row_has_vis)):
                    masked_off = np.where(r_sub_vis[row_has_vis], det["r_theta_st"][mask][row_has_vis], np.inf)
                    best_off = np.min(masked_off, axis=1)
                    peak_metric = f"偏角 {float(np.min(best_off)):.1f}°~{float(np.max(best_off)):.1f}°"

            stations_str = " / ".join(active_names) if active_names else "无可视站星"
            measured = f"{stations_str} ({peak_metric})" if peak_metric else f"{stations_str} · 覆盖 {cov_ratio:.0f}%"
            if not passed:
                uncovered_min = lw_svc._duration_where(elapsed_min, ~cov_vec, s_min, e_min)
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

    # 3. Mission timeline blocks (0 to max elapsed_min)
    max_t = float(elapsed_min[-1]) if elapsed_min.size else 10500.0

    def _bool_intervals(flag: np.ndarray) -> list[dict[str, float]]:
        out = []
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
        (lw_cfg.burn_sun_angle_max_deg - v for v in det["burn_max_theta"].values()),
        default=0.0,
    )

    return {
        "launch_utc": format_utc(launch_dt),
        "launch_bj": launch_dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M"),
        "t0_utc": format_utc(t0_dt),
        "t0_bj": t0_dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "first_orbit_shadow_min": det["first_orbit_shadow_min"],
        "longest_shadow_min": det["longest_shadow_min"],
        "min_burn_sun_margin_deg": round(float(min_burn_margin), 2),
        "burn_sun_angle_max_deg": float(lw_cfg.burn_sun_angle_max_deg),
        "burn_sun_axis": lw_cfg.burn_sun_axis,
        "first_orbit_max_shadow_min": float(lw_cfg.first_orbit_max_shadow_min),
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


def _list_local_archives(limit: int = 30) -> list[dict[str, Any]]:
    if not RUNS_DIR.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    dirs = sorted(
        (p for p in RUNS_DIR.iterdir() if p.is_dir() and not p.name.startswith("upload_")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for d in dirs[:limit]:
        meta_path = d / "run_meta.json"
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        files = []
        for f in sorted(d.iterdir()):
            if f.is_file():
                files.append(
                    {
                        "name": f.name,
                        "path": str(f.resolve()),
                        "size_bytes": f.stat().st_size,
                        "ext": f.suffix.lower(),
                    }
                )
        if not files:
            continue
        entries.append(
            {
                "run_id": d.name,
                "modified": datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "dir": str(d.resolve()),
                "upstream_run_id": str(meta.get("upstream_run_id") or "--"),
                "scan_span_label": str(meta.get("scan_span_label") or "--"),
                "windows_count": int(meta.get("windows_count", 0)),
                "max_duration_min": float(meta.get("max_duration_min", 0.0)),
                "bottleneck_summary": str(meta.get("bottleneck_summary") or "--"),
                "has_snapshot": (d / "result_snapshot.json").is_file(),
                "files": files,
            }
        )
    return entries


class LaunchWindowWebHandler(BaseHTTPRequestHandler):
    server_version = "SMARTLaunchWindowWebUI/2.0"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[lw-webui] {self.address_string()} - {format % args}\n")

    def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        cl = int(self.headers.get("Content-Length", "0") or "0")
        if cl < 0 or cl > _MAX_JSON_BODY_BYTES:
            raise PayloadTooLargeError(f"请求体过大 ({cl} bytes)，最大允许 {_MAX_JSON_BODY_BYTES} bytes。")
        if cl == 0:
            return {}
        raw = self.rfile.read(cl)
        if not raw.strip():
            return {}
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("JSON 请求体必须为对象")
        return obj

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (STATIC_DIR / clean).resolve()
        if not _is_path_within(target, STATIC_DIR) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        raw = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path == "/api/health":
                health = ENGINE.execute("health", {})
                up = _discover_upstream_runs(limit=10)
                health["upstream_available"] = up["upstream_available"]
                health["upstream_project_dir"] = up["upstream_project_dir"]
                health["latest_upstream_id"] = up["latest"]["run_id"] if up["latest"] else ""
                health["upstream_runs_count"] = len(up["runs"])
                self._send_json({"ok": True, "data": health})
                return

            if path == "/api/defaults":
                data = ENGINE.execute("defaults", {})
                self._send_json({"ok": True, "data": data})
                return

            if path == "/api/upstream/runs":
                self._send_json({"ok": True, "data": _discover_upstream_runs(limit=40)})
                return

            if path == "/api/upstream/orbit-preview":
                fp_str = (qs.get("path") or [""])[0]
                max_pts = int((qs.get("max_points") or ["900"])[0])
                target = Path(fp_str).expanduser().resolve()
                if not _is_safe_readable_path(target):
                    self._send_json({"ok": False, "error": "路径不在允许读取范围内"}, status=HTTPStatus.FORBIDDEN)
                    return
                self._send_json({"ok": True, "data": _read_orbit_preview(target, max_points=max_pts)})
                return

            if path == "/api/samples":
                fp_str = (qs.get("path") or [""])[0]
                start_u = (qs.get("start_utc") or [""])[0]
                end_u = (qs.get("end_utc") or [""])[0]
                limit = int((qs.get("limit") or ["4000"])[0])
                target = Path(fp_str).expanduser().resolve()
                if not _is_safe_readable_path(target):
                    self._send_json({"ok": False, "error": "路径不在允许读取范围内"}, status=HTTPStatus.FORBIDDEN)
                    return
                self._send_json(
                    {
                        "ok": True,
                        "data": _read_samples_csv(target, start_utc=start_u, end_utc=end_u, limit=limit),
                    }
                )
                return

            if path == "/api/runs":
                self._send_json({"ok": True, "data": {"runs": _list_local_archives(limit=30)}})
                return

            if path.startswith("/api/runs/") and path.endswith("/load"):
                run_id = path[len("/api/runs/") : -len("/load")].strip("/")
                run_dir = (RUNS_DIR / run_id).resolve()
                if not _is_path_within(run_dir, RUNS_DIR) or not run_dir.is_dir():
                    self._send_json({"ok": False, "error": "归档目录不存在"}, status=HTTPStatus.NOT_FOUND)
                    return
                snap_file = run_dir / "result_snapshot.json"
                if not snap_file.is_file():
                    self._send_json({"ok": False, "error": "该归档缺少可回载快照"}, status=HTTPStatus.NOT_FOUND)
                    return
                snap = json.loads(snap_file.read_text(encoding="utf-8"))
                self._send_json({"ok": True, "data": snap})
                return

            if path == "/api/preview":
                fp_str = (qs.get("path") or [""])[0]
                max_lines = min(300, max(10, int((qs.get("max_lines") or ["120"])[0])))
                target = Path(fp_str).expanduser().resolve()
                if not _is_safe_readable_path(target) or not target.is_file():
                    self._send_json({"ok": False, "error": "文件不可读取"}, status=HTTPStatus.FORBIDDEN)
                    return
                lines = []
                with target.open("r", encoding="utf-8-sig", errors="replace") as f:
                    for _ in range(max_lines):
                        ln = f.readline()
                        if not ln:
                            break
                        lines.append(ln.rstrip("\r\n"))
                self._send_json(
                    {
                        "ok": True,
                        "data": {
                            "name": target.name,
                            "size_bytes": target.stat().st_size,
                            "lines": lines,
                        },
                    }
                )
                return

            if path == "/api/download":
                fp_str = (qs.get("path") or [""])[0]
                target = Path(fp_str).expanduser().resolve()
                if not _is_safe_readable_path(target) or not target.is_file():
                    self.send_error(HTTPStatus.FORBIDDEN, "File not accessible")
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                raw = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Disposition", _build_content_disposition(target.name))
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/download-zip":
                run_id = (qs.get("run_id") or [""])[0].strip()
                run_dir = (RUNS_DIR / run_id).resolve()
                if not run_id or not _is_path_within(run_dir, RUNS_DIR) or not run_dir.is_dir():
                    self.send_error(HTTPStatus.NOT_FOUND, "Archive run not found")
                    return
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for f in sorted(run_dir.iterdir()):
                        if f.is_file():
                            zf.write(f, arcname=f"{run_id}/{f.name}")
                raw = buf.getvalue()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", _build_content_disposition(f"{run_id}.zip"))
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path in ("/", "/index.html"):
                self._serve_static("index.html")
                return

            self._serve_static(path)
        except Exception as exc:
            self._send_json(
                {"ok": False, "error": str(exc), "traceback": traceback.format_exc()},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()

            if path == "/api/run-stream":
                self._handle_run_stream(body)
                return

            if path == "/api/diagnose":
                diag = _compute_single_window_diagnostics(body)
                self._send_json({"ok": True, "data": diag})
                return

            if path == "/api/upload-upstream":
                self._handle_upload_upstream(body)
                return

            if path == "/api/open-dir":
                run_id = str(body.get("run_id") or "").strip()
                target = (RUNS_DIR / run_id).resolve() if run_id else RUNS_DIR.resolve()
                if not _is_path_within(target, RUNS_DIR) or not target.is_dir():
                    self._send_json({"ok": False, "error": "仅允许打开本地 runs 输出目录"}, status=HTTPStatus.FORBIDDEN)
                    return
                if sys.platform == "win32":
                    os.startfile(str(target))  # type: ignore[attr-defined]
                self._send_json({"ok": True, "data": {"opened": str(target)}})
                return

            self._send_json({"ok": False, "error": f"未知接口: {path}"}, status=HTTPStatus.NOT_FOUND)
        except PayloadTooLargeError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        except Exception as exc:
            self._send_json(
                {"ok": False, "error": str(exc), "traceback": traceback.format_exc()},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def _handle_upload_upstream(self, body: dict[str, Any]) -> None:
        csv_text = str(body.get("orbit_history_csv_text") or "")
        strat_obj = body.get("maneuver_strategy")
        if not csv_text.strip() or not isinstance(strat_obj, dict):
            raise ValueError("手动上传必须同时提供 full_orbit_history.csv 与 maneuver_strategy.json。")
        up_dir = _create_run_dir("upload_upstream")
        (up_dir / "full_orbit_history.csv").write_text(csv_text, encoding="utf-8")
        (up_dir / "maneuver_strategy.json").write_text(
            json.dumps(strat_obj, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        parsed = _parse_upstream_run_dir(up_dir, source_kind="uploaded")
        self._send_json({"ok": True, "data": parsed})

    def _handle_run_stream(self, body: dict[str, Any]) -> None:
        command = str(body.get("command") or "launch_window").strip()
        if command != "launch_window":
            self._send_json({"ok": False, "error": f"仅支持 launch_window 流式扫描: {command!r}"}, status=HTTPStatus.BAD_REQUEST)
            return
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        upstream_run_id = str(body.get("upstream_run_id") or "custom").strip()

        orbit_csv = Path(str(payload.get("orbit_history_csv") or "")).expanduser().resolve()
        if not _is_safe_readable_path(orbit_csv) or not orbit_csv.is_file():
            self._send_json({"ok": False, "error": f"轨道历史 CSV 不存在或不可访问: {orbit_csv}"}, status=HTTPStatus.BAD_REQUEST)
            return

        run_dir = _create_run_dir("lw")
        exec_payload = dict(payload)
        exec_payload["orbit_history_csv"] = str(orbit_csv)
        exec_payload["output_dir"] = str(run_dir)

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        ev_q: "queue.Queue[tuple[str, Any]]" = queue.Queue()

        def _worker() -> None:
            try:
                def _on_prog(msg: dict[str, Any]) -> None:
                    ev_q.put(("progress", msg))

                t0 = time.monotonic()
                data = ENGINE.execute("launch_window", exec_payload, on_progress=_on_prog)
                elapsed_s = round(time.monotonic() - t0, 2)

                # Save reproducible config snapshot + run metadata + full reloadable snapshot
                cfg_norm = data.get("config_normalized") or {}
                cfg_snap = run_dir / "launch_window_config_snapshot.json"
                cfg_snap.write_text(json.dumps(cfg_norm, ensure_ascii=False, indent=2), encoding="utf-8")

                windows = data.get("windows") or []
                max_dur = max((float(w.get("duration_min", 0.0)) for w in windows), default=0.0)
                lead_c = windows[0].get("window_start_constraint", "--") if windows else "--"
                tail_c = windows[0].get("window_end_constraint", "--") if windows else "--"
                try:
                    span_days = round(
                        (parse_utc(str(data.get("scan_end_utc"))) - parse_utc(str(data.get("scan_start_utc")))).total_seconds()
                        / 86400.0,
                        1,
                    )
                except Exception:
                    span_days = 0.0
                step_m = float(cfg_norm.get("sample_step_min", 2.0))
                meta = {
                    "run_id": run_dir.name,
                    "created_bj": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "upstream_run_id": upstream_run_id,
                    "orbit_history_csv": str(orbit_csv),
                    "scan_span_label": f"{span_days}天 / {step_m:.1f} min",
                    "windows_count": len(windows),
                    "max_duration_min": round(max_dur, 1),
                    "bottleneck_summary": f"{lead_c} / {tail_c}" if windows else "无可行窗口",
                    "elapsed_s": elapsed_s,
                }
                (run_dir / "run_meta.json").write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
                )

                data["run_id"] = run_dir.name
                data["run_dir"] = str(run_dir)
                data["config_snapshot_json"] = str(cfg_snap)
                data["upstream_run_id"] = upstream_run_id
                data["elapsed_s"] = elapsed_s

                # Save compact reloadable snapshot
                (run_dir / "result_snapshot.json").write_text(
                    json.dumps(
                        {
                            "meta": meta,
                            "result": data,
                            "maneuver_strategy": exec_payload.get("maneuver_strategy")
                            if isinstance(exec_payload.get("maneuver_strategy"), dict)
                            else None,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )

                ev_q.put(("result", {"ok": True, "data": data}))
            except EngineCallError as exc:
                ev_q.put(("result", {"ok": False, "error": str(exc), "traceback": exc.traceback_text}))
            except Exception as exc:
                ev_q.put(("result", {"ok": False, "error": str(exc), "traceback": traceback.format_exc()}))
            finally:
                ev_q.put(("done", None))

        threading.Thread(target=_worker, daemon=True).start()

        while True:
            try:
                ev_type, ev_data = ev_q.get(timeout=10.0)
            except queue.Empty:
                try:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                except Exception:
                    break
                continue
            if ev_type == "done":
                break
            chunk = f"event: {ev_type}\ndata: {json.dumps(ev_data, ensure_ascii=False)}\n\n".encode("utf-8")
            try:
                self.wfile.write(chunk)
                self.wfile.flush()
            except Exception:
                break


def main(argv: list[str] | None = None) -> int:
    global UPSTREAM_PROJECT_DIR, UPSTREAM_RUNS_DIR
    parser = argparse.ArgumentParser(description="SMART Launch Window WebUI Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8766, help="Bind port (default: 8766)")
    parser.add_argument("--upstream-dir", default="", help="Optional path to 1.变轨策略CLI directory")
    args = parser.parse_args(argv)

    if args.upstream_dir:
        UPSTREAM_PROJECT_DIR = Path(args.upstream_dir).expanduser().resolve()
        UPSTREAM_RUNS_DIR = UPSTREAM_PROJECT_DIR / "webui" / "runs"

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), LaunchWindowWebHandler)
    sys.stderr.write(
        f"[lw-webui] Serving SMART Launch Window WebUI at http://{args.host}:{args.port}/\n"
        f"[lw-webui] Upstream maneuver runs dir: {UPSTREAM_RUNS_DIR}\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ENGINE.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
