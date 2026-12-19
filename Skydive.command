#!/bin/sh
set -eu
ulimit -c 0 2>/dev/null || true
cd -P -- "$(dirname -- "$0")"
export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:/opt/homebrew/bin:$PATH"
if [ ! -x .venv/bin/python ]; then
    echo '먼저 README의 설치 명령을 실행하세요.'
    exit 1
fi
if .venv/bin/python -E -s -B -m skydive.agent show >/dev/null 2>&1; then
    exit 0
fi
if [ "$(/usr/bin/uname -s)" = Darwin ]; then
    for item in SkydiveHost:skydive-host Dictate:dictate WindowStream:window-stream Readout:readout VideoText:video-text ArtifactHost:artifact-host CloseResults:close-results StopHotkey:stop-hotkey LiveWindow:live-window LiveWindowPolicy:live-window LiveWindowPolicy:window-stream; do
        source_file="integrations/macos/${item%:*}.swift"
        binary=".build/${item#*:}"
        if [ ! -x "$binary" ] || [ "$source_file" -nt "$binary" ]; then
            ./build-native
            break
        fi
    done
fi
exec .venv/bin/python -E -s -B -m skydive.bridge
