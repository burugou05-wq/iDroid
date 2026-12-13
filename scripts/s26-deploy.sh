#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later

# Persist Galaxy S26 optimized iDroid binaries, bind-mount service.d script, and s26-boostd.
# Usage: scripts/s26-deploy.sh [--serial SERIAL] [--uninstall]
set -euo pipefail

cd "$(dirname "$0")/.."

SERIAL="${ANDROID_SERIAL:-}"
UNINSTALL=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      cat <<'EOF'
Usage: scripts/s26-deploy.sh [--serial SERIAL] [--uninstall]

Installs the optimized iDroid binaries, KernelSU boot script (/data/adb/service.d/idroid-s26.sh),
and s26-boostd into /data/adb/idroid-opt/ on a rooted Galaxy S26 so optimizations and
UI-lock/VolUp+VolDown controls persist across reboots.
EOF
      exit 0
      ;;
    -s|--serial)
      [ "$#" -ge 2 ] || { echo "error: --serial requires an argument" >&2; exit 2; }
      SERIAL="$2"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ -z "$SERIAL" ]; then
  SERIAL="$(adb devices -l | awk 'NR>1 && $2=="device" && /usb:/ {print $1; exit}')"
  if [ -z "$SERIAL" ]; then
    SERIAL="$(adb devices -l | awk 'NR>1 && $2=="device" {print $1; exit}')"
  fi
fi
[ -n "$SERIAL" ] || { echo "error: no connected adb device found" >&2; exit 1; }

if [ "$UNINSTALL" = 1 ]; then
  echo "Uninstalling persistent iDroid S26 setup from $SERIAL..."
  adb -s "$SERIAL" shell su <<'EOF'
if [ -f /data/adb/idroid-opt/s26-boostd.pid ]; then
  kill "$(cat /data/adb/idroid-opt/s26-boostd.pid)" 2>/dev/null || true
  sleep 1
fi
pkill -9 -x s26-boostd 2>/dev/null || true
am task lock stop 2>/dev/null || true
am force-stop dev.idroid.panel
pkill -9 -f 'libikernel.so' 2>/dev/null || true
pkill -9 -f 'libgpuhost.so' 2>/dev/null || true
pkill -9 -f 'libidroidrelay.so' 2>/dev/null || true
P=$(pm path dev.idroid.panel 2>/dev/null | sed -n 's/^package://p' | head -1)
if [ -n "$P" ]; then
  LIBDIR="${P%/base.apk}/lib/arm64"
  for f in libikernel.so libgpuhost.so libreims_vgpu.so libreims_vgpu_compile.so libidroidpanel.so libidroidrelay.so; do
    umount "$LIBDIR/$f" 2>/dev/null || true
  done
fi
rm -f /data/adb/service.d/idroid-s26.sh
rm -rf /data/adb/idroid-opt
EOF
  echo "Uninstalled."
  exit 0
fi

GPU_HOST_BIN="build/gpu/stripped/libgpuhost.so"
[ -f "$GPU_HOST_BIN" ] || GPU_HOST_BIN="build/gpu/host/bin/gpu-host"
RVG_LIB="build/gpu/stripped/libreims_vgpu.so"
[ -f "$RVG_LIB" ] || RVG_LIB="build/gpu/host/lib/libreims_vgpu.so"
RVG_CMP="build/gpu/stripped/libreims_vgpu_compile.so"
[ -f "$RVG_CMP" ] || RVG_CMP="build/gpu/host/bin/reims-vgpu-compile"

for req in build/android/ikernel "$GPU_HOST_BIN" "$RVG_LIB" "$RVG_CMP" \
           build/android/libidroidpanel.so build/android/libidroidrelay.so build/android/s26-boostd; do
  [ -f "$req" ] || { echo "error: missing built artifact: $req" >&2; exit 1; }
done

echo "Deploying S26 optimized binaries & KernelSU boot script to $SERIAL..."

adb -s "$SERIAL" shell 'rm -rf /data/local/tmp/idroid-stage && mkdir -p /data/local/tmp/idroid-stage'
adb -s "$SERIAL" push build/android/ikernel /data/local/tmp/idroid-stage/libikernel.so >/dev/null
adb -s "$SERIAL" push "$GPU_HOST_BIN" /data/local/tmp/idroid-stage/libgpuhost.so >/dev/null
adb -s "$SERIAL" push "$RVG_LIB" /data/local/tmp/idroid-stage/libreims_vgpu.so >/dev/null
adb -s "$SERIAL" push "$RVG_CMP" /data/local/tmp/idroid-stage/libreims_vgpu_compile.so >/dev/null
adb -s "$SERIAL" push build/android/libidroidpanel.so /data/local/tmp/idroid-stage/libidroidpanel.so >/dev/null
adb -s "$SERIAL" push build/android/libidroidrelay.so /data/local/tmp/idroid-stage/libidroidrelay.so >/dev/null
adb -s "$SERIAL" push build/android/s26-boostd /data/local/tmp/idroid-stage/s26-boostd >/dev/null

