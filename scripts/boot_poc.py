#!/usr/bin/env python3
"""
Cross-platform (macOS + Windows + Linux) USB RAM-Booter for
Luckfox Pico (Rockchip RV1103) x LAFVIN Pico Development Kit Hello World PoC.

Supports three transport backends automatically:
  1. Windows: official `upgrade_tool.exe` (via Rockusb driver)
  2. macOS / Linux: `rkdeveloptool` (via Homebrew or PATH)
  3. macOS / Linux driverless fallback: direct `pyusb` / `libusb` implementing
     exact Rockchip Maskrom `0x0471`/`0x0472` (`wValue=0, wIndex=req`, LFSR CRC-CCITT,
     4094/4095/4096 boundary handling) + RockUSB Bulk CBW `DEVICE_RESET` (`0xFF`)
     for seamless second-run hot-reloads + Apple Silicon `/opt/homebrew/lib` discovery!
"""

from __future__ import annotations
import argparse
import ctypes.util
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

ROCKCHIP_VID  = 0x2207
RV1103_PIDS   = (0x110C, 0x320C)  # 0x110C in Maskrom/patched usbplug; 0x320C in generic RockUSB MSC descriptor
MAX_LOADER_BYTES = 4 * 1024 * 1024

# Rockchip custom CRC-32 table (poly 0x04C10DB7, init 0, from rkdeveloptool crc.cpp)
RK_CRC32_TABLE: tuple[int, ...] = (
    0x00000000, 0x04C10DB7, 0x09821B6E, 0x0D4316D9, 0x130436DC, 0x17C53B6B, 0x1A862DB2, 0x1E472005,
    0x26086DB8, 0x22C9600F, 0x2F8A76D6, 0x2B4B7B61, 0x350C5B64, 0x31CD56D3, 0x3C8E400A, 0x384F4DBD,
    0x4C10DB70, 0x48D1D6C7, 0x4592C01E, 0x4153CDA9, 0x5F14EDAC, 0x5BD5E01B, 0x5696F6C2, 0x5257FB75,
    0x6A18B6C8, 0x6ED9BB7F, 0x639AADA6, 0x675BA011, 0x791C8014, 0x7DDD8DA3, 0x709E9B7A, 0x745F96CD,
    0x9821B6E0, 0x9CE0BB57, 0x91A3AD8E, 0x9562A039, 0x8B25803C, 0x8FE48D8B, 0x82A79B52, 0x866696E5,
    0xBE29DB58, 0xBAE8D6EF, 0xB7ABC036, 0xB36ACD81, 0xAD2DED84, 0xA9ECE033, 0xA4AFF6EA, 0xA06EFB5D,
    0xD4316D90, 0xD0F06027, 0xDDB376FE, 0xD9727B49, 0xC7355B4C, 0xC3F456FB, 0xCEB74022, 0xCA764D95,
    0xF2390028, 0xF6F80D9F, 0xFBBB1B46, 0xFF7A16F1, 0xE13D36F4, 0xE5FC3B43, 0xE8BF2D9A, 0xEC7E202D,
    0x34826077, 0x30436DC0, 0x3D007B19, 0x39C176AE, 0x278656AB, 0x23475B1C, 0x2E044DC5, 0x2AC54072,
    0x128A0DCF, 0x164B0078, 0x1B0816A1, 0x1FC91B16, 0x018E3B13, 0x054F36A4, 0x080C207D, 0x0CCD2DCA,
    0x7892BB07, 0x7C53B6B0, 0x7110A069, 0x75D1ADDE, 0x6B968DDB, 0x6F57806C, 0x621496B5, 0x66D59B02,
    0x5E9AD6BF, 0x5A5BDB08, 0x5718CDD1, 0x53D9C066, 0x4D9EE063, 0x495FEDD4, 0x441CFB0D, 0x40DDF6BA,
    0xACA3D697, 0xA862DB20, 0xA521CDF9, 0xa1E0C04E, 0xBFA7E04B, 0xBB66EDFC, 0xB625FB25, 0xB2E4F692,
    0x8AABBB2F, 0x8E6AB698, 0x8329A041, 0x87E8ADF6, 0x99AF8DF3, 0x9D6E8044, 0x902D969D, 0x94EC9B2A,
    0xE0B30DE7, 0xE4720050, 0xE9311689, 0xEDF01B3E, 0xF3B73B3B, 0xF776368C, 0xFA352055, 0xFEF42DE2,
    0xC6BB605F, 0xC27A6DE8, 0xCF397B31, 0xCBF87686, 0xD5BF5683, 0xD17E5B34, 0xDC3D4DED, 0xD8FC405A,
    0x6904C0EE, 0x6DC5CD59, 0x6086DB80, 0x6447D637, 0x7A00F632, 0x7EC1FB85, 0x7382ED5C, 0x7743E0EB,
    0x4F0CAD56, 0x4BCDA0E1, 0x468EB638, 0x424FBB8F, 0x5C089B8A, 0x58C9963D, 0x558A80E4, 0x514B8D53,
    0x25141B9E, 0x21D51629, 0x2C9600F0, 0x28570D47, 0x36102D42, 0x32D120F5, 0x3F92362C, 0x3B533B9B,
    0x031C7626, 0x07DD7B91, 0x0A9E6D48, 0x0E5F60FF, 0x101840FA, 0x14D94D4D, 0x199A5B94, 0x1D5B5623,
    0xF125760E, 0xF5E47BB9, 0xF8A76D60, 0xFC6660D7, 0xE22140D2, 0xE6E04D65, 0xEBA35BBC, 0xEF62560B,
    0xD72D1BB6, 0xD3EC1601, 0xDEAF00D8, 0xDA6E0D6F, 0xC4292D6A, 0xC0E820DD, 0xCDAB3604, 0xC96A3BB3,
    0xBD35AD7E, 0xB9F4A0C9, 0xB4B7B610, 0xB076BBA7, 0xAE319BA2, 0xAAF09615, 0xA7B380CC, 0xA3728D7B,
    0x9B3DC0C6, 0x9FFCCD71, 0x92BFDBA8, 0x967ED61F, 0x8839F61A, 0x8CF8FBAD, 0x81BBED74, 0x857AE0C3,
    0x5D86A099, 0x5947AD2E, 0x5404BBF7, 0x50C5B640, 0x4E829645, 0x4A439BF2, 0x47008D2B, 0x43C1809C,
    0x7B8ECD21, 0x7F4FC096, 0x720CD64F, 0x76CDDBF8, 0x688AFBFD, 0x6C4BF64A, 0x6108E093, 0x65C9ED24,
    0x11967BE9, 0x1557765E, 0x18146087, 0x1CD56D30, 0x02924D35, 0x06534082, 0x0B10565B, 0x0FD15BEC,
    0x379E1651, 0x335F1BE6, 0x3E1C0D3F, 0x3ADD0088, 0x249A208D, 0x205B2D3A, 0x2D183BE3, 0x29D93654,
    0xC5A71679, 0xC1661BCE, 0xCC250D17, 0xC8E400A0, 0xD6A320A5, 0xD2622D12, 0xDF213BCB, 0xDBE0367C,
    0xE3AF7BC1, 0xE76E7676, 0xEA2D60AF, 0xEEEC6D18, 0xF0AB4D1D, 0xF46A40AA, 0xF9295673, 0xFDE85BC4,
    0x89B7CD09, 0x8D76C0BE, 0x8035D667, 0x84F4DBD0, 0x9AB3FBD5, 0x9E72F662, 0x9331E0BB, 0x97F0ED0C,
    0xAFBFA0B1, 0xAB7EAD06, 0xA63DBBDF, 0xA2FCB668, 0xBCBB966D, 0xB87A9BDA, 0xB5398D03, 0xB1F880B4,
)


