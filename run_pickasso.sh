#!/usr/bin/env bash
set -euo pipefail

pickasso_dir="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$pickasso_dir"
pickasso_python="$pickasso_dir/.venv/bin/python"
pickasso_requirements="$pickasso_dir/requirements.txt"
pickasso_stamp="$pickasso_dir/.venv/.pickasso-requirements.sha256"
pickasso_version_check='import sys, struct; assert sys.version_info >= (3, 11), "Python 3.11 or newer is required"; assert struct.calcsize("P") == 8, "64-bit Python is required"'

if [[ ! -x "$pickasso_python" ]]; then
    pickasso_bootstrap=''
    for pickasso_candidate in python3 python3.14 python3.13 python3.12 python3.11 python; do
        if command -v "$pickasso_candidate" >/dev/null 2>&1 && "$pickasso_candidate" -c "$pickasso_version_check" >/dev/null 2>&1; then
            pickasso_bootstrap="$(command -v "$pickasso_candidate")"
            break
        fi
    done
    if [[ -z "$pickasso_bootstrap" ]]; then
        printf '%s\n' 'Install 64-bit Python 3.11 or newer, including its venv module, then run this launcher again.' >&2
        exit 1
    fi
    printf 'Creating Pickasso environment with %s\n' "$pickasso_bootstrap"
    "$pickasso_bootstrap" -m venv --prompt Pickasso "$pickasso_dir/.venv"
fi

if ! "$pickasso_python" -c "$pickasso_version_check" >/dev/null 2>&1; then
    printf '%s\n' 'The existing .venv cannot run 64-bit Python 3.11 or newer. Rename that folder and run this launcher again. Your workspace is stored separately.' >&2
    exit 1
fi

pickasso_requirements_hash="$("$pickasso_python" -c 'import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$pickasso_requirements")"
pickasso_previous_hash=''
if [[ -f "$pickasso_stamp" ]]; then pickasso_previous_hash="$(cat "$pickasso_stamp")"; fi
if [[ "$pickasso_requirements_hash" != "$pickasso_previous_hash" ]] || ! "$pickasso_python" -c 'import numpy, scipy, skimage, mrcfile, PIL, tifffile' >/dev/null 2>&1; then
    printf '%s\n' 'Installing application dependencies into .venv...'
    "$pickasso_python" -m pip --isolated install --require-virtualenv --disable-pip-version-check -r "$pickasso_requirements"
    "$pickasso_python" -c 'import numpy, scipy, skimage, mrcfile, PIL, tifffile'
    printf '%s\n' "$pickasso_requirements_hash" > "$pickasso_stamp"
fi

exec "$pickasso_python" -m pickasso --open --port 8787 "$@"
