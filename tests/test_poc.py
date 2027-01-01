#!/usr/bin/env python3
"""
Automated verification & adversarial regression-lock suite for the
Luckfox Pico (RV1103) x LAFVIN Pico Dev Kit RAM-Boot PoC.
"""

from __future__ import annotations
import re
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import patch_usbplug  # noqa: E402
import boot_poc       # noqa: E402


def _reference_rk_crc_ccitt_bit_by_bit(data: bytes) -> int:
    """Bit-by-bit reference translation of rkdeveloptool crc.cpp::CRC_CCITT (lines 295-321)."""
    crc = 0xFFFF
    for ch in data:
        for mask in (0x80, 0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x01):
            if crc & 0x8000:
                crc = ((crc << 1) & 0xFFFF) ^ 0x1021
            else:
                crc = (crc << 1) & 0xFFFF
            if ch & mask:
                crc ^= 0x1021
    return crc


class TestArmAndThumbEncoders(unittest.TestCase):
    def test_arm_branch_forward_and_backward(self) -> None:
        self.assertEqual(patch_usbplug.encode_arm_branch(0x00000000, 0x00010000), 0xEA003FFE)
        self.assertEqual(patch_usbplug.encode_arm_branch(0x00000000, 0x0000020C), 0xEA000081)
        # Post-QSAK tail hook 0x0294 -> 0x00010000: rel = 0x10000 - 0x29c = 0xfd64 -> imm24 = 0x3f59
        self.assertEqual(patch_usbplug.encode_arm_branch(0x00000294, 0x00010000), 0xEA003F59)

    def test_arm_branch_rejects_misaligned_and_out_of_range(self) -> None:
        with self.assertRaises(ValueError):
            patch_usbplug.encode_arm_branch(0x0, 0x10002)
        with self.assertRaises(ValueError):
            patch_usbplug.encode_arm_branch(0x0, 0x04000000)

    def test_thumb2_blx_encoding_matches_objdump_verified_bytes(self) -> None:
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
        struct.pack_into("<I", b, 0x294, 0xE59FF044)
        struct.pack_into("<I", b, 0x2C0, 0x0000CE00)
        struct.pack_into("<I", b, 0x2D4, 0x03001000)
        struct.pack_into("<I", b, 0x2D8, 0x0300DB1C)
        struct.pack_into("<I", b, 0x2DC, 0x03492F84)
        struct.pack_into("<I", b, 0x2E0, 0x0300AA45)
        b[patch_usbplug.USBPLUG_HOOK_OFF : patch_usbplug.USBPLUG_HOOK_OFF + 4] = bytes([0x03, 0xF0, 0x02, 0xFB])
        b[patch_usbplug.USBPLUG_CBW_HOOK_OFF : patch_usbplug.USBPLUG_CBW_HOOK_OFF + 4] = bytes([0x00, 0x21, 0x01, 0x20])
        struct.pack_into("<I", b, 0xCE00, patch_usbplug.QSAK_MAGIC)
        return bytes(b)

    def test_post_qsak_hook_preserves_entry_and_updates_sentinel(self) -> None:
        plug = self._synthetic_usbplug()
        payload = b"\x11\x22\x33\x44\x55"
        patched = patch_usbplug.make_code472(plug, payload)

        # +0x00 entry (`b 0x020c`) MUST remain untouched so QSAK & MMU/cache disable run first (S1-04 lock)
        self.assertEqual(struct.unpack_from("<I", patched, 0x00)[0], 0xEA000081)
        # +0x0294 tail jump MUST branch to 0x00010000 stage-0 relocator
        self.assertEqual(struct.unpack_from("<I", patched, 0x0294)[0], 0xEA003F59)

        qsak_off = struct.unpack_from("<I", patched, 0x02C0)[0]
        self.assertEqual(qsak_off, len(patched) - 4)
        self.assertEqual(struct.unpack_from("<I", patched, qsak_off)[0], patch_usbplug.QSAK_MAGIC)
        self.assertGreater(patch_usbplug.TARGET_RAM_ADDR, 0x034F0000)

    def test_build_relocator_stub_works_and_rejects_invalid_lengths(self) -> None:
        stub = patch_usbplug.build_relocator_stub(64)
        self.assertEqual(len(stub), 72)
        with self.assertRaises(ValueError):
            patch_usbplug.build_relocator_stub(0)
        with self.assertRaises(ValueError):
            patch_usbplug.build_relocator_stub(63)

    def test_make_code472_rejects_empty_corrupted_or_oversized_payload(self) -> None:
        plug = self._synthetic_usbplug()
        with self.assertRaises(ValueError):
            patch_usbplug.make_code472(plug, b"")
        with self.assertRaises(ValueError):
            patch_usbplug.make_code472(plug[:-4], b"\x00" * 16)
        with self.assertRaises(ValueError):
            patch_usbplug.make_code472(plug, b"\x00" * (100 * 1024))


