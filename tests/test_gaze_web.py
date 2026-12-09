import json
import math
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from annot_pipeline.gaze_data import validation_result
from annot_pipeline.gaze_metrics import d3_metrics, d3_summary
from annot_pipeline.gaze_web import (
    RESOURCES,
    SDK_URL,
    BrowserClock,
    LocalPageServer,
    WebBackend,
    WebBridge,
)


def test_browser_clock_uses_minimum_round_trip_and_never_assumes_shared_epoch(monkeypatch):
    monkeypatch.setattr(time, "perf_counter_ns", lambda: 100_000_000_000)
    clock = BrowserClock()
    with pytest.raises(ValueError):
        clock.convert(1000)
    clock.sync(1000, "100000000000", 8)
    clock.sync(1001, "100000900000", 2)
    timestamp, uncertainty = clock.convert(1101)
    assert timestamp == 100_100_900_000 and uncertainty == 1
    for _ in range(25):
        clock.sync(1001, "100000900000", 2)
    assert len(clock.probes) == 16


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_browser_clock_rejects_invalid_uncertainty(bad):
    with pytest.raises((ValueError, OverflowError)):
        BrowserClock().sync(1, time.perf_counter_ns(), bad)


def test_browser_clock_skips_slow_and_stale_probes_without_losing_good_mapping(monkeypatch):
    now = 100_000_000_000
    monkeypatch.setattr(time, "perf_counter_ns", lambda: now)
    clock = BrowserClock()
    assert clock.sync(1000, str(now), 2) is True
    previous = list(clock.probes)
    assert clock.sync(1100, str(now), 400) is False
    assert clock.sync(1100, str(now - 6_000_000_000), 2) is False
    assert clock.probes == previous
    assert clock.convert(1200) == (now + 200_000_000, 1)
    assert clock.sync(1200, str(now), 1) is True


def test_slow_initial_clock_probe_does_not_enable_unsynchronized_sampling():
    clock = BrowserClock()
    assert clock.sync(1000, str(time.perf_counter_ns()), 400) is False
    assert not clock.probes
    with pytest.raises(ValueError, match="尚未同步"):
        clock.convert(1200)


def test_periodic_clock_delay_during_calibration_does_not_disconnect_camera():
    backend = WebBackend.__new__(WebBackend)
    backend.closed = False
    backend.clock_mapping = BrowserClock()
    now = time.perf_counter_ns()
    backend.clock_mapping.sync(1000, now, 2)
    messages, failures = [], []
    backend.controller = SimpleNamespace(message=messages.append, fail=failures.append)
    backend.message(dict(type="clock_sync", midpoint_ms=1100, qt_ns=str(now), rtt_ms=400))
    backend.message(
        dict(type="clock_sync", midpoint_ms=1100, qt_ns=str(now - 6_000_000_000), rtt_ms=2)
    )
    backend.message(dict(type="sample", browser_ms=1200, sequence=1, valid=False))
    assert not failures
    assert messages[0]["capture_ns"] == now + 200_000_000
    assert messages[0]["valid"] is False


def test_web_transport_distinguishes_malformed_samples_from_clock_delays():
    backend = WebBackend.__new__(WebBackend)
    backend.closed = False
    backend.clock_mapping = BrowserClock()
    failures = []
    backend.controller = SimpleNamespace(fail=failures.append)
    backend.message(dict(type="clock_sync", midpoint_ms=None, qt_ns="not-a-clock", rtt_ms=2))
    assert len(failures) == 1 and "计时同步" in failures[0]
    assert "not-a-clock" not in failures[0]


def test_web_transport_does_not_report_ready_without_initial_clock_sync():
    backend = WebBackend.__new__(WebBackend)
    backend.closed = False
    backend.clock_mapping = BrowserClock()
    backend.background = lambda: None
    messages, failures = [], []
    backend.controller = SimpleNamespace(message=messages.append, fail=failures.append)
    backend.message(dict(type="ready"))
    assert not messages
    assert len(failures) == 1 and "计时尚未同步" in failures[0]


