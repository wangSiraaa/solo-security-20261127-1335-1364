#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 -m subtitle_studio acceptance "$@"
python3 -m subtitle_studio ticket-acceptance "$@"
