#!/usr/bin/env python3
"""
Multi-Transport Hard Firmware OTA Updater (USB + Wi-Fi HTTP + Bluetooth UART)
for Luckfox Pico (Rockchip RV1103) x LAFVIN Pico Development Kit.

Supports three push transports into the RV1103's on-chip CRC-32 verified
atomic DDR2 hot-swap engine (0x03700000 staging -> 0x03780000 ARMv7 trampoline):
  1. `--transport usb`       : Direct RockUSB 0xEF zero-reboot hot-swap (<0.4s),
                               or `--full-loader` Maskrom 0x0471/0x0472 cold/warm boot.
  2. `--transport wifi`      : Push firmware `.bin` over Wi-Fi / LAN HTTP `POST /api/ota`
                               to the gateway server (`screen_stream.py --host 0.0.0.0`).
  3. `--transport bluetooth` : Stream framed `RVOT` packet over Bluetooth SPP / BLE-UART
                               serial port (`/dev/cu.*` or `COM*`) directly into RV1103
                               Hardware UART2 (`0xFF4C0000`, Pins 1 & 2 = GP0/GP1).
"""

from __future__ import annotations
import argparse
import json
import struct
import sys
import time
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import boot_poc  # noqa: E402

CMD_OTA_PACKET      = 0xEF
OTA_STATUS_BYTES    = 512
OTA_MAGIC_RVOS      = 0x534F5652  # "RVOS"
OTA_MAX_BYTES       = 96 * 1024

OTA_TRANS_RAMBOOT   = 0
OTA_TRANS_USB       = 1
OTA_TRANS_WIFI      = 2
OTA_TRANS_BLUETOOTH = 3

TRANSPORT_IDS = {
    "usb": OTA_TRANS_USB,
    "wifi": OTA_TRANS_WIFI,
    "bluetooth": OTA_TRANS_BLUETOOTH,
}

DEFAULT_FIRMWARE = ROOT / "poc" / "build" / "hello_lafvin.bin"


def validate_raw_firmware(payload: bytes) -> int:
    """Validate raw bare-metal ARMv7 firmware image (`0x03500000` vector) and return Rockchip CRC-32."""
    if len(payload) < 16 or len(payload) > OTA_MAX_BYTES:
        raise ValueError(f"Invalid firmware payload size: {len(payload)} bytes (must be 16..{OTA_MAX_BYTES})")
    first_word = struct.unpack_from("<I", payload, 0)[0]
    if (first_word & 0xFF000000) != 0xEA000000:
        raise ValueError(
            f"Firmware image does not start with ARM branch vector at +0x00 (got 0x{first_word:08x}); "
            "pass raw `hello_lafvin.bin` (or use `--full-loader` for `LDR ` containers)."
        )
    return boot_poc.rk_crc32(payload)


def build_rvot_uart_frame(payload: bytes, transport_id: int = OTA_TRANS_BLUETOOTH) -> bytes:
    """
    Build 16-byte 'RVOT' header + raw payload for RV1103 Hardware UART2 (`0xFF4C0000`, Pins 1 & 2)
    Bluetooth SPP / BLE-UART (`HC-05`, `HM-10`, `JDY-31`) or Wi-Fi UART (`ESP-AT`) streaming.
    """
    crc = validate_raw_firmware(payload)
    hdr = struct.pack("<4sIIB3x", b"RVOT", len(payload), crc, transport_id & 0xFF)
    assert len(hdr) == 16
    return hdr + payload


def pack_ota_chunk_cbw_cb(chunk: bytes) -> bytes:
    """
    Pack 1..14 firmware bytes into 16-byte RockUSB CBWCB for opcode 0xEF (`OTA_SUB_CHUNK`).
    Note: raw bytes sit at CBW[17..30]; `usbplug` at 0x0300689e byte-swaps CBW[17..20] and CBW[22..23]
    in-place before invoking C `handle_ota_cbw`, which reverses those two fields back to raw order!
    """
    if not (1 <= len(chunk) <= 14):
        raise ValueError(f"Chunk must be 1..14 bytes, got {len(chunk)}")
    padded = chunk.ljust(14, b"\x00")
    return bytes([CMD_OTA_PACKET, 0x80 | len(chunk)]) + padded