def test_web_bridge_exposes_only_bounded_messages_not_file_or_process_access():
    bridge = WebBridge()
    messages = []
    bridge.received.connect(messages.append)
    bridge.message(json.dumps({"type": "open_file", "path": "/etc/passwd"}))
    bridge.message("x" * 128001)
    assert not messages
    bridge.message(json.dumps({"type": "sample", "sequence": 1}))
    assert messages == [{"type": "sample", "sequence": 1}]


def test_local_page_opts_into_isolation_for_official_wasm_threads():
    server = LocalPageServer.__new__(LocalPageServer)
    server.prefix, server.pending = "/test-token/", {}
    server.serverPort = lambda: 32100
    written = []

    class Socket:
        def readAll(self):
            return b"GET /test-token/ HTTP/1.1\r\nHost: 127.0.0.1:32100\r\n\r\n"

        def write(self, data):
            written.append(data)

        def disconnectFromHost(self):
            pass

    server.respond(Socket())
    header = written[0].split(b"\r\n\r\n", 1)[0]
    assert b"200 OK" in header
    assert b"Cross-Origin-Opener-Policy: same-origin" in header
    assert b"Cross-Origin-Embedder-Policy: credentialless" in header
    assert b"Access-Control-Allow-Origin: *" not in header


@pytest.mark.parametrize(
    "origin,kind,consent,granted",
    [
        ("http://127.0.0.1:32100", "MediaVideoCapture", True, True),
        ("http://127.0.0.1:32100", "MediaAudioCapture", True, False),
        ("http://127.0.0.1:32100", "DesktopVideoCapture", True, False),
        ("https://example.com", "MediaVideoCapture", True, False),
        ("http://127.0.0.1:32101", "MediaVideoCapture", True, False),
        ("http://127.0.0.1:32100", "MediaVideoCapture", False, False),
    ],
)
def test_permission_is_only_video_for_consented_exact_local_origin(origin, kind, consent, granted):
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePermission

    backend = WebBackend.__new__(WebBackend)
    backend.closed = False
    backend.server = SimpleNamespace(serverPort=lambda: 32100)
    backend.controller = SimpleNamespace(
        dialog=SimpleNamespace(consent=SimpleNamespace(isChecked=lambda: consent))
    )
    decisions = []
    request = SimpleNamespace(
        origin=lambda: QUrl(origin),
        permissionType=lambda: getattr(QWebEnginePermission.PermissionType, kind),
        grant=lambda: decisions.append(True),
        deny=lambda: decisions.append(False),
    )
    backend.permission(request)
    assert decisions == [granted]


def test_web_transport_maps_timestamp_without_modifying_normalized_coordinates():
    backend = WebBackend.__new__(WebBackend)
    backend.closed = False
    backend.clock_mapping = BrowserClock()
    now = time.perf_counter_ns()
    backend.clock_mapping.sync(1000, now, 2)
    messages = []
    backend.controller = SimpleNamespace(message=messages.append)
    backend.handle_message(
        dict(type="sample", browser_ms=1002, sequence=1, screen_norm_xy=[0.2, 0.8], valid=True)
    )
    assert messages[0]["capture_ns"] == now + 2_000_000
    assert messages[0]["screen_norm_xy"] == [0.2, 0.8]
    assert messages[0]["sync_uncertainty_ms"] == 1


def test_host_assets_are_packaged_and_use_real_supported_sdk_parameters():
    from scripts.export_source import source_files

    js = (RESOURCES / "host.js").read_text()
    assert SDK_URL in js
    assert "sdk.setCalibrationPenalty(config.penalty)" in js
    assert "sdk.setOneEuroFilter(0.6, config.beta, 1.0)" in js
    assert "sdk.startCalibration(config.mode, config.method, config.latency, config.order" in js
    assert "gfp_pub_" not in js and "sdk.trainCalibration(" not in js
    exported = {path.resolve() for path in source_files()}
    assert (RESOURCES / "host.js").resolve() in exported
    assert (RESOURCES / "index.html").resolve() in exported
    root = RESOURCES.parents[1]
    for name in ("gaze_worker.py", "gaze_sdk.py", "gaze_runtime.py"):
        assert not (root / name).exists()