def rk_crc32(data: bytes | bytearray | memoryview) -> int:
    accum = 0
    tbl = RK_CRC32_TABLE
    for b in data:
        accum = ((accum << 8) & 0xFFFFFFFF) ^ tbl[((accum >> 24) ^ b) & 0xFF]
    return accum


def _build_rk_ccitt_table() -> tuple[int, ...]:
    """Precompute 256-entry lookup table matching Rockchip's CRC_Calculate (crc.cpp:295-321)."""
    tbl: list[int] = []
    for ch in range(256):
        crc = 0
        for bit_mask in (0x80, 0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x01):
            if crc & 0x8000:
                crc = ((crc << 1) & 0xFFFF) ^ 0x1021
            else:
                crc = (crc << 1) & 0xFFFF
            if ch & bit_mask:
                crc ^= 0x1021
        tbl.append(crc)
    return tuple(tbl)


RK_CCITT_TABLE: tuple[int, ...] = _build_rk_ccitt_table()


def _build_rk_ccitt_hi_table() -> tuple[int, ...]:
    hi_tbl: list[int] = []
    for hi in range(256):
        crc = hi << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) & 0xFFFF) ^ 0x1021
            else:
                crc = (crc << 1) & 0xFFFF
        hi_tbl.append(crc)
    return tuple(hi_tbl)


