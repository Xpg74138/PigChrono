# 眼动采集 / Gaze recording

PigChrono 可在人工标注时记录标注者的屏幕注视轨迹，关联实际显示帧、当前主体、标签和标注版本。
完整安装包内置眼动后端和公开模型。摄像头仅在明确同意并点击连接后启用；不保存人脸视频，不上传数据。

## 安装版

使用包含眼动组件的 `.exe` / `.deb` 安装包，不需要安装 Python、配置环境路径或首次下载模型。
“眼动”面板显示“内置眼动后端”，连接时自动启动私有后台进程；普通标注不会加载眼动模型。
后端缺失或损坏时请重新安装完整软件包，人工标注和已有轨迹回放仍可使用。
早期不含眼动组件的安装包需要更换为完整构建；已有安装不会自动更新。

## 源码开发环境

眼动后端使用独立 Python 3.11/3.12 环境。以下命令在单独的环境中安装 GazeFollower：

```bash
python -m venv .venv-gaze
```

Ubuntu：

```bash
sudo apt-get install -y libegl1 libgles2 libgl1 libportaudio2
.venv-gaze/bin/python -m pip install "setuptools<81" "gazefollower @ https://github.com/GanchengZhu/GazeFollower/archive/68b89c87aa4bd789158127718184cf3a6a425d33.zip"
```

MediaPipe 的 CPU 后端也依赖 EGL/GLES 系统库。Ubuntu 安装包会声明这些依赖；
源码环境缺少时，后端会报告具体库名和安装命令。

Windows PowerShell：

```powershell
.\.venv-gaze\Scripts\python.exe -m pip install "setuptools<81" "gazefollower @ https://github.com/GanchengZhu/GazeFollower/archive/68b89c87aa4bd789158127718184cf3a6a425d33.zip"
```

源码运行时优先自动使用 `build/desktop/dist/PigChrono/gaze-runtime/` 或
`build/gaze/dist/PigChronoGaze/` 中已构建的后端，再使用 `.venv-gaze`。
没有内置构建时，开发界面允许选择对应 Python 可执行文件，而不是虚拟环境文件夹。
依赖仅在开发安装和构建时需要网络，采集和回放均在本机进行。

## 采集

1. 打开帧目录，点击顶部“眼动”或按 `Ctrl+Shift+G`。
2. 选择摄像头编号、分辨率和标注显示器，填写匿名标注者编号。默认请求 720p，可选 1080p / 480p；
   连接后显示摄像头实际返回的分辨率，不将低分辨率画面放大后冒充高清。
   如需毫米 / 视角误差，实测并填写屏幕可视区域宽、高及眼屏距离（cm）；宽高不含边框。
   三项全部留空时仅报告百分比，不假设屏幕大小或观看距离。
3. 勾选本机采集同意项，点击“连接摄像头”；预览中检查面部和双眼。
4. 点击“开始校准”。默认 13 点（可选 9 点），保持头部稳定，注视圆点后按空格或点击圆点开始采样。
   每点采足稳定样本后前进；样本不足会停留，按空格重采。画面中显示头部移动、模糊等拒绝原因。
   也可选择“自动采样”。Esc 取消。
5. 点击“独立五点验证”。验证点不同于校准点，自动采样；通过后可开始记录。
   “查看验证点位”显示目标、预测中位位置、逐点样本数与误差。
6. 点击“开始记录”并正常观看、播放、暂停和标注。默认不显示注视点，以减少反馈干扰。
7. 通过眼动面板暂停、继续或结束记录。结束时等待在途样本；断开摄像头会释放设备。

关闭眼动面板会断开摄像头；开始记录时面板只是隐藏，可再次打开操作。
切换片段前先结束记录。应用退出或设备断开时保留已写入数据，并标记尾部同步状态。

同一显示器内的窗口移动、画布缩放和平移会更新坐标变换。
显示器分辨率、系统缩放变化或跨显示器移动后，应重新连接、校准和验证。
更换标注者、改变摄像头或明显移动头部后也应重新校准。

