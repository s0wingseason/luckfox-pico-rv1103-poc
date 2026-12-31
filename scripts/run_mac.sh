#!/usr/bin/env bash
set -euo pipefail

# One-command macOS / Linux runner for Luckfox Pico (RV1103) x LAFVIN Hello World PoC
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "=== Luckfox Pico RV1103 x LAFVIN Pico Dev Kit — macOS USB RAM-Booter ==="

if ! command -v rkdeveloptool >/dev/null 2>&1; then
  if ! python3 -c "import usb.core" >/dev/null 2>&1; then
    echo "[Setup] Installing libusb + pyusb for driverless macOS RockUSB..."
    if command -v brew >/dev/null 2>&1; then
      brew list libusb >/dev/null 2>&1 || brew install libusb
    fi
    python3 -m pip install --user pyusb || python3 -m pip install --break-system-packages pyusb
  fi
fi

python3 "${REPO_ROOT}/scripts/boot_poc.py" "$@"
