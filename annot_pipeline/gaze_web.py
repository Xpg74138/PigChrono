"""GazeFollower2 WebSDK transport; no Python eye model or regression fallback."""

from __future__ import annotations

import json
import math
import os
import secrets
import time
from pathlib import Path

from PySide6.QtCore import QFile, QIODevice, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import QHostAddress, QTcpServer

SDK_VERSION = "2.4.0"
SDK_URL = f"https://cdn.jsdelivr.net/npm/@gazefollower/web@{SDK_VERSION}/dist/gazefollower2.min.js"
RESOURCES = Path(__file__).with_name("resources") / "gaze"


def prepare_webengine():
    # Keep inference timers running when the calibration view is hidden. These
    # affect renderer scheduling only; never disable browser sandbox/security.
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "").split()
    for flag in (
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    ):
        if flag not in flags:
            flags.append(flag)
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join(flags)


def installation_check(*, probe_browser=False):
    # Importing checks the frozen Qt modules without opening a browser/camera or
    # consuming an official SDK session. Authorization is a separate user action.
    prepare_webengine()
    from PySide6 import QtWebChannel, QtWebEngineCore, QtWebEngineWidgets  # noqa: F401

    if not all((RESOURCES / name).is_file() for name in ("index.html", "host.js")):
        raise RuntimeError("GazeFollower2 页面资源缺失，请重新安装。")
    result = dict(
        ok=True,
        backend="GazeFollower2",
        version=SDK_VERSION,
        camera_opened=False,
        authorized=False,
        model_inference_tested=False,
    )
    if probe_browser:
        from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile

        loop = QEventLoop()
        profile = QWebEngineProfile()
        page = QWebEnginePage(profile)
        verified = []

        def loaded(ok):
            if ok:
                page.runJavaScript(
                    "typeof WebAssembly === 'object' && typeof performance.now === 'function'",
                    lambda value: (verified.append(value is True), loop.quit()),
                )
            else:
                loop.quit()

        page.loadFinished.connect(loaded)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(10000)
        page.setHtml("<!doctype html><title>PigChrono browser probe</title>")
        loop.exec()
        timeout.stop()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(page, QEvent.DeferredDelete)
        profile.deleteLater()
        QCoreApplication.sendPostedEvents(profile, QEvent.DeferredDelete)
        if verified != [True]:
            raise RuntimeError("QtWebEngine 浏览器运行检查失败。")
        result["browser_process_tested"] = True
    return result


class BrowserClock:
    """Map SDK performance.now() to Qt perf_counter_ns using minimum-RTT probes."""

    def __init__(self):
        self.probes = []

    def sync(self, midpoint_ms, qt_ns, rtt_ms):
        midpoint_ms, qt_ns, rtt_ms = float(midpoint_ms), int(qt_ns), float(rtt_ms)
        if (
            not all(math.isfinite(v) for v in (midpoint_ms, qt_ns, rtt_ms))
            or min(midpoint_ms, qt_ns, rtt_ms) < 0
        ):
            raise ValueError("浏览器计时同步无效。")
        # A busy renderer/Qt event loop can delay one periodic probe. It says
        # nothing about SDK sample validity: retain the last good mapping, and
        # let the next probe retry. Never introduce a high-uncertainty offset.
        if rtt_ms > 100 or abs(time.perf_counter_ns() - qt_ns) > 5_000_000_000:
            return False
        self.probes.append((rtt_ms, qt_ns - midpoint_ms * 1_000_000))
        self.probes = self.probes[-16:]
        return True

    def convert(self, milliseconds):
        if not self.probes or not math.isfinite(milliseconds):
            raise ValueError("浏览器计时尚未同步。")
        rtt, offset = min(self.probes)
        return round(milliseconds * 1_000_000 + offset), rtt / 2