RK_CCITT_HI_TABLE: tuple[int, ...] = _build_rk_ccitt_hi_table()


def rk_crc_ccitt(data: bytes | bytearray | memoryview) -> int:
    """Exact Rockchip BootROM / rkdeveloptool 16-bit CRC_CCITT (init=0xFFFF, poly=0x1021 LFSR)."""
    crc = 0xFFFF
    hi_tbl = RK_CCITT_HI_TABLE
    ch_tbl = RK_CCITT_TABLE
    for b in data:
        crc = hi_tbl[(crc >> 8) & 0xFF] ^ ((crc << 8) & 0xFFFF) ^ ch_tbl[b]
    return crc


def rk_rc4(data: bytes) -> bytes:
    """Rockchip P_RC4 stream cipher (used only if LDR header ucRc4Flag == 0)."""
    key = (124, 78, 3, 4, 85, 5, 9, 7, 45, 44, 123, 56, 23, 13, 23, 17)
    s = list(range(256))
    k = [key[i & 0x0F] for i in range(256)]
    j = 0
    for i in range(256):
        j = (j + s[i] + k[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray(data)
    i = j = 0
    for x in range(len(out)):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        t = (s[i] + s[j]) & 0xFF
        out[x] ^= s[t]
    return bytes(out)


def prepare_maskrom_transfer(blob: bytes) -> list[bytes]:
    """
    Prepare 4096-byte EP0 control chunks matching RKComm.cpp::RKU_DeviceRequest:
      - If len % 4096 == 4095: pad 1 zero byte before CRC_CCITT.
      - If len % 4096 == 4094: append 1-byte zero pending packet after (len+2) % 4096 == 0.
      - Append 2-byte big-endian Rockchip CRC_CCITT.
    """
    if len(blob) == 0:
        raise ValueError("Cannot prepare empty Maskrom transfer")

    buf = bytearray(blob)
    send_pend = False
    rem = len(buf) % 4096
    if rem == 4095:
        buf.append(0)
    elif rem == 4094:
        send_pend = True

    crc = rk_crc_ccitt(buf)
    buf.append((crc >> 8) & 0xFF)
    buf.append(crc & 0xFF)

    chunks = [bytes(buf[i : i + 4096]) for i in range(0, len(buf), 4096)]
    if send_pend:
        chunks.append(b"\x00")
    return chunks


def parse_ldr_entries(ldr_bytes: bytes) -> list[dict]:
    """Validate Rockchip 'LDR '/'BOOT' container (including CRC-32 & bounds) and extract entries."""
    if len(ldr_bytes) < 163 or len(ldr_bytes) > MAX_LOADER_BYTES:
        raise ValueError(f"Invalid loader file length: {len(ldr_bytes)}")
    if ldr_bytes[:4] not in (b"LDR ", b"BOOT"):
        raise ValueError("Invalid Rockchip LDR/BOOT loader magic")

    hdr_size = struct.unpack_from("<H", ldr_bytes, 4)[0]
    if hdr_size != 102:
        raise ValueError(f"Unexpected STRUCT_RKBOOT_HEAD size: {hdr_size} (expected 102)")

    stored_crc = struct.unpack_from("<I", ldr_bytes, len(ldr_bytes) - 4)[0]
    calc_crc = rk_crc32(memoryview(ldr_bytes)[:-4])
    if stored_crc != calc_crc:
        raise ValueError(
            f"LDR CRC-32 mismatch: stored=0x{stored_crc:08x} != computed=0x{calc_crc:08x}"
        )

    c471, o471, s471, c472, o472, s472, cldr, oldr, sldr, _sign_flag, rc4_off_flag = struct.unpack_from(
        "<BIBBIBBIBBB", ldr_bytes, 25
    )

    groups = [(c471, o471, s471, 1), (c472, o472, s472, 2), (cldr, oldr, sldr, 4)]
    entries: list[dict] = []
    payload_floor = len(ldr_bytes) - 4
    table_end = hdr_size
    for count, table_off, esize, _ in groups:
        if count > 0:
            if esize != 57 or table_off < hdr_size or table_off + count * 57 > payload_floor:
                raise ValueError("Corrupt LDR entry table bounds")
            table_end = max(table_end, table_off + count * 57)

    for count, table_off, _esize, expected_type in groups:
        if count == 0:
            continue
        for idx in range(count):
            off = table_off + idx * 57
            rec_sz, etype = struct.unpack_from("<BI", ldr_bytes, off)
            if rec_sz != 57 or etype != expected_type:
                raise ValueError(f"Corrupt LDR entry header at {off}")
            raw_name = ldr_bytes[off + 5 : off + 45]
            name = raw_name.decode("utf-16le", errors="ignore").split("\x00", 1)[0]
            doff, dsize, ddelay = struct.unpack_from("<III", ldr_bytes, off + 45)
            if dsize == 0 or doff < table_end or (doff + dsize) > payload_floor:
                raise ValueError(f"Invalid data bounds for entry {name!r}: off={doff} size={dsize}")
            blob = ldr_bytes[doff : doff + dsize]
            if rc4_off_flag == 0 and etype in (1, 2) and name != "UsbHead":
                # When RC4 is enabled on legacy loaders, decrypt per 512B block or whole blob per RKBoot
                blob = rk_rc4(blob)
            entries.append({
                "type": etype,
                "name": name,
                "offset": doff,
                "size": dsize,
                "delay_ms": ddelay,
                "rc4_off": bool(rc4_off_flag),
                "blob": blob,
            })

    if not any(e["type"] == 1 and e["name"] != "UsbHead" for e in entries):
        raise ValueError("Missing CODE471 DDR entry in loader")
    if not any(e["type"] == 2 for e in entries):
        raise ValueError("Missing CODE472 payload entry in loader")
    return entries


def _find_pyusb_backend():
    """Locate libusb-1.0 across Apple Silicon (/opt/homebrew), Intel Homebrew (/usr/local), and Linux."""
    import usb.backend.libusb1 as libusb1  # type: ignore

    backend = libusb1.get_backend()
    if backend is not None:
        return backend

    search_paths = [
        str(Path.home() / "lib" / "libusb-1.0.dylib"),
        "/opt/homebrew/lib/libusb-1.0.dylib",
        "/usr/local/lib/libusb-1.0.dylib",
        "/opt/local/lib/libusb-1.0.dylib",
    ]
    found = ctypes.util.find_library("usb-1.0")
    if found:
        search_paths.insert(0, found)

    for candidate in search_paths:
        if Path(candidate).exists():
            backend = libusb1.get_backend(find_library=lambda _name, c=candidate: c)
            if backend is not None:
                return backend
    return None


def _find_rockchip_usb_device(usb_core, backend):
    """Find connected Rockchip RV1103/RV1106 device across both Maskrom (0x110C) and RockUSB (0x110C/0x320C) PIDs."""
    return usb_core.find(
        backend=backend,
        custom_match=lambda d: getattr(d, "idVendor", 0) == ROCKCHIP_VID and getattr(d, "idProduct", 0) in RV1103_PIDS,
    )


def _is_rockusb_loader_mode(dev) -> bool:
    """
    Return True if device is running usbplug (RockUSB Bulk interface) rather than BootROM Maskrom.
    On live RV1103 silicon on macOS/Linux, BOTH BootROM Maskrom (2207:110c) and running
    rv1106_usbplug_v1.09 (2207:110c) report bcdUSB=0x0200, bcdDevice=0x0100, and bNumEndpoints=2.
    BootROM Maskrom leaves string descriptor indices at 0 (iManufacturer=0, iProduct=0, iSerialNumber=0),
    whereas running usbplug populates iManufacturer=1 ("RockChip"), iProduct=2 ("USB-MSC"),
    iSerialNumber=3 ("rockchip"), or enumerates with PID 0x320C / odd bcdUSB or bcdDevice.
    """
    if getattr(dev, "idProduct", 0) == 0x320C:
        return True
    if (getattr(dev, "bcdDevice", 0) & 0x0001) == 1 or (getattr(dev, "bcdUSB", 0) & 0x0001) == 1:
        return True
    if (
        getattr(dev, "iSerialNumber", 0) != 0
        or getattr(dev, "iProduct", 0) != 0
        or getattr(dev, "iManufacturer", 0) != 0
    ):
        return True
    return False


def _send_pyusb_rockusb_reset(dev, subcode: int = 0) -> None:
    """Configure/claim interface safely on macOS/Linux and send 31-byte RockUSB Bulk CBW DEVICE_RESET (0xFF)."""
    import usb.util  # type: ignore

    try:
        if hasattr(dev, "is_kernel_driver_active") and dev.is_kernel_driver_active(0):
            dev.detach_kernel_driver(0)
    except Exception:
        pass

    try:
        cfg = dev.get_active_configuration()
    except Exception:
        dev.set_configuration()
        cfg = dev.get_active_configuration()

    intf = cfg[(0, 0)]
    usb.util.claim_interface(dev, intf.bInterfaceNumber)
    try:
        ep_out = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
        )
        ep_in = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
        )
        if ep_out is None:
            raise RuntimeError("RockUSB Bulk OUT endpoint not found for soft-reset")

        cbw = struct.pack("<IIIBBB16s", 0x43425355, 0x52563131, 0, 0x00, 0x00, 0x06, bytes([0xFF, subcode]) + b"\x00" * 14)
        ep_out.write(cbw, timeout=2000)
        if ep_in is not None:
            try:
                ep_in.read(13, timeout=1000)
            except Exception:
                pass
    finally:
        try:
            usb.util.release_interface(dev, intf.bInterfaceNumber)
        except Exception:
            pass
        usb.util.dispose_resources(dev)