adb -s "$SERIAL" shell su <<'EOF'
set -e
if [ -f /data/adb/idroid-opt/s26-boostd.pid ]; then
  kill "$(cat /data/adb/idroid-opt/s26-boostd.pid)" 2>/dev/null || true
  sleep 1
fi
if [ -f /data/local/tmp/idroid-opt/s26-boostd.pid ]; then
  kill "$(cat /data/local/tmp/idroid-opt/s26-boostd.pid)" 2>/dev/null || true
  sleep 1
fi
pkill -9 -x s26-boostd 2>/dev/null || true
am task lock stop 2>/dev/null || true
am force-stop dev.idroid.panel
pkill -9 -f 'libikernel.so' 2>/dev/null || true
pkill -9 -f 'libgpuhost.so' 2>/dev/null || true
pkill -9 -f 'libidroidrelay.so' 2>/dev/null || true
sleep 1

P=$(pm path dev.idroid.panel | sed -n 's/^package://p' | head -1)
[ -n "$P" ] || { echo "error: dev.idroid.panel not installed" >&2; exit 1; }
LIBDIR="${P%/base.apk}/lib/arm64"

LIBS="libikernel.so libgpuhost.so libreims_vgpu.so libreims_vgpu_compile.so libidroidpanel.so libidroidrelay.so"
for f in $LIBS; do
  umount "$LIBDIR/$f" 2>/dev/null || true
done

mkdir -p /data/adb/idroid-opt /data/adb/service.d
for f in $LIBS; do
  mv -f "/data/local/tmp/idroid-stage/$f" "/data/adb/idroid-opt/$f"
  chmod 755 "/data/adb/idroid-opt/$f"
  chown system:system "/data/adb/idroid-opt/$f"
  chcon u:object_r:apk_data_file:s0 "/data/adb/idroid-opt/$f"
done
mv -f /data/local/tmp/idroid-stage/s26-boostd /data/adb/idroid-opt/s26-boostd
chmod 755 /data/adb/idroid-opt/s26-boostd
chown root:root /data/adb/idroid-opt/s26-boostd
rm -rf /data/local/tmp/idroid-stage /data/local/tmp/idroid-opt

cat > /data/adb/service.d/idroid-s26.sh <<'BOOT'
#!/system/bin/sh
# KernelSU service.d hook for iDroid S26 optimizations & s26-boostd
OPT=/data/adb/idroid-opt
i=0
while [ "$(getprop sys.boot_completed)" != "1" ] && [ "$i" -lt 60 ]; do
  sleep 1
  i=$((i + 1))
done
P=$(pm path dev.idroid.panel 2>/dev/null | sed -n 's/^package://p' | head -1)
if [ -n "$P" ] && [ -d "$OPT" ]; then
  LIBDIR="${P%/base.apk}/lib/arm64"
  for f in libikernel.so libgpuhost.so libreims_vgpu.so libreims_vgpu_compile.so libidroidpanel.so libidroidrelay.so; do
    if [ -f "$OPT/$f" ] && [ -f "$LIBDIR/$f" ]; then
      chmod 755 "$OPT/$f"
      chown system:system "$OPT/$f"
      chcon u:object_r:apk_data_file:s0 "$OPT/$f"
      umount "$LIBDIR/$f" 2>/dev/null || true
      mount --bind "$OPT/$f" "$LIBDIR/$f"
    fi
  done
  if [ -x "$OPT/s26-boostd" ] && ! pgrep -x s26-boostd >/dev/null 2>&1; then
    setsid "$OPT/s26-boostd" >/dev/null 2>&1 </dev/null &
  fi
fi
BOOT
chmod 755 /data/adb/service.d/idroid-s26.sh

# Apply immediately for the current boot as well
sh /data/adb/service.d/idroid-s26.sh
am start -n dev.idroid.panel/.MainActivity
EOF

echo "Done! Persistent KernelSU hook installed at /data/adb/service.d/idroid-s26.sh."
