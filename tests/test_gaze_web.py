import json
import math
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from annot_pipeline.gaze_data import validation_result
from annot_pipeline.gaze_metrics import d3_metrics
from annot_pipeline.gaze_web import RESOURCES, SDK_URL, BrowserClock, WebBackend, WebBridge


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


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 101])
def test_browser_clock_rejects_invalid_or_excessive_uncertainty(bad):
    with pytest.raises((ValueError, OverflowError)):
        BrowserClock().sync(1, time.perf_counter_ns(), bad)


def test_web_bridge_exposes_only_bounded_messages_not_file_or_process_access():
    bridge = WebBridge()
    messages = []
    bridge.received.connect(messages.append)
    bridge.message(json.dumps({"type": "open_file", "path": "/etc/passwd"}))
    bridge.message("x" * 128001)
    assert not messages
    bridge.message(json.dumps({"type": "sample", "sequence": 1}))
    assert messages == [{"type": "sample", "sequence": 1}]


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


def test_javascript_transport_contract_with_fake_sdk_without_camera_or_network(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed for the JavaScript transport contract check")
    source = (RESOURCES / "host.js").read_text()
    # Substitute a fake SDK only in this isolated test copy; production imports
    # the official URL. No real key, model, permission or network request exists.
    source = source.replace("await import(SDK_URL)", "({default: window.GazeFollower2})")
    prelude = r"""
const calls=[], messages=[], handlers={};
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
 setGazeListener(fn){this.listener=fn},setStatsListener(){},async begin(){calls.push(['begin'])},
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
window.GazeFollower2.isCalibrated=true;window.GazeFollower2.options.onFinish();
window.GazeFollower2.listener({x:768,y:480,valid:true},1200);
subscriber(JSON.stringify({command:'stop'}));
console.log(JSON.stringify({calls,messages}));
"""
    script = tmp_path / "host-contract.mjs"
    script.write_text(prelude + source + ending)
    result = subprocess.run(
        [node, str(script)], capture_output=True, text=True, check=True, timeout=10
    )
    data = json.loads(result.stdout)
    assert ["calibrate", "13-point", "auto", 78, "random"] in data["calls"]
    assert ["filter", 0.6, 0.005, 1] in data["calls"]
    assert ["area", 1536, 960] in data["calls"]
    assert next(m for m in data["messages"] if m["type"] == "calibrated")["penalty_applied"] == 30
    assert next(m for m in data["messages"] if m["type"] == "sample")["screen_norm_xy"] == [
        0.5,
        0.5,
    ]
    assert "fake-private-key" not in result.stdout and ["end"] in data["calls"]
