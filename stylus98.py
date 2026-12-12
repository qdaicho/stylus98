"""Stylus98 desktop entry point."""
import argparse
import re
import sys

from PySide6.QtCore import QRect, QRectF, Qt, QSettings, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout,
    QGroupBox, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QProxyStyle, QScrollArea, QSpinBox, QStyle, QVBoxLayout, QWidget,
)
from serial.tools.list_ports import comports

from grbl import Grbl, tap_commands
from mirror import Mirror, iphone_attached
from updates import UpdateChecker, launch_updated_app


class Preview(QWidget):
    selected = Signal(float, float)
    GUTTER = 16
    EDGE_SNAP = 8

    def __init__(self):
        super().__init__()
        self.image = QImage()
        self.target = None
        self.waiting_text = "Receiver stopped"
        self.setMinimumSize(280, 400)

    def frame_rect(self):
        available = self.rect().adjusted(self.GUTTER, self.GUTTER, -self.GUTTER, -self.GUTTER)
        size = self.image.size().scaled(available.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2,
                     (self.height() - size.height()) // 2, size.width(), size.height())

    def set_frame(self, image):
        if not self.image.isNull() and self.image.size() != image.size():
            self.target = None
        self.image = image
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#151515"))
        if self.image.isNull():
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.waiting_text)
            return
        rect = self.frame_rect()
        painter.drawImage(rect, self.image)
        painter.setPen(QColor("#727272"))
        painter.drawRect(rect.adjusted(-1, -1, 0, 0))
        if self.target is not None:
            x, y = self.target
            px, py = round(rect.x() + x * rect.width()), round(rect.y() + y * rect.height())
            for color, width in (("#000000", 4), ("#ffff00", 2)):
                painter.setPen(QPen(QColor(color), width))
                painter.drawLine(px - 9, py, px + 9, py)
                painter.drawLine(px, py - 9, px, py + 9)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.image.isNull():
            return
        target = self.target_at(event.position())
        if target is not None:
            self.target = target
            self.selected.emit(*target)
            self.update()

    def target_at(self, point):
        rect = QRectF(self.frame_rect())
        snap = self.EDGE_SNAP
        if rect.isEmpty() or not rect.adjusted(-snap, -snap, snap, snap).contains(point):
            return None
        x = (point.x() - rect.x()) / rect.width()
        y = (point.y() - rect.y()) / rect.height()
        x_inset = 0.5 / self.image.width()
        y_inset = 0.5 / self.image.height()
        return (max(x_inset, min(1 - x_inset, x)),
                max(y_inset, min(1 - y_inset, y)))


