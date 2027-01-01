#!/usr/bin/env bash
set -euo pipefail

# One-command macOS / Linux runner for Luckfox Pico (RV1103) x LAFVIN Hello World PoC
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Fast-path non-USB flags without triggering dependency installation
for arg in "$@"; do
  case "$arg" in
    --verify-only|--help|-h)
      exec python3 "${REPO_ROOT}/scripts/boot_poc.py" "$@"
      ;;
  esac
done

echo "=== Luckfox Pico RV1103 x LAFVIN Pico Dev Kit — macOS USB RAM-Booter ==="

PYTHON_BIN="python3"

if ! command -v rkdeveloptool >/dev/null 2>&1; then
  # Ensure libusb-1.0 shared library exists on macOS
  if [[ "$(uname -s)" == "Darwin" ]]; then
    if [[ ! -f "/opt/homebrew/lib/libusb-1.0.dylib" && ! -f "/usr/local/lib/libusb-1.0.dylib" && ! -f "${HOME}/lib/libusb-1.0.dylib" ]]; then
      if command -v brew >/dev/null 2>&1; then
        echo "[Setup] Installing libusb via Homebrew..."
        brew install libusb
      else
        echo "ERROR: Homebrew not found and libusb-1.0 is missing. Install Homebrew (https://brew.sh) and run: brew install libusb" >&2
        exit 1
      fi
    fi
  fi

  # Use an isolated repo-local virtualenv if pyusb is not already available
  if ! "${PYTHON_BIN}" -c "import usb.core" >/dev/null 2>&1; then
    VENV_DIR="${REPO_ROOT}/.venv"
    if [[ ! -x "${VENV_DIR}/bin/python3" ]]; then
      echo "[Setup] Creating local Python venv at ${VENV_DIR}..."
      python3 -m venv "${VENV_DIR}"
    fi
    PYTHON_BIN="${VENV_DIR}/bin/python3"
    if ! "${PYTHON_BIN}" -c "import usb.core" >/dev/null 2>&1; then
      echo "[Setup] Installing pinned pyusb==1.3.1 inside .venv..."
      "${PYTHON_BIN}" -m pip install --quiet "pyusb==1.3.1"
    fi
  fi
fi

exec "${PYTHON_BIN}" "${REPO_ROOT}/scripts/boot_poc.py" "$@"