def parse_rvos_status(buf: bytes) -> dict:
    if len(buf) < 28:
        raise ValueError(f"Short RVOS status buffer: {len(buf)} bytes")
    magic, flags, write_off, total_len, exp_crc, last_crc, gen = struct.unpack_from("<7I", buf, 0)
    if magic != OTA_MAGIC_RVOS:
        raise ValueError(f"Invalid OTA status magic: 0x{magic:08x}")
    return {
        "ok": bool(flags & 0xFF),
        "err_code": (flags >> 8) & 0xFF,
        "active": bool((flags >> 16) & 0xFF),
        "boot_transport": (flags >> 24) & 0xFF,
        "write_off": write_off,
        "total_len": total_len,
        "expected_crc": exp_crc,
        "last_crc": last_crc,
        "ota_generation": gen,
    }


def _send_ota_cbw(ep_out, ep_in, tag: int, cbw_cb: bytes) -> dict:
    assert len(cbw_cb) == 16
    cbw = struct.pack("<IIIBBB16s", 0x43425355, tag & 0xFFFFFFFF, OTA_STATUS_BYTES, 0x80, 0x00, 0x10, cbw_cb)
    written = ep_out.write(cbw, timeout=2000)
    if written != 31:
        raise RuntimeError(f"Short OTA CBW write: {written} != 31")
    data = bytes(ep_in.read(OTA_STATUS_BYTES, timeout=2500))
    csw = bytes(ep_in.read(13, timeout=2000))
    csw_sig, csw_tag, _res, csw_status = struct.unpack("<IIIB", csw)
    if csw_sig != 0x53425355 or csw_tag != (tag & 0xFFFFFFFF) or csw_status != 0:
        raise RuntimeError(f"OTA CBW CSW failure: sig=0x{csw_sig:08x} status={csw_status}")
    return parse_rvos_status(data)