class Window(QMainWindow):
    def __init__(self, automatic=True):
        super().__init__()
        self.setWindowTitle("Stylus98")
        self.resize(1050, 820)
        self.settings = QSettings("Stylus98", "Stylus98")
        self.grbl = Grbl()
        self.mirror = Mirror()
        self.updater = UpdateChecker(self)
        self.restart_file = None
        self.motion_buttons = []
        self.phone_present = False
        self.preview = Preview()
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=400)
        self.log.setFont(QFont("Monospace", 10))
        self.log.setMaximumHeight(145)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        sidebar = QWidget()
        left, right = QVBoxLayout(sidebar), QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setWidget(sidebar)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(scroll)
        layout.addLayout(right, 1)
        self.make_serial(left)
        self.make_motion(left)
        self.make_tap(left)
        left.addStretch()
        scroll.setMinimumWidth(sidebar.sizeHint().width() + 18)
        mirror_controls = QHBoxLayout()
        self.usb_label = QLabel()
        self.receiver = self.button("Start receiver", self.toggle_receiver)
        self.auto = QCheckBox("Start receiver when USB iPhone is present")
        self.auto.setChecked(automatic and self.settings.value("auto_receiver", True, bool))
        self.auto.toggled.connect(lambda checked: self.settings.setValue("auto_receiver", checked))
        mirror_controls.addWidget(self.usb_label)
        mirror_controls.addStretch()
        mirror_controls.addWidget(self.receiver)
        right.addLayout(mirror_controls)
        right.addWidget(self.auto)
        self.pairing = QLabel("iPhone Control Center → Screen Mirroring → Stylus98")
        self.pairing.setWordWrap(True)
        right.addWidget(self.pairing)
        self.video_status = QLabel()
        right.addWidget(self.video_status)
        right.addWidget(self.preview, 1)
        right.addWidget(self.log)
        menu = self.menuBar().addMenu("Help")
        self.check_update = menu.addAction("Check for updates",
                                           lambda: self.updater.check(manual=True))
        self.restart_update = menu.addAction("Restart to finish update", self.restart_after_update)
        self.restart_update.setEnabled(False)
        self.updater.message.connect(self.statusBar().showMessage)
        self.updater.available.connect(self.offer_update)
        self.updater.installed.connect(self.update_installed)
        self.grbl.changed.connect(self.refresh)
        self.grbl.message.connect(self.controller_message)
        self.mirror.message.connect(self.mirror_message)
        self.mirror.frame.connect(self.preview.set_frame)
        self.mirror.changed.connect(self.receiver_changed)
        self.mirror.stream_started.connect(self.reset_preview)
        self.preview.selected.connect(lambda *_: self.refresh())
        self.ui_timer = QTimer(self, interval=500)
        self.ui_timer.timeout.connect(self.poll)
        self.ui_timer.start()
        self.poll()
        if automatic:
            QTimer.singleShot(1500, self.updater.check)

    def button(self, text, action, *, motion=False):
        button = QPushButton(text)
        button.clicked.connect(action)
        if motion:
            self.motion_buttons.append(button)
        return button

    def group(self, layout, title):
        group = QGroupBox(title)
        layout.addWidget(group)
        return group

    def make_serial(self, layout):
        form = QFormLayout(self.group(layout, "GRBL controller"))
        self.ports = QComboBox(editable=True)
        self.scan_ports()
        form.addRow("Port · 115200 baud", self.ports)
        row = QHBoxLayout()
        self.connect_button = self.button("Connect", self.toggle_serial)
        row.addWidget(self.connect_button)
        row.addWidget(self.button("Scan", self.scan_ports))
        form.addRow(row)
        self.position = QLabel()
        self.position.setFont(QFont("Monospace", 10))
        self.position.setStyleSheet("color:#151515; background:#fff; border:1px inset #686868; padding:7px")
        form.addRow(self.position)

    def make_motion(self, layout):
        grid = QGridLayout(self.group(layout, "Machine controls"))
        self.home = self.button("Home ($H)", self.home_machine)
        self.unlock = self.button("Unlock alarm", lambda: self.grbl.alarm_command("$X"))
        self.hold = self.button("Feed hold / cancel jog", self.hold_motion)
        self.hold.setStyleSheet("color:#820000;font-weight:bold")
        grid.addWidget(self.home, 0, 0)
        grid.addWidget(self.unlock, 0, 1)
        grid.addWidget(self.button("Read settings", self.read_settings), 0, 2)
        grid.addWidget(self.hold, 1, 0, 1, 2)
        self.resume = self.button("Resume", self.resume_motion)
        grid.addWidget(self.resume, 1, 2)
        self.step = QComboBox()
        self.step.addItems(["0.1", "1", "5", "10"])
        self.step.setCurrentText("1")
        grid.addWidget(QLabel("Jog step (mm)"), 2, 0)
        grid.addWidget(self.step, 2, 1, 1, 2)
        for axis, direction, row, column in (
            ("Y", 1, 3, 1), ("X", -1, 4, 0), ("X", 1, 4, 2),
            ("Y", -1, 5, 1), ("Z", 1, 3, 2), ("Z", -1, 5, 2),
        ):
            label = axis + ("+" if direction > 0 else "−")
            grid.addWidget(self.button(label, lambda _, a=axis, d=direction: self.jog(a, d),
                                       motion=True), row, column)
        for column, axes in enumerate(("XY", "Z", "XYZ")):
            grid.addWidget(self.button("Zero " + axes, lambda _, a=axes: self.zero(a),
                                       motion=True), 6, column)
        grid.addWidget(self.button("Enable homing…", self.enable_homing), 7, 0, 1, 3)

    def make_tap(self, layout):
        form = QFormLayout(self.group(layout, "Phone calibration · G54"))
        self.width_mm = self.number("width", 66.59, 10, 200)
        self.height_mm = self.number("height", 144.78, 20, 250)
        self.lift = self.number("lift", 2, 0.5, 10)
        form.addRow("Screen width (mm)", self.width_mm)
        form.addRow("Screen height (mm)", self.height_mm)
        form.addRow("Lift above glass (mm)", self.lift)
        self.xy_feed = self.feed_control("xy_feed", 1000, 50, 3000)
        self.z_feed = self.feed_control("z_feed", 600, 60, 1000)
        form.addRow("XY travel (mm/min)", self.xy_feed)
        form.addRow("Z clearance (mm/min)", self.z_feed)
        hint = QLabel("XY zero at bottom-left, +X right, +Y up.\nZ zero at touch, +Z away from glass.")
        form.addRow(hint)
        self.arm = QCheckBox("Phone secured, path clear, calibration verified")
        self.arm.toggled.connect(lambda _: self.refresh())
        form.addRow(self.arm)
        self.target_label = QLabel("Click the mirrored image to select a target.")
        form.addRow(self.target_label)
        self.tap = self.button("Tap selected point", self.tap_target)
        form.addRow(self.tap)
        self.tap_status = QLabel(wordWrap=True)
        self.tap_status.setMaximumWidth(350)
        form.addRow(self.tap_status)
        for name, field in (("width", self.width_mm), ("height", self.height_mm), ("lift", self.lift)):
            field.valueChanged.connect(lambda value, key=name: self.calibration_changed(key, value))

    def number(self, key, default, low, high):
        field = QDoubleSpinBox(decimals=2, minimum=low, maximum=high)
        field.setValue(self.settings.value(key, default, float))
        return field

    def feed_control(self, key, default, low, high):
        field = QSpinBox(minimum=low, maximum=high, singleStep=50)
        field.setValue(self.settings.value(key, default, int))
        field.valueChanged.connect(lambda value: self.settings.setValue(key, value))
        return field

    def calibration_changed(self, name, value):
        self.settings.setValue(name, value)
        self.arm.setChecked(False)
        self.refresh()

    def scan_ports(self):
        selected = self.ports.currentText() or self.settings.value("port", "/dev/ttyUSB0", str)
        self.ports.clear()
        self.ports.addItems(sorted(port.device for port in comports()))
        self.ports.setCurrentText(selected)

    def toggle_serial(self):
        self.arm.setChecked(False)
        if self.grbl.port:
            self.grbl.close()
        else:
            path = self.ports.currentText().strip()
            self.grbl.open(path)
            if self.grbl.port:
                self.settings.setValue("port", path)

    def controller_message(self, text):
        if text.startswith(("ALARM:", "error:", "Grbl", "Controller response timed out")):
            self.arm.setChecked(False)
        self.log.appendPlainText(text)

    def mirror_message(self, text):
        self.log.appendPlainText(text)
        pin = re.search(r'ENTER PIN\s*=\s*"([0-9]{4})"', text, re.IGNORECASE)
        if pin:
            self.pairing.setText(f"Enter this AirPlay PIN on your iPhone: {pin[1]}")

    def toggle_receiver(self):
        if self.mirror.running:
            self.mirror.stop()
        else:
            self.mirror.start()

    def receiver_changed(self):
        self.receiver.setText("Stop receiver" if self.mirror.running else "Start receiver")
        if not self.mirror.running:
            self.arm.setChecked(False)
            self.pairing.setText("iPhone Control Center → Screen Mirroring → Stylus98")
            self.reset_preview()
        self.refresh()

    def reset_preview(self):
        self.arm.setChecked(False)
        self.preview.target = None
        self.preview.set_frame(QImage())

    def poll(self):
        present = iphone_attached()
        if present and not self.phone_present and self.auto.isChecked():
            self.mirror.start()
        self.phone_present = present
        self.usb_label.setText("iPhone on USB" if present else "iPhone USB disconnected")
        if self.preview.image.isNull():
            self.video_status.setText("")
        elif self.mirror.live:
            self.video_status.setText("Live iPhone preview")
        else:
            self.video_status.setText("Last received frame · confirm before tapping")
        if not self.mirror.running:
            self.preview.waiting_text = "Receiver stopped"
        elif self.mirror.streaming:
            self.preview.waiting_text = "AirPlay connected · waiting for first video frame"
        else:
            self.preview.waiting_text = "Select Stylus98 in iPhone Screen Mirroring"
        if self.preview.image.isNull():
            self.preview.update()
        self.refresh()

    def target_mm(self):
        if self.preview.target is None:
            return None
        x, y = self.preview.target
        return x * self.width_mm.value(), (1 - y) * self.height_mm.value()

    def portrait_matches(self):
        image = self.preview.image
        if image.isNull():
            return False
        expected = self.width_mm.value() / self.height_mm.value()
        return abs(image.width() / image.height() / expected - 1) < 0.08

    def refresh(self):
        if not hasattr(self, "tap"):
            return
        g = self.grbl
        self.restart_update.setEnabled(bool(self.restart_file and (not g.port or g.idle)))
        self.connect_button.setText("Disconnect" if g.port else "Connect")
        self.ports.setEnabled(not g.port)
        for button in self.motion_buttons:
            button.setEnabled(g.idle)
        self.home.setEnabled(g.idle or g.state == "Alarm" and not g.pending)
        self.unlock.setEnabled(g.state == "Alarm" and not g.pending)
        self.hold.setEnabled(bool(g.port))
        self.resume.setEnabled(bool(g.port and g.state == "Hold" and not g.pending))
        rows = [g.state or ("Waiting for GRBL" if g.port else "Disconnected")]
        for label, pos in (("Work", g.work), ("Machine", g.machine)):
            values = "   ".join(f"{axis} {value:.3f}" for axis, value in zip("XYZ", pos)) if pos else "—"
            rows.append(f"{label}  {values}")
        self.position.setText("\n".join(rows))
        target = self.target_mm()
        self.target_label.setText(f"Target  X {target[0]:.2f}   Y {target[1]:.2f} mm"
                                  if target else "Click the mirrored image to select a target.")
        reason = self.tap_blocker(target)
        self.tap.setEnabled(not reason)
        self.tap_status.setText(reason or ("Ready to tap." if self.mirror.live
                                          else "Confirm the target on the phone before tapping."))

    def tap_blocker(self, target):
        if not self.grbl.port:
            return "Connect the GRBL controller."
        if not self.grbl.idle:
            return "Wait for the controller to report Idle."
        if self.grbl.work is None:
            return "Waiting for work coordinates after zeroing."
        if not self.mirror.running or self.preview.image.isNull():
            return "Start mirroring and wait for a video frame."
        if not self.portrait_matches():
            return "Match the portrait video to the calibrated screen dimensions."
        if not target or not (0 < target[0] < self.width_mm.value()
                              and 0 < target[1] < self.height_mm.value()):
            return "Select a point inside the iPhone preview."
        if not self.arm.isChecked():
            return "Verify the phone and check the calibration box after zeroing."
        return ""

    def jog(self, axis, direction):
        step = direction * float(self.step.currentText())
        feed = min(self.z_feed.value(), 300) if axis == "Z" else self.xy_feed.value()
        self.grbl.run(f"$J=G91 G21 {axis}{step:.3f} F{feed}")

    def zero(self, axes):
        self.arm.setChecked(False)
        coordinates = " ".join(axis + "0" for axis in axes)
        self.grbl.run(f"G21 G90 G54 G10 L20 P1 {coordinates}", "$#")

    def read_settings(self):
        if self.grbl.state == "Alarm":
            self.grbl.alarm_command("$$")
        else:
            self.grbl.run("$$", "$I")

    def enable_homing(self):
        if not (self.grbl.idle or self.grbl.state == "Alarm"):
            return
        if QMessageBox.question(self, "Enable homing",
            "Are working X, Y and Z homing switches installed and is homing configured? "
            "This writes $22=1 to the controller.") == QMessageBox.StandardButton.Yes:
            if self.grbl.state == "Alarm":
                self.grbl.alarm_command("$22=1")
            else:
                self.grbl.run("$22=1", "$$")

    def home_machine(self):
        if QMessageBox.question(self, "Home machine",
            "Clear the machine and remove the phone from the moving area. "
            "Home using installed and configured limit switches?") != QMessageBox.StandardButton.Yes:
            return
        self.arm.setChecked(False)
        if self.grbl.state == "Alarm":
            self.grbl.alarm_command("$H")
        else:
            self.grbl.run("$H")

    def hold_motion(self):
        self.arm.setChecked(False)
        self.grbl.hold()

    def resume_motion(self):
        if self.grbl.port and self.grbl.state == "Hold":
            self.grbl.send(b"~")

    def tap_target(self):
        target = self.target_mm()
        if self.tap_blocker(target):
            return
        if not self.mirror.live:
            self.preview.setEnabled(False)
            try:
                answer = QMessageBox.question(
                    self, "Confirm last video frame",
                    "The preview has no recent frame. Verify on the physical iPhone that "
                    "the selected point still shows the intended target. Tap that point?"
                )
            finally:
                self.preview.setEnabled(True)
            if answer != QMessageBox.StandardButton.Yes or target != self.target_mm():
                return
        if not self.tap_blocker(target):
            self.grbl.run(*tap_commands(*target, self.width_mm.value(),
                                        self.height_mm.value(), self.lift.value(),
                                        self.xy_feed.value(), self.z_feed.value()))

    def offer_update(self, version, asset):
        if self.restart_file:
            return
        if not self.updater.can_install(asset):
            self.statusBar().showMessage(
                f"Version {version} is available. Run the compiled app from a writable location "
                "to install it in-app.", 12000)
            return
        if QMessageBox.question(
            self, "Stylus98 update",
            f"Download and install {version}? Stylus98 will restart if the controller is idle."
        ) == QMessageBox.StandardButton.Yes:
            self.updater.install(asset)

    def update_installed(self, path):
        self.restart_file = path
        self.check_update.setEnabled(False)
        self.refresh()
        if self.grbl.port and not self.grbl.idle:
            self.statusBar().showMessage(
                "Update installed. When the CNC is idle, choose Help → Restart to finish update.")
        else:
            self.restart_after_update()

    def restart_after_update(self):
        if not self.restart_file or self.grbl.port and not self.grbl.idle:
            return
        self.grbl.close()
        self.mirror.stop()
        if launch_updated_app(self.restart_file):
            self.close()
        else:
            self.statusBar().showMessage("Could not restart. Use Help → Restart to try again.")

    def closeEvent(self, event):
        if self.grbl.port and not self.grbl.idle:
            self.grbl.hold()
        self.grbl.close()
        self.mirror.stop()
        event.accept()


