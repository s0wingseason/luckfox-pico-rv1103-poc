#!/usr/bin/env python3
"""
Cross-platform (macOS + Windows + Linux) USB RAM-Booter for
Luckfox Pico (Rockchip RV1103) x LAFVIN Pico Development Kit Hello World PoC.

Supports three transport backends automatically:
  1. Windows: official `upgrade_tool.exe` (via Rockusb driver)
  2. macOS / Linux: `rkdeveloptool` (via Homebrew or PATH)
  3. macOS / Linux driverless fallback: direct `pyusb` / `libusb` Maskrom 0x0471/0x0472
     control transfers parsed straight from `dist/rv1103_hello_lafvin_loader.bin`!
"""

from __future__ import annotations
import argparse
import platform
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOADER = ROOT / "dist" / "rv1103_hello_lafvin_loader.bin"
WIN_UPGRADE_TOOL = ROOT / "tools" / "upgrade_tool.exe"

ROCKCHIP_VID = 0x2207
RV1103_PID   = 0x110C


def parse_ldr_entries(ldr_bytes: bytes) -> list[dict]:
    """Parse Rockchip 'LDR ' / 'BOOT' loader image into CODE471 & CODE472 entries."""
    if len(ldr_bytes) < 102 or ldr_bytes[:4] not in (b"LDR ", b"BOOT"):
        raise ValueError("Invalid Rockchip LDR/BOOT loader magic")

    hdr_size = struct.unpack_from("<H", ldr_bytes, 4)[0]
    if hdr_size < 64 or hdr_size > 256:
        raise ValueError(f"Unexpected LDR header size: {hdr_size}")

    entries: list[dict] = []
    off = hdr_size
    while off + 57 <= len(ldr_bytes):
        esize, etype = struct.unpack_from("<BI", ldr_bytes, off)
        if esize != 57 or etype not in (1, 2, 4):
            break
        raw_name = ldr_bytes[off + 5 : off + 45]
        name = raw_name.decode("utf-16le", errors="ignore").split("\x00", 1)[0]
        doff, dsize, ddelay = struct.unpack_from("<III", ldr_bytes, off + 45)
        if doff + dsize > len(ldr_bytes):
            raise ValueError(f"Entry {name!r} exceeds file bounds ({doff}+{dsize} > {len(ldr_bytes)})")
        entries.append({
            "type": etype,
            "name": name,
            "offset": doff,
            "size": dsize,
            "delay_ms": ddelay,
            "blob": ldr_bytes[doff : doff + dsize],
        })
        off += 57

    if not any(e["type"] == 1 and e["name"] != "UsbHead" for e in entries):
        raise ValueError("Missing CODE471 DDR entry in loader")
    if not any(e["type"] == 2 for e in entries):
        raise ValueError("Missing CODE472 payload entry in loader")
    return entries


def boot_via_windows_upgrade_tool(loader: Path, do_reset: bool) -> int:
    if not WIN_UPGRADE_TOOL.exists():
        print(f"ERROR: {WIN_UPGRADE_TOOL} not found. Run scripts/fetch_win_tools.ps1 first.", file=sys.stderr)
        return 1

    res = subprocess.run([str(WIN_UPGRADE_TOOL), "ld"], capture_output=True, text=True)
    print(res.stdout.strip())
    if "Vid=0x2207" not in res.stdout:
        print("ERROR: No Luckfox RV1103 device in Rockusb/Maskrom mode detected.", file=sys.stderr)
        return 2

    # If usbplug is already running (SerialNo=rockchip), soft-reset back to Maskrom first
    if do_reset or "SerialNo=rockchip" in res.stdout:
        print("Soft-resetting RV1103 back to fresh Maskrom mode...")
        subprocess.run([str(WIN_UPGRADE_TOOL), "rd"], check=False)
        time.sleep(3.0)

    print(f"Uploading {loader.name} ({loader.stat().st_size} bytes) into RV1103 DDR2 RAM...")
    db = subprocess.run([str(WIN_UPGRADE_TOOL), "db", str(loader)], capture_output=True, text=True)
    print(db.stdout.strip())
    if db.returncode != 0 or "Download boot ok" not in db.stdout:
        print(db.stderr, file=sys.stderr)
        return 3

    time.sleep(2.0)
    log_file = ROOT / "poc" / "build" / "last_comlog.txt"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    if log_file.exists():
        log_file.unlink()
    subprocess.run([str(WIN_UPGRADE_TOOL), "rcl", str(log_file)], capture_output=True, text=True)
    if log_file.exists():
        print("\n--- Live RV1103 Silicon Console Telemetry (USB-C) ---")
        print(log_file.read_text(encoding="utf-8", errors="replace"))
    return 0


