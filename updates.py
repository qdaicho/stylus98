"""Check GitHub Releases and atomically replace a verified portable binary."""
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QIODevice, QObject, QSaveFile, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

VERSION = "0.1.0"
REPOSITORY = "qdaicho/stylus98"
ASSET = "stylus98-linux-x86_64"


def version_parts(tag):
    if re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
        return tuple(map(int, tag.lstrip("v").split(".")))
    return ()


def github_url(url, prefix):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.netloc == "github.com"
            and parsed.path.startswith(f"/{REPOSITORY}/releases/{prefix}"))


class UpdateChecker(QObject):
    available = Signal(str, str, dict)
    message = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.reply = None
        self.download = None

    def check(self, manual=False):
        if self.reply or self.download:
            return
        request = QNetworkRequest(QUrl(f"https://api.github.com/repos/{REPOSITORY}/releases/latest"))
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setTransferTimeout(8000)
        self.reply = self.network.get(request)
        self.reply.finished.connect(lambda: self.finished(manual))

    def finished(self, manual):
        reply, self.reply = self.reply, None
        if reply.error() != QNetworkReply.NetworkError.NoError:
            if manual:
                self.message.emit("Update check failed: " + reply.errorString())
            reply.deleteLater()
            return
        try:
            release = json.loads(bytes(reply.readAll()))
            tag = release["tag_name"]
            url = release["html_url"]
            if github_url(url, "tag/") and version_parts(tag) > version_parts(VERSION):
                asset = next((a for a in release.get("assets", []) if a.get("name") == ASSET), {})
                self.available.emit(tag, url, asset)
            elif manual:
                self.message.emit(f"Stylus98 {VERSION} is up to date.")
        except (KeyError, TypeError, ValueError):
            if manual:
                self.message.emit("GitHub returned invalid release information.")
        finally:
            reply.deleteLater()

    def can_install(self, asset):
        if "__compiled__" not in globals() or self.download:
            return False
        path = Path(sys.argv[0]).resolve()
        try:
            size = asset.get("size", 0)
            return (path.is_file() and os.access(path.parent, os.W_OK)
                    and asset.get("name") == ASSET
                    and github_url(asset.get("browser_download_url", ""), "download/")
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or "")
                    and 0 < size < 200_000_000)
        except (OSError, TypeError, ValueError):
            return False

    def install(self, asset):
        if not self.can_install(asset):
            return
        path = Path(sys.argv[0]).resolve()
        output = QSaveFile(str(path))
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            self.message.emit("Could not stage update: " + output.errorString())
            return
        try:
            os.fchmod(output.handle(), path.stat().st_mode & 0o777)
        except OSError as error:
            output.cancelWriting()
            self.message.emit(f"Could not set update permissions: {error}")
            return
        request = QNetworkRequest(QUrl(asset["browser_download_url"]))
        request.setTransferTimeout(20000)
        reply = self.download = self.network.get(request)
        digest = hashlib.sha256()
        size = 0
        failed = False

        def read():
            nonlocal size, failed
            data = bytes(reply.readAll())
            size += len(data)
            if size > asset["size"] or output.write(data) != len(data):
                failed = True
                reply.abort()
            else:
                digest.update(data)

        def done():
            self.download = None
            if (failed or reply.error() != QNetworkReply.NetworkError.NoError
                or size != asset["size"] or "sha256:" + digest.hexdigest() != asset["digest"]):
                output.cancelWriting()
                self.message.emit("Update failed verification. The current app is intact.")
            elif output.commit():
                self.message.emit("Update installed. Close and reopen Stylus98 to use it.")
            else:
                self.message.emit("Could not install update: " + output.errorString())
            reply.deleteLater()

        reply.readyRead.connect(read)
        reply.finished.connect(done)
        self.message.emit("Downloading update from GitHub Releases…")
