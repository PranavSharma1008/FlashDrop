#!/usr/bin/env bash

# Move to the folder containing this script
cd "$(dirname "$0")" || exit 1

# Check virtual environment
if [ -f ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
else
    echo "Python environment missing. Please run setup first."
    exit 1
fi

# Load .env file if present
if [ -f ".env" ]; then
    set -a
    # shellcheck disable=SC1091
    source ".env" 2>/dev/null
    set +a
fi

# Clean up any leftover stale FlashDrop processes on ports 5001 or 9009
for port in 5001 9009; do
    pids=$(lsof -ti :$port 2>/dev/null)
    if [ -n "$pids" ]; then
        for p in $pids; do
            pcmd=$(ps -p "$p" -o command= 2>/dev/null)
            if [[ "$pcmd" =~ "app.py" ]] || [[ "$pcmd" =~ "flashdrop" ]]; then
                kill -9 "$p" 2>/dev/null
            fi
        done
    fi
done

reset_flashdrop_proxies() {
    command -v networksetup >/dev/null 2>&1 || return 0
    networksetup -listallnetworkservices 2>/dev/null | grep -v '^\*' | grep -v 'denotes' | while IFS= read -r svc; do
        [ -z "$svc" ] && continue
        web_out=$(networksetup -getwebproxy "$svc" 2>/dev/null)
        if [[ "$web_out" =~ "127.0.0.1" ]] && [[ "$web_out" =~ "Enabled: Yes" ]]; then
            networksetup -setwebproxystate "$svc" off >/dev/null 2>&1 &
        fi
        sec_out=$(networksetup -getsecurewebproxy "$svc" 2>/dev/null)
        if [[ "$sec_out" =~ "127.0.0.1" ]] && [[ "$sec_out" =~ "Enabled: Yes" ]]; then
            networksetup -setsecurewebproxystate "$svc" off >/dev/null 2>&1 &
        fi
        socks_out=$(networksetup -getsocksfirewallproxy "$svc" 2>/dev/null)
        if [[ "$socks_out" =~ "127.0.0.1" ]] && [[ "$socks_out" =~ "Enabled: Yes" ]]; then
            networksetup -setsocksfirewallproxystate "$svc" off >/dev/null 2>&1 &
        fi
        auto_out=$(networksetup -getautoproxyurl "$svc" 2>/dev/null)
        if [[ "$auto_out" =~ "127.0.0.1" ]] && [[ "$auto_out" =~ "Enabled: Yes" ]]; then
            networksetup -setautoproxystate "$svc" off >/dev/null 2>&1 &
        fi
    done
    wait 2>/dev/null
}

# Clean up any leftover proxy settings from previous unclean shutdown
reset_flashdrop_proxies

# Cleanup function when script exits or terminal is closed
cleanup() {
    trap - EXIT HUP INT TERM QUIT ABRT
    echo ""
    echo "[FlashDrop] Terminal closed or stopped. Restoring network settings and releasing ports..."
    if [ -n "$PY_PID" ] && kill -0 "$PY_PID" 2>/dev/null; then
        kill -TERM "$PY_PID" 2>/dev/null
        for i in {1..20}; do
            if ! kill -0 "$PY_PID" 2>/dev/null; then
                break
            fi
            sleep 0.1
        done
        if kill -0 "$PY_PID" 2>/dev/null; then
            kill -9 "$PY_PID" 2>/dev/null
        fi
        wait "$PY_PID" 2>/dev/null
    fi

    # Reset macOS network proxies only where FlashDrop's local proxy is actually active
    if command -v networksetup >/dev/null 2>&1; then
        echo "[FlashDrop] Checking macOS network proxies..."
        reset_flashdrop_proxies
    fi
    rm -f "$HOME/.flashdrop_proxy.env" 2>/dev/null

    # Ensure ports are completely freed
    for port in 5001 9009; do
        pids=$(lsof -ti :$port 2>/dev/null)
        if [ -n "$pids" ]; then
            for p in $pids; do
                pcmd=$(ps -p "$p" -o command= 2>/dev/null)
                if [[ "$pcmd" =~ "app.py" ]] || [[ "$pcmd" =~ "flashdrop" ]]; then
                    kill -9 "$p" 2>/dev/null
                fi
            done
        fi
    done
    exit 0
}

# Trap terminal hangup, exit, and interrupt signals
trap cleanup EXIT HUP INT TERM QUIT ABRT

export FLASHDROP_PARENT_PID=$$
export FLASHDROP_TERMINAL=1

# ------------------------------------------------------------------------------
# 5G High-Speed Booster & Carrier Throttle Bypass (TTL 65)
# ------------------------------------------------------------------------------
if [ -f "./optimize_network.sh" ]; then
    echo ""
    echo "=================================================================="
    echo "⚡ FlashDrop High-Speed Network Booster"
    echo "   Setting TTL=65 (bypasses carrier hotspot throttle) & 5G buffers."
    echo "   Please enter your macOS admin password if prompted below:"
    echo "=================================================================="
    if sudo ./optimize_network.sh; then
        echo "✅ Network optimization applied successfully!"
    else
        echo "⚠️  Network optimization skipped or sudo failed. Continuing with FlashDrop..."
    fi
    echo ""
fi

# Start FlashDrop in the background and wait on PID
"$PYTHON_BIN" app.py &
PY_PID=$!

wait "$PY_PID"
