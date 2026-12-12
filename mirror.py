"""UxPlay receiver and loopback-only H.264 preview."""
import shutil
import socket
from pathlib import Path
from time import monotonic

import gi
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo
from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtGui import QImage

Gst.init(None)


def iphone_attached():
    for device in Path("/sys/bus/usb/devices").glob("*"):
        try:
            if (device / "idVendor").read_text().strip() == "05ac" and (
                "iphone" in (device / "product").read_text().lower()
                or (device / "idProduct").read_text().strip() == "12a8"
            ):
                return True
        except OSError:
            continue
    return False


class Mirror(QObject):
    frame = Signal(QImage)
    message = Signal(str)
    changed = Signal()
    stream_started = Signal()

    def __init__(self, receiver_name="Stylus98"):
        super().__init__()
        self.receiver_name = receiver_name
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_log)
        self.process.finished.connect(self.cleanup)
        self.process.errorOccurred.connect(self.process_error)
        self.pipeline = None
        self.last_frame = 0
        self.streaming = False
        self.stopping = False
        self.timer = QTimer(self, interval=33)
        self.timer.timeout.connect(self.poll_frame)

    @property
    def running(self):
        return self.process.state() != QProcess.ProcessState.NotRunning

    @property
    def live(self):
        return self.running and monotonic() - self.last_frame < 5

    def start(self):
        if self.running:
            return
        if not shutil.which("uxplay") or not shutil.which("stdbuf"):
            self.message.emit("The receiver needs UxPlay and stdbuf.")
            return
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        try:
            self.pipeline = Gst.parse_launch(
                f'udpsrc address=127.0.0.1 port={port} '
                'caps="application/x-rtp,media=video,encoding-name=H264,payload=96,clock-rate=90000" '
                '! rtph264depay ! '
                'video/x-h264,alignment=au ! h264parse ! avdec_h264 max-threads=2 thread-type=slice ! '
                'videoconvert ! video/x-raw,format=RGB ! '
                'appsink name=preview max-buffers=1 drop=true sync=false'
            )
            self.sink = self.pipeline.get_by_name("preview")
            self.pipeline.set_state(Gst.State.PLAYING)
        except Exception as exc:
            self.cleanup()
            self.message.emit(f"Video pipeline failed: {exc}")
            return
        self.process.start("stdbuf", [
            "-oL", "-eL", "uxplay",
            "-n", self.receiver_name, "-nh", "-m", "-pin", "-as", "0",
            "-vrtp", f"pt=96 config-interval=1 ! udpsink host=127.0.0.1 port={port} sync=false"
        ])
        self.timer.start()
        self.message.emit(f"On iPhone, choose {self.receiver_name} in Control Center → Screen Mirroring.")
        self.changed.emit()

    def read_log(self):
        while self.process.canReadLine():
            line = bytes(self.process.readLine()).decode(errors="replace").strip()
            if "starting mirroring" in line.lower():
                self.streaming = True
                self.last_frame = 0
                self.stream_started.emit()
            if line:
                self.message.emit(line)

    def process_error(self, _error):
        if not self.stopping:
            self.message.emit(self.process.errorString())
        if not self.running:
            self.cleanup()

    def poll_frame(self):
        bus = self.pipeline.get_bus()
        error = bus.pop_filtered(Gst.MessageType.ERROR)
        if error:
            self.message.emit(str(error.parse_error()[0]))
            self.stop()
            return
        sample = self.sink.emit("try-pull-sample", 0)
        if sample is None:
            return
        info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        buffer = sample.get_buffer()
        ok, mapped = buffer.map(Gst.MapFlags.READ)
        if ok:
            try:
                image = QImage(mapped.data, info.width, info.height, info.stride[0],
                               QImage.Format.Format_RGB888).copy()
                if not image.isNull():
                    if not self.last_frame:
                        self.message.emit(f"Preview received {image.width()} × {image.height()} video.")
                    self.last_frame = monotonic()
                    self.frame.emit(image)
            finally:
                buffer.unmap(mapped)

    def cleanup(self, *_args):
        self.timer.stop()
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        self.last_frame = 0
        self.streaming = False
        self.changed.emit()

    def stop(self):
        self.stopping = True
        if self.running:
            self.process.terminate()
            if not self.process.waitForFinished(700):
                self.process.kill()
                self.process.waitForFinished(700)
        self.cleanup()
        self.stopping = False
