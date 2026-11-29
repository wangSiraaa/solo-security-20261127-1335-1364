#!/bin/sh
set -eu
cd "$(dirname "$0")"
echo "== core compositor acceptance =="
python3 -m subtitle_studio acceptance "$@"
echo "== sponsorship / voucher desk acceptance =="
python3 -m subtitle_studio.sponsor_acceptance
