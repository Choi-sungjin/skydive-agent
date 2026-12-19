#!/bin/sh
set -eu
ulimit -c 0 2>/dev/null || true
cd -P -- "$(dirname -- "$0")"
export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:/opt/homebrew/bin:$PATH"
if [ ! -x .venv/bin/python ]; then
    echo '먼저 README의 설치 명령을 실행하세요.'
    exit 1
fi
if [ "$(/usr/bin/uname -s)" = Darwin ] && { [ ! -x .build/skydive-host ] || [ ! -x .build/dictate ] || [ ! -x .build/window-stream ] || [ ! -x .build/readout ] ||
    [ integrations/macos/WindowStream.swift -nt .build/window-stream ] || [ integrations/macos/Readout.swift -nt .build/readout ] || [ integrations/macos/SkydiveHost.swift -nt .build/skydive-host ] || [ integrations/macos/Dictate.swift -nt .build/dictate ]; }; then
    ./build-native
fi
exec .venv/bin/python -E -s -B -m skydive.bridge