## 质量与时间

- 每点先稳定注视 1 秒；确认后延迟 0.2 秒开始采样。校准每点至少持续 2 秒并收集 36 个稳定样本；
  验证每点至少 1.5 秒及 24 个有效样本。低帧率时延长至最多 6 秒；不足时重采，不自动跳过。
- 同时检查闭眼、有限特征、脸部大小、眼部像素、模糊与亮度。根据连续面部关键点检查头部移动、
  倾斜及相对校准位置的变化；校准额外要求虹膜相对眼部的位置稳定，不以“预测接近目标”判断好样本。
  头位参考在校准时建立，验证和记录期间不会自动跟随漂移。头姿检查是二维几何代理，不是三维角度测量。
  清晰度与亮度门限是启发式质量检查，并非适用于所有摄像头的精度保证。
- 按校准点留一交叉验证比较原始模型坐标的仿射映射与高维特征岭回归，同时选择正则项。
  拟合使用每点六组特征，评估使用保留点逐帧的异常特征过滤后样本，不只评价平均特征；
  每点等权、按屏幕宽高比计算误差，接近最优（误差相差不超过 5%）时优先选择简单映射。
  候选分数、最终映射和质量拒绝计数随会话保存；未使用独立验证点选择映射或正则项。
  参考[官方 Web 示例](https://github.com/GanchengZhu/GazeFollower2/blob/4003e98b3a831c6cba1ae62339e40d154d1dadc6/app.js)
  的 13 点确认与岭回归思路，继续使用本地 GazeFollower 公开模型。
- 独立验证有效率至少为 70%。默认中位误差不超过屏幕对角线的 3%，P95 不超过 6%；门限可配置。
- 验证指标使用全部有效样本，每点至少 8 个；不选“最接近目标”的窗口，不用验证数据调整回归模型。
  点位图中的预测位置是中位位置，表格误差仍来自全部样本。尾部样本按采集时间等待，最多 2 秒。
  无效样本不计入位置误差，但仍计入有效率分母；验证报告显示拒绝原因，记录中保留质量标记与指标。
  验证和记录不以虹膜稳定筛选样本，以免排除真实视线移动；原始模型坐标仍保留，不用平滑掩盖偏差。
- 校准目标按实际绘制位置转换为所选显示器的 Qt 逻辑归一坐标，不重复乘 Windows 缩放倍数。
- 可选物理参数将归一化偏移转换为屏面毫米误差与近似视角误差：
  `error_cm = hypot(dx_norm * width_cm, dy_norm * height_cm)`，
  `error_deg = degrees(2 * atan(error_cm / (2 * distance_cm)))`。
  视角是基于屏面偏移和实测视距的近似换算，不是眼球三维角度；默认通过门限仍按百分比计算。
  这些参数保存在验证报告及会话元数据中；改变眼屏距离后须重新校准。
- 校准拟合误差不是独立验证误差。门限用于数据质量筛选，不代表对实际精度的保证。
- 采样使用摄像头读取后的软件单调时间戳，另外保留 UTC、推理完成和主进程接收时间。
- 主程序、校准目标和眼动后端统一使用系统级高精度 `perf_counter_ns()`；Windows
  Python 3.11/3.12 不使用精度较低的 `monotonic_ns()` 做跨进程对齐。
  `session.json` 保存时钟来源、实现和分辨率；新旧计时协议不可混用，更新源码后须重新构建后端。
- 图像绘制完成记录是呈现时间的近似，不是显示器扫描输出或硬件曝光时间。
- 样本按采集时间匹配显示记录，不按推理返回时的当前帧匹配。
- 屏幕坐标为显示器内归一化坐标，投影时转成 Qt 逻辑坐标，再还原到原图像素。
- 保留追踪失败、画布外、界面、非活动窗口及无法同步等状态；不将无效点替换为 `(0, 0)`。
- 不为跳过的显示帧补造眼动；重复观看和暂停观察保留真实观察时间。
- 摄像头请求 30 FPS，实际采样率受设备和推理速度影响，应从记录时间戳测量。
  读取摄像头与模型推理分线程，推理只取最新帧，避免应用层积帧；记录 `camera_sequence`，
  不为跳过的摄像头帧补造预测。时间戳在读取完成时产生，仍不等于硬件曝光时间。
  面板分别显示读帧和推理速率，以及读取完成至推理完成的软件耗时；这些数值不包含驱动缓冲延迟。
  预览最多每秒刷新 10 次，不代表实际采集或推理速率。诊断值每秒更新并记录到会话事件。

普通摄像头轨迹是带误差的标注者视觉线索，不是精确的行为区域真值。
当前版本不自动判定注视/扫视事件，不推断注视点属于哪头猪，也不生成训练热力图。

## 文件

数据保存在帧目录同级的 `<帧目录名>__gaze/<会话 ID>/`：

| 文件 | 内容 |
| --- | --- |
| `session.json` | 匿名标注者、后端/模型版本、显示器、独立验证结果、采集窗口和完成状态 |
| `samples.jsonl` | 原始模型坐标、校准坐标、原图坐标、采样序号、时间戳、追踪及投影状态 |
| `events.jsonl` | 实际显示帧及变换、任务上下文、区间操作、标注版本快照、撤销/重做及采样缺口 |

不改动原图和 SEG，不改变原有 `__annotations.json` 结构。
通过事件 ID、标注操作 ID 和标注内容 SHA-256 关联两个数据流；没有产生标注时也可独立记录观察。
每次保存只保留真实成功的标注版本，便于在后续修改标签后追溯当时的判断。
后台写入队列溢出或磁盘错误会明确停止采集，不影响人工标注。

记录中的 `tail_complete=false` 表示退出、断开或超时前未确认所有在途样本已收到。
崩溃时 `session.json` 可能仍是 `recording`；应视为未完整结束的会话。
JSONL 每行独立存储，回放可忽略崩溃产生的不完整行；正式分析前应先检查数据完整性。
眼动目录包含研究数据，不应随代码提交或公开上传。

## 回放

打开原片段后，在“眼动”中点击“回放记录”，选择会话的 `session.json`。
回放使用独立画布，支持拖动观察时间及播放轨迹，不改变主窗口帧位置或已有标注。
橙色轨迹显示当前帧最近一秒的有效图像内样本；并非已经识别的注视事件。
大记录仅预览前 50 万个图像内样本并明确提示，原始记录不会被截断。

## 授权

眼动适配代码属于 PigChrono；完整桌面安装包随附独立的 GazeFollower 第三方运行组件和公开 7M 模型。
GazeFollower 声明使用 [CC BY-NC-SA 4.0](https://github.com/GanchengZhu/GazeFollower#license-information)，
不因本项目采用 MIT 而改变。使用或再分发前须确认署名、非商业及相同方式共享等要求，
并核对具体代码与模型的授权范围。
不包含需申请的私有 32M 模型。原始第三方代码及模型未修改，固定上游提交为
`68b89c87aa4bd789158127718184cf3a6a425d33`。
安装器声明见 [INSTALLER-NOTICES.txt](../packaging/INSTALLER-NOTICES.txt)；
完整上游许可证保存在安装目录 `gaze-runtime/_internal/gazefollower-1.1.1.dist-info/licenses/`。

## 构建

在目标 Windows / Ubuntu 系统执行：

```bash
python -m pip install -e ".[desktop-build]"
python scripts/build_desktop.py          # Windows runtime + Inno Setup
python scripts/build_desktop.py --deb    # Ubuntu amd64
```

默认自动建立隔离构建环境并安装 `packaging/gaze-requirements.txt`。
也可用 `--gaze-python /path/to/python` 复用已安装这些依赖的开发环境。
只有冻结后的后端被打入安装包，不复制虚拟环境的绝对路径。
构建检查及安装检查均加载两个模型并在公开示例图片上推理，不打开摄像头。
可单独运行 `gaze-runtime/PigChronoGaze --self-test`（Windows 为 `.exe`）检查安装完整性。

## English

Full desktop installers bundle a private gaze runtime and public models; no Python setup
or first-use model download is needed. Open **Gaze** (`Ctrl+Shift+G`), select a camera
and a display, choose 720p (default), 1080p or 480p, and enter an anonymous participant ID. Explicit consent
is required before opening the camera. Complete 13-point calibration (9 optional) and independent
five-point validation, then start recording while annotating normally.

Fixate, then confirm each calibration target with Space or a click. After a one-second
settling period and 0.2-second confirmation delay, calibration collects at least 36 stable samples
over at least two seconds. Validation uses at least 24 samples over 1.5 seconds; both extend
to six seconds or allow retries instead of skipping bad points. Automatic confirmation is available.
Point-balanced calibration compares affine and feature-ridge mappings and regularization using
individual held-calibration-target frames, never the independent validation points.
The spatial report shows target/predicted locations and per-point sample counts/errors.
Reported validation metrics use all valid samples, not a best-target/window selection.
Optionally enter the measured visible display width/height and eye-to-screen distance,
all in centimeters, for planar millimeter and approximate visual-angle errors. There
are no invented physical-size/distance defaults; leave all three blank for percentage
metrics only. Values are stored with the report/session. Percentage gates are unchanged.

Quality checks cover eye pixels, sharpness, lighting and relative head geometry. Calibration
additionally requires stable iris geometry; validation and recording do not discard eye movements
on that basis. Head checks are 2-D geometric proxies, not 3-D pose estimates. Invalid samples
remain in the validity denominator, with rejection counts shown in the report.

Acquisition and inference run separately, keeping only the latest camera frame without inventing
predictions for skipped frames. The panel reports actual resolution, camera-read/inference rates
and read-to-processing software time. Preview is capped at 10 Hz and is not the sampling rate.
Timing excludes exposure/driver buffering latency; diagnostics are stored in session events.

The held-out validation requires at least eight valid samples at each point, at least 70%
valid samples overall, a median error within the configured screen-diagonal percentage,
and P95 within twice that threshold. Default limits are 3% and 6%. These are quality gates,
not guarantees of accuracy. Recalibrate after changing participants, camera/head position,
display configuration or monitor.

Samples are aligned to the canvas view at software capture time, including zoom, pan,
playback speed, pauses, repeated viewing and annotation context. Invalid/outside/occluded
gaze is retained with explicit flags, never clamped into an image or replaced by `(0, 0)`.
Rendering timestamps approximate presentation; they are not hardware exposure/scanout timestamps.
All alignment timestamps use the system-wide high-resolution `perf_counter_ns()` clock,
including the GUI, calibration targets and private backend. Clock implementation and
resolution are recorded. Protocol 4 requires the current quality-aware worker; rebuild the backend
after updating source. Existing recordings remain readable using their own relative timing.

Sessions are stored beside frames under `<clip>__gaze/<session-id>/` as `session.json`,
`samples.jsonl` and `events.jsonl`. Annotation revisions and IDs link gaze to labels without
changing source images, SEG or the annotation JSON schema. No face video is saved or uploaded.
Queue/disk failures stop recording visibly; `tail_complete=false` signals an unconfirmed tail.

**Replay** opens `session.json` for the currently loaded clip in a separate canvas. Preview
is limited to 500,000 in-image samples with an explicit notice; source records remain intact.
Fixation classification, instance attribution and training heatmaps are not part of this phase.

The bundled GazeFollower backend and public 7M model retain their own CC BY-NC-SA 4.0
terms and are not relicensed as MIT. No private 32M model is included. Review their
authorization before use or redistribution. Source developers may build the private
runtime or use a separate Python environment; installers never require that setup.
On Ubuntu, source environments also need `libegl1`, `libgles2`, `libgl1` and
`libportaudio2`. EGL/GLES libraries are required even for CPU-only MediaPipe;
the `.deb` declares them as package dependencies.