class ClassicStyle(QProxyStyle):
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_EtchDisabledText:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def apply_classic_theme(app):
    app.setStyle(ClassicStyle("Windows"))
    app.setFont(QFont("Sans Serif", 11))
    palette = QPalette()
    colors = {
        "Window": "#c0c0c0", "WindowText": "#161616",
        "Button": "#c0c0c0", "ButtonText": "#161616",
        "Base": "#ffffff", "AlternateBase": "#eeeeee", "Text": "#161616",
        "Light": "#ffffff", "Midlight": "#e2e2e2", "Mid": "#999999",
        "Dark": "#686868", "Shadow": "#2b2b2b",
        "Highlight": "#000080", "HighlightedText": "#ffffff",
        "ToolTipBase": "#ffffdd", "ToolTipText": "#161616",
        "PlaceholderText": "#505050",
    }
    for role, color in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in ("WindowText", "ButtonText", "Text", "PlaceholderText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role),
                         QColor("#515151"))
    app.setPalette(palette)
    app.setStyleSheet("""
        QPushButton { padding: 4px 8px; min-height: 21px; }
        QGroupBox { font-weight: bold; margin-top: 7px; }
        QGroupBox::title { subcontrol-origin: margin; left: 7px; padding: 0 2px; }
        QCheckBox { spacing: 6px; padding: 2px 0; }
    """)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-auto", action="store_true", help="Skip automatic receiver and update startup")
    parser.add_argument("--smoke", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    apply_classic_theme(app)
    window = Window(automatic=not (args.no_auto or args.smoke))
    window.show()
    if args.smoke:
        QTimer.singleShot(500, window.close)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
