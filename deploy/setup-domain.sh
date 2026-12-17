#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ "$#" == 1 && "$1" == "--panel" ]]; then
    exec python3 -IB deploy/domain_panel.py
fi
exec python3 -IB deploy/domain_tls.py "$@"
