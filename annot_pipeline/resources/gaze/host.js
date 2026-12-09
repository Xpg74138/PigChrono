// SDK algorithms are not copied or patched. Only transport and application UI live here.
const SDK_URL = 'https://cdn.jsdelivr.net/npm/@gazefollower/web@2.4.0/dist/gazefollower2.min.js';
let bridge, sdk, sequence = 0, calibrating = false, stopped = false, activeKey = '', lastDiagnostics = 0;
let clockProbeRunning = false;
let calibrationSettings = null;
let calibrationPoint = null, pointStartedMs = 0, lastProgressMs = 0;
let performanceInfo = {inference_fps: null, inference_ms: null, execution_provider: 'unknown'};
const providers = new Set(['webgpu', 'webgpu-worker', 'wasm-worker', 'wasm-cpu-3threads',
    'wasm-cpu-1thread', 'wasm-cpu-3threads-worker', 'wasm-cpu-1thread-worker']);
const status = document.getElementById('status');
const send = (message) => bridge.message(JSON.stringify(message));
function cameraInfo() {
    const track = sdk?.videoElement?.srcObject?.getVideoTracks?.()[0];
    const settings = track?.getSettings?.() || {};
    return {
        camera_width: Number.isFinite(settings.width) ? settings.width : null,
        camera_height: Number.isFinite(settings.height) ? settings.height : null,
        camera_fps: Number.isFinite(settings.frameRate) ? settings.frameRate : null
    };
}
const fail = (error) => {
    let detail = String(error?.message || '请检查网络、项目授权和额度');
    if (activeKey) detail = detail.split(activeKey).join('[密钥已隐藏]');
    detail = detail.replace(/gfp_[A-Za-z0-9_-]+/g, '[密钥已隐藏]');
    status.textContent = `GazeFollower2：${detail.slice(0, 400)}`;
    send({type: 'error', message: status.textContent});
};
const probe = () => new Promise(resolve => {
    if (stopped || clockProbeRunning) { resolve(false); return; }
    clockProbeRunning = true;
    let finished = false;
    const finish = ok => {
        if (finished) return;
        finished = true;
        clearTimeout(timeout);
        clockProbeRunning = false;
        resolve(ok);
    };
    const timeout = setTimeout(() => finish(false), 2000);
    const a = performance.now();
    bridge.clock(a, qt_ns => {
        if (finished || stopped) { finish(false); return; }
        const b = performance.now();
        // Model loading/calibration may stall either event loop. A delayed
        // probe is not a fatal SDK error; keep the last good clock mapping.
        if (!Number.isFinite(b - a) || b - a < 0 || b - a > 100) {
            finish(false);
            return;
        }
        send({type: 'clock_sync', midpoint_ms: (a + b) / 2, qt_ns, rtt_ms: b - a});
        finish(true);
    });
});
function calibrationFinished() {
    if (stopped || !calibrating) return;
    calibrating = false;
    send({type: 'calibrated', ok: sdk.isCalibrated === true,
        algorithm: 'GazeFollower2-MultivariateRidge', settings: calibrationSettings,
        viewport_size: [innerWidth, innerHeight], penalty_applied: sdk.getCalibrationPenalty()});
    calibrationSettings = null;
    calibrationPoint = null;
}
function calibrationProgress(point, force = false) {
    if (stopped || !calibrating) return;
    const now = performance.now();
    const pursuit = calibrationSettings.mode === 'lissajous';
    const index = Number.isInteger(point.index) ? point.index : calibrationPoint?.point_index ?? 0;
    const changed = !calibrationPoint || calibrationPoint.point_index !== index;
    if (changed) pointStartedMs = now;
    const total = pursuit ? 1 : Number.isInteger(point.total) && point.total > 0 ? point.total : parseInt(calibrationSettings.mode);
    let percent = changed ? 0 : calibrationPoint.progress_percent;
    if (Number.isFinite(point.collected) && point.target > 0) percent = point.collected / point.target * 100;
    else if (Number.isFinite(point.progress)) percent = point.progress;
    calibrationPoint = {mode: calibrationSettings.mode, point_index: index, point_count: total,
        progress_percent: Math.min(100, Math.max(0, percent)), point_elapsed_ms: now - pointStartedMs};
    if (!changed && !force && now - lastProgressMs < 200) return;
    lastProgressMs = now;
    const fps = performanceInfo.inference_fps;
    const speed = fps === null ? '等待推理统计' : `推理 ${fps.toFixed(1)} Hz`;
    const action = pursuit ? `只用眼睛追随目标 · ${calibrationSettings.pursuit_speed} px/s` :
        calibrationSettings.method === 'auto' ? '自动采样（45帧）' : '注视目标后点击（24帧）';
    let warning = '';
    if (pursuit && fps !== null && fps < 10) {
        warning = ' · 推理偏慢，动态追随精度需独立验证';
    } else if (!pursuit && ((fps !== null && fps < 10 && now - pointStartedMs > 4000) || now - pointStartedMs > 10000)) {
        warning = ' · 采样偏慢；可取消休息，再切换点击采样';
    }
    const label = pursuit ? '平滑追随' : `校准 ${index + 1}/${total}`;
    status.textContent = `${label} · ${Math.round(calibrationPoint.progress_percent)}% · ` +
        `${action} · ${speed} · ${pursuit ? '已用' : '本点'} ${((now - pointStartedMs) / 1000).toFixed(1)}秒${warning}`;
    send({type: 'calibration_progress', ...calibrationPoint, ...performanceInfo});
}
function sample(data, ts) {
    if (stopped) return;
    // The official WebJS guide documents (null, null) as a calibration-complete
    // notification, not a gaze sample. onFinish may follow: report it only once.
    if (data === null && ts === null) { calibrationFinished(); return; }
    if (!data || calibrating || !Number.isFinite(ts) || ts < 0) return;
    const width = innerWidth, height = innerHeight;
    const finite = Number.isFinite(data.x) && Number.isFinite(data.y);
    send({type: 'sample', sequence: ++sequence, browser_ms: ts,
        valid: data.valid === true && finite, screen_norm_xy: finite ? [data.x / width, data.y / height] : null,
        sdk_viewport_xy: finite ? [data.x, data.y] : null, sdk_viewport_size: [width, height],
        sdk_unfiltered_viewport_xy: Number.isFinite(sdk.rawX) && Number.isFinite(sdk.rawY) ? [sdk.rawX, sdk.rawY] : null,
        quality_issues: Array.isArray(data.qualityIssues) ? data.qualityIssues : [],
        quality_score: data.qualityScore, is_blinking: data.isBlinking, head_pose: data.headPose,
        left_openness: data.leftOpenness, right_openness: data.rightOpenness});
}
async function connect(config) {
    // Only called after consent, a non-empty personal key and an explicit click in Qt.
    activeKey = config.project_key;
    const module = await import(SDK_URL);
    sdk = window.GazeFollower2 || module.default;
    if (!sdk || typeof sdk.setCalibrationPenalty !== 'function' || typeof sdk.setOneEuroFilter !== 'function') {
        throw new Error('Unsupported SDK');
    }
    await sdk.register({project_key: config.project_key, participant_id: config.participant});
    config.project_key = '';  // Never forward credentials into diagnostics or recording metadata.
    if (stopped) return;
    sdk.setGazeListener(sample);
    sdk.setStatsListener(stats => {
        if (stopped) return;
        const now = performance.now();
        if (now - lastDiagnostics < 1000) return;
        lastDiagnostics = now;
        // Do not pass SDK session/account objects across the bridge.
        const provider = sdk.estimator?.activeExecutionProvider;
        performanceInfo = {
            inference_fps: Number.isFinite(stats.fps) && stats.fps >= 0 ? stats.fps : null,
            inference_ms: Number.isFinite(stats.totalMs) && stats.totalMs >= 0 ? stats.totalMs : null,
            execution_provider: providers.has(provider) ? provider : 'unknown'
        };
        send({type: 'diagnostics', face_detected: !!stats.isFaceDetected, ...performanceInfo, ...cameraInfo(),
            cross_origin_isolated: globalThis.crossOriginIsolated === true,
            shared_array_buffer: typeof SharedArrayBuffer !== 'undefined'});
        if (calibrating && calibrationPoint) calibrationProgress({index: calibrationPoint.point_index}, true);
        if (sdk.isPaused && !calibrating) {
            send({type: 'error', message: 'GazeFollower2 已暂停，请检查官方授权或项目额度。'});
        }
    });
    status.textContent = '正在加载官方模型；摄像头仅用于本机推理…';
    // Like the official demo, prefer GPU for FaceLandmarker. The SDK retains
    // its own CPU fallback; the gaze estimator chooses its backend separately.
    await sdk.begin(progress => { status.textContent = `加载模型 ${Math.round(progress * 100)}%`; },
        {delegate: 'GPU'});
    if (stopped) { sdk.end(); return; }
    const anchor = document.getElementById('video-anchor');
    anchor.append(sdk.videoElement, sdk.overlayCanvas);
    sdk.showVideo(true);
    sdk.showPredictionPoints(true);
    status.textContent = '摄像头已连接，返回眼动面板开始校准';
    send({type: 'ready', ...cameraInfo()});
    setInterval(() => {
        if (!stopped && sdk.isPaused) {
            send({type: 'error', message: 'GazeFollower2 已暂停，请检查官方授权或项目额度。'});
        }
    }, 1000);
}
async function command(message) {
    if (message.command === 'connect') return connect(message);
    if (message.command === 'stop') {
        stopped = true;
        if (sdk) sdk.end();
        send({type: 'stopped'});
        return;
    }
    if (!sdk || stopped) return;
    if (message.command === 'begin_calibration') {
        const config = message.settings;
        calibrationSettings = config;
        calibrationPoint = null;
        calibrating = true;
        sdk.setTrackingArea({x: 0, y: 0, width: innerWidth, height: innerHeight});
        sdk.setCalibrationPenalty(config.penalty);
        if (sdk.getCalibrationPenalty() !== config.penalty) throw new Error('Penalty not applied');
        sdk.setOneEuroFilter(0.6, config.beta, 1.0);
        sdk.enableGazeFilter = config.smoothing;
        if (config.mode === 'lissajous') {
            if (typeof sdk.setLissajousSpeed !== 'function') throw new Error('SDK 不支持平滑追随');
            sdk.setLissajousSpeed(config.pursuit_speed);
        }
        sdk.showVideo(false);
        sdk.showPredictionPoints(false);
        document.getElementById('video-anchor').style.display = 'none';
        status.textContent = '注视目标 · 取消可休息，之后重新连接标定';
        const clickOptions = config.mode !== 'lissajous' && config.method === 'click' ?
            {clickSampleCount: 24, preClickMs: 200, postClickDelay: 100} : {};
        sdk.startCalibration(config.mode, config.method, config.latency, config.order, {
            ...clickOptions,
            onPoint: point => calibrationProgress(point, config.mode !== 'lissajous'),
            onProgress: point => calibrationProgress(point),
            onFinish: calibrationFinished
        });
    }
}
new QWebChannel(qt.webChannelTransport, async channel => {
    bridge = channel.objects.pigchrono;
    bridge.command.connect(raw => {
        try { Promise.resolve(command(JSON.parse(raw))).catch(fail); } catch { fail(); }
    });
    document.getElementById('cancel').onclick = () => send({type: 'cancelled'});
    addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); send({type: 'cancelled'}); }
    });
    let synchronized = false;
    for (let i = 0; i < 8; i++) {
        if (stopped) return;
        synchronized = (await probe()) || synchronized;
    }
    if (stopped) return;
    if (!synchronized) {
        fail(new Error('浏览器计时同步未完成，请关闭占用较高的程序后重新连接。'));
        return;
    }
    setInterval(probe, 5000);
    send({type: 'host_ready'});
});
addEventListener('beforeunload', () => { stopped = true; if (sdk) sdk.end(); });