class LocalPageServer(QTcpServer):
    """Serve exactly three application assets on a random loopback-only URL."""

    def __init__(self, parent):
        super().__init__(parent)
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.pending = {}
        self.newConnection.connect(self.accept_connections)
        if not self.listen(QHostAddress.LocalHost, 0):
            raise RuntimeError("无法启动本机眼动页面：" + self.errorString())
        self.url = QUrl(f"http://127.0.0.1:{self.serverPort()}{self.prefix}")

    def accept_connections(self):
        while self.hasPendingConnections():
            socket = self.nextPendingConnection()
            self.pending[socket] = b""
            socket.readyRead.connect(lambda socket=socket: self.respond(socket))
            socket.disconnected.connect(lambda socket=socket: self.pending.pop(socket, None))
            socket.disconnected.connect(socket.deleteLater)
            QTimer.singleShot(5000, socket, socket.disconnectFromHost)

    def respond(self, socket):
        request = self.pending.get(socket, b"") + bytes(socket.readAll())
        self.pending[socket] = request
        if len(request) > 8192:
            socket.disconnectFromHost()
            return
        if b"\r\n\r\n" not in request:
            return
        first = request.split(b"\r\n", 1)[0].split()
        body, mime, status = b"Not found", "text/plain", "404 Not Found"
        host = f"host: 127.0.0.1:{self.serverPort()}".encode()
        if len(first) == 3 and first[0] == b"GET" and host in request.lower().split(b"\r\n"):
            path = first[1].decode("ascii", errors="replace")
            allowed = {
                self.prefix: ("index.html", "text/html"),
                self.prefix + "host.js": ("host.js", "text/javascript"),
            }
            if path in allowed:
                name, mime = allowed[path]
                body, status = (RESOURCES / name).read_bytes(), "200 OK"
            elif path == self.prefix + "channel.js":
                resource = QFile(":/qtwebchannel/qwebchannel.js")
                if resource.open(QIODevice.ReadOnly):
                    body, mime, status = bytes(resource.readAll()), "text/javascript", "200 OK"
        header = (
            f"HTTP/1.1 {status}\r\nContent-Type: {mime}; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
            # Required for SharedArrayBuffer / the official SDK's WASM threads.
            # credentialless permits public CDN scripts without relaxing CORS
            # for API fetches or disabling the Chromium sandbox.
            "Cross-Origin-Opener-Policy: same-origin\r\n"
            "Cross-Origin-Embedder-Policy: credentialless\r\n"
            "X-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
        )
        socket.write(header.encode() + body)
        socket.disconnectFromHost()


class WebBridge(QObject):
    received = Signal(dict)
    command = Signal(str)

    @Slot(float, result=str)
    def clock(self, _browser_ms):
        return str(time.perf_counter_ns())

    @Slot(str)
    def message(self, payload):
        if len(payload) > 128_000:
            return
        try:
            message = json.loads(payload)
            if isinstance(message, dict) and message.get("type") in {
                "host_ready",
                "ready",
                "sample",
                "clock_sync",
                "calibrated",
                "error",
                "diagnostics",
                "cancelled",
                "stopped",
                "calibration_progress",
            }:
                self.received.emit(message)
        except (ValueError, TypeError):
            self.received.emit(dict(type="error", message="眼动页面返回无效数据。"))


