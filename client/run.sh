#!/usr/bin/env bash
# Launch the go_rsp client inside its own virtualenv.
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d .venv ]; then
    echo "Creating virtualenv in $(pwd)/.venv ..."
    python3 -m venv .venv
fi

# shellcheck disable=SC1091
. .venv/bin/activate

python -m pip install --quiet --disable-pip-version-check -r requirements.txt
exec python main.py "$@"
