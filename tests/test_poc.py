#!/usr/bin/env python3
"""
Automated verification & adversarial regression suite for the
Luckfox Pico (RV1103) x LAFVIN Pico Dev Kit RAM-Boot PoC.
"""

from __future__ import annotations
import re
import struct
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import patch_usbplug  # noqa: E402
import boot_poc       # noqa: E402


class TestArmAndThumbEncoders(unittest.TestCase):
    def test_arm_branch_forward_and_backward(self) -> None:
        # 0x00000000 -> 0x00010000: rel = 0xfff8 -> imm24 = 0x3ffe -> 0xea003ffe
        self.assertEqual(patch_usbplug.encode_arm_branch(0x00000000, 0x00010000), 0xEA003FFE)
        # 0x00000000 -> 0x0000020c: original usbplug entry word 0xea000081
        self.assertEqual(patch_usbplug.encode_arm_branch(0x00000000, 0x0000020C), 0xEA000081)
        # Backward branch 0x0001002c -> 0x0000020c
        self.assertEqual(patch_usbplug.encode_arm_branch(0x0001002C, 0x0000020C), 0xEAFFC076)

    def test_arm_branch_rejects_misaligned_and_out_of_range(self) -> None:
        with self.assertRaises(ValueError):
            patch_usbplug.encode_arm_branch(0x0, 0x10002)
        with self.assertRaises(ValueError):
            patch_usbplug.encode_arm_branch(0x0, 0x04000000)

    def test_thumb2_blx_encoding_matches_objdump_verified_bytes(self) -> None:
        # Verified via arm-none-eabi-objdump: 0x03006ea4 -> blx 0x03500000 == f0f9 e0ac
        encoded = patch_usbplug.encode_thumb2_blx_to_arm(0x03006EA4, 0x03500000)
        hw1, hw2 = struct.unpack("<HH", encoded)
        self.assertEqual(hw1, 0xF0F9)
        self.assertEqual(hw2, 0xE0AC)

    def test_thumb2_blx_rejects_odd_or_distant_targets(self) -> None:
        with self.assertRaises(ValueError):
            patch_usbplug.encode_thumb2_blx_to_arm(0x03006EA4, 0x03500001)
        with self.assertRaises(ValueError):
            patch_usbplug.encode_thumb2_blx_to_arm(0x03006EA4, 0x00010000)


class TestCode472PatcherAndMemorySafety(unittest.TestCase):
    def _synthetic_usbplug(self) -> bytes:
        b = bytearray(52740)
        struct.pack_into("<I", b, 0x00, 0xEA000081)
        struct.pack_into("<I", b, 0x208, patch_usbplug.QSAK_MAGIC)
        struct.pack_into("<I", b, 0x2C0, 0x0000CE00)
        struct.pack_into("<I", b, 0x2D4, 0x03001000)
        struct.pack_into("<I", b, 0x2D8, 0x0300DB1C)
        struct.pack_into("<I", b, 0x2DC, 0x03492F84)
        b[patch_usbplug.USBPLUG_HOOK_OFF : patch_usbplug.USBPLUG_HOOK_OFF + 4] = bytes([0x03, 0xF0, 0x02, 0xFB])
        struct.pack_into("<I", b, 0xCE00, patch_usbplug.QSAK_MAGIC)
        return bytes(b)

    def test_make_code472_updates_qsak_and_preserves_non_overlapping_regions(self) -> None:
        plug = self._synthetic_usbplug()
        payload = b"\x11\x22\x33\x44\x55"  # unaligned 5-byte payload
        patched = patch_usbplug.make_code472(plug, payload)

        # Trailing QSAK offset recorded at [0x02c0] must match actual QSAK sentinel at EOF-4
        qsak_off = struct.unpack_from("<I", patched, 0x02C0)[0]
        self.assertEqual(qsak_off, len(patched) - 4)
        self.assertEqual(struct.unpack_from("<I", patched, qsak_off)[0], patch_usbplug.QSAK_MAGIC)

        # Original usbplug .data/.bss layout pointers must remain untouched
        self.assertEqual(struct.unpack_from("<I", patched, 0x02D4)[0], 0x03001000)
        self.assertEqual(struct.unpack_from("<I", patched, 0x02D8)[0], 0x0300DB1C)
        self.assertEqual(struct.unpack_from("<I", patched, 0x02DC)[0], 0x03492F84)

        # Target RAM 0x03500000 must sit strictly above usbplug .bss + stack headroom (< 0x034f0000)
        self.assertGreater(patch_usbplug.TARGET_RAM_ADDR, 0x034F0000)

    def test_make_code472_rejects_corrupted_usbplug_or_oversized_payload(self) -> None:
        plug = self._synthetic_usbplug()
        with self.assertRaises(ValueError):
            patch_usbplug.make_code472(plug[:-4], b"\x00" * 16)
        with self.assertRaises(ValueError):
            patch_usbplug.make_code472(plug, b"\x00" * (100 * 1024))


class TestBuiltArtifactsAndRepoHygiene(unittest.TestCase):
    def test_dist_loader_container_valid(self) -> None:
        loader_path = ROOT / "dist" / "rv1103_hello_lafvin_loader.bin"
        self.assertTrue(loader_path.exists(), "Prebuilt dist/rv1103_hello_lafvin_loader.bin must exist for macOS takeover")
        entries = boot_poc.parse_ldr_entries(loader_path.read_bytes())
        types = [e["type"] for e in entries]
        self.assertIn(1, types)
        self.assertIn(2, types)

    def test_font8x8_covers_all_printable_ascii(self) -> None:
        font_hdr = (ROOT / "poc" / "src" / "font8x8.h").read_text(encoding="utf-8")
        rows = re.findall(r"\{0x[0-9A-Fa-f]{2}(?:,0x[0-9A-Fa-f]{2}){7}\}", font_hdr)
        self.assertEqual(len(rows), 95, "font8x8_basic must contain all 95 printable ASCII glyphs (0x20..0x7E)")

    def test_mac_script_uses_lf_line_endings(self) -> None:
        mac_sh = (ROOT / "scripts" / "run_mac.sh").read_bytes()
        self.assertNotIn(b"\r\n", mac_sh, "run_mac.sh must use LF line endings so bash on macOS never fails with $'\\r'")

    def test_no_secrets_or_api_keys_in_tracked_files(self) -> None:
        secret_patterns = [
            re.compile(r"sk-proj-[A-Za-z0-9_-]{10,}"),
            re.compile(r"AQ\.Ab8RN6[A-Za-z0-9_-]{10,}"),
            re.compile(r"gho_[A-Za-z0-9]{15,}"),
        ]
        res = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False)
        candidates = [ROOT / line.strip() for line in res.stdout.splitlines() if line.strip()]
        for p in ROOT.rglob("*"):
            if p.is_file() and ".git" not in p.parts and p.suffix in {".c", ".h", ".S", ".py", ".sh", ".ps1", ".md", ".txt"}:
                if p not in candidates:
                    candidates.append(p)
        for path in candidates:
            if not path.exists() or path.suffix in {".bin", ".exe", ".img", ".elf"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pat in secret_patterns:
                self.assertIsNone(pat.search(text), f"Forbidden secret pattern detected in {path}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