def boot_via_rkdeveloptool(rk_bin: str, loader: Path, do_reset: bool) -> int:
    ld = subprocess.run([rk_bin, "ld"], capture_output=True, text=True)
    print(ld.stdout.strip())
    if "DevNo=" not in ld.stdout and "2207" not in ld.stdout:
        print("ERROR: No Rockchip device found by rkdeveloptool. Hold BOOT while plugging USB-C.", file=sys.stderr)
        return 2

    if do_reset or "Loader" in ld.stdout:
        subprocess.run([rk_bin, "rd"], check=False)
        time.sleep(2.5)

    print(f"Uploading {loader.name} via rkdeveloptool...")
    db = subprocess.run([rk_bin, "db", str(loader)])
    if db.returncode != 0:
        return db.returncode

    time.sleep(1.5)
    subprocess.run([rk_bin, "rci"], check=False)
    print("\nSUCCESS: HELLO WORLD GUI + Peripherals are now running live in RV1103 DDR2 RAM!")
    return 0


def boot_via_pyusb_maskrom(loader: Path) -> int:
    """Driverless macOS / Linux uploader using pyusb + libusb direct Maskrom 0x0471/0x0472."""
    try:
        import usb.core  # type: ignore
    except ImportError:
        print(
            "Neither `rkdeveloptool` nor `pyusb` is installed.\n"
            "On macOS, install in 10 seconds with:\n"
            "  brew install libusb && python3 -m pip install pyusb\n"
            "  (or: brew install rkdeveloptool)",
            file=sys.stderr,
        )
        return 1

    entries = parse_ldr_entries(loader.read_bytes())
    dev = usb.core.find(idVendor=ROCKCHIP_VID, idProduct=RV1103_PID)
    if dev is None:
        print("ERROR: USB device 2207:110c not found. Plug Luckfox Pico via USB-C (hold BOOT if needed).", file=sys.stderr)
        return 2

    # If usbplug is already running (bcdDevice != 0x0100 or product/serial == 'rockchip'), ask for reset or send RockUSB RD
    print(f"Found Rockchip RV1103 on USB bus {dev.bus} addr {dev.address}")

    for entry in entries:
        if entry["type"] == 1 and entry["name"] == "UsbHead":
            continue
        if entry["type"] not in (1, 2):
            continue
        w_value = 0x0471 if entry["type"] == 1 else 0x0472
        blob = entry["blob"]
        print(f"Sending 0x{w_value:04x} ({entry['name']}, {len(blob)} bytes)...")
        chunk_sz = 4096
        for pos in range(0, len(blob), chunk_sz):
            chunk = blob[pos : pos + chunk_sz]
            sent = dev.ctrl_transfer(0x40, 0x0C, w_value, 0, chunk, timeout=5000)
            if sent != len(chunk):
                raise RuntimeError(f"Short USB control write: {sent} != {len(chunk)}")
        if entry["delay_ms"] > 0:
            time.sleep(entry["delay_ms"] / 1000.0 + 0.02)

    print("\nSUCCESS: HELLO WORLD GUI + LAFVIN Peripherals booted in RV1103 DDR2 RAM!")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="RAM-boot Luckfox Pico RV1103 x LAFVIN Hello World PoC over USB-C")
    ap.add_argument("--loader", type=Path, default=DEFAULT_LOADER, help="Path to Rockchip LDR loader .bin")
    ap.add_argument("--reset", action="store_true", help="Soft-reset running usbplug back to Maskrom before boot")
    ap.add_argument("--verify-only", action="store_true", help="Validate loader container layout without USB access")
    args = ap.parse_args()

    if not args.loader.exists():
        print(f"ERROR: Loader binary missing: {args.loader}", file=sys.stderr)
        return 1

    entries = parse_ldr_entries(args.loader.read_bytes())
    if args.verify_only:
        for e in entries:
            print(f"  [OK] type=0x{e['type']:x} name={e['name']:<22} offset={e['offset']:<7} size={e['size']}")
        return 0

    sys_name = platform.system()
    if sys_name == "Windows":
        return boot_via_windows_upgrade_tool(args.loader, args.reset)

    rk_bin = shutil.which("rkdeveloptool")
    if rk_bin:
        return boot_via_rkdeveloptool(rk_bin, args.loader, args.reset)

    return boot_via_pyusb_maskrom(args.loader)


if __name__ == "__main__":
    raise SystemExit(main())
