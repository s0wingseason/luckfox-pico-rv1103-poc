#!/usr/bin/env python3
"""
1 Hz Live Screen Streamer & HTTP Screenshot Server for
Luckfox Pico (Rockchip RV1103) x LAFVIN Pico Development Kit.

Reads the tear-free 320x480 RGB565 DDR2 framebuffer + telemetry snapshot directly
from the running RV1103 over High-Speed USB-C (RockUSB custom opcode 0xEE),
encodes a truecolor 24-bit PNG in pure Python (zero Pillow dependency), and
POSTs screenshot images every 1.0 second over HTTP (`POST /api/screenshot`),
serving a live 1 Hz viewer + `/latest.png` + `/telemetry.json` on http://127.0.0.1:8765.
"""

from __future__ import annotations
import argparse
import json
import os
import struct
import sys
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import boot_poc  # noqa: E402

CMD_READ_FRAMEBUF = 0xEE
FB_HEADER_BYTES   = 512
FB_WIDTH          = 320
FB_HEIGHT         = 480
FB_PIXEL_BYTES    = FB_WIDTH * FB_HEIGHT * 2
FB_TOTAL_BYTES    = FB_HEADER_BYTES + FB_PIXEL_BYTES
FB_TOTAL_SECTORS  = FB_TOTAL_BYTES // 512  # 601 sectors
CHUNK_SECTORS     = 64                     # 32,768 bytes per Bulk IN transfer

RGB_PRESET_NAMES = (
    "EMERALD",
    "CYAN",
    "ROYAL",
    "MAGENTA",
    "GOLD",
    "CRIMSON",
    "WHITE",
)

DEFAULT_OUT_DIR = ROOT / "poc" / "build" / "live_screen"


def _build_rgb565_lut() -> tuple[bytes, ...]:
    """Precompute 65,536-entry RGB565 -> 3-byte RGB888 lookup table."""
    lut: list[bytes] = []
    for c in range(65536):
        r5 = (c >> 11) & 0x1F
        g6 = (c >> 5) & 0x3F
        b5 = c & 0x1F
        r8 = (r5 << 3) | (r5 >> 2)
        g8 = (g6 << 2) | (g6 >> 4)
        b8 = (b5 << 3) | (b5 >> 2)
        lut.append(bytes((r8, g8, b8)))
    return tuple(lut)


_RGB565_LUT: tuple[bytes, ...] = _build_rgb565_lut()


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def rgb565_to_png_bytes(rgb565_le: bytes, width: int = FB_WIDTH, height: int = FB_HEIGHT) -> bytes:
    """Encode little-endian RGB565 framebuffer into a standard 24-bit RGB PNG."""
    expected = width * height * 2
    if len(rgb565_le) != expected:
        raise ValueError(f"Expected {expected} RGB565 bytes, got {len(rgb565_le)}")

    lut = _RGB565_LUT
    row_fmt = f"<{width}H"
    stride = width * 2
    raw_rows: list[bytes] = []
    for y in range(height):
        off = y * stride
        words = struct.unpack_from(row_fmt, rgb565_le, off)
        raw_rows.append(b"\x00" + b"".join(lut[w] for w in words))

    compressed = zlib.compress(b"".join(raw_rows), level=4)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def parse_fb_header(hdr_bytes: bytes) -> dict:
    """Parse 512-byte poc_fb_header_t ('RVFB') from RV1103 DDR2 snapshot."""
    if len(hdr_bytes) < 60:
        raise ValueError(f"Header too short: {len(hdr_bytes)} bytes")

    (
        magic,
        version,
        header_bytes,
        width,
        height,
        pixel_bytes,
        frame_seq,
        uptime_ms,
        adc_x,
        adc_y,
        joy_cx,
        joy_cy,
        btn1_count,
        btn2_count,
        ddr_mbps,
        btn1_down,
        btn2_down,
        led1_on,
        led2_on,
        rgb_idx,
        rainbow_auto,
        overvolt_warn,
        ota_transport_id,
        snapshot_count,
        ota_generation,
    ) = struct.unpack_from("<4sHHHHIIIHHHHIII8BII", hdr_bytes, 0)

    if magic != b"RVFB":
        raise ValueError(f"Invalid framebuffer magic: {magic!r} (expected b'RVFB')")
    if header_bytes != FB_HEADER_BYTES or width != FB_WIDTH or height != FB_HEIGHT or pixel_bytes != FB_PIXEL_BYTES:
        raise ValueError(
            f"Unexpected framebuffer geometry: hdr={header_bytes} {width}x{height} bytes={pixel_bytes}"
        )

    trans_names = {0: "RAMBOOT", 1: "USB", 2: "WIFI", 3: "BLUETOOTH"}
    preset_name = RGB_PRESET_NAMES[rgb_idx] if rgb_idx < len(RGB_PRESET_NAMES) else f"IDX_{rgb_idx}"
    return {
        "version": version,
        "width": width,
        "height": height,
        "frame_seq": frame_seq,
        "uptime_ms": uptime_ms,
        "uptime_s": round(uptime_ms / 1000.0, 2),
        "adc_x": adc_x,
        "adc_y": adc_y,
        "joy_cx": joy_cx,
        "joy_cy": joy_cy,
        "btn1_down": bool(btn1_down),
        "btn2_down": bool(btn2_down),
        "btn1_count": btn1_count,
        "btn2_count": btn2_count,
        "total_presses": btn1_count + btn2_count,
        "led1_on": bool(led1_on),
        "led2_on": bool(led2_on),
        "rgb_idx": rgb_idx,
        "rgb_name": preset_name,
        "rainbow_auto": bool(rainbow_auto),
        "ddr_mbps": ddr_mbps,
        "overvolt_warn": bool(overvolt_warn),
        "ota_transport": trans_names.get(ota_transport_id, f"ID_{ota_transport_id}"),
        "ota_generation": ota_generation,
        "snapshot_count": snapshot_count,
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }


