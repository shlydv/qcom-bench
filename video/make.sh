#!/bin/sh
# Rebuild: data -> frames -> mp4. Run from anywhere.
set -e
cd "$(dirname "$0")"
PY=../.venv/bin/python; [ -x "$PY" ] || PY=python3
$PY build_data.py
nice -n 19 node capture.mjs
nice -n 19 swift encode.swift frames out/season-replay.mp4 30
