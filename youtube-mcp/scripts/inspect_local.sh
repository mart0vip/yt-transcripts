#!/usr/bin/env bash
# Levanta el server con el MCP Inspector para probarlo localmente.
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run mcp dev src/youtube_mcp/server.py