def read_framebuffer_via_rockusb(dev, ep_out, ep_in, tag_seed: int = 1) -> tuple[dict, bytes]:
    """Read atomic 601-sector (307,712-byte) RVFB header + RGB565 frame over RockUSB Bulk 0xEE."""
    buf = bytearray()
    sector = 0
    seq = 0
    while sector < FB_TOTAL_SECTORS:
        count = min(CHUNK_SECTORS, FB_TOTAL_SECTORS - sector)
        req_len = count * 512
        tag = (0x52560000 + ((tag_seed & 0xFF) << 8) + seq) & 0xFFFFFFFF
        cbw_cb = struct.pack(">BBIBH7x", CMD_READ_FRAMEBUF, 0x00, sector, 0x00, count)
        cbw = struct.pack("<IIIBBB16s", 0x43425355, tag, req_len, 0x80, 0x00, 0x0A, cbw_cb)

        written = ep_out.write(cbw, timeout=2000)
        if written != 31:
            raise RuntimeError(f"Short CBW write: {written} != 31")

        chunk = bytes(ep_in.read(req_len, timeout=3000))
        if len(chunk) != req_len:
            raise RuntimeError(f"Short framebuffer Bulk IN read at sector {sector}: {len(chunk)} != {req_len}")

        csw = bytes(ep_in.read(13, timeout=2000))
        if len(csw) != 13:
            raise RuntimeError(f"Short CSW read: {len(csw)} != 13")
        csw_sig, csw_tag, _residue, csw_status = struct.unpack("<IIIB", csw)
        if csw_sig != 0x53425355 or csw_tag != tag or csw_status != 0:
            raise RuntimeError(
                f"RockUSB 0xEE CSW error: sig=0x{csw_sig:08x} tag=0x{csw_tag:08x} status={csw_status}"
            )

        buf.extend(chunk)
        sector += count
        seq += 1

    telemetry = parse_fb_header(bytes(buf[:FB_HEADER_BYTES]))
    pixels = bytes(buf[FB_HEADER_BYTES:FB_TOTAL_BYTES])
    return telemetry, pixels