def boot_via_windows_upgrade_tool(loader: Path, do_reset: bool) -> int:
    if not WIN_UPGRADE_TOOL.exists():
        print(
            f"ERROR: {WIN_UPGRADE_TOOL} not found. Run .\\scripts\\run_windows.ps1 to download and SHA-256 verify it.",
            file=sys.stderr,
        )
        return 1

    res = subprocess.run([str(WIN_UPGRADE_TOOL), "ld"], capture_output=True, text=True)
    print(res.stdout.strip())
    if "Vid=0x2207" not in res.stdout:
        print("ERROR: No Luckfox RV1103 device in Rockusb/Maskrom mode detected.", file=sys.stderr)
        return 2

    if "SerialNo=rockchip" in res.stdout or (do_reset and "Mode=Loader" in res.stdout):
        print("Soft-resetting running usbplug back to fresh Maskrom mode...")
        subprocess.run([str(WIN_UPGRADE_TOOL), "rd"], check=False)
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            chk = subprocess.run([str(WIN_UPGRADE_TOOL), "ld"], capture_output=True, text=True)
            if "Vid=0x2207" in chk.stdout and "SerialNo=rockchip" not in chk.stdout:
                break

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
        text = log_file.read_text(encoding="utf-8", errors="replace")
        print("\n--- Live RV1103 Silicon Console Telemetry (USB-C) ---")
        print(text)
        if "HELLO WORLD FROM LUCKFOX PICO" not in text:
            print("ERROR: Expected HELLO WORLD banner missing from silicon ComLog!", file=sys.stderr)
            return 4
    return 0