class TestRockchipProtocolAndLdrContainer(unittest.TestCase):
    def test_rk_crc_ccitt_matches_bit_by_bit_reference(self) -> None:
        samples = [
            b"",
            b"123456789",
            b"\x00" * 4096,
            b"\xff" * 1024,
            bytes(range(256)) * 17,
        ]
        for s in samples:
            self.assertEqual(boot_poc.rk_crc_ccitt(s), _reference_rk_crc_ccitt_bit_by_bit(s))

    def test_prepare_maskrom_transfer_chunking_and_boundaries(self) -> None:
        # 1. Exact multiple of 4096 (e.g. 24576 = 6 * 4096, like DDR CODE471!):
        #    Appending 2-byte CRC produces 6 * 4096 + 2 bytes -> 7th chunk is 2 bytes (< 4096 terminator!)
        ddr_like = b"\xAA" * 24576
        chunks = boot_poc.prepare_maskrom_transfer(ddr_like)
        self.assertEqual(len(chunks), 7)
        self.assertEqual(len(chunks[-1]), 2)
        expected_crc = struct.pack(">H", boot_poc.rk_crc_ccitt(ddr_like))
        self.assertEqual(chunks[-1], expected_crc)

        # 2. 4094-byte payload -> +2B CRC == 4096 -> must emit extra 1-byte zero pending packet!
        b4094 = b"\x55" * 4094
        c4094 = boot_poc.prepare_maskrom_transfer(b4094)
        self.assertEqual([len(c) for c in c4094], [4096, 1])
        self.assertEqual(c4094[1], b"\x00")

        # 3. 4095-byte payload -> padded to 4096 before CRC -> [4096, 2]
        b4095 = b"\x33" * 4095
        c4095 = boot_poc.prepare_maskrom_transfer(b4095)
        self.assertEqual([len(c) for c in c4095], [4096, 2])
        self.assertEqual(c4095[1], struct.pack(">H", boot_poc.rk_crc_ccitt(b4095 + b"\x00")))

    def test_ldr_builder_and_parser_crc32_tamper_detection(self) -> None:
        ldr = patch_usbplug.build_ldr_container(b"\x12" * 2500, b"\x34" * 5000, b"\x56" * 3000)
        entries = boot_poc.parse_ldr_entries(ldr)
        self.assertEqual([e["type"] for e in entries], [1, 2, 4, 4])

        # Flipping 1 bit inside CODE472 MUST be rejected by Rockchip CRC-32 validation (S2-03 lock)
        tampered = bytearray(ldr)
        tampered[len(tampered) // 2] ^= 0x01
        with self.assertRaises(ValueError):
            boot_poc.parse_ldr_entries(bytes(tampered))

    def test_pyusb_uploader_uses_windex_and_handles_loader_soft_reset(self) -> None:
        ldr = patch_usbplug.build_ldr_container(b"\x12" * 100, b"\x34" * 200)
        tmp_ldr = ROOT / "poc" / "build" / "_unit_test_ldr.bin"
        tmp_ldr.parent.mkdir(parents=True, exist_ok=True)
        tmp_ldr.write_bytes(ldr)

        try:
            ctrl_calls: list[tuple] = []
            bulk_writes: list[bytes] = []

            class FakeEp:
                def __init__(self, addr: int):
                    self.bEndpointAddress = addr

                def write(self, data: bytes, timeout: int = 0) -> int:
                    bulk_writes.append(bytes(data))
                    return len(data)

                def read(self, size: int, timeout: int = 0) -> bytes:
                    return b"USBS" + b"\x00" * 9

            class FakeIntf:
                def __init__(self, num_eps: int):
                    self.bInterfaceNumber = 0
                    self.bNumEndpoints = num_eps
                    self._eps = [FakeEp(0x01), FakeEp(0x81)] if num_eps >= 2 else []

                def __iter__(self):
                    return iter(self._eps)

            class FakeCfg:
                def __init__(self, num_eps: int):
                    self._intf = FakeIntf(num_eps)

                def __getitem__(self, key):
                    return self._intf

            class FakeDev:
                def __init__(
                    self,
                    pid: int,
                    num_eps: int,
                    bcd: int,
                    configured: bool = True,
                    iserial: int = 0,
                    iproduct: int = 0,
                    imanufacturer: int = 0,
                    bcd_usb: int = 0x0200,
                ):
                    self.idVendor = 0x2207
                    self.idProduct = pid
                    self._cfg = FakeCfg(num_eps)
                    self.bcdDevice = bcd
                    self.bcdUSB = bcd_usb
                    self.iSerialNumber = iserial
                    self.iProduct = iproduct
                    self.iManufacturer = imanufacturer
                    self._configured = configured
                    self.bus = 1
                    self.address = 5

                def __getitem__(self, idx: int):
                    if idx != 0:
                        raise IndexError(idx)
                    return self._cfg

                def set_configuration(self):
                    self._configured = True

                def get_active_configuration(self):
                    if not self._configured:
                        raise RuntimeError("USBError: Device is unconfigured (bConfigurationValue == 0)")
                    return self._cfg

                def ctrl_transfer(self, bmReq, bReq, wVal, wIdx, data, timeout=0):
                    ctrl_calls.append((bmReq, bReq, wVal, wIdx, bytes(data)))
                    return len(data)

            # Live Apple Silicon macOS regression lock:
            # BOTH RV1103 BootROM Maskrom (0x110C) and rv1106_usbplug_v1.09 (0x110C) expose 2 bulk endpoints
            # and bcdUSB=0x0200, bcdDevice=0x0100; Maskrom has string indices 0 while Loader has iSerialNumber=3.
            self.assertFalse(
                boot_poc._is_rockusb_loader_mode(FakeDev(0x110C, 2, 0x0100, iserial=0, iproduct=0, imanufacturer=0))
            )
            self.assertTrue(
                boot_poc._is_rockusb_loader_mode(FakeDev(0x110C, 2, 0x0100, iserial=3, iproduct=2, imanufacturer=1))
            )

            # Sequence of realistic macOS USB enumerations:
            #   1) Initially running usbplug as 0x2207:0x110C (2 bulk endpoints, bcd=0x0100, iSerialNumber=3)
            #   2) Re-enumerated in Maskrom as 0x2207:0x110C (2 bulk endpoints, bcd=0x0100, iSerialNumber=0)
            #   3) Post-boot re-enumerated as 0x2207:0x110C (2 bulk endpoints, bcd=0x0100, iSerialNumber=3)
            find_seq = [
                FakeDev(0x110C, 2, 0x0100, configured=False, iserial=3, iproduct=2, imanufacturer=1),
                FakeDev(0x110C, 2, 0x0100, configured=False, iserial=0, iproduct=0, imanufacturer=0),
                FakeDev(0x110C, 2, 0x0100, configured=False, iserial=3, iproduct=2, imanufacturer=1),
            ]

            def fake_find(**kw):
                cand = find_seq.pop(0)
                matcher = kw.get("custom_match")
                if matcher is not None and not matcher(cand):
                    return None
                return cand

            fake_usb_core = mock.MagicMock()
            fake_usb_core.find.side_effect = fake_find

            fake_usb_util = mock.MagicMock()
            fake_usb_util.ENDPOINT_OUT = 0x00
            fake_usb_util.ENDPOINT_IN = 0x80
            fake_usb_util.endpoint_direction.side_effect = lambda a: a & 0x80
            fake_usb_util.find_descriptor.side_effect = (
                lambda intf, custom_match: next((e for e in intf if custom_match(e)), None)
            )

            fake_usb_pkg = mock.MagicMock()
            fake_usb_pkg.core = fake_usb_core
            fake_usb_pkg.util = fake_usb_util

            with mock.patch.dict(sys.modules, {"usb": fake_usb_pkg, "usb.core": fake_usb_core, "usb.util": fake_usb_util}), \
                 mock.patch.object(boot_poc, "_find_pyusb_backend", return_value=object()), \
                 mock.patch.object(boot_poc.time, "sleep"):
                rc = boot_poc.boot_via_pyusb_maskrom(tmp_ldr, do_reset=True)

            self.assertEqual(rc, 0)
            # Must have sent 31-byte USBC ResetDevice (opcode 0xFF at byte 15)
            self.assertEqual(len(bulk_writes), 1)
            self.assertEqual(bulk_writes[0][:4], b"USBC")
            self.assertEqual(bulk_writes[0][15], 0xFF)

            # Every EP0 transfer MUST use bmReq=0x40, bReq=0x0C, wValue=0, wIndex in (0x0471, 0x0472) (B1 lock!)
            self.assertGreaterEqual(len(ctrl_calls), 2)
            for bmReq, bReq, wVal, wIdx, _payload in ctrl_calls:
                self.assertEqual(bmReq, 0x40)
                self.assertEqual(bReq, 0x0C)
                self.assertEqual(wVal, 0)
                self.assertIn(wIdx, (0x0471, 0x0472))
        finally:
            tmp_ldr.unlink(missing_ok=True)


class TestBuiltArtifactsAndRepoHygiene(unittest.TestCase):
    def test_dist_loader_container_valid(self) -> None:
        loader_path = ROOT / "dist" / "rv1103_hello_lafvin_loader.bin"
        self.assertTrue(loader_path.exists())
        entries = boot_poc.parse_ldr_entries(loader_path.read_bytes())
        types = [e["type"] for e in entries]
        self.assertIn(1, types)
        self.assertIn(2, types)

    def test_font8x8_covers_all_printable_ascii(self) -> None:
        font_hdr = (ROOT / "poc" / "src" / "font8x8.h").read_text(encoding="utf-8")
        rows = re.findall(r"\{0x[0-9A-Fa-f]{2}(?:,0x[0-9A-Fa-f]{2}){7}\}", font_hdr)
        self.assertEqual(len(rows), 95)

    def test_mac_script_uses_lf_and_no_break_system_packages(self) -> None:
        mac_bytes = (ROOT / "scripts" / "run_mac.sh").read_bytes()
        self.assertNotIn(b"\r\n", mac_bytes)
        self.assertNotIn(b"--break-system-packages", mac_bytes)

    def test_windows_script_propagates_nonzero_exit_and_verifies_sha256(self) -> None:
        ps1_text = (ROOT / "scripts" / "run_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("Get-FileHash", ps1_text)
        self.assertIn("exit $LASTEXITCODE", ps1_text)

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


class TestLiveScreenshotHttpAndMultiTransportOta(unittest.TestCase):
    def test_rgb565_to_png_and_http_screenshot_plus_wifi_ota_server(self) -> None:
        import shutil
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        import screen_stream
        import ota_push

        tmp_dir = ROOT / "poc" / "build" / "_unit_test_screen"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        store = screen_stream.LiveScreenStore(tmp_dir)

        ota_received: list[tuple[bytes, str]] = []

        def fake_ota_cb(fw: bytes, trans: str) -> dict:
            crc = ota_push.validate_raw_firmware(fw)
            ota_received.append((fw, trans))
            return {"ok": True, "transport": trans, "crc32": f"0x{crc:08x}", "ota_generation": 1}

        srv = ThreadingHTTPServer(("127.0.0.1", 0), screen_stream.make_http_handler(store, ota_callback=fake_ota_cb))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Build synthetic 512B RVFB header + 320x480 RGB565 frame, parse, encode PNG, POST over HTTP
            hdr = struct.pack(
                "<4sHHHHIIIHHHHIII8BII",
                b"RVFB", 1, 512, 320, 480, 320 * 480 * 2,
                42, 12345, 510, 515, 512, 512,
                3, 2, 19,
                1, 0, 1, 1, 2, 1, 0, 2,
                7, 1,
            ).ljust(512, b"\x00")
            meta = screen_stream.parse_fb_header(hdr)
            self.assertEqual(meta["ota_transport"], "WIFI")
            self.assertEqual(meta["ota_generation"], 1)
            self.assertEqual(meta["total_presses"], 5)

            rgb565 = struct.pack("<H", 0x07E0) * (320 * 480)
            png = screen_stream.rgb565_to_png_bytes(rgb565, 320, 480)
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")

            resp = screen_stream.post_screenshot_http(f"http://127.0.0.1:{port}/api/screenshot", png, meta)
            self.assertTrue(resp["ok"])
            self.assertEqual(resp["http_posts_received"], 1)
            self.assertTrue((tmp_dir / "latest.png").is_file())

            fetched_png = urllib.request.urlopen(f"http://127.0.0.1:{port}/latest.png", timeout=3).read()
            self.assertEqual(fetched_png, png)

            # 2. Test Wi-Fi HTTP OTA firmware push (`POST /api/ota`)
            fake_fw = struct.pack("<I", 0xEA000005) + bytes(range(252))
            ota_resp = ota_push.push_ota_via_wifi_http(fake_fw, f"http://127.0.0.1:{port}/api/ota")
            self.assertTrue(ota_resp["ok"])
            self.assertEqual(len(ota_received), 1)
            self.assertEqual(ota_received[0], (fake_fw, "wifi"))
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_ota_chunk_cbw_survives_usbplug_inplace_byteswap_and_rvot_uart_frame(self) -> None:
        import ota_push

        sample14 = bytes(range(0xA0, 0xAE))  # 14 distinct bytes
        cbw_cb = ota_push.pack_ota_chunk_cbw_cb(sample14)
        cbw = bytearray(struct.pack("<IIIBBB16s", 0x43425355, 1, 512, 0x80, 0, 16, cbw_cb))

        # Simulate usbplug 0x0300689e..0x030068b6 in-place byte-swap of CBW[17..20] and CBW[22..23]
        cbw[17:21] = cbw[17:21][::-1]
        cbw[22:24] = cbw[22:24][::-1]

        # Simulate C `handle_ota_cbw` un-swap logic
        recovered = bytes([
            cbw[20], cbw[19], cbw[18], cbw[17],
            cbw[21],
            cbw[23], cbw[22],
            *cbw[24:31],
        ])
        self.assertEqual(recovered, sample14)

        # Verify Bluetooth/Wi-Fi Hardware UART2 RVOT frame structure & rejection of non-ARM binaries
        valid_fw = struct.pack("<I", 0xEA000002) + b"\x99" * 60
        rvot = ota_push.build_rvot_uart_frame(valid_fw, transport_id=ota_push.OTA_TRANS_BLUETOOTH)
        self.assertEqual(rvot[:4], b"RVOT")
        magic, plen, pcrc, ptrans = struct.unpack_from("<4sIIB", rvot, 0)
        self.assertEqual(plen, len(valid_fw))
        self.assertEqual(pcrc, boot_poc.rk_crc32(valid_fw))
        self.assertEqual(ptrans, ota_push.OTA_TRANS_BLUETOOTH)
        self.assertEqual(rvot[16:], valid_fw)

        with self.assertRaises(ValueError):
            ota_push.validate_raw_firmware(b"\x00\x00\x00\x00" * 16)


if __name__ == "__main__":
    unittest.main(verbosity=2)