def test_d3_reports_best_window_separately_and_never_changes_all_sample_gate():
    geometry = dict(width_cm=34.5, height_cm=19.4, distance_cm=60)
    target = [0.5, 0.5]
    samples = [dict(point=0, valid=True, screen_norm_xy=[0.9, 0.9]) for _ in range(30)]
    samples += [dict(point=0, valid=True, screen_norm_xy=target) for _ in range(25)]
    result = d3_metrics(samples, target, geometry, [1920, 1080])
    assert result["window_start"] == 30 and result["d3_degrees"] == 0
    assert result["window_samples"] == 25 and result["total_valid_samples"] == 55
    report = validation_result(samples, [1920, 1080], targets={0: target})
    assert not report["passed"] and report["median_error_percent"] > 3


def test_validation_uses_all_13_targets_including_the_final_one():
    targets = {i: [0.15 + i * 0.05, 0.5] for i in range(13)}
    samples = [
        dict(point=i, valid=True, screen_norm_xy=xy) for i, xy in targets.items() for _ in range(10)
    ]
    result = validation_result(samples, [1920, 1080], targets=targets)
    assert result["passed"] and len(result["points"]) == 13
    assert not validation_result(samples[:-10], [1920, 1080], targets=targets)["passed"]


def test_d3_geometry_converts_angular_error_and_excludes_invalid_samples():
    geometry = dict(width_cm=40, height_cm=20, distance_cm=60)
    result = d3_metrics(
        [dict(valid=True, screen_norm_xy=[0.6, 0.5]), dict(valid=False, screen_norm_xy=[0, 0])],
        [0.5, 0.5],
        geometry,
        [2000, 1000],
    )
    assert result["accuracy_px"] == pytest.approx(200)
    assert result["accuracy_mm"] == pytest.approx(40)
    assert result["accuracy_degrees"] == pytest.approx(math.degrees(2 * math.atan2(4, 120)))
    assert result["rms_degrees"] == 0
    assert d3_metrics([], [0.5, 0.5], geometry, [2000, 1000]) is None


@pytest.mark.parametrize(
    "accuracy,grade", [(1.29, "优秀"), (1.3, "良好"), (2, "一般"), (3, "建议重校准")]
)
def test_d3_summary_uses_demo_rating_without_modifying_quality_gate(accuracy, grade):
    points = [dict(d3=dict(accuracy_degrees=accuracy, rms_degrees=0.4), passed=False)] * 13
    summary = d3_summary(points)
    assert summary["mean_accuracy_degrees"] == pytest.approx(accuracy)
    assert summary["grade"] == grade and summary["complete"]
    assert all(not point["passed"] for point in points)
    assert d3_summary(points + [dict(d3=None)])["grade"] == "点位不完整"
    assert d3_summary([dict(d3=None)]) is None


