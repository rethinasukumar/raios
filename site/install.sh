#!/usr/bin/env sh
set -eu

REPO_URL="git+https://github.com/rethinasukumar/raios.git"

echo "[RAIOS] Installing RAIOS (Your Personal Distributed Cloud)..."

if command -v pipx >/dev/null 2>&1; then
  pipx install --force "$REPO_URL"
elif command -v python3 >/dev/null 2>&1; then
  python3 -m pip install --user --upgrade "$REPO_URL"
elif command -v python >/dev/null 2>&1; then
  python -m pip install --user --upgrade "$REPO_URL"
else
  echo "[RAIOS] Error: Python 3.10+ (or pipx) is required. Install Python and retry."
  exit 1
fi

echo ""
echo "[RAIOS] Installed successfully!"
echo "Next steps:"
echo "  raios doctor"
echo "  raios region init && raios region deploy"
echo "  raios app deploy synthetic-bank"
