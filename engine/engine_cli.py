"""Headless calculation CLI for standalone Launch Window scanning.

All progress and final responses are emitted as UTF-8 NDJSON lines on stdout.
Diagnostic logs go exclusively to stderr so stdout stays machine-parseable.
"""

from __future__ import annotations

import argparse
import csv
from datetime import timedelta, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from typing import Any

# Ensure engine/src is importable when invoked from source checkout.
_ENGINE_DIR = Path(__file__).resolve().parent
_SRC_DIR = _ENGINE_DIR / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from smart.runtime_paths import app_dir, bundle_dir, is_frozen  # noqa: E402

try:
    os.chdir(str(app_dir()))
except OSError:
    pass

import numpy as np  # noqa: E402

from smart.services.launch_window import (  # noqa: E402
    TrackingAsset,
    compute_launch_windows,
    config_from_payload,
    default_launch_window_config,
    normalize_launch_window_config,
    tracking_assets_from_config,
)
from smart.services.time_utils import format_utc, parse_utc  # noqa: E402

BEIJING_TZ = timezone(timedelta(hours=8))

LAUNCH_WINDOW_RESULT_HEADERS = [
    "窗口前沿 (北京时间)",
    "窗口后沿 (北京时间)",
    "长度/min",
    "入轨 T0 前沿 (北京时间)",
    "第一圈地影/min",
    "窗口前沿轨道最长地影/min",
    "窗口后沿轨道最长地影/min",
    "窗口前沿限制条件",
    "窗口后沿限制条件",
]


def _configure_utf8_stdio() -> None:
    for attr in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, attr, None)
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
                continue
            except Exception:
                pass
        buf = getattr(stream, "buffer", None)
        if buf is not None:
            try:
                wrapped = io.TextIOWrapper(buf, encoding="utf-8", errors="replace", line_buffering=(attr != "stdin"))
                setattr(sys, attr, wrapped)
            except Exception:
                pass


_ACTIVE_REQUEST_ID: str | None = None