@pytest.mark.parametrize("provider", ["webgpu-worker", "wasm-cpu-3threads-worker"])
def test_javascript_transport_contract_with_fake_sdk_without_camera_or_network(tmp_path, provider):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed for the JavaScript transport contract check")
    source = (RESOURCES / "host.js").read_text()
    # Substitute a fake SDK only in this isolated test copy; production imports
    # the official URL. No real key, model, permission or network request exists.
    source = source.replace("await import(SDK_URL)", "({default: window.GazeFollower2})")
    prelude = r"""
const calls=[], messages=[], handlers={};
let fakeNow=10000;
globalThis.performance={now:()=>fakeNow};
const anchor={append(){},style:{}};
globalThis.document={getElementById(){return anchor}};
globalThis.innerWidth=1536;globalThis.innerHeight=960;
globalThis.addEventListener=()=>{};globalThis.setInterval=()=>0;
globalThis.qt={webChannelTransport:{}};
let subscriber;
const fakeBridge={message(raw){messages.push(JSON.parse(raw))},clock(t,cb){cb(String(1e12))},
              command:{connect(fn){subscriber=fn}}};
globalThis.QWebChannel=function(_,cb){this.task=cb({objects:{pigchrono:fakeBridge}})};
globalThis.window={GazeFollower2:{isPaused:false,isCalibrated:false,
 async register(c){calls.push(['register',c.participant_id])},
 setGazeListener(fn){this.listener=fn},setStatsListener(fn){this.statsListener=fn},
 async begin(progress,options){calls.push(['begin',options])},
 estimator:{activeExecutionProvider:null},
 setLissajousSpeed(speed){calls.push(['pursuit-speed',speed])},
 showVideo(){},showPredictionPoints(){},videoElement:{},overlayCanvas:{},
 setTrackingArea(area){calls.push(['area',area.width,area.height])},
 setCalibrationPenalty(x){this.penalty=x},getCalibrationPenalty(){return this.penalty},
 setOneEuroFilter(...args){calls.push(['filter',...args])},
 startCalibration(...args){calls.push(['calibrate',...args.slice(0,4)]);this.options=args[4]},
 end(){calls.push(['end'])}}};
"""
    ending = r"""
await new Promise(r=>setImmediate(r));
subscriber(JSON.stringify({command:'connect',project_key:'fake-private-key',participant:'A01'}));
await new Promise(r=>setImmediate(r));
subscriber(JSON.stringify({command:'begin_calibration',settings:{mode:'13-point',method:'auto',
 order:'random',latency:78,penalty:30,beta:.005,smoothing:true}}));
await new Promise(r=>setImmediate(r));
window.GazeFollower2.options.onPoint({index:0,total:13});
window.GazeFollower2.options.onProgress({index:0,total:13,progress:50});
fakeNow+=1000;
window.GazeFollower2.statsListener({isFaceDetected:true,fps:5,totalMs:180});
window.GazeFollower2.isCalibrated=true;window.GazeFollower2.options.onFinish();
window.GazeFollower2.listener(null,null);
window.GazeFollower2.listener({x:768,y:480,valid:true},null);
window.GazeFollower2.listener({x:768,y:480,valid:true},NaN);
window.GazeFollower2.listener({x:768,y:480,valid:true},1200);
subscriber(JSON.stringify({command:'begin_calibration',settings:{mode:'13-point',method:'click',
 order:'random',latency:78,penalty:30,beta:.005,smoothing:true}}));
await new Promise(r=>setImmediate(r));
const clickOptions=window.GazeFollower2.options;
window.GazeFollower2.listener(null,null);window.GazeFollower2.options.onFinish();
for (const count of [5,9,28]) {
    subscriber(JSON.stringify({command:'begin_calibration',settings:{mode:`${count}-point`,method:'click',
     order:'random',latency:78,penalty:30,beta:.005,smoothing:true}}));
    await new Promise(r=>setImmediate(r));
    window.GazeFollower2.options.onPoint({index:0,total:count});
    window.GazeFollower2.listener(null,null);
}
subscriber(JSON.stringify({command:'begin_calibration',settings:{mode:'lissajous',method:'click',
 pursuit_speed:250,order:'random',latency:78,penalty:30,beta:.005,smoothing:true}}));
await new Promise(r=>setImmediate(r));
const pursuitOptions=window.GazeFollower2.options;
pursuitOptions.onPoint({index:0,total:1});
// Official continuous motion calls onPoint each animation frame. Do not flood Qt.
const before=messages.filter(m=>m.type==='calibration_progress').length;
for (let i=0;i<60;i++) {fakeNow+=1;pursuitOptions.onPoint({index:0,total:1})}
const progressFlood=messages.filter(m=>m.type==='calibration_progress').length-before;
fakeNow+=300;pursuitOptions.onProgress({index:0,total:1,progress:40});
window.GazeFollower2.listener(null,null);
subscriber(JSON.stringify({command:'stop'}));
window.GazeFollower2.listener(null,null);
console.log(JSON.stringify({calls,messages,clickOptions,pursuitOptions,progressFlood}));
"""
    script = tmp_path / "host-contract.mjs"
    backend = f"window.GazeFollower2.estimator.activeExecutionProvider={json.dumps(provider)};\n"
    script.write_text(prelude + backend + source + ending)
    result = subprocess.run(
        [node, str(script)], capture_output=True, text=True, check=True, timeout=10
    )
    data = json.loads(result.stdout)
    assert [call for call in data["calls"] if call[0] == "begin"] == [
        ["begin", {"delegate": "GPU"}]
    ]
    assert sum(m["type"] == "ready" for m in data["messages"]) == 1
    assert not any(m["type"] == "error" for m in data["messages"])
    assert ["calibrate", "13-point", "auto", 78, "random"] in data["calls"]
    assert ["filter", 0.6, 0.005, 1] in data["calls"]
    assert ["area", 1536, 960] in data["calls"]
    assert next(m for m in data["messages"] if m["type"] == "calibrated")["penalty_applied"] == 30
    assert next(m for m in data["messages"] if m["type"] == "sample")["screen_norm_xy"] == [
        0.5,
        0.5,
    ]
    assert sum(m["type"] == "calibrated" for m in data["messages"]) == 6
    assert sum(m["type"] == "sample" for m in data["messages"]) == 1
    progress = [m for m in data["messages"] if m["type"] == "calibration_progress"]
    assert any(m["point_index"] == 0 and m["progress_percent"] == 50 for m in progress)
    assert any(m["inference_fps"] == 5 for m in progress)
    diagnostics = next(m for m in data["messages"] if m["type"] == "diagnostics")
    assert diagnostics["execution_provider"] == provider
    assert diagnostics["inference_ms"] == 180
    assert data["clickOptions"] == dict(clickSampleCount=24, preClickMs=200, postClickDelay=100)
    for count in (5, 9, 28):
        assert ["calibrate", f"{count}-point", "click", 78, "random"] in data["calls"]
    assert ["pursuit-speed", 250] in data["calls"]
    assert ["calibrate", "lissajous", "click", 78, "random"] in data["calls"]
    assert data["pursuitOptions"] == {} and data["progressFlood"] == 0
    smooth = [m for m in progress if m.get("mode") == "lissajous"]
    assert smooth and all(m["point_count"] == 1 for m in smooth)
    assert any(m["progress_percent"] == 40 for m in smooth)
    assert "fake-private-key" not in result.stdout and ["end"] in data["calls"]