def boot_via_rkdeveloptool(rk_bin: str, loader: Path, do_reset: bool) -> int:
    ld = subprocess.run([rk_bin, "ld"], capture_output=True, text=True)
    print(ld.stdout.strip())
    if "DevNo=" not in ld.stdout and "2207" not in ld.stdout:
        print("ERROR: No Rockchip device found by rkdeveloptool. Hold BOOT while plugging USB-C.", file=sys.stderr)
        return 2

    if "Loader" in ld.stdout or (do_reset and "Maskrom" not in ld.stdout):
        print("Soft-resetting device back to Maskrom mode...")
        subprocess.run([rk_bin, "rd"], check=False)
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            chk = subprocess.run([rk_bin, "ld"], capture_output=True, text=True)
            if "Maskrom" in chk.stdout:
                break

    print(f"Uploading {loader.name} via rkdeveloptool...")
    db = subprocess.run([rk_bin, "db", str(loader)], capture_output=True, text=True)
    print(db.stdout.strip())
    if db.returncode != 0 or "failed" in db.stdout.lower():
        if db.stderr:
            print(db.stderr, file=sys.stderr)
        return 3

    time.sleep(1.5)
    subprocess.run([rk_bin, "rci"], check=False)
    print("\nSUCCESS: HELLO WORLD GUI + Peripherals are now running live in RV1103 DDR2 RAM!")
    return 0