class WebBackend(QObject):
    """Lazy QtWebEngine host. Hidden view retains its calibrated full-screen viewport."""

    def __init__(self, controller, key, settings):
        super().__init__(controller)
        prepare_webengine()
        from PySide6.QtCore import Qt
        from PySide6.QtWebChannel import QWebChannel
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
        from PySide6.QtWebEngineWidgets import QWebEngineView

        owner = self

        class Page(QWebEnginePage):
            def acceptNavigationRequest(self, url, _kind, main_frame):
                return not main_frame or url == owner.server.url or url.toString() == "about:blank"

            def javaScriptConsoleMessage(self, _level, _message, _line, _source):
                pass  # SDK authorization responses may contain identifiers; never log them.

        class View(QWebEngineView):
            def closeEvent(self, event):
                event.ignore()
                owner.controller.disconnect_camera()

            def keyPressEvent(self, event):
                if event.key() == Qt.Key_Escape:
                    owner.controller.disconnect_camera()
                    event.accept()
                else:
                    super().keyPressEvent(event)

        self.controller, self.key, self.settings = controller, key, settings
        self.clock_mapping, self.closed = BrowserClock(), False
        self.server = LocalPageServer(self)
        self.profile = QWebEngineProfile(self)  # Off-the-record, no persisted credentials.
        self.profile.downloadRequested.connect(lambda download: download.cancel())
        self.page = Page(self.profile, self)
        self.channel, self.bridge = QWebChannel(self.page), WebBridge(self.page)
        self.channel.registerObject("pigchrono", self.bridge)
        self.page.setWebChannel(self.channel)
        self.bridge.received.connect(self.message)
        self.view = View()
        self.view.setWindowTitle("GazeFollower2 · Esc 断开摄像头")
        self.view.setPage(self.page)
        self.page.settings().setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        self.page.permissionRequested.connect(self.permission)
        self.page.renderProcessTerminated.connect(
            lambda *_: (
                controller.fail("GazeFollower2 浏览器进程已退出。") if not self.closed else None
            )
        )
        self.page.loadFinished.connect(
            lambda ok: (
                controller.fail("眼动本机页面加载失败。") if not ok and not self.closed else None
            )
        )
        self.show()
        self.page.setUrl(self.server.url)

    def permission(self, permission):
        from PySide6.QtWebEngineCore import QWebEnginePermission

        if (
            not self.closed
            and self.controller.dialog.consent.isChecked()
            and permission.origin().host() == "127.0.0.1"
            and permission.origin().port() == self.server.serverPort()
            and permission.permissionType() == QWebEnginePermission.PermissionType.MediaVideoCapture
        ):
            permission.grant()
        else:
            permission.deny()

    def show(self):
        screen = self.controller.monitor
        self.view.setGeometry(screen.geometry())
        self.view.winId()
        self.view.windowHandle().setScreen(screen)
        self.view.showFullScreen()
        self.view.raise_()

    def background(self):
        from PySide6.QtWebEngineCore import QWebEnginePage

        self.view.hide()
        self.page.setLifecycleState(QWebEnginePage.LifecycleState.Active)
        # Preserve page visibility and SDK timer activity without a window over
        # the annotation canvas; do not change its calibrated viewport size.
        self.page.setVisible(True)

    def send(self, command, **fields):
        if not self.closed:
            self.bridge.command.emit(json.dumps(dict(command=command, **fields), allow_nan=False))

    def message(self, message):
        try:
            self.handle_message(message)
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            stage = {
                "clock_sync": "计时同步",
                "sample": "采样",
                "ready": "初始化",
                "calibrated": "校准结果",
            }.get(message.get("type"), "通信")
            # Identify the failing stage, but never echo payloads/exception text
            # that could contain a personal project key or SDK account details.
            self.controller.fail(
                f"GazeFollower2 {stage}数据格式异常（{type(error).__name__}），请重新连接。"
            )

    def handle_message(self, message):
        if self.closed:
            return
        kind = message["type"]
        if kind == "clock_sync":
            self.clock_mapping.sync(message["midpoint_ms"], message["qt_ns"], message["rtt_ms"])
            return
        if kind == "host_ready":
            self.send("connect", project_key=self.key, participant=self.settings["participant"])
            self.key = ""
            return
        if kind == "sample":
            try:
                timestamp, uncertainty = self.clock_mapping.convert(message.pop("browser_ms"))
            except (ValueError, KeyError):
                return
            message.update(
                capture_ns=timestamp,
                inference_started_ns=timestamp,
                processed_ns=time.perf_counter_ns(),
                sync_uncertainty_ms=uncertainty,
            )
        elif kind in ("ready", "calibrated"):
            self.background()
        if kind == "ready":
            if not self.clock_mapping.probes:
                self.controller.fail(
                    "GazeFollower2 浏览器计时尚未同步，请关闭占用较高的程序后重新连接。"
                )
                return
            message.update(
                backend="GazeFollower2",
                version=SDK_VERSION,
                sdk_url=SDK_URL,
                clock="browser-performance-now-mapped-to-perf-counter-ns",
                timestamp_source="sdk_inference_started_perf_clock",
            )
        self.controller.message(message)

    def close(self):
        if self.closed:
            return
        self.send("stop")
        self.closed, self.key = True, ""
        self.bridge.blockSignals(True)
        self.server.close()
        self.view.hide()
        # Destroying the page/profile also terminates media tracks if SDK.end()
        # fails or is still initializing. No calibration finish/train on cancel.
        self.view.deleteLater()
        self.page.deleteLater()
        self.page.destroyed.connect(self.profile.deleteLater)
        self.page.destroyed.connect(self.deleteLater)
