#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CMD="${1:-run}"
shift || true

cd "${ROOT_DIR}"

install_deps() {
  echo "[dev_linux] Installing Debian/Ubuntu Tauri v2 + X11 build/runtime dependencies..."
  sudo apt-get update
  sudo apt-get install -y --no-install-recommends \
    ca-certificates curl git build-essential pkg-config libssl-dev \
    libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev \
    librsvg2-dev patchelf dpkg-dev binutils xdotool xclip

  if ! command -v node >/dev/null 2>&1; then
    echo "[dev_linux] Installing Node.js 22..."
    curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
    sudo apt-get install -y --no-install-recommends nodejs
  fi

  if ! command -v cargo >/dev/null 2>&1; then
    echo "[dev_linux] Installing Rust toolchain..."
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable
    # shellcheck disable=SC1091
    source "${HOME}/.cargo/env"
  fi
  if command -v rustup >/dev/null 2>&1; then
    if ! rustc --version >/dev/null 2>&1; then
      rustup toolchain install stable
      rustup default stable
    fi
  fi

  npm ci
  echo "[dev_linux] Setup complete! Next try: ./packaging/dev_linux.sh debug-keys"
}

case "${CMD}" in
  setup)
    install_deps
    ;;
  debug-keys)
    cargo build --manifest-path "src-tauri/Cargo.toml"
    "${ROOT_DIR}/src-tauri/target/debug/agy-wechat-bridge" --debug-scan-keys "$@"
    ;;
  sudo-debug-keys)
    cargo build --manifest-path "src-tauri/Cargo.toml"
    sudo "${ROOT_DIR}/src-tauri/target/debug/agy-wechat-bridge" --debug-scan-keys "$@"
    ;;
  run)
    npm run build
    cargo build --manifest-path "src-tauri/Cargo.toml" --features custom-protocol
    pkill -f 'target/debug/agy-wechat-bridge' || true
    exec "${ROOT_DIR}/src-tauri/target/debug/agy-wechat-bridge" "$@"
    ;;
  deb)
    bash "${SCRIPT_DIR}/build_linux.sh"
    echo "[dev_linux] Install with: sudo apt install --reinstall ./release/linux/agy-wechat-bridge-linux-*.deb"
    ;;
  test)
    cargo test --manifest-path "src-tauri/Cargo.toml" "$@"
    ;;
  *)
    echo "Usage: $0 {setup|debug-keys|sudo-debug-keys|run|deb|test} [extra args]"
    exit 1
    ;;
esac