class LiveScreenStore:
    """Thread-safe in-memory + atomic on-disk store for incoming 1 Hz HTTP screenshots."""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.png_path = self.out_dir / "latest.png"
        self.json_path = self.out_dir / "telemetry.json"
        self._lock = threading.Lock()
        self._latest_png: bytes = b""
        self._latest_meta: dict = {}
        self._posts_received: int = 0

    def update(self, png_bytes: bytes, meta: dict) -> dict:
        if len(png_bytes) < 64 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Invalid PNG payload")
        with self._lock:
            self._posts_received += 1
            enriched = dict(meta)
            enriched["http_posts_received"] = self._posts_received
            enriched["png_bytes"] = len(png_bytes)

            tmp_png = self.out_dir / ".latest.png.tmp"
            tmp_json = self.out_dir / ".telemetry.json.tmp"
            tmp_png.write_bytes(png_bytes)
            os.replace(tmp_png, self.png_path)

            tmp_json.write_text(json.dumps(enriched, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_json, self.json_path)

            self._latest_png = png_bytes
            self._latest_meta = enriched
            return enriched

    def snapshot(self) -> tuple[bytes, dict]:
        with self._lock:
            return self._latest_png, dict(self._latest_meta)


LIVE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Luckfox Pico RV1103 × LAFVIN — 1 Hz Live Screen</title>
  <style>
    body { background: #0a1022; color: #e8eefc; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
           margin: 0; padding: 24px; display: flex; gap: 28px; align-items: flex-start; flex-wrap: wrap; }
    .card { background: #14203e; border: 1px solid #2d3a5a; border-radius: 12px; padding: 18px; }
    img { width: 320px; height: 480px; image-rendering: pixelated; border: 2px solid #00e6b4; border-radius: 6px; display: block; }
    h1 { font-size: 18px; margin: 0 0 12px 0; color: #00e6b4; }
    pre { margin: 0; font-size: 13px; line-height: 1.5; color: #dbe6ff; }
    .badge { display: inline-block; padding: 3px 8px; background: #007acc; border-radius: 4px; font-size: 12px; margin-bottom: 12px; }
  </style>
</head>
<body>
  <div class="card">
    <h1>LIVE RV1103 DDR2 FRAMEBUFFER (1 Hz HTTP)</h1>
    <img id="screen" src="/latest.png" alt="Luckfox Pico Live Screen" />
  </div>
  <div class="card" style="min-width: 340px;">
    <span class="badge" id="status">LIVE 1.0s POLLING</span>
    <pre id="meta">Waiting for first frame...</pre>
  </div>
  <script>
    async function refresh() {
      try {
        const r = await fetch('/telemetry.json?t=' + Date.now(), {cache: 'no-store'});
        if (r.ok) {
          const j = await r.json();
          document.getElementById('meta').textContent = JSON.stringify(j, null, 2);
          document.getElementById('screen').src = '/latest.png?seq=' + (j.http_posts_received || Date.now());
        }
      } catch (e) {}
    }
    refresh();
    setInterval(refresh, 1000);
  </script>
</body>
</html>
"""


def make_http_handler(store: LiveScreenStore, ota_callback=None):
    class ScreenHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return  # Keep stdout clean for structured 1 Hz telemetry logs

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            png_bytes, meta = store.snapshot()
            if path in ("/", "/index.html"):
                body = LIVE_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/latest.png":
                if not png_bytes:
                    self.send_error(404, "No screenshot received yet")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.end_headers()
                self.wfile.write(png_bytes)
            elif path in ("/telemetry.json", "/api/telemetry"):
                body = json.dumps(meta, indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404, "Not Found")

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/ota":
                if ota_callback is None:
                    self.send_error(503, "OTA gateway callback not attached")
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if length < 16 or length > 96 * 1024:
                    self.send_error(400, f"Invalid OTA payload size: {length}")
                    return
                fw_bytes = self.rfile.read(length)
                trans_hdr = self.headers.get("X-OTA-Transport", "wifi").lower()
                try:
                    result = ota_callback(fw_bytes, trans_hdr)
                except Exception as exc:
                    self.send_error(400, f"OTA failed: {exc}")
                    return
                resp = json.dumps(result).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return

            if path != "/api/screenshot":
                self.send_error(404, "Not Found")
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2 * 1024 * 1024:
                self.send_error(400, "Invalid Content-Length")
                return
            png_bytes = self.rfile.read(length)
            raw_meta = self.headers.get("X-Luckfox-Telemetry", "{}")
            try:
                meta = json.loads(raw_meta)
                enriched = store.update(png_bytes, meta)
            except Exception as exc:
                self.send_error(400, f"Invalid screenshot payload: {exc}")
                return

            resp = json.dumps({"ok": True, "http_posts_received": enriched["http_posts_received"]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    return ScreenHTTPHandler


def post_screenshot_http(post_url: str, png_bytes: bytes, telemetry: dict) -> dict:
    req = urllib.request.Request(
        post_url,
        data=png_bytes,
        method="POST",
        headers={
            "Content-Type": "image/png",
            "X-Luckfox-Telemetry": json.dumps(telemetry, separators=(",", ":")),
        },
    )
    with urllib.request.urlopen(req, timeout=3.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _open_rockusb_endpoints():
    import usb.core  # type: ignore
    import usb.util  # type: ignore

    backend = boot_poc._find_pyusb_backend()
    if backend is None:
        raise RuntimeError("libusb-1.0 backend not found")

    dev = boot_poc._find_rockchip_usb_device(usb.core, backend)
    if dev is None or not boot_poc._is_rockusb_loader_mode(dev):
        raise RuntimeError("Luckfox Pico RV1103 running firmware not detected on USB (run ./scripts/run_mac.sh first)")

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
    ep_out = usb.util.find_descriptor(
        intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
    )
    ep_in = usb.util.find_descriptor(
        intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
    )
    if ep_out is None or ep_in is None:
        raise RuntimeError("RockUSB Bulk IN/OUT endpoints missing")
    return usb.util, dev, intf, ep_out, ep_in


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main() -> int:
    ap = argparse.ArgumentParser(description="1 Hz USB-to-HTTP Screenshot Streamer for Luckfox Pico RV1103")
    ap.add_argument("--host", default="127.0.0.1", help="Local HTTP bind address (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8787, help="Local HTTP port (default: 8787)")
    ap.add_argument("--post-url", default="", help="Override HTTP POST target URL (default: http://<host>:<port>/api/screenshot)")
    ap.add_argument("--interval", type=float, default=1.0, help="Screenshot interval in seconds (default: 1.0)")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Directory for latest.png & telemetry.json")
    ap.add_argument("--once", action="store_true", help="Capture and HTTP-POST one screenshot and exit")
    ap.add_argument("--no-server", action="store_true", help="Do not start local HTTP receiver (POST to external --post-url only)")
    args = ap.parse_args()

    store = LiveScreenStore(args.out_dir.resolve())
    server = None
    actual_port = args.port
    usb_lock = threading.Lock()
    usb_ctx = None

    def handle_live_ota(fw_bytes: bytes, trans_name: str) -> dict:
        nonlocal usb_ctx
        import ota_push
        tid = ota_push.TRANSPORT_IDS.get(trans_name, ota_push.OTA_TRANS_WIFI)
        with usb_lock:
            if usb_ctx is None:
                usb_ctx = _open_rockusb_endpoints()
            _u, _d, _i, ep_out, ep_in = usb_ctx
            res = ota_push.push_ota_via_rockusb_hotswap(fw_bytes, transport_id=tid, ep_out=ep_out, ep_in=ep_in)
            time.sleep(0.15)  # Allow <50ms ARMv7 trampoline hot-swap + TFT init to settle
            return res

    if not args.no_server:
        server = ReusableThreadingHTTPServer((args.host, args.port), make_http_handler(store, ota_callback=handle_live_ota))
        actual_port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        print(
            f"[HTTP] Live 1 Hz Screenshot + Wi-Fi OTA Server listening at http://{args.host}:{actual_port}/ "
            f"(saving to {store.png_path})",
            flush=True,
        )

    post_url = args.post_url or f"http://{args.host}:{actual_port}/api/screenshot"
    shot_idx = 0

    try:
        while True:
            t_start = time.monotonic()
            try:
                with usb_lock:
                    if usb_ctx is None:
                        usb_ctx = _open_rockusb_endpoints()
                    usb_util, dev, intf, ep_out, ep_in = usb_ctx
                    shot_idx += 1
                    telemetry, rgb565 = read_framebuffer_via_rockusb(dev, ep_out, ep_in, tag_seed=shot_idx)
                png_bytes = rgb565_to_png_bytes(rgb565, telemetry["width"], telemetry["height"])
                resp = post_screenshot_http(post_url, png_bytes, telemetry)
                dt_ms = (time.monotonic() - t_start) * 1000.0
                print(
                    f"[Shot #{resp.get('http_posts_received', shot_idx):04d}] "
                    f"POST {post_url} -> 200 OK ({len(png_bytes)}B PNG in {dt_ms:.1f}ms) | "
                    f"up={telemetry['uptime_s']}s frame={telemetry['frame_seq']} "
                    f"joy=({telemetry['adc_x']},{telemetry['adc_y']}) "
                    f"btn=({int(telemetry['btn1_down'])},{int(telemetry['btn2_down'])}) "
                    f"presses={telemetry['total_presses']} rgb={telemetry['rgb_name']}",
                    flush=True,
                )
                if args.once:
                    return 0
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                if usb_ctx is not None:
                    usb_util, dev, intf, _, _ = usb_ctx
                    try:
                        usb_util.release_interface(dev, intf.bInterfaceNumber)
                    except Exception:
                        pass
                    try:
                        usb_util.dispose_resources(dev)
                    except Exception:
                        pass
                    usb_ctx = None
                print(f"[Stream] Waiting for RV1103 RockUSB framebuffer ({exc})...", file=sys.stderr, flush=True)
                if args.once:
                    return 1

            elapsed = time.monotonic() - t_start
            sleep_s = max(0.05, args.interval - elapsed)
            time.sleep(sleep_s)
    except KeyboardInterrupt:
        print("\n[Stream] Stopped.", flush=True)
        return 0
    finally:
        if usb_ctx is not None:
            usb_util, dev, intf, _, _ = usb_ctx
            try:
                usb_util.release_interface(dev, intf.bInterfaceNumber)
            except Exception:
                pass
            try:
                usb_util.dispose_resources(dev)
            except Exception:
                pass
        if server is not None:
            server.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