def push_ota_via_rockusb_hotswap(
    payload: bytes,
    transport_id: int = OTA_TRANS_USB,
    ep_out=None,
    ep_in=None,
) -> dict:
    """Zero-reboot CRC-32 verified DDR2 hot-swap over RockUSB opcode 0xEF (~0.3s)."""
    crc = validate_raw_firmware(payload)
    own_usb = False
    usb_util = dev = intf = None

    if ep_out is None or ep_in is None:
        import screen_stream
        usb_util, dev, intf, ep_out, ep_in = screen_stream._open_rockusb_endpoints()
        own_usb = True

    try:
        t0 = time.monotonic()
        crc_hi = (crc >> 16) & 0xFFFF
        crc_lo = crc & 0xFFFF
        # Wire format: >BBIBH (pre-swapped by usbplug 0x0300689e into <I total_len and <H crc_hi!) + <H crc_lo + 5x
        begin_cb = struct.pack(">BBIBH", CMD_OTA_PACKET, 0x01, len(payload), transport_id & 0xFF, crc_hi) + struct.pack(
            "<H5x", crc_lo
        )
        st = _send_ota_cbw(ep_out, ep_in, 0x4F540000, begin_cb)
        if not st["ok"]:
            raise RuntimeError(f"OTA_BEGIN rejected by device: {st}")

        seq = 1
        for off in range(0, len(payload), 14):
            chunk = payload[off : off + 14]
            cb = pack_ota_chunk_cbw_cb(chunk)
            st = _send_ota_cbw(ep_out, ep_in, 0x4F540000 + seq, cb)
            if not st["ok"]:
                raise RuntimeError(f"OTA_CHUNK failed at offset {off}: {st}")
            seq += 1

        commit_cb = bytes([CMD_OTA_PACKET, 0x03]) + b"\x00" * 14
        st = _send_ota_cbw(ep_out, ep_in, 0x4F54FFFF, commit_cb)
        if not st["ok"]:
            raise RuntimeError(f"OTA_COMMIT CRC/vector verification failed on silicon: {st}")

        st["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        st["crc32"] = f"0x{crc:08x}"
        return st
    finally:
        if own_usb and usb_util is not None and dev is not None and intf is not None:
            try:
                usb_util.release_interface(dev, intf.bInterfaceNumber)
            except Exception:
                pass
            try:
                usb_util.dispose_resources(dev)
            except Exception:
                pass


def push_ota_via_wifi_http(payload: bytes, url: str, transport_name: str = "wifi") -> dict:
    """Push firmware `.bin` over Wi-Fi / LAN HTTP `POST /api/ota`."""
    validate_raw_firmware(payload)
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "X-OTA-Transport": transport_name,
        },
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def push_ota_via_bluetooth_uart(payload: bytes, port_path: str, baud: int = 115200) -> dict:
    """
    Stream framed `RVOT` firmware update over Bluetooth SPP / BLE-UART (`/dev/cu.*` / `COM*`)
    directly into RV1103 Hardware UART2 (`0xFF4C0000`, Pins 1 & 2 = GP0/GP1).
    Uses POSIX `termios` / `os.open` so even zero-pyserial environments work natively on macOS/Linux!
    """
    frame = build_rvot_uart_frame(payload, transport_id=OTA_TRANS_BLUETOOTH)
    import os
    import termios

    baud_map = {
        9600: termios.B9600,
        19200: termios.B19200,
        38400: termios.B38400,
        57600: termios.B57600,
        115200: termios.B115200,
        230400: termios.B230400,
    }
    if baud not in baud_map:
        raise ValueError(f"Unsupported POSIX baud rate {baud}; choose from {sorted(baud_map)}")

    t0 = time.monotonic()
    fd = os.open(port_path, os.O_RDWR | os.O_NOCTTY)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0  # iflag: raw
        attrs[1] = 0  # oflag: raw
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0  # lflag: raw
        attrs[4] = baud_map[baud]
        attrs[5] = baud_map[baud]
        termios.tcsetattr(fd, termios.TCSANOW, attrs)

        # Send 16-byte RVOT header first, then stream chunks cleanly for BT SPP buffers
        os.write(fd, frame[:16])
        time.sleep(0.03)
        mv = memoryview(frame)[16:]
        for off in range(0, len(mv), 256):
            os.write(fd, mv[off : off + 256])
            time.sleep(0.005)
        return {
            "ok": True,
            "transport": "bluetooth",
            "port": port_path,
            "baud": baud,
            "wire_bytes": len(frame),
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
    finally:
        os.close(fd)


def main() -> int:
    ap = argparse.ArgumentParser(description="Push firmware updates to Luckfox Pico RV1103 over USB, Wi-Fi, or Bluetooth")
    ap.add_argument("--transport", choices=("usb", "wifi", "bluetooth"), default="usb", help="Target update transport")
    ap.add_argument("--firmware", type=Path, default=DEFAULT_FIRMWARE, help="Path to raw `hello_lafvin.bin` (or `LDR` with --full-loader)")
    ap.add_argument("--full-loader", action="store_true", help="USB only: push full Rockchip LDR container via Maskrom reset")
    ap.add_argument("--wifi-url", default="http://127.0.0.1:8765/api/ota", help="Wi-Fi / LAN HTTP OTA endpoint URL")
    ap.add_argument("--bt-port", default="", help="Bluetooth serial port (e.g. /dev/cu.HC-05 or /dev/cu.JDY-31-SPP)")
    ap.add_argument("--bt-baud", type=int, default=115200, help="Bluetooth UART baud rate (default: 115200)")
    args = ap.parse_args()

    fw_path = args.firmware.resolve()
    if not fw_path.is_file():
        print(f"ERROR: Firmware file not found: {fw_path}", file=sys.stderr)
        return 1

    if args.transport == "usb" and args.full_loader:
        return boot_poc.boot_via_pyusb_maskrom(fw_path, do_reset=True)

    payload = fw_path.read_bytes()
    if args.transport == "usb":
        res = push_ota_via_rockusb_hotswap(payload, transport_id=OTA_TRANS_USB)
        print(f"[OTA USB] Zero-reboot hot-swap COMPLETE: {json.dumps(res)}")
        return 0

    if args.transport == "wifi":
        res = push_ota_via_wifi_http(payload, args.wifi_url, transport_name="wifi")
        print(f"[OTA Wi-Fi HTTP] Push COMPLETE: {json.dumps(res)}")
        return 0

    if not args.bt_port:
        print("ERROR: `--bt-port /dev/cu.<device>` is required for `--transport bluetooth`", file=sys.stderr)
        return 1
    res = push_ota_via_bluetooth_uart(payload, args.bt_port, args.bt_baud)
    print(f"[OTA Bluetooth UART] Stream COMPLETE: {json.dumps(res)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
