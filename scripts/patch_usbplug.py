#!/usr/bin/env python3
"""
Cross-platform Rockchip RV1103 (Luckfox Pico x LAFVIN Pico Dev Kit)
CODE472 Patcher & Rockchip LDR ('BOOT') Loader Builder.

Packs:
  1. CODE471: rv1106_ddr_924MHz_v1.15.bin (initializes 64MB DDR2 @ 924MHz)
  2. CODE472: Patched rv1106_usbplug_v1.09.bin + compiled ARMv7 hello_lafvin.bin
     - Entry at DDR2 0x00000000 jumps to 0x00010000 stage-0 relocator,
       copies hello_lafvin.bin (0x00010020 -> 0x03500000), then runs usbplug (0x0000020c).
     - Patches usbplug idle poll (0x03006ea4 -> Thumb-2 BLX 0x03500000) so the
       3.5" ST7796 TFT, Joystick, Buttons, WS2812 RGB, LEDs, and Beeper run live
       while RockUSB remains active over USB-C.
"""

from __future__ import annotations
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USBPLUG_ORIG = ROOT / "tools" / "rkbin" / "bin" / "rv11" / "rv1106_usbplug_v1.09.bin"
PAYLOAD_BIN  = ROOT / "poc" / "build" / "hello_lafvin.bin"
OUT_CODE472  = ROOT / "poc" / "build" / "rv1103_hello_usbplug.bin"

STAGING_OFF      = 0x00010000
RELOC_HDR_BYTES  = 0x20
TARGET_RAM_ADDR  = 0x03500000
USBPLUG_HOOK_RAM = 0x03006EA4
USBPLUG_HOOK_OFF = 0x02E4 + (USBPLUG_HOOK_RAM - 0x03001000)  # 0x6188
QSAK_MAGIC       = 0x4B415351


def encode_arm_branch(src_addr: int, dst_addr: int) -> int:
    """Encode unconditional ARM32 `b <dst_addr>` from `src_addr`."""
    rel = dst_addr - (src_addr + 8)
    if rel % 4 != 0 or not (-0x02000000 <= rel < 0x02000000):
        raise ValueError(f"ARM branch out of range: 0x{src_addr:x} -> 0x{dst_addr:x}")
    imm24 = (rel >> 2) & 0x00FFFFFF
    return 0xEA000000 | imm24


def encode_thumb2_blx_to_arm(src_addr: int, dst_arm_addr: int) -> bytes:
    """
    Encode 32-bit Thumb-2 `BLX <label>` (T2 encoding, calls 4-byte aligned ARM target).
    """
    if dst_arm_addr & 0x3:
        raise ValueError(f"BLX target 0x{dst_arm_addr:08x} must be 4-byte aligned")
    base_pc = (src_addr + 4) & ~0x3
    offset = dst_arm_addr - base_pc
    if not (-16777216 <= offset <= 16777212) or (offset & 0x3):
        raise ValueError(f"Thumb-2 BLX offset out of range: {offset}")

    s = 1 if offset < 0 else 0
    imm32 = offset & 0x01FFFFFF
    i1 = (imm32 >> 23) & 1
    i2 = (imm32 >> 22) & 1
    imm10h = (imm32 >> 12) & 0x3FF
    imm10l = (imm32 >> 2) & 0x3FF
    j1 = (~i1 ^ s) & 1
    j2 = (~i2 ^ s) & 1

    hw1 = 0xF000 | (s << 10) | imm10h
    hw2 = 0xC000 | (j1 << 13) | (0 << 12) | (j2 << 11) | (imm10l << 1)
    return struct.pack("<HH", hw1, hw2)


def build_relocator_stub(payload_len_aligned: int) -> bytes:
    """
    Build 32-byte ARM32 relocator stub placed at 0x00010000:
      ldr r0, =0x00010020          @ +0x00
      ldr r1, =0x03500000          @ +0x04
      ldr r2, =(0x03500000 + len)  @ +0x08
    loop:
      ldr r3, [r0], #4             @ +0x0c
      str r3, [r1], #4             @ +0x10
      cmp r1, r2                   @ +0x14
      blt loop                     @ +0x18
      b   0x0000020c               @ +0x1c  ( wait -> literal pool! Let's use movw/movt so 0 literal pool!)
    """
    def mov32(reg: int, val: int) -> list[int]:
        lo = val & 0xFFFF
        hi = (val >> 16) & 0xFFFF
        # ARMv7 MOVW Rd, #lo : 1110 0011 0000 imm4 Rd imm12
        movw = 0xE3000000 | ((lo >> 12) << 16) | (reg << 12) | (lo & 0xFFF)
        # ARMv7 MOVT Rd, #hi : 1110 0011 0100 imm4 Rd imm12
        movt = 0xE3400000 | ((hi >> 12) << 16) | (reg << 12) | (hi & 0xFFF)
        return [movw, movt]

    src_start = STAGING_OFF + RELOC_HDR_BYTES
    dst_start = TARGET_RAM_ADDR
    dst_end   = TARGET_RAM_ADDR + payload_len_aligned

    insns: list[int] = []
    insns += mov32(0, src_start)      # +0x00, +0x04 (8B)
    insns += mov32(1, dst_start)      # +0x08, +0x0c (8B)
    insns += mov32(2, dst_end)        # +0x10, +0x14 (8B)
    # Wait: 6 insns = 24B, + 4 loop insns + 1 dsb + 1 branch = 12 insns = 48B (0x30)!
    raise AssertionError("Use 0x30 header size below")


