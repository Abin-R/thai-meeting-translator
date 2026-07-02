#!/bin/bash
# Portable launcher for the Meeting Translator (Thai -> English, OpenAI API).
# Works from wherever the repo lives, on macOS or Linux. Double-click friendly:
# starts the server if needed, waits until it responds, then opens the browser.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR" || exit 1

URL="http://localhost:8000"
LOG="server.log"

# Python from the local venv (created by install.sh); fall back to system python3.
PY="$DIR/venv/bin/python"
[ -x "$PY" ] || PY="python3"

is_up() { curl -s -o /dev/null --max-time 1 "$URL"; }

# Open the browser the right way for the OS.
open_url() {
    command -v open      >/dev/null 2>&1 && { open "$URL"      >/dev/null 2>&1; return; }  # macOS
    command -v xdg-open  >/dev/null 2>&1 && { xdg-open "$URL"  >/dev/null 2>&1; return; }  # Linux
    for b in google-chrome chromium-browser chromium firefox; do
        command -v "$b" >/dev/null 2>&1 && { "$b" "$URL" >/dev/null 2>&1 & return; }
    done
}

if is_up; then
    echo "Server already running — opening browser."
    open_url
    exit 0
fi

echo "$(date) — starting Meeting Translator..." >>"$LOG"
"$PY" app.py >>"$LOG" 2>&1 &
SERVER_PID=$!

# Wait until the server actually responds (up to ~40s), then open the browser.
for i in $(seq 1 80); do
    if is_up; then
        open_url
        break
    fi
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
        echo "Server failed to start. Last log lines:"
        tail -n 20 "$LOG"
        read -rp "Press Enter to close..."
        exit 1
    fi
    sleep 0.5
done

# Keep the terminal attached so closing it stops the app.
wait "$SERVER_PID"
