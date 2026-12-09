// SDK algorithms are not copied or patched. Only transport and application UI live here.
const SDK_URL = 'https://cdn.jsdelivr.net/npm/@gazefollower/web@2.4.0/dist/gazefollower2.min.js';
let bridge, sdk, sequence = 0, calibrating = false, stopped = false, activeKey = '', lastDiagnostics = 0;
let clockProbeRunning = false;
let calibrationSettings = null;
const status = document.getElementById('status');
const send = (message) => bridge.message(JSON.stringify(message));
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
        send({type: 'diagnostics', face_detected: !!stats.isFaceDetected});
        if (sdk.isPaused && !calibrating) {
            send({type: 'error', message: 'GazeFollower2 已暂停，请检查官方授权或项目额度。'});
        }
    });
    status.textContent = '正在加载官方模型；摄像头仅用于本机推理…';
    await sdk.begin(progress => { status.textContent = `加载模型 ${Math.round(progress * 100)}%`; });
    if (stopped) { sdk.end(); return; }
    const anchor = document.getElementById('video-anchor');
    anchor.append(sdk.videoElement, sdk.overlayCanvas);
    sdk.showVideo(true);
    sdk.showPredictionPoints(true);
    status.textContent = '摄像头已连接，返回眼动面板开始校准';
    send({type: 'ready'});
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
        calibrating = true;
        sdk.setTrackingArea({x: 0, y: 0, width: innerWidth, height: innerHeight});
        sdk.setCalibrationPenalty(config.penalty);
        if (sdk.getCalibrationPenalty() !== config.penalty) throw new Error('Penalty not applied');
        sdk.setOneEuroFilter(0.6, config.beta, 1.0);
        sdk.enableGazeFilter = config.smoothing;
        sdk.showVideo(false);
        sdk.showPredictionPoints(false);
        document.getElementById('video-anchor').style.display = 'none';
        status.textContent = '注视目标 · 自动采样 · 取消将断开摄像头';
        sdk.startCalibration(config.mode, config.method, config.latency, config.order, {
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
