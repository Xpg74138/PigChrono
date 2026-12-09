# 眼动采集 / Gaze recording

PigChrono 使用官方 [GazeFollower2](https://github.com/GanchengZhu/GazeFollower2)
WebSDK 2.4.0，由安装包内置的 QtWebEngine 运行。普通标注与历史轨迹回放不需要联网或密钥。

## 连接与校准

1. 从官方平台申请自己的 Project Key，允许 `127.0.0.1` 域名；授权、配额和计费遵循官方规则。
2. 打开片段，点击“眼动”（`Ctrl+Shift+G`），填写 Project Key、匿名标注者编号及标注显示器。
3. 实测并填写屏幕可视区域宽、高和眼屏距离（cm）。默认 34.5×19.4 cm、60 cm 只是示例预设，
   不代表自动测量。屏幕切换后需要重新填写。
4. 同意摄像头采集与 SDK 联网授权，点击“连接摄像头”。浏览器页面加载官方 SDK 与模型，
   按需申请摄像头权限；不会申请麦克风权限。初始化完成后自动返回设置面板。
5. 点击“开始校准”，在所选显示器全屏注视官方目标。默认 13 点、随机顺序、自动采样，
   λ=30、补偿 78 ms、一欧元滤波开启，β=0.005。可在面板调整。
   自动模式每点准备 1.5 秒、采集 45 个特征帧、完成后停留 0.5 秒，低推理帧率会延长每点时间。
   例如有效采样 5 Hz 时仅采样就约需 9 秒，不包含准备和换点时间。可用“切换点击采样”，
   使用官方 24 帧点击模式（200 ms 回溯、100 ms 切点延迟），不改写自动采样算法。
   “恢复截图参数”恢复以上标定参数，不覆盖实测尺寸、视距或密钥。
   标定方式提供 5、9、13、28 点，以及官方 Lissajous 连续平滑追随。离散点支持随机/固定顺序、
   自动/点击采样；平滑模式只需眼睛追随移动目标，禁用无关的点位顺序和点击方式。
   平滑追随速度可设 50～800 CSS px/s，默认250，直接调用官方 `setLissajousSpeed`；
   耗时由 SDK 按轨迹长度与速度决定，不固定为25秒。它与一欧元输出滤波是两个独立设置。
6. 点击“独立验证（13点）”：每点稳定 0.5 秒，至少采样 1.5 秒；不足 8 个有效样本时延长，
   最多采样 4 秒，换点 0.15 秒。无新样本也会超时换点，不按误差好坏选择停止时机。
   正常帧率下 13 点约 28 秒，低帧率时可能延长；实际时长与样本数保存在验证报告中。
7. 验证通过后点击“开始记录”；未达标时点击“仍然记录（未达标）”，确认后可开始记录。
   记录期间保留“验证未达标”提示，不改变原质检结果。正常播放、暂停、选择猪只和编辑标注，
   可在眼动面板暂停、继续或结束。普通人工标注不依赖眼动验证。

校准使用官方 `startCalibration`、`setCalibrationPenalty`、
`setOneEuroFilter`，不在 Python 中重写回归或校准采样。SDK 在官方 CDN 中加载，
没有复制或修改其二进制与模型。没有密钥、授权失败或 SDK 不可用时不会回退到旧版后端。
按[官方 WebJS 文档](https://gazefollower.com/docs)处理校准完成时的 `(null, null)` 通知，
它不是注视样本；与 `onFinish` 重复通知时只处理一次。缺少有效时间戳的样本不用于时间对齐。

校准可能消耗官方项目额度，请先确认项目授权和计费规则。此功能不内置演示公共密钥。
Project Key 仅保留于当前运行内存，不自动保存到配置，不进入轨迹文件、日志或 Git。
QtWebEngine 使用临时浏览器配置；断开时关闭页面、释放摄像头并清除浏览器会话。
取消校准会断开摄像头，需要重新连接，不调用校准完成或训练接口。

## 坐标与时间

校准页面始终使用所选显示器的全屏视口；后台记录时保留同样的视口尺寸，不缩小到预览窗口。
SDK 返回的是浏览器视口坐标，先按 `innerWidth/innerHeight` 归一化，再映射到 Qt 显示器逻辑坐标，
仅添加一次显示器原点，不重复乘系统缩放倍数。跨显示器或显示设置变化后必须重新连接、校准。

SDK 回调时间戳是浏览器推理起始时间，不是摄像头曝光时间。通过多次往返探测的最小 RTT，
将 `performance.now()` 对齐到 Qt 的 `perf_counter_ns()`，并周期同步、保存同步不确定度。
单次往返超过 100 ms 或响应过期时跳过该次同步，保留上次有效映射并在下周期重试，
不会因此中断校准。首次连接仍须完成有效同步，否则不启用采集。
为兼容旧轨迹格式，映射后的时间仍存于 `capture_ns`；新会话的
`timestamp_source=sdk_inference_started_perf_clock` 明确标注了其含义。
画面呈现时间也是软件近似，不能用于声称硬件级同步。

原始图像投影使用对应时间的显示记录，包括当前帧、缩放、平移和标注上下文。
保留画布外、界面内、追踪失败和无法同步等状态，不把无效点替换为零，不补造跳过帧的预测。
SDK 校准未滤波坐标与输出滤波坐标按其实际字段保存，不将校准输出冒充基础模型原始输出。

## 验证

验证随机点分布在屏幕 12%～88% 区域内，不参与 SDK 校准训练。
保留全部有效样本的中位误差、P95、有效率及逐点统计；默认质检门限仍为有效率至少 70%、
每点至少 8 个有效样本、中位误差不超过屏幕对角线的 3%、P95 不超过 6%。
这些门限决定报告是否达标，不再强制禁止记录。未达标时须逐次确认，`session.json` 保留
`validation.passed=false`，并在 `validation_override` 中保存确认时间和失败原因，
`events.jsonl` 另存 `validation_override_confirmed` 事件。确认框默认取消，不记忆放行。
未完成 SDK 校准、未完成独立验证、未同意采集、无实时样本或显示器不匹配时仍禁止眼动记录。

另报告与官方示例定义对应的 D3 最佳 25 样本窗口：以角度准确度与相邻样本角度 RMS
的平方和开根号选择窗口。D3 的 ACC/RMS 与全部样本指标分列，不混用，也不借其窗口选择
放宽通过门限。毫米和视角依赖真实屏幕尺寸与观看距离。任何统计门限都不是精度保证。

D3 汇总同时显示 Demo 的平均 ACC 评级：小于 1.3°“优秀”、小于 2°“良好”、小于 3°“一般”，
其余建议重校准。本工具的 D3 使用 SDK 标记有效的样本，Demo 则收集有限坐标；该过滤差异明确
保留在记录中。D3 评级与全样本质检分开，不能用前者冒充全部样本达标。界面列出未达标点位、
有效率及超限指标，区分“SDK 校准已完成”和“独立质检未通过”。

## 标定速度

摄像头是否检测到人脸、实际推理 Hz、每帧耗时和 SDK 执行后端显示在眼动面板；全屏校准显示
当前点、采集百分比与耗时。推理偏慢时提示取消休息或切换点击采样，不减少官方自动模式的样本数。
推理 Hz 不等同于摄像头采集帧率，也不等同于有效特征采样率。
相机 FPS 单列为摄像头轨道配置值，不代表实测送帧频率；SDK 计算毫秒也不一定包含送帧等待和
线程调度，不能简单取倒数作为推理 Hz。低推理频率下平滑追随的精度需单独验证。

本机页面使用 COOP/COEP 跨源隔离，使官方 SDK 在 CPU 回退时可以启用多线程 WASM；
不关闭浏览器沙箱、不强制绕过 GPU 限制。实际是否使用 WebGPU 或多线程以 SDK 上报为准，
未上报时不推断后端。该改动不保证所有设备获得相同加速。

人脸关键点检测与官方 Demo 一样，通过 `begin(..., {delegate: 'GPU'})` 优先使用 GPU，
初始化失败时由 SDK 回退到 CPU。眼动网络后端由 SDK 单独选择；面板的 WebGPU/CPU
状态表示眼动网络实际后端，不表示人脸检测一定使用相同后端。

## 数据与回放

数据保存在帧目录同级 `<片段名>__gaze/<会话ID>/`：

- `session.json`：匿名编号、SDK 版本、配置、显示器、验证和完成状态。
- `samples.jsonl`：SDK 注视点、同步后的时间、质量标记、投影与原图坐标。
- `events.jsonl`：实际呈现帧、变换、主体与标签上下文、标注版本及撤销/重做。

不改变原图、SEG 或人工标注结构，不保存人脸视频。摄像头图像由 SDK 在本机浏览器处理；
授权及模型加载需要联网。旧记录仍可在独立回放画布打开；旧、新后端的时间和误差定义
应按各自会话元数据区分。正式分析前需检查有效率、同步不确定度和尾部完成状态。

## 打包与验证范围

安装包包含 QtWebEngine、QtWebChannel 和本机桥接页面；不再构建独立 Python 眼动环境，
不携带 GazeFollower 1、MNN 或旧眼动模型。安装检查不访问摄像头、不请求授权或消耗额度，
也不代表已完成真实模型推理/校准测试。最终精度需使用有效项目密钥在实际设备上验证。

GazeFollower2 SDK/模型及服务适用[官方授权](https://github.com/GanchengZhu/GazeFollower2/blob/main/LICENSE)，
不因本项目 MIT 许可证而改变；特别注意其域名授权和再分发限制。

## English

Gaze recording uses the official GazeFollower2 WebSDK 2.4.0 inside bundled QtWebEngine.
Enter your own Project Key (allow 127.0.0.1), participant ID, monitor and measured screen
geometry. Network access and official authorization/quota terms apply; calibration may
consume project credits. Keys are memory-only and never stored in recordings or source.

Defaults: 13 points, randomized order, automatic sampling, penalty 30, latency 78 ms,
1-Euro smoothing with beta 0.005. Calibration and regression are performed by the SDK,
not a Python reimplementation. There is no fallback to GazeFollower 1.
Official auto dwell collects 45 feature frames after 1.5 seconds of preparation; it is not
a fixed 1.5-second trial. Click mode uses 24 frames with a 200 ms look-back and 100 ms
transition delay. The reset preset preserves physical measurements and the private key.
Calibration choices include 5/9/13/28-point grids and official Lissajous smooth pursuit.
Pursuit speed is adjustable from 50 to 800 CSS px/s (default 250); duration is determined
by the SDK trajectory, not forced to 25 seconds. Point order and click/dwell controls
are disabled for pursuit. It is separate from output smoothing.
Cross-origin isolation enables the SDK's multithreaded WASM fallback where supported;
actual inference Hz/provider and per-point progress are shown, without forcing unsafe GPU flags.
FaceLandmarker requests the GPU delegate like the official demo, with the SDK's CPU
fallback retained. The gaze estimator selects its backend independently; the provider
shown in the panel reports the gaze estimator, not the FaceLandmarker delegate.

Independent validation uses 13 random targets and separately reports all-valid-sample
errors and D3 best-window metrics. Each point settles for 500 ms, then samples for at
least 1500 ms, extending up to 4000 ms if fewer than 8 valid samples arrive. Transitions
take 150 ms. Sampling never waits indefinitely or stops based on error quality.
Actual per-point sampling durations are stored alongside the unchanged quality results.
Failed validation allows recording only after explicit confirmation, with Cancel as the
default. The failed report, override timestamp/reasons and confirmation event remain in
the session files; no quality result is promoted to a pass. SDK calibration, completed
validation, consent, live samples and matching display geometry remain mandatory.
Best-window metrics do not change the quality thresholds. The demo-style mean-ACC rating is
separate, and this tool filters D3 inputs by SDK validity rather than finite coordinates alone.
SDK inference timestamps are mapped from browser performance.now() to Qt perf_counter_ns()
using minimum-RTT probes; they are not hardware exposure timestamps.
Delayed periodic clock probes are skipped without replacing the last good mapping;
an initial successful synchronization remains mandatory. Fullscreen viewport
dimensions are preserved while sampling in the background. Camera video is not saved.
Existing annotation files and gaze replay remain compatible. Installer checks do not
authorize the SDK, open cameras or establish real calibration accuracy.
