#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
compiler="${PYTHON:-.venv/bin/python}"
exec "$compiler" -m nuitka --mode=onefile --enable-plugin=pyside6 \
    --include-qt-plugins=platforms --assume-yes-for-downloads \
    --jobs="${JOBS:-4}" --output-dir="${BUILD_DIR:-build}" \
    --output-filename=stylus98-linux-x86_64 stylus98.py
