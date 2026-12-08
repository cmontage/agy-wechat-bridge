#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:-2.1.0}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ "${1:-}" == "--docker" ]] || [[ "${2:-}" == "--docker" ]]; then
  if [[ "${1:-}" == "--docker" ]]; then
    VERSION="${2:-2.1.0}"
  fi
  IMAGE_NAME="agy-wechat-bridge-builder:debian12"
  docker build -t "${IMAGE_NAME}" -f "${SCRIPT_DIR}/Dockerfile.debian12" "${ROOT_DIR}"
  exec docker run --rm -v "${ROOT_DIR}:/workspace" -w /workspace "${IMAGE_NAME}" \
    bash packaging/build_linux.sh "${VERSION}"
fi

cd "${ROOT_DIR}"

PY_BIN="${PYTHON_BIN:-python3}"
if ! "${PY_BIN}" -m PyInstaller --version >/dev/null 2>&1; then
  "${PY_BIN}" -m pip install "pyinstaller>=6.10.0"
fi

RELEASE_LINUX_DIR="${ROOT_DIR}/release/linux"
APP_BUNDLE="${RELEASE_LINUX_DIR}/agy-wechat-bridge"
WORK_DIR="${ROOT_DIR}/build/pyinstaller-linux"
mkdir -p "${RELEASE_LINUX_DIR}"
rm -rf "${APP_BUNDLE}" "${WORK_DIR}"

"${PY_BIN}" -m PyInstaller \
  --noconfirm \
  --clean \
  --workpath "${WORK_DIR}" \
  --distpath "${RELEASE_LINUX_DIR}" \
  "${SCRIPT_DIR}/agy-wechat-bridge.spec"

# Verify zero live user data leakage
for forbidden in "config/config.json" "config/sessions.json" "GEMINI.md" "bridge.log" "data" "memes"; do
  if [[ -e "${APP_BUNDLE}/${forbidden}" ]] || [[ -e "${APP_BUNDLE}/_internal/${forbidden}" ]]; then
    echo "ERROR: Forbidden live user artifact leaked into bundle: ${forbidden}" >&2
    exit 1
  fi
done

# 1. Portable tar.gz
TAR_PATH="${RELEASE_LINUX_DIR}/AntigravityWeChatBridge-linux-x64.tar.gz"
rm -f "${TAR_PATH}"
tar -C "${RELEASE_LINUX_DIR}" -czf "${TAR_PATH}" "agy-wechat-bridge"

# 2. Debian .deb package (when dpkg-deb is available)
if command -v dpkg-deb >/dev/null 2>&1; then
  DEB_ROOT="${ROOT_DIR}/build/deb_pkg"
  rm -rf "${DEB_ROOT}"
  mkdir -p "${DEB_ROOT}/DEBIAN" \
           "${DEB_ROOT}/opt/agy-wechat-bridge" \
           "${DEB_ROOT}/usr/bin" \
           "${DEB_ROOT}/usr/share/applications" \
           "${DEB_ROOT}/usr/lib/systemd/user"

  cp -a "${APP_BUNDLE}/." "${DEB_ROOT}/opt/agy-wechat-bridge/"
  ln -s "/opt/agy-wechat-bridge/agy-wechat-bridge" "${DEB_ROOT}/usr/bin/agy-wechat-bridge"
  install -m 0644 "${SCRIPT_DIR}/deb/agy-wechat-bridge.desktop" "${DEB_ROOT}/usr/share/applications/agy-wechat-bridge.desktop"
  install -m 0644 "${SCRIPT_DIR}/systemd/agy-wechat-bridge.service" "${DEB_ROOT}/usr/lib/systemd/user/agy-wechat-bridge.service"

  cat > "${DEB_ROOT}/DEBIAN/control" <<EOF
Package: agy-wechat-bridge
Version: ${VERSION}
Section: net
Priority: optional
Architecture: amd64
Maintainer: Antigravity WeChat Bridge Maintainers
Depends: libc6 (>= 2.36), libxcb-cursor0, libegl1, libxkbcommon0, libxkbcommon-x11-0, libgl1, libdbus-1-3, libglib2.0-0
Recommends: xdotool, xclip, wl-clipboard, ydotool, python3-pyatspi, polkitd | policykit-1
Description: Antigravity WeChat Bridge for Linux 4.x
 Read-only SQLCipher 4 WeChat 4.x bridge with PySide6 Glass UI and --headless daemon support.
EOF

  DEB_PATH="${RELEASE_LINUX_DIR}/agy-wechat-bridge_${VERSION}_amd64.deb"
  rm -f "${DEB_PATH}"
  dpkg-deb --build "${DEB_ROOT}" "${DEB_PATH}"
  echo "[build_linux] DEB Package: ${DEB_PATH}"
fi

echo "[build_linux] Tarball: ${TAR_PATH}"
