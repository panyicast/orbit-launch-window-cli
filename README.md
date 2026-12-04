# 发射窗口计算 CLI（独立运行版）

本目录为从变轨策略引擎拆分独立出来的**纯发射窗口扫描与约束评估 CLI 引擎**，与 `1.变轨策略CLI` 完全解耦，仅依赖 `numpy`（无 SciPy、无 SPICE 内核依赖），并支持 Python 3.8.10 独立运行与 PyInstaller 打包。

## 目录结构

- `.venv/`：独立的 Python 3.8.10 虚拟环境（依赖清单见 `requirements.txt`）
- `engine/engine_cli.py`：无头计算 CLI 入口（UTF-8 NDJSON 输入输出）
- `engine/src/smart/services/launch_window_config.py`：配置数据类、预设、归一化与约束时间表达式解析
- `engine/src/smart/services/launch_window_geometry.py`：天文太阳/GMST、测控可见性/遮挡、姿态、圆柱/锥形/WGS84 扁球地影与过零插值几何
- `engine/src/smart/services/launch_window_scanner.py`：列式轨道加载、Chebyshev-GMST 批处理扫描引擎、窗口二分精化与公共单窗口诊断 API
- `engine/src/smart/services/launch_window.py`：统一公共门面（兼容重导出上述模块的全部公共接口）
- `engine/src/smart/services/time_utils.py`：轻量 UTC 时间解析/格式化工具
- `engine/tests/test_launch_window_cli.py`：CLI、F4 发射窗口回归、批处理等价性与物理精度开关测试
- `engine/tests/test_webui_server.py`：本地 WebUI 服务端与单窗口诊断接口测试
- `engine/launch_window_engine.spec`：PyInstaller 打包配置
- `presets/F4/`：F4 发射窗口预设配置（`launch_window.json`、`maneuver_strategy.json`、`full_orbit_history.csv`）
- `scripts/build-engine.ps1`：本地独立引擎打包与冒烟测试脚本
- `webui/`：本地零框架 WebUI 工作台（`server.py` + `static/` 5 大工程模块，支持 SSE 实时进度与上游自动发现）
- `run_cli.bat`：CLI 便捷启动脚本（自动清空 `PYTHONPATH` / `PYTHONHOME`）
- `run_webui.bat`：本地 WebUI 启动脚本（默认监听 `http://127.0.0.1:8766/`）

## 环境依赖

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

主要依赖（`requirements.txt`）：
- `numpy==1.24.4`
- `pytest==7.4.4`
- `pyinstaller==5.13.2`

## 与变轨策略 CLI 的上下游接口

上游（`1.变轨策略CLI`）执行 `maneuver_optimize` 后会产出：
1. `artifacts.orbit_history_csv`（例如 `full_orbit_history.csv`）
2. `artifacts.maneuver_strategy_json`（或返回对象中的 `maneuver_strategy` JSON）

将这两个文件/对象与 `launch_window_config` 传入本 CLI 的 `launch_window` 命令，即可独立完成发射窗口扫描，并输出：
- `windows`：可行发射窗口列表（含 UTC/北京时间起止、长度、入轨 T0、地影与起止限制条件）
- `gantt_rows`：窗口与各约束分项甘特图区间
- `results_csv`（`launch_window_results.csv`）与 `samples_csv`（`launch_window_samples.csv`）

## CLI 使用方式

### 1. 通过请求文件运行（单次请求）

```powershell
.\run_cli.bat --request-file request.json
```

### 2. 通过标准输入流运行（常驻 `--serve` 模式）

```powershell
.\run_cli.bat --serve
```

每行输入一条 JSON 请求（UTF-8），程序逐行输出 `type: "progress"` 或 `type: "result"` 的 NDJSON 响应；发送 `{"command": "shutdown", "payload": {}}` 退出。

### 3. 支持的 CLI 命令

- `health`：检查 Python 版本、NumPy 状态与预设路径
- `defaults`：获取默认发射窗口配置与 F4 预设
- `launch_window`：扫描可行发射窗口并输出 CSV 与甘特图数据

### 4. 可选高精度与过滤配置项（`launch_window_config`）

- `min_window_duration_min`（默认 `60.0`）：过滤短于该时长的可行发射窗口
- `sample_step_min`（下限 `0.1` min）：扫描时间步长
- `refine_window_boundaries`（默认 `false`）与 `boundary_refine_tol_s`（默认 `5.0`）：对粗扫检出的窗口前沿/后沿执行二分精化
- `shadow_model`（默认 `"cylindrical"`）：地影模型，可选 `"cylindrical"`（圆柱）、`"conical_umbra"`（锥形本影）、`"conical_penumbra"`（锥形半影）
- `use_oblate_earth_shadow`（默认 `false`）：启用 WGS84 椭球地球扁率地影（同时作用于中继星地球遮挡判定）
- `interpolate_shadow_boundaries`（默认 `false`）：在主扫描与诊断链路中启用地影边界过零线性插值时长（消除离散步长量化误差）
- `use_geodetic_station_normal`（默认 `false`）：启用 WGS84 椭球面大地法向计算地面站仰角
- `check_relay_earth_occlusion`（默认 `false`）：启用中继星视线地球遮挡检测

## 本地 WebUI 工作台

```powershell
.\run_webui.bat
```

启动后访问 `http://127.0.0.1:8766/`，包含五大模块：发射窗口扫描、约束矩阵配置、测控站网管理、单窗口诊断分析、导出与星历归档，并支持自动发现同级目录 `1.变轨策略CLI\webui\runs\` 中的最新变轨结果。

## 运行单元测试

```powershell
$env:PYTHONPATH = ""
$env:PYTHONHOME = ""
.\.venv\Scripts\python.exe -m pytest engine\tests -v
```
