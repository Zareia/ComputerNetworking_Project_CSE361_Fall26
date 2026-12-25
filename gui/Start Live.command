#!/bin/sh
cd "$(dirname "$0")" || exit 1
if [ -x /opt/homebrew/bin/python3 ]; then
    exec /opt/homebrew/bin/python3 -I -B -S live.py
fi
exec python3 -I -B -S live.py
