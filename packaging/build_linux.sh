#!/usr/bin/env bash
set -euo pipefail

ARCH_INPUT="${1:-}"
VERSION="${VERSION:-2.1.0}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -z "${ARCH_INPUT}" ]]; then
  UNAME_M="$(uname -m)"
  if [[ "${UNAME_M}" == "aarch64" || "${UNAME_M}" == "arm64" ]]; then
    ARCH="arm64"
  else
    ARCH="x86_64"
  fi
else
  ARCH="${ARCH_INPUT}"
fi

if [[ "${ARCH}" == "arm64" || "${ARCH}" == "aarch64" ]]; then
  ARCH="arm64"
  DEB_ARCH="arm64"
  ARCH_PKG_ARCH="aarch64"
  RUST_TARGET="${RUST_TARGET:-aarch64-unknown-linux-gnu}"
else
  ARCH="x86_64"
  DEB_ARCH="amd64"
  ARCH_PKG_ARCH="x86_64"
  RUST_TARGET="${RUST_TARGET:-x86_64-unknown-linux-gnu}"
fi

cd "${ROOT_DIR}"

echo "[build_linux] Building frontend (dist-web/)..."
npm run build

echo "[build_linux] Compiling Rust Tauri release binary for ${RUST_TARGET}..."
cargo build --manifest-path "src-tauri/Cargo.toml" --release --features custom-protocol --target "${RUST_TARGET}"

BIN_SRC="${ROOT_DIR}/src-tauri/target/${RUST_TARGET}/release/agy-wechat-bridge"
if [[ ! -f "${BIN_SRC}" ]]; then
  echo "ERROR: Built binary not found: ${BIN_SRC}" >&2
  exit 1
fi
strip "${BIN_SRC}" || true

RELEASE_LINUX_DIR="${ROOT_DIR}/release/linux"
mkdir -p "${RELEASE_LINUX_DIR}"

# 1. Portable + Arch-ready tar.gz: agy-wechat-bridge-linux-<arch>.tar.gz
TAR_STAGE="${ROOT_DIR}/src-tauri/target/stage-linux-${ARCH}"
rm -rf "${TAR_STAGE}"
mkdir -p "${TAR_STAGE}/agy-wechat-bridge"
install -m 0755 "${BIN_SRC}" "${TAR_STAGE}/agy-wechat-bridge/agy-wechat-bridge"
install -m 0644 "${SCRIPT_DIR}/deb/agy-wechat-bridge.desktop" "${TAR_STAGE}/agy-wechat-bridge/agy-wechat-bridge.desktop"
install -m 0644 "${SCRIPT_DIR}/systemd/agy-wechat-bridge.service" "${TAR_STAGE}/agy-wechat-bridge/agy-wechat-bridge.service"

cat > "${TAR_STAGE}/agy-wechat-bridge/PKGBUILD" <<EOF
# Maintainer: CMontage
pkgname=agy-wechat-bridge
pkgver=${VERSION}
pkgrel=1
pkgdesc="Antigravity WeChat Bridge for Linux 4.x (Tauri v2 + Pure Rust)"
arch=('${ARCH_PKG_ARCH}')
url="https://github.com/cmontage/agy-wechat-bridge"
license=('MIT')
depends=('webkit2gtk-4.1' 'gtk3' 'libayatana-appindicator' 'openssl' 'dbus' 'glib2')
optdepends=(
  'xdotool: X11 WeChat window lookup and key injection'
  'xclip: X11 clipboard text and image paste'
  'wl-clipboard: Wayland clipboard text and image paste'
  'ydotool: Wayland uinput key injection'
  'polkit: pkexec GUI key extraction prompt'
)

package() {
  install -Dm755 "\${startdir}/agy-wechat-bridge" "\${pkgdir}/opt/agy-wechat-bridge/agy-wechat-bridge"
  install -dm755 "\${pkgdir}/usr/bin"
  ln -s "/opt/agy-wechat-bridge/agy-wechat-bridge" "\${pkgdir}/usr/bin/agy-wechat-bridge"
  install -Dm644 "\${startdir}/agy-wechat-bridge.desktop" "\${pkgdir}/usr/share/applications/agy-wechat-bridge.desktop"
  install -Dm644 "\${startdir}/agy-wechat-bridge.service" "\${pkgdir}/usr/lib/systemd/user/agy-wechat-bridge.service"
}
EOF

TAR_PATH="${RELEASE_LINUX_DIR}/agy-wechat-bridge-linux-${ARCH}.tar.gz"
rm -f "${TAR_PATH}"
tar -C "${TAR_STAGE}" -czf "${TAR_PATH}" "agy-wechat-bridge"
echo "[build_linux] Tarball (Arch-ready): ${TAR_PATH}"

# 2. Debian .deb package: agy-wechat-bridge-linux-<arch>.deb
if command -v dpkg-deb >/dev/null 2>&1; then
  DEB_ROOT="${ROOT_DIR}/src-tauri/target/deb-stage-${ARCH}"
  rm -rf "${DEB_ROOT}"
  mkdir -p "${DEB_ROOT}/DEBIAN" \
           "${DEB_ROOT}/opt/agy-wechat-bridge" \
           "${DEB_ROOT}/usr/bin" \
           "${DEB_ROOT}/usr/share/applications" \
           "${DEB_ROOT}/usr/lib/systemd/user"

  install -m 0755 "${BIN_SRC}" "${DEB_ROOT}/opt/agy-wechat-bridge/agy-wechat-bridge"
  ln -s "/opt/agy-wechat-bridge/agy-wechat-bridge" "${DEB_ROOT}/usr/bin/agy-wechat-bridge"
  install -m 0644 "${SCRIPT_DIR}/deb/agy-wechat-bridge.desktop" "${DEB_ROOT}/usr/share/applications/agy-wechat-bridge.desktop"
  install -m 0644 "${SCRIPT_DIR}/systemd/agy-wechat-bridge.service" "${DEB_ROOT}/usr/lib/systemd/user/agy-wechat-bridge.service"

  cat > "${DEB_ROOT}/DEBIAN/control" <<EOF
Package: agy-wechat-bridge
Version: ${VERSION}
Section: net
Priority: optional
Architecture: ${DEB_ARCH}
Maintainer: CMontage <wlioer.sec@outlook.com>
Depends: libc6 (>= 2.34), libwebkit2gtk-4.1-0 | libwebkit2gtk-4.0-37, libgtk-3-0, libayatana-appindicator3-1 | libappindicator3-1, librsvg2-2, libdbus-1-3, libglib2.0-0
Recommends: xdotool, xclip, wl-clipboard, ydotool, polkitd | policykit-1
Description: Antigravity WeChat Bridge for Linux 4.x (Tauri v2 + Pure Rust)
 Zero-Python pure Rust WeChat 4.x SQLCipher bridge with Tauri v2 Night Optical Glass UI and --headless daemon support.
EOF

  DEB_PATH="${RELEASE_LINUX_DIR}/agy-wechat-bridge-linux-${ARCH}.deb"
  rm -f "${DEB_PATH}"
  dpkg-deb --build "${DEB_ROOT}" "${DEB_PATH}"
  echo "[build_linux] DEB Package: ${DEB_PATH}"
fi
