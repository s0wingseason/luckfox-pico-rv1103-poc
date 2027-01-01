#!/usr/bin/env python3
"""
Cross-platform Rockchip RV1103 (Luckfox Pico x LAFVIN Pico Dev Kit)
CODE472 Patcher & Pure-Python Rockchip 'LDR ' Container Packer.

Architecture:
  1. Preserves usbplug's +0x0000 entry (`b 0x020c`) so CPSR IRQ masking,
     QSAK download-completeness check, MMU/D-cache/I-cache disable, .data/.bss
     relocation, and stack setup all complete BEFORE any custom code executes.
  2. Patches usbplug's tail jump at 0x0294 (`ldr pc, [0x02e0]`) to branch to
     0x00010000, where our 72-byte stage-0 relocator copies `hello_lafvin.bin`
     (0x00010048 -> 0x03500000) using unsigned `blo`, executes full ARMv7-A
     cache/pipeline barriers (`DSB` -> `ICIALLU` + `BPIALL` -> `DSB` -> `ISB`),
     and jumps to usbplug's Thumb-2 `main()` (`0x0300aa45`).
  3. Patches usbplug's idle poll at 0x03006ea4 (`bl 0x0300a4ac`) to Thumb-2
     `blx 0x03500000` (`_poc_start`).
  4. Packs a valid Rockchip `LDR ` loader (`dist/rv1103_hello_lafvin_loader.bin`)
     in pure Python (computing Rockchip's 0x04C10DB7 CRC_32), working identically
     on Apple Silicon macOS, Intel macOS, Windows, and Linux with zero x86 binaries.
"""

from __future__ import annotations
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DDR_BIN      = ROOT / "tools" / "rkbin" / "bin" / "rv11" / "rv1106_ddr_924MHz_v1.15.bin"
USBPLUG_ORIG = ROOT / "tools" / "rkbin" / "bin" / "rv11" / "rv1106_usbplug_v1.09.bin"
SPL_BIN      = ROOT / "tools" / "rkbin" / "bin" / "rv11" / "rv1106_spl_v1.02.bin"
PAYLOAD_BIN  = ROOT / "poc" / "build" / "hello_lafvin.bin"
OUT_CODE472  = ROOT / "poc" / "build" / "rv1103_hello_usbplug.bin"
OUT_LDR      = ROOT / "dist" / "rv1103_hello_lafvin_loader.bin"

STAGING_OFF          = 0x00010000
RELOC_HDR_BYTES      = 0x48  # 18 ARM instructions = 72 bytes -> payload at 0x00010048
TARGET_RAM_ADDR      = 0x03500000
TARGET_USB_HOOK_ADDR = 0x03500004
USBPLUG_TAIL_OFF     = 0x0294
USBPLUG_MAIN_THUMB   = 0x0300AA45
USBPLUG_HOOK_RAM     = 0x03006EA4
USBPLUG_HOOK_OFF     = 0x02E4 + (USBPLUG_HOOK_RAM - 0x03001000)      # 0x6188
USBPLUG_CBW_HOOK_RAM = 0x03006618
USBPLUG_CBW_HOOK_OFF = 0x02E4 + (USBPLUG_CBW_HOOK_RAM - 0x03001000)  # 0x58FC
QSAK_MAGIC           = 0x4B415351

# Rockchip custom CRC-32 lookup table (poly 0x04C10DB7, init 0, from rkdeveloptool crc.cpp)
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
    0xACA3D697, 0xA862DB20, 0xA521CDF9, 0xA1E0C04E, 0xBFA7E04B, 0xBB66EDFC, 0xB625FB25, 0xB2E4F692,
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


def encode_arm_branch(src_addr: int, dst_addr: int) -> int:
    """Encode unconditional ARM32 `b <dst_addr>` from `src_addr`."""
    rel = dst_addr - (src_addr + 8)
    if rel % 4 != 0 or not (-0x02000000 <= rel < 0x02000000):
        raise ValueError(f"ARM branch out of range: 0x{src_addr:x} -> 0x{dst_addr:x}")
    imm24 = (rel >> 2) & 0x00FFFFFF
    return 0xEA000000 | imm24