@pytest.mark.parametrize("clock_mode", ["transient-delay", "all-delayed", "timeout"])
def test_javascript_clock_retries_delays_but_requires_initial_sync(tmp_path, clock_mode):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed for the JavaScript transport contract check")
    # This exercises only our local bridge: no SDK import, key or camera use.
    prelude = (
        "const clockMode = "
        + json.dumps(clock_mode)
        + r""";
let now=1000, boot, periodic, slow=false, timerId=0;
const messages=[], late=[];
globalThis.performance={now:()=>now};
globalThis.document={getElementById:()=>({})};
globalThis.addEventListener=()=>{};
globalThis.qt={webChannelTransport:{}};
const nativeSetTimeout=setTimeout;
globalThis.setTimeout=(fn,ms)=>{
    if(clockMode==='timeout') {queueMicrotask(()=>{now+=ms;fn()});return ++timerId}
    return nativeSetTimeout(fn,ms);
};
globalThis.setInterval=fn=>{periodic=fn;return 1};
const fakeBridge={message(raw){messages.push(JSON.parse(raw))},command:{connect(){}},
    clock(t,cb){
        if(clockMode==='timeout') {late.push(cb);return}
        now+=(slow || clockMode==='all-delayed')?400:1;
        cb('100000000000');
    }};
globalThis.QWebChannel=function(_,cb){boot=cb({objects:{pigchrono:fakeBridge}})};
"""
    )
    ending = r"""
await boot;
const before=messages.filter(m=>m.type==='clock_sync').length;
let afterSlow=before, afterRecovery=before;
if(clockMode==='transient-delay') {
    slow=true;await periodic();
    afterSlow=messages.filter(m=>m.type==='clock_sync').length;
    slow=false;await periodic();
    afterRecovery=messages.filter(m=>m.type==='clock_sync').length;
}
for(const callback of late) callback('100000000000');
console.log(JSON.stringify({messages,before,afterSlow,afterRecovery}));
"""
    script = tmp_path / "clock-contract.mjs"
    script.write_text(prelude + (RESOURCES / "host.js").read_text() + ending)
    result = subprocess.run(
        [node, str(script)], capture_output=True, text=True, check=True, timeout=10
    )
    data = json.loads(result.stdout)
    types = [m["type"] for m in data["messages"]]
    if clock_mode == "transient-delay":
        assert data["before"] == data["afterSlow"] == 8
        assert data["afterRecovery"] == 9
        assert types.count("host_ready") == 1 and "error" not in types
    else:
        assert "host_ready" not in types and "clock_sync" not in types
        assert types.count("error") == 1
        assert "计时同步未完成" in data["messages"][-1]["message"]
