#!/bin/bash
# ==============================================================================
# FlashDrop Network Booster for macOS & TetherKit (5G Wired USB Tethering)
# ==============================================================================
# Optimizes TCP buffers, bypasses carrier hotspot throttle (TTL 65 for Jio/Airtel),
# aligns cellular MTU (1400), and speeds up DNS queries.
# ==============================================================================

set -e

echo "🚀 Starting FlashDrop Network Speed Booster..."
echo "--------------------------------------------------"

# 1. Require root/sudo for kernel-level networking tweaks
if [ "$EUID" -ne 0 ]; then
  echo "⚠️  Please run this script with sudo: sudo ./optimize_network.sh"
  exit 1
fi

# 2. Bypass Mobile Carrier Tethering Throttle (TTL 65)
# When Mac sends TTL 65, Android decrements by 1 hop -> Jio/Airtel receives TTL 64
# (Traffic appears 100% native from phone instead of throttled hotspot)
echo "⚡ [1/5] Setting IP Packet TTL to 65 (Bypassing Carrier Throttle)..."
sysctl -w net.inet.ip.ttl=65

# 3. Optimize macOS TCP Send & Receive Buffer Windows (Gigabit 5G Tuning)
echo "⚡ [2/5] Maximizing macOS TCP Buffer Windows for High-Speed 5G..."
sysctl -w kern.ipc.maxsockbuf=16777216
sysctl -w net.inet.tcp.sendspace=1048576
sysctl -w net.inet.tcp.recvspace=1048576
sysctl -w net.inet.tcp.autorcvbufmax=16777216
sysctl -w net.inet.tcp.autosndbufmax=16777216

# 4. Align MTU on TetherKit Interface (feth0 / feth1) to Match Mobile Modem (1400)
# Prevents packet fragmentation on Jio/Airtel/5G modems
echo "⚡ [3/5] Aligning MTU to 1400 to prevent packet fragmentation..."
for iface in $(ifconfig -l | tr ' ' '\n' | grep '^feth'); do
  if ifconfig "$iface" >/dev/null 2>&1; then
    echo "   -> Setting MTU 1400 on $iface"
    ifconfig "$iface" mtu 1400 2>/dev/null || true
  fi
done

# 5. Fast DNS Cache Flush
echo "⚡ [4/5] Flushing macOS DNS Cache..."
dscacheutil -flushcache || true
killall -HUP mDNSResponder 2>/dev/null || true

# 6. Check Phone Optimization via ADB if available
echo "⚡ [5/5] Checking connected Android phone optimizations..."
ADB_BIN=""
for candidate in "$(which adb 2>/dev/null)" "/opt/homebrew/bin/adb" "/usr/local/bin/adb" "$HOME/Library/Android/sdk/platform-tools/adb" "/Users/${SUDO_USER:-$USER}/Library/Android/sdk/platform-tools/adb"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    ADB_BIN="$candidate"
    break
  fi
done

if [ -n "$ADB_BIN" ] && [ -x "$ADB_BIN" ]; then
  DEVICE=$($ADB_BIN devices | grep -w "device" | head -n 1 | awk '{print $1}')
  if [ -n "$DEVICE" ]; then
    echo "   -> Optimizing phone ($DEVICE)..."
    $ADB_BIN -s "$DEVICE" shell "settings put global tether_dun_required 0" 2>/dev/null || true
    $ADB_BIN -s "$DEVICE" shell "settings put global mobile_data_always_on 1" 2>/dev/null || true
    $ADB_BIN -s "$DEVICE" shell "setprop net.tcp.buffersize.default 4096,87380,4194304,4096,16384,4194304" 2>/dev/null || true
    $ADB_BIN -s "$DEVICE" shell "setprop net.tcp.buffersize.rmnet 524288,1048576,8388608,262144,524288,8388608" 2>/dev/null || true
    $ADB_BIN -s "$DEVICE" shell "setprop net.tcp.buffersize.5g 1048576,2097152,8388608,524288,1048576,8388608" 2>/dev/null || true
    echo "   -> Disabled tether DUN restriction, enabled mobile data keep-alive & tuned 8MB 5G TCP buffers."
  fi
fi

echo "--------------------------------------------------"
echo "✅ All Network Speed Optimizations Applied Successfully!"
echo ""
echo "💡 Tip: Make sure your Mac Wi-Fi is turned OFF to route 100% of data through the USB cable."
echo ""