def make_code472(usbplug_bytes: bytes, payload_bytes: bytes) -> bytes:
    if len(usbplug_bytes) != 52740:
        raise ValueError(f"Unexpected usbplug size: {len(usbplug_bytes)}")

    # Verify original instructions before patching
    orig_entry = struct.unpack_from("<I", usbplug_bytes, 0x00)[0]
    if orig_entry != 0xEA000081:
        raise ValueError(f"Unexpected usbplug +0x00 word: 0x{orig_entry:08x}")

    orig_qsak = struct.unpack_from("<I", usbplug_bytes, 0xCE00)[0]
    if orig_qsak != QSAK_MAGIC:
        raise ValueError(f"Missing QSAK sentinel at 0xce00: 0x{orig_qsak:08x}")

    orig_hook = usbplug_bytes[USBPLUG_HOOK_OFF : USBPLUG_HOOK_OFF + 4]
    if orig_hook != bytes([0x03, 0xF0, 0x02, 0xFB]):
        raise ValueError(f"Unexpected bytes at hook 0x{USBPLUG_HOOK_OFF:x}: {orig_hook.hex()}")

    # Pad payload to 4-byte boundary
    if len(payload_bytes) % 4 != 0:
        payload_bytes += b"\x00" * (4 - (len(payload_bytes) % 4))

    if len(payload_bytes) > 96 * 1024:
        raise ValueError(f"Payload too large ({len(payload_bytes)} bytes > 96KB)")

    hdr_size = 0x30  # 12 ARM instructions = 48 bytes
    src_start = STAGING_OFF + hdr_size
    dst_start = TARGET_RAM_ADDR
    dst_end   = TARGET_RAM_ADDR + len(payload_bytes)

    def mov32(reg: int, val: int) -> list[int]:
        lo = val & 0xFFFF
        hi = (val >> 16) & 0xFFFF
        movw = 0xE3000000 | ((lo >> 12) << 16) | (reg << 12) | (lo & 0xFFF)
        movt = 0xE3400000 | ((hi >> 12) << 16) | (reg << 12) | (hi & 0xFFF)
        return [movw, movt]

    stub_insns: list[int] = []
    stub_insns += mov32(0, src_start)   # 0x00, 0x04
    stub_insns += mov32(1, dst_start)   # 0x08, 0x0c
    stub_insns += mov32(2, dst_end)     # 0x10, 0x14
    # loop at +0x18 (0x00010018):
    stub_insns.append(0xE4903004)       # +0x18: ldr r3, [r0], #4
    stub_insns.append(0xE4813004)       # +0x1c: str r3, [r1], #4
    stub_insns.append(0xE1510002)       # +0x20: cmp r1, r2
    stub_insns.append(0xBAFFFFFB)       # +0x24: blt 0x00010018 (-5 words from PC=+0x2c -> +0x18)
    stub_insns.append(0xF57FF04F)       # +0x28: dsb sy
    stub_insns.append(encode_arm_branch(STAGING_OFF + 0x2C, 0x0000020C))  # +0x2c: b 0x0000020c

    stub_bytes = struct.pack(f"<{len(stub_insns)}I", *stub_insns)
    assert len(stub_bytes) == hdr_size

    buf = bytearray(usbplug_bytes)
    # 1. Patch +0x00 entry branch -> 0x00010000 relocator
    struct.pack_into("<I", buf, 0x00, encode_arm_branch(0x00000000, STAGING_OFF))

    # 2. Patch usbplug idle poll 0x03006ea4 -> Thumb-2 BLX 0x03500000
    blx_bytes = encode_thumb2_blx_to_arm(USBPLUG_HOOK_RAM, TARGET_RAM_ADDR)
    buf[USBPLUG_HOOK_OFF : USBPLUG_HOOK_OFF + 4] = blx_bytes

    # 3. Pad to STAGING_OFF (0x10000), append relocator + payload + trailing QSAK sentinel
    if len(buf) > STAGING_OFF:
        raise ValueError("usbplug exceeds STAGING_OFF")
    buf.extend(b"\x00" * (STAGING_OFF - len(buf)))
    buf.extend(stub_bytes)
    buf.extend(payload_bytes)

    new_qsak_off = len(buf)
    buf.extend(struct.pack("<I", QSAK_MAGIC))

    # 4. Update usbplug literal pool [0x02c0] so download-completeness check verifies full payload
    struct.pack_into("<I", buf, 0x02C0, new_qsak_off)

    return bytes(buf)


def main() -> int:
    if not USBPLUG_ORIG.exists():
        print(f"ERROR: Missing {USBPLUG_ORIG}", file=sys.stderr)
        return 1
    if not PAYLOAD_BIN.exists():
        print(f"ERROR: Missing {PAYLOAD_BIN}", file=sys.stderr)
        return 1

    out = make_code472(USBPLUG_ORIG.read_bytes(), PAYLOAD_BIN.read_bytes())
    OUT_CODE472.parent.mkdir(parents=True, exist_ok=True)
    OUT_CODE472.write_bytes(out)
    print(f"Built patched CODE472: {OUT_CODE472} ({len(out)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
