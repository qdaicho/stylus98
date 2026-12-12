"""Small, single-command-at-a-time GRBL 1.1 transport."""
import fcntl
import shutil
import subprocess
import termios
from collections import deque
from time import monotonic

import serial
from PySide6.QtCore import QObject, QTimer, Signal


class Grbl(QObject):
    changed = Signal()
    message = Signal(str)

    def __init__(self):
        super().__init__()
        self.port = None
        self.state = ""
        self.machine = self.work = self.offset = None
        self.homing = None
        self.queue = deque()
        self.pending = None
        self.buffer = bytearray()
        self.last_status = 0
        self.last_query = 0
        self.ready_after = 0
        self.timer = QTimer(self, interval=25)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    @property
    def idle(self):
        return bool(self.port and self.state == "Idle" and not self.pending
                    and not self.queue and monotonic() - self.last_status < 1)

    def open(self, path):
        if self.port:
            return
        if shutil.which("fuser") and subprocess.run(
            ["fuser", "-s", path], check=False
        ).returncode == 0:
            self.message.emit("Close the other CNC sender before connecting.")
            return
        try:
            self.port = serial.Serial(path, 115200, timeout=0, write_timeout=0.2,
                                      exclusive=True)
            fcntl.ioctl(self.port.fileno(), termios.TIOCEXCL)
        except (OSError, serial.SerialException) as exc:
            self.close()
            self.message.emit(str(exc))
            return
        self.ready_after = monotonic() + 2
        self.message.emit(f"Opened {path} at 115200 baud")
        self.changed.emit()

    def close(self):
        if self.port:
            self.port.close()
        self.port = None
        self.pending = None
        self.queue.clear()
        self.buffer.clear()
        self.state = ""
        self.machine = self.work = self.offset = None
        self.homing = None
        self.last_status = self.last_query = 0
        self.changed.emit()

    def send(self, payload):
        try:
            self.port.write(payload)
            return True
        except (OSError, serial.SerialException) as exc:
            self.close()
            self.message.emit(str(exc))
            return False

    def run(self, *commands):
        if not self.idle:
            return
        self.queue.extend(commands)
        self.advance()
        self.changed.emit()

    def alarm_command(self, command):
        if self.port and self.state == "Alarm" and not self.pending:
            self.queue.append(command)
            self.advance()
            self.changed.emit()

    def hold(self):
        if self.port:
            self.queue.clear()
            self.send(b"!\x85")
            self.message.emit("Feed hold / jog cancel requested")
            self.changed.emit()

    def advance(self):
        if not self.queue:
            return
        command = self.queue.popleft()
        if self.send(command.encode("ascii") + b"\n"):
            self.message.emit("> " + command)
            self.pending = (command, monotonic() + (120 if command == "$H" else 65))
            if command.startswith(("$J=", "$H", "G21 G90 G54 G1 ")):
                self.state = ""

    def tick(self):
        if not self.port:
            return
        now = monotonic()
        try:
            self.buffer.extend(self.port.read(8192))
        except (OSError, serial.SerialException) as exc:
            self.close()
            self.message.emit(str(exc))
            return
        while b"\n" in self.buffer:
            raw, _, self.buffer = self.buffer.partition(b"\n")
            self.receive(raw.decode("ascii", errors="replace").strip())
            if not self.port:
                return
        if self.pending and now > self.pending[1]:
            self.queue.clear()
            self.pending = None
            self.send(b"!\x85")
            self.message.emit("Controller response timed out. Feed hold requested. Reconnect before sending commands.")
            self.close()
            return
        if now >= self.ready_after and now - self.last_query >= 0.2:
            self.last_query = now
            self.send(b"?")
            if now - self.last_status > 1 and self.state:
                self.state = ""
                self.changed.emit()

    def receive(self, line):
        if not line:
            return
        if line.startswith("<") and line.endswith(">"):
            fields = line[1:-1].split("|")
            self.state = fields[0].split(":")[0]
            for field in fields[1:]:
                name, _, value = field.partition(":")
                if name in {"MPos", "WPos", "WCO"}:
                    try:
                        xyz = tuple(float(part) for part in value.split(","))
                        if len(xyz) != 3:
                            continue
                    except ValueError:
                        continue
                    if name == "MPos":
                        self.machine, self.work = xyz, None
                    elif name == "WPos":
                        self.work, self.machine = xyz, None
                    else:
                        self.offset = xyz
            if self.offset is not None:
                if self.machine is not None:
                    self.work = tuple(m - o for m, o in zip(self.machine, self.offset))
                elif self.work is not None:
                    self.machine = tuple(w + o for w, o in zip(self.work, self.offset))
            self.last_status = monotonic()
            self.changed.emit()
            return
        if line.startswith("Grbl") or line.startswith("ALARM:"):
            self.queue.clear()
            self.pending = None
            self.offset = self.machine = self.work = None
            self.state = "Alarm" if line.startswith("ALARM:") else ""
        if line == "$22=1":
            self.homing = True
        elif line == "$22=0":
            self.homing = False
        self.message.emit(line)
        if self.pending and (line == "ok" or line.startswith("error:")):
            command, _ = self.pending
            self.pending = None
            if line == "ok":
                if command.startswith("G10"):
                    self.offset = self.work = None
                self.advance()
            else:
                self.queue.clear()
        self.changed.emit()


def tap_commands(x, y, width, height, lift, xy_feed=1000, z_feed=600):
    """Return a staged tap in the calibrated G54 frame, with no Z overtravel."""
    if not (0 < x < width and 0 < y < height and 0.5 <= lift <= 10):
        raise ValueError("Tap target or lift is outside the calibrated range")
    if not (50 <= xy_feed <= 3000 and 60 <= z_feed <= 1000):
        raise ValueError("Travel speed is outside the supported range")
    return (
        "M5",
        f"G21 G90 G54 G1 Z{lift:.3f} F{z_feed}", "G4 P0",
        f"G21 G90 G54 G1 X{x:.3f} Y{y:.3f} F{xy_feed}", "G4 P0",
        f"G21 G90 G54 G1 Z0.350 F{z_feed}", "G4 P0",
        "G21 G90 G54 G1 Z0 F120", "G4 P0.12",
        f"G21 G90 G54 G1 Z{lift:.3f} F{z_feed}", "G4 P0",
    )
