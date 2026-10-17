#!/usr/bin/env bash

# Move to the folder containing this script
cd "$(dirname "$0")" || exit 1

# Find cloudflared binary
CLOUDFLARED_BIN="$(command -v cloudflared 2>/dev/null)"
if [ -z "$CLOUDFLARED_BIN" ]; then
    if [ -x "/opt/homebrew/bin/cloudflared" ]; then
        CLOUDFLARED_BIN="/opt/homebrew/bin/cloudflared"
    elif [ -x "/usr/local/bin/cloudflared" ]; then
        CLOUDFLARED_BIN="/usr/local/bin/cloudflared"
    fi
fi

if [ -z "$CLOUDFLARED_BIN" ]; then
    echo "❌ cloudflared is not installed."
    echo "👉 Please install it by running: brew install cloudflared"
    exit 1
fi

# Detect Python binary
if [ -f ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
else
    PYTHON_BIN="python"
fi

# Check if FlashDrop is already running on port 5001 or 5000
FLASHDROP_PORT=5001
STARTED_FLASHDROP=0
PY_PID=""

check_port_running() {
    local port=$1
    if command -v lsof >/dev/null 2>&1; then
        lsof -ti ":$port" >/dev/null 2>&1
        return $?
    fi
    return 1
}

# Find which port FlashDrop is on, or start it if not running
if check_port_running 5001; then
    echo "✅ FlashDrop is already running on port 5001."
    FLASHDROP_PORT=5001
elif check_port_running 5000; then
    echo "✅ FlashDrop is running on port 5000."
    FLASHDROP_PORT=5000
else
    echo "⚡ FlashDrop is not running. Starting FlashDrop server in the background..."
    "$PYTHON_BIN" app.py >/tmp/flashdrop.log 2>&1 &
    PY_PID=$!
    STARTED_FLASHDROP=1

    # Wait for server to bind port
    for _ in {1..30}; do
        if check_port_running 5001; then
            FLASHDROP_PORT=5001
            break
        elif check_port_running 5000; then
            FLASHDROP_PORT=5000
            break
        fi
        sleep 0.2
    done
    echo "✅ FlashDrop started on port $FLASHDROP_PORT."
fi

# Clean cleanup on exit
cleanup() {
    trap - EXIT HUP INT TERM QUIT ABRT
    echo ""
    echo "🛑 Stopping Cloudflare Tunnel..."
    if [ -n "$TUNNEL_PID" ] && kill -0 "$TUNNEL_PID" 2>/dev/null; then
        kill "$TUNNEL_PID" 2>/dev/null
    fi

    if [ "$STARTED_FLASHDROP" -eq 1 ] && [ -n "$PY_PID" ] && kill -0 "$PY_PID" 2>/dev/null; then
        echo "🛑 Stopping FlashDrop background server..."
        kill -TERM "$PY_PID" 2>/dev/null
        sleep 0.5
        kill -9 "$PY_PID" 2>/dev/null 2>&1
    fi
    exit 0
}

trap cleanup EXIT HUP INT TERM QUIT ABRT

echo ""
echo "================================================================="
echo " 🌐 Starting Cloudflare Public HTTPS Tunnel for FlashDrop"
echo " 🔗 Local Target: http://127.0.0.1:${FLASHDROP_PORT}"
echo " ⏳ Generating your secure public link..."
echo "================================================================="
echo ""

# Run cloudflared tunnel
"$CLOUDFLARED_BIN" tunnel --url "http://127.0.0.1:${FLASHDROP_PORT}" &
TUNNEL_PID=$!

wait "$TUNNEL_PID"