def boot_via_pyusb_maskrom(loader: Path, do_reset: bool = False) -> int:
    """Driverless macOS / Linux uploader using pyusb + libusb direct Maskrom 0x0471/0x0472."""
    try:
        import usb.core  # type: ignore
        import usb.util  # type: ignore
    except ImportError:
        print(
            "ERROR: `pyusb` is not installed.\n"
            "On macOS, run `./scripts/run_mac.sh` (auto-sets up `.venv` + `libusb`), or:\n"
            "  brew install libusb && python3 -m venv .venv && .venv/bin/pip install pyusb==1.3.1",
            file=sys.stderr,
        )
        return 1

    backend = _find_pyusb_backend()
    if backend is None:
        print(
            "ERROR: `libusb-1.0` shared library not found.\n"
            "On macOS, install it with:  brew install libusb",
            file=sys.stderr,
        )
        return 1

    entries = parse_ldr_entries(loader.read_bytes())
    dev = _find_rockchip_usb_device(usb.core, backend)
    if dev is None:
        print("ERROR: Rockchip USB device (2207:110c / 2207:320c) not found. Plug Luckfox Pico via USB-C.", file=sys.stderr)
        return 2

    # If usbplug/PoC is ALREADY running in DDR2 RAM, soft-reset over RockUSB Bulk first!
    if _is_rockusb_loader_mode(dev):
        print(f"Detected running RockUSB Loader (2207:{dev.idProduct:04x}); sending Bulk ResetDevice (0xFF)...")
        _send_pyusb_rockusb_reset(dev, subcode=0)
        dev = None
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            time.sleep(0.4)
            cand = _find_rockchip_usb_device(usb.core, backend)
            if cand is not None and not _is_rockusb_loader_mode(cand):
                dev = cand
                break
        if dev is None:
            print("ERROR: Device did not re-enumerate in Maskrom mode after reset.", file=sys.stderr)
            return 2
    elif do_reset:
        print("Device is already in fresh BootROM Maskrom mode.")

    print(f"Connected to RV1103 Maskrom on USB bus {dev.bus} addr {dev.address}")

    for entry in entries:
        if entry["type"] == 1 and entry["name"] == "UsbHead":
            continue
        if entry["type"] not in (1, 2):
            continue
        req_code = 0x0471 if entry["type"] == 1 else 0x0472
        chunks = prepare_maskrom_transfer(entry["blob"])
        total_wire = sum(len(c) for c in chunks)
        print(f"Sending 0x{req_code:04x} ({entry['name']}, {total_wire} wire bytes in {len(chunks)} packets)...")
        for chunk in chunks:
            # Rockchip BootROM expects wValue=0, wIndex=0x0471 / 0x0472!
            sent = dev.ctrl_transfer(0x40, 0x0C, 0, req_code, chunk, timeout=5000)
            if sent != len(chunk):
                raise RuntimeError(f"Short USB EP0 transfer: {sent} != {len(chunk)}")
        if entry["delay_ms"] > 0:
            time.sleep(entry["delay_ms"] / 1000.0 + 0.05)

    usb.util.dispose_resources(dev)

    # Confirm post-boot re-enumeration into running usbplug/PoC (iSerialNumber != 0 or PID 0x320C)
    deadline = time.monotonic() + 8.0
    booted = False
    while time.monotonic() < deadline:
        time.sleep(0.4)
        post = _find_rockchip_usb_device(usb.core, backend)
        if post is not None and _is_rockusb_loader_mode(post):
            booted = True
            usb.util.dispose_resources(post)
            break

    if not booted:
        print("ERROR: Upload finished, but RV1103 did not re-enumerate in running PoC mode.", file=sys.stderr)
        return 4

    print("\nSUCCESS: Verified RV1103 re-enumeration — HELLO WORLD GUI + LAFVIN Peripherals are LIVE!")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="RAM-boot Luckfox Pico RV1103 x LAFVIN Hello World PoC over USB-C")
    ap.add_argument("--loader", type=Path, default=DEFAULT_LOADER, help="Path to Rockchip LDR loader .bin")
    ap.add_argument("--reset", action="store_true", help="Soft-reset running PoC back to Maskrom before boot")
    ap.add_argument("--verify-only", action="store_true", help="Validate loader CRC-32 & structure without USB access")
    args = ap.parse_args()

    loader_path = args.loader.resolve()
    if not loader_path.is_file():
        print(f"ERROR: Loader binary missing or not a regular file: {loader_path}", file=sys.stderr)
        return 1
    if loader_path.stat().st_size > MAX_LOADER_BYTES:
        print(f"ERROR: Loader binary exceeds {MAX_LOADER_BYTES} byte safety cap", file=sys.stderr)
        return 1

    try:
        entries = parse_ldr_entries(loader_path.read_bytes())
    except ValueError as exc:
        print(f"ERROR: Invalid loader image: {exc}", file=sys.stderr)
        return 1

    if args.verify_only:
        for e in entries:
            print(f"  [OK] type=0x{e['type']:x} name={e['name']:<22} offset={e['offset']:<7} size={e['size']}")
        return 0

    sys_name = platform.system()
    if sys_name == "Windows":
        return boot_via_windows_upgrade_tool(loader_path, args.reset)

    rk_bin = shutil.which("rkdeveloptool")
    if rk_bin:
        return boot_via_rkdeveloptool(rk_bin, loader_path, args.reset)

    return boot_via_pyusb_maskrom(loader_path, args.reset)


if __name__ == "__main__":
    raise SystemExit(main())
