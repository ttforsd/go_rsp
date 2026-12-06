#!/usr/bin/env bash
# Build the standalone macOS app bundle (client/dist/go_rsp.app).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
    echo "Creating virtualenv in $(pwd)/.venv ..."
    python3 -m venv .venv
fi
. .venv/bin/activate
python -m pip install --quiet --disable-pip-version-check -r requirements-dev.txt

pyinstaller --noconfirm --clean --windowed \
    --name go_rsp \
    --osx-bundle-identifier com.go-rsp.client \
    main.py

echo
echo "Built $(pwd)/dist/go_rsp.app"