def _emit(event: dict[str, Any]) -> None:
    if _ACTIVE_REQUEST_ID is not None and "id" not in event:
        event["id"] = _ACTIVE_REQUEST_ID
    line = json.dumps(event, ensure_ascii=False, allow_nan=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _emit_progress(done: int, total: int, message: str) -> None:
    _emit({"type": "progress", "done": int(done), "total": int(total), "message": str(message)})


def _preset_dir() -> Path | None:
    for candidate in (
        app_dir().parent / "presets" / "F4",
        app_dir() / "presets" / "F4",
        bundle_dir() / "presets" / "F4",
        _ENGINE_DIR.parent / "presets" / "F4",
    ):
        if candidate.is_dir():
            return candidate
    return None


def _handle_health(_payload: dict[str, Any]) -> dict[str, Any]:
    preset_dir = _preset_dir()
    return {
        "service": "launch_window_cli",
        "python_version": sys.version.split()[0],
        "numpy_version": getattr(np, "__version__", "unknown"),
        "frozen": is_frozen(),
        "app_dir": str(app_dir()),
        "cwd": os.getcwd(),
        "presets_available": preset_dir is not None,
        "presets_dir": str(preset_dir) if preset_dir is not None else "",
    }


def _handle_defaults(_payload: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "launch_window": default_launch_window_config(),
        "f4_preset": None,
    }
    preset_dir = _preset_dir()
    if preset_dir is not None:
        f4: dict[str, Any] = {}
        for key, filename in (
            ("launch_window", "launch_window.json"),
            ("maneuver_strategy", "maneuver_strategy.json"),
        ):
            fp = preset_dir / filename
            if fp.is_file():
                f4[key] = json.loads(fp.read_text(encoding="utf-8"))
        orbit_csv = preset_dir / "full_orbit_history.csv"
        if orbit_csv.is_file():
            f4["orbit_history_csv"] = str(orbit_csv)
        data["f4_preset"] = f4
    return data


def _to_bj_str(utc_value: Any, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not utc_value:
        return ""
    return parse_utc(str(utc_value)).astimezone(BEIJING_TZ).strftime(fmt)


def _merge_gantt_rows(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not samples:
        return []

    parsed_epochs = [parse_utc(str(item["launch_utc"])) for item in samples]
    if len(parsed_epochs) >= 2:
        diffs = [
            (parsed_epochs[i + 1] - parsed_epochs[i]).total_seconds()
            for i in range(len(parsed_epochs) - 1)
            if (parsed_epochs[i + 1] - parsed_epochs[i]).total_seconds() > 0
        ]
        step_s = min(diffs) if diffs else 600.0
    else:
        step_s = 600.0

    constraint_names: list[str] = []
    seen_names: set[str] = set()
    for sample in samples:
        raw_crs = sample.get("constraint_results") or []
        if isinstance(raw_crs, str):
            raw_crs = json.loads(raw_crs) if raw_crs.strip() else []
        for entry in raw_crs:
            if not isinstance(entry, dict) or not entry.get("enabled", True):
                continue
            cname = str(entry.get("name") or "").strip()
            if cname and cname not in seen_names:
                seen_names.add(cname)
                constraint_names.append(cname)

    rows: list[dict[str, Any]] = []

    def _collect_segments(label: str, status: str, predicate: Any) -> dict[str, Any]:
        segs: list[dict[str, Any]] = []
        run_start = None
        run_last = None
        for idx, sample in enumerate(samples):
            passed = bool(predicate(sample))
            ep = parsed_epochs[idx]
            if passed:
                if run_start is None:
                    run_start = ep
                run_last = ep
            elif run_start is not None and run_last is not None:
                run_end = run_last + timedelta(seconds=step_s)
                segs.append(
                    {
                        "start_utc": format_utc(run_start),
                        "end_utc": format_utc(run_end),
                        "start_bj": run_start.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M"),
                        "end_bj": run_end.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M"),
                        "duration_min": round((run_end - run_start).total_seconds() / 60.0, 2),
                    }
                )
                run_start = None
                run_last = None
        if run_start is not None and run_last is not None:
            run_end = run_last + timedelta(seconds=step_s)
            segs.append(
                {
                    "start_utc": format_utc(run_start),
                    "end_utc": format_utc(run_end),
                    "start_bj": run_start.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M"),
                    "end_bj": run_end.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M"),
                    "duration_min": round((run_end - run_start).total_seconds() / 60.0, 2),
                }
            )
        return {"label": label, "status": status, "segments": segs}

    rows.append(_collect_segments("发射窗口计算结果", "window", lambda s: bool(s.get("ok"))))
    for cname in constraint_names:
        def _pred(s: dict[str, Any], target: str = cname) -> bool:
            raw_crs = s.get("constraint_results") or []
            if isinstance(raw_crs, str):
                raw_crs = json.loads(raw_crs) if raw_crs.strip() else []
            for entry in raw_crs:
                if isinstance(entry, dict) and str(entry.get("name") or "").strip() == target:
                    return bool(entry.get("passed"))
            return False

        rows.append(_collect_segments(cname, "pass", _pred))

    return rows


def _handle_launch_window(payload: dict[str, Any]) -> dict[str, Any]:
    out_dir = Path(payload.get("output_dir") or tempfile.mkdtemp(prefix="smart_lw_")).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    orbit_csv = Path(payload["orbit_history_csv"]).expanduser().resolve()
    if not orbit_csv.is_file():
        raise FileNotFoundError(f"Orbit history CSV not found: {orbit_csv}")

    raw_strategy = payload.get("maneuver_strategy")
    if isinstance(raw_strategy, (str, Path)):
        maneuver_strategy = json.loads(Path(raw_strategy).expanduser().read_text(encoding="utf-8"))
    elif isinstance(raw_strategy, dict):
        maneuver_strategy = raw_strategy
    else:
        raise ValueError("maneuver_strategy is required for launch window computation.")

    cfg_dict = normalize_launch_window_config(payload.get("launch_window_config"))
    lw_cfg = config_from_payload(cfg_dict)

    assets: list[TrackingAsset] | None = None
    if isinstance(payload.get("assets"), list) and payload["assets"]:
        assets = [
            TrackingAsset(
                name=str(item["name"]),
                longitude_deg=float(item["longitude_deg"]),
                latitude_deg=float(item["latitude_deg"]),
                altitude_m=float(item.get("altitude_m", 0.0)),
                asset_type=str(item.get("asset_type", "ground")),
            )
            for item in payload["assets"]
        ]
    else:
        assets = tracking_assets_from_config(lw_cfg)

    last_emit = [0.0]

    def _on_progress(done: int, total: int) -> None:
        now = time.monotonic()
        if done == 0 or done >= total or (now - last_emit[0]) >= 0.15:
            last_emit[0] = now
            _emit_progress(done, total, f"发射窗口扫描中：{done} / {total}")

    _emit_progress(0, 100, "正在初始化发射窗口扫描...")
    windows, samples = compute_launch_windows(
        orbit_history_csv=orbit_csv,
        maneuver_strategy=maneuver_strategy,
        config=lw_cfg,
        assets=assets,
        progress_callback=_on_progress,
    )

    samples_csv = out_dir / "launch_window_samples.csv"
    sample_fields = [
        "launch_utc",
        "t0_utc",
        "ok",
        "failure",
        "first_orbit_shadow_min",
        "longest_shadow_min",
        "constraint_results",
    ]
    with samples_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=sample_fields)
        writer.writeheader()
        for sample in samples:
            row = {k: sample.get(k, "") for k in sample_fields}
            if not isinstance(row["constraint_results"], str):
                row["constraint_results"] = json.dumps(row["constraint_results"], ensure_ascii=False)
            writer.writerow(row)

    results_csv = out_dir / "launch_window_results.csv"
    window_rows: list[dict[str, Any]] = []
    with results_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        csv_writer = csv.writer(handle)
        csv_writer.writerow(LAUNCH_WINDOW_RESULT_HEADERS)
        for win in windows:
            start_utc = str(win.window_start_utc)
            end_utc = str(win.window_end_utc)
            t0_start_utc = format_utc(parse_utc(start_utc) + timedelta(seconds=float(lw_cfg.rocket_flight_time_s)))
            row_dict = {
                "window_start_utc": start_utc,
                "window_end_utc": end_utc,
                "t0_start_utc": t0_start_utc,
                "window_start_bj": _to_bj_str(start_utc),
                "window_end_bj": _to_bj_str(end_utc),
                "duration_min": round(float(win.duration_min), 3),
                "t0_start_bj": _to_bj_str(t0_start_utc),
                "first_orbit_shadow_min": round(float(win.first_orbit_shadow_min), 3),
                "window_start_longest_shadow_min": round(float(win.window_start_longest_shadow_min), 3),
                "window_end_longest_shadow_min": round(float(win.window_end_longest_shadow_min), 3),
                "window_start_constraint": str(win.window_start_constraint or "--"),
                "window_end_constraint": str(win.window_end_constraint or "--"),
            }
            window_rows.append(row_dict)
            csv_writer.writerow(
                [
                    row_dict["window_start_bj"],
                    row_dict["window_end_bj"],
                    row_dict["duration_min"],
                    row_dict["t0_start_bj"],
                    row_dict["first_orbit_shadow_min"],
                    row_dict["window_start_longest_shadow_min"],
                    row_dict["window_end_longest_shadow_min"],
                    row_dict["window_start_constraint"],
                    row_dict["window_end_constraint"],
                ]
            )

    gantt_rows = _merge_gantt_rows(samples)
    scan_start_utc = samples[0]["launch_utc"] if samples else lw_cfg.start_utc
    scan_end_utc = (
        gantt_rows[0]["segments"][-1]["end_utc"]
        if gantt_rows and gantt_rows[0]["segments"]
        else lw_cfg.end_utc
    )
    if samples:
        last_ep = parse_utc(str(samples[-1]["launch_utc"]))
        if len(samples) >= 2:
            step_s = max(60.0, (parse_utc(str(samples[1]["launch_utc"])) - parse_utc(str(samples[0]["launch_utc"]))).total_seconds())
        else:
            step_s = float(lw_cfg.sample_step_min) * 60.0
        scan_end_utc = format_utc(last_ep + timedelta(seconds=step_s))

    _emit_progress(len(samples), max(1, len(samples)), f"扫描完成：共找到 {len(window_rows)} 个可行发射窗口")
    return {
        "windows": window_rows,
        "gantt_rows": gantt_rows,
        "scan_start_utc": format_utc(scan_start_utc),
        "scan_end_utc": format_utc(scan_end_utc),
        "samples_count": len(samples),
        "samples_csv": str(samples_csv),
        "results_csv": str(results_csv),
        "config_normalized": cfg_dict,
    }


_HANDLERS = {
    "health": _handle_health,
    "defaults": _handle_defaults,
    "launch_window": _handle_launch_window,
}


def dispatch_request(request: dict[str, Any]) -> dict[str, Any]:
    command = str(request.get("command") or "").strip()
    if command not in _HANDLERS:
        raise ValueError(f"Unsupported launch-window engine command: {command!r}")
    payload = request.get("payload") or {}
    if not isinstance(payload, dict):
        raise ValueError("Request payload must be a JSON object.")
    return _HANDLERS[command](payload)


def _run_serve_loop() -> int:
    global _ACTIVE_REQUEST_ID
    while True:
        raw_line = sys.stdin.readline()
        if not raw_line:
            return 0
        raw_stripped = raw_line.strip().lstrip("\ufeff").strip()
        if not raw_stripped:
            continue
        _ACTIVE_REQUEST_ID = None
        try:
            request = json.loads(raw_stripped)
            if not isinstance(request, dict):
                raise ValueError("Top-level request must be a JSON object.")
            req_id = request.get("id")
            if req_id is not None:
                _ACTIVE_REQUEST_ID = str(req_id)
            command = str(request.get("command") or "").strip()
            if command == "shutdown":
                _emit({"type": "result", "ok": True, "data": {"shutdown": True}})
                return 0
            data = dispatch_request(request)
            _emit({"type": "result", "ok": True, "data": data})
        except Exception as exc:
            _emit(
                {
                    "type": "result",
                    "ok": False,
                    "error": str(exc),
                    "traceback": traceback.format_exc(),
                }
            )
        finally:
            _ACTIVE_REQUEST_ID = None


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="SMART Launch Window calculation engine CLI")
    parser.add_argument("--request-file", type=str, default="", help="Path to UTF-8 JSON request file")
    parser.add_argument("--serve", action="store_true", help="Run persistent NDJSON request loop over stdin/stdout")
    args = parser.parse_args(argv)

    if args.serve:
        return _run_serve_loop()

    try:
        if args.request_file:
            raw = Path(args.request_file).read_text(encoding="utf-8")
        else:
            raw = sys.stdin.read()
        if not raw.strip():
            raise ValueError("Empty JSON request.")
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError("Top-level request must be a JSON object.")
        data = dispatch_request(request)
        _emit({"type": "result", "ok": True, "data": data})
        return 0
    except Exception as exc:
        _emit(
            {
                "type": "result",
                "ok": False,
                "error": str(exc),
                "traceback": traceback.format_exc(),
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