def encode_thumb2_blx_to_arm(src_addr: int, dst_arm_addr: int) -> bytes:
    """Encode 32-bit Thumb-2 `BLX <label>` (T2 encoding, calls 4-byte aligned ARM target)."""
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
    Build 72-byte (18-instruction) ARM32 stage-0 relocator placed at 0x00010000.
    Invoked from usbplug 0x0294 AFTER CPSR mask, QSAK check, MMU/cache disable,
    .data/.bss setup, and stack init.
    """
    if payload_len_aligned <= 0 or (payload_len_aligned % 4) != 0:
        raise ValueError(f"Invalid aligned payload length: {payload_len_aligned}")

    def mov32(reg: int, val: int) -> list[int]:
        lo = val & 0xFFFF
        hi = (val >> 16) & 0xFFFF
        movw = 0xE3000000 | ((lo >> 12) << 16) | (reg << 12) | (lo & 0xFFF)
        movt = 0xE3400000 | ((hi >> 12) << 16) | (reg << 12) | (hi & 0xFFF)
        return [movw, movt]

    src_start = STAGING_OFF + RELOC_HDR_BYTES
    dst_start = TARGET_RAM_ADDR
    dst_end   = TARGET_RAM_ADDR + payload_len_aligned

    insns: list[int] = []
    insns += mov32(0, src_start)            # 0, 1: r0 = 0x00010048
    insns += mov32(1, dst_start)            # 2, 3: r1 = 0x03500000
    insns += mov32(2, dst_end)              # 4, 5: r2 = 0x03500000 + len
    insns.append(0xE4903004)                # 6: ldr r3, [r0], #4
    insns.append(0xE4813004)                # 7: str r3, [r1], #4
    insns.append(0xE1510002)                # 8: cmp r1, r2
    insns.append(0x3AFFFFFB)                # 9: blo loop (unsigned <)
    insns.append(0xE3A04000)                # 10: mov r4, #0
    insns.append(0xF57FF04F)                # 11: dsb sy
    insns.append(0xEE074F15)                # 12: mcr p15, 0, r4, c7, c5, 0 (ICIALLU)
    insns.append(0xEE074FD5)                # 13: mcr p15, 0, r4, c7, c5, 6 (BPIALL)
    insns.append(0xF57FF04F)                # 14: dsb sy
    insns.append(0xF57FF06F)                # 15: isb sy
    insns += mov32(12, USBPLUG_MAIN_THUMB)  # 16, 17: r12 = 0x0300aa45 -> need 19th word for bx!
    # Keep exact 18 words by loading 0x0300aa45 from [0x02e0] in 1 instruction (`ldr pc, [r4, #0x2e0]`!):
    insns = insns[:16]
    insns.append(0xE594C2E0)                # 16: ldr r12, [r4, #0x2e0] (r4==0 -> [0x000002e0] == 0x0300aa45!)
    insns.append(0xE12FFF1C)                # 17: bx r12 (interworking branch to Thumb main!)

    stub = struct.pack("<18I", *insns)
    assert len(stub) == RELOC_HDR_BYTES
    return stub


def make_code472(usbplug_bytes: bytes, payload_bytes: bytes) -> bytes:
    if len(usbplug_bytes) != 52740:
        raise ValueError(f"Unexpected usbplug size: {len(usbplug_bytes)}")
    if len(payload_bytes) == 0:
        raise ValueError("Payload cannot be empty")

    orig_entry = struct.unpack_from("<I", usbplug_bytes, 0x00)[0]
    if orig_entry != 0xEA000081:
        raise ValueError(f"Unexpected usbplug +0x00 word: 0x{orig_entry:08x}")

    orig_tail = struct.unpack_from("<I", usbplug_bytes, USBPLUG_TAIL_OFF)[0]
    if orig_tail != 0xE59FF044:
        raise ValueError(f"Unexpected usbplug +0x0294 word: 0x{orig_tail:08x}")

    orig_main = struct.unpack_from("<I", usbplug_bytes, 0x02E0)[0]
    if orig_main != USBPLUG_MAIN_THUMB:
        raise ValueError(f"Unexpected usbplug +0x02e0 main ptr: 0x{orig_main:08x}")

    orig_qsak = struct.unpack_from("<I", usbplug_bytes, 0xCE00)[0]
    if orig_qsak != QSAK_MAGIC:
        raise ValueError(f"Missing QSAK sentinel at 0xce00: 0x{orig_qsak:08x}")

    orig_hook = usbplug_bytes[USBPLUG_HOOK_OFF : USBPLUG_HOOK_OFF + 4]
    if orig_hook != bytes([0x03, 0xF0, 0x02, 0xFB]):
        raise ValueError(f"Unexpected bytes at hook 0x{USBPLUG_HOOK_OFF:x}: {orig_hook.hex()}")

    orig_cbw_hook = usbplug_bytes[USBPLUG_CBW_HOOK_OFF : USBPLUG_CBW_HOOK_OFF + 4]
    if orig_cbw_hook != bytes([0x00, 0x21, 0x01, 0x20]):
        raise ValueError(f"Unexpected bytes at CBW hook 0x{USBPLUG_CBW_HOOK_OFF:x}: {orig_cbw_hook.hex()}")

    if len(payload_bytes) % 4 != 0:
        payload_bytes += b"\x00" * (4 - (len(payload_bytes) % 4))

    if len(payload_bytes) > 96 * 1024:
        raise ValueError(f"Payload too large ({len(payload_bytes)} bytes > 96KB)")

    stub_bytes = build_relocator_stub(len(payload_bytes))

    buf = bytearray(usbplug_bytes)
    # 1. Leave +0x00 (`b 0x020c`) untouched! Patch post-QSAK tail jump at 0x0294 -> 0x00010000
    struct.pack_into("<I", buf, USBPLUG_TAIL_OFF, encode_arm_branch(USBPLUG_TAIL_OFF, STAGING_OFF))

    # 2. Patch usbplug idle poll 0x03006ea4 -> Thumb-2 BLX 0x03500000 (_poc_start)
    buf[USBPLUG_HOOK_OFF : USBPLUG_HOOK_OFF + 4] = encode_thumb2_blx_to_arm(USBPLUG_HOOK_RAM, TARGET_RAM_ADDR)

    # 3. Patch usbplug unknown-CBW fallback 0x03006618 -> Thumb-2 BLX 0x03500004 (_poc_usb_hook)
    buf[USBPLUG_CBW_HOOK_OFF : USBPLUG_CBW_HOOK_OFF + 4] = encode_thumb2_blx_to_arm(
        USBPLUG_CBW_HOOK_RAM, TARGET_USB_HOOK_ADDR
    )

    # 4. Pad to STAGING_OFF (0x10000), append relocator + payload + trailing QSAK sentinel
    buf.extend(b"\x00" * (STAGING_OFF - len(buf)))
    buf.extend(stub_bytes)
    buf.extend(payload_bytes)

    new_qsak_off = len(buf)
    buf.extend(struct.pack("<I", QSAK_MAGIC))

    # 4. Point usbplug's 0x0210 QSAK check at the final end-of-image sentinel
    struct.pack_into("<I", buf, 0x02C0, new_qsak_off)
    return bytes(buf)


def build_ldr_container(ddr_bytes: bytes, code472_bytes: bytes, spl_bytes: bytes | None = None) -> bytes:
    """
    Pure-Python Rockchip 'LDR ' container builder (compatible with upgrade_tool,
    rkdeveloptool, and boot_poc.py on Windows/macOS/Linux without x86 boot_merger).
    """
    if len(ddr_bytes) == 0 or len(code472_bytes) == 0:
        raise ValueError("DDR and CODE472 blobs must be non-empty")

    def align_2048(b: bytes) -> bytes:
        rem = len(b) % 2048
        return b if rem == 0 else b + (b"\x00" * (2048 - rem))

    ddr_padded = align_2048(ddr_bytes)
    plug_padded = align_2048(code472_bytes)

    entries_spec: list[tuple[int, str, bytes, int]] = [
        (1, "rv1106_ddr_924MHz_v1", ddr_padded, 1),
        (2, "rv1103_hello_usbplug", plug_padded, 0),
    ]
    if spl_bytes:
        entries_spec.append((4, "FlashData", ddr_padded, 0))
        entries_spec.append((4, "FlashBoot", align_2048(spl_bytes), 0))

    hdr_size = 102
    entry_size = 57
    count_471 = sum(1 for t, _, _, _ in entries_spec if t == 1)
    count_472 = sum(1 for t, _, _, _ in entries_spec if t == 2)
    count_ldr = sum(1 for t, _, _, _ in entries_spec if t == 4)

    off_471 = hdr_size
    off_472 = off_471 + count_471 * entry_size
    off_ldr = off_472 + count_472 * entry_size
    data_cursor = off_ldr + count_ldr * entry_size

    now = datetime.now(timezone.utc)
    rk_time = struct.pack("<HBBBBB", now.year, now.month, now.day, now.hour, now.minute, now.second)
    chip_tag = struct.unpack("<I", b"6011")[0]  # RV1106 / RV1103 tag in STRUCT_RKBOOT_HEAD

    head = struct.pack(
        "<IHII7sIBIBBIBBIBBB57s",
        0x2052444C,       # uiTag = 'LDR '
        hdr_size,         # usSize = 102
        0x00000101,       # dwVersion = 1.1
        0x00010000,       # dwMergeVersion
        rk_time,          # stReleaseTime (7 bytes)
        chip_tag,         # emSupportChip = '6011'
        count_471, off_471, entry_size,
        count_472, off_472, entry_size,
        count_ldr, off_ldr, entry_size,
        0,                # ucSignFlag = 0
        1,                # ucRc4Flag = 1 (RC4_OFF = true -> plaintext)
        b"\x00" * 57,
    )
    assert len(head) == hdr_size

    entry_table = bytearray()
    data_blobs = bytearray()
    for etype, name, blob, delay in entries_spec:
        name_u16 = name[:19].encode("utf-16le").ljust(40, b"\x00")
        entry = struct.pack(
            "<BI40sIII",
            entry_size,
            etype,
            name_u16,
            data_cursor + len(data_blobs),
            len(blob),
            delay,
        )
        assert len(entry) == entry_size
        entry_table.extend(entry)
        data_blobs.extend(blob)

    body = bytes(head) + bytes(entry_table) + bytes(data_blobs)
    crc = rk_crc32(body)
    return body + struct.pack("<I", crc)


def recover_blobs_from_existing_ldr(ldr_path: Path) -> tuple[bytes, bytes, bytes | None]:
    """Self-contained recovery of clean DDR, pristine usbplug v1.09, and SPL from dist/*.bin when rkbin is absent."""
    import boot_poc

    entries = boot_poc.parse_ldr_entries(ldr_path.read_bytes())
    ddr = next(e["blob"] for e in entries if e["type"] == 1 and e["name"] != "UsbHead")
    patched_c472 = next(e["blob"] for e in entries if e["type"] == 2)
    spl_list = [e["blob"] for e in entries if e["type"] == 4 and e["name"] == "FlashBoot"]
    spl = spl_list[0] if spl_list else None

    plug = bytearray(patched_c472[:52740])
    struct.pack_into("<I", plug, USBPLUG_TAIL_OFF, 0xE59FF044)
    struct.pack_into("<I", plug, 0x02C0, 0x0000CE00)
    plug[USBPLUG_HOOK_OFF : USBPLUG_HOOK_OFF + 4] = bytes([0x03, 0xF0, 0x02, 0xFB])
    plug[USBPLUG_CBW_HOOK_OFF : USBPLUG_CBW_HOOK_OFF + 4] = bytes([0x00, 0x21, 0x01, 0x20])
    struct.pack_into("<I", plug, 0xCE00, QSAK_MAGIC)
    return ddr, bytes(plug), spl


def main() -> int:
    if not PAYLOAD_BIN.exists():
        print(f"ERROR: Missing {PAYLOAD_BIN}", file=sys.stderr)
        return 1

    if USBPLUG_ORIG.exists() and DDR_BIN.exists():
        ddr_bytes = DDR_BIN.read_bytes()
        usbplug_bytes = USBPLUG_ORIG.read_bytes()
        spl_bytes = SPL_BIN.read_bytes() if SPL_BIN.exists() else None
    elif OUT_LDR.exists():
        ddr_bytes, usbplug_bytes, spl_bytes = recover_blobs_from_existing_ldr(OUT_LDR)
    else:
        print(f"ERROR: Missing {USBPLUG_ORIG} and no existing {OUT_LDR} to recover blobs from", file=sys.stderr)
        return 1

    code472 = make_code472(usbplug_bytes, PAYLOAD_BIN.read_bytes())
    OUT_CODE472.parent.mkdir(parents=True, exist_ok=True)
    OUT_CODE472.write_bytes(code472)
    print(f"Built patched CODE472: {OUT_CODE472} ({len(code472)} bytes)")

    ldr = build_ldr_container(ddr_bytes, code472, spl_bytes)
    OUT_LDR.parent.mkdir(parents=True, exist_ok=True)
    OUT_LDR.write_bytes(ldr)
    print(f"Built Rockchip LDR container: {OUT_LDR} ({len(ldr)} bytes, CRC32=0x{struct.unpack_from('<I', ldr, len(ldr)-4)[0]:08x})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
