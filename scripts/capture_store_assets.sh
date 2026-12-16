#!/usr/bin/env bash
# Start a private X11 desktop and a D-Bus without service activation.
set -euo pipefail

capture_scripts=$(cd -- "$(dirname -- "$0")" && pwd)
capture_runtime=$(mktemp -d)
trap 'rm -rf -- "$capture_runtime"' EXIT

cat > "$capture_runtime/bus.conf" <<'EOF'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
EOF

export XDG_RUNTIME_DIR="$capture_runtime"
export CFVIGIL_CAPTURE_PYTHON="${CFVIGIL_CAPTURE_PYTHON:-python3}"
export CFVIGIL_CAPTURE_WM="${CFVIGIL_CAPTURE_WM:-openbox}"
export CFVIGIL_CAPTURE_COMPOSITOR="${CFVIGIL_CAPTURE_COMPOSITOR:-xcompmgr}"
unshare -Urn dbus-run-session --config-file="$capture_runtime/bus.conf" -- \
  xvfb-run -a -s '-screen 0 1600x1000x24' bash -c '
    set -euo pipefail
    "$CFVIGIL_CAPTURE_WM" &
    capture_wm=$!
    "$CFVIGIL_CAPTURE_COMPOSITOR" &
    capture_compositor=$!
    trap '\''kill "$capture_wm" "$capture_compositor" 2>/dev/null || true
           wait "$capture_wm" "$capture_compositor" 2>/dev/null || true'\'' EXIT
    timeout 6s bash -c '\''
      until xprop -root _NET_SUPPORTING_WM_CHECK | rg -q "window id #"; do sleep 0.1; done
    '\''
    "$CFVIGIL_CAPTURE_PYTHON" "$@"
  ' capture "$capture_scripts/capture_store_assets.py" "$@"
