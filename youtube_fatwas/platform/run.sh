#!/usr/bin/env bash
# Fatwa Farm platform: the local web app for the YouTube -> Tadqeeq -> Daleel pipeline.
# Opens on http://127.0.0.1:7870 (this machine only).
set -euo pipefail
cd "$(dirname "$0")"
export GRADIO_SERVER_NAME=127.0.0.1
export GRADIO_SERVER_PORT=7870
exec uv run python -m fatwa_platform.app "$@"
