# Luckfox Pico (RV1103) × LAFVIN Pico Development Kit — RAM-Boot Hello World PoC

Cross-platform (**macOS Apple Silicon / Intel** + **Windows 11** + **Linux**) bare-metal **ARMv7 Cortex-A7 DDR2 RAM-booted** interactive `"HELLO WORLD!"` GUI & full peripheral Proof-of-Concept for the **Luckfox Pico (Rockchip RV1103)** and **LAFVIN Pico Development Kit (LB005)**.

---

## 1. Hardware Discovery & Why This Uses Direct DDR2 RAM-Boot

Live die telemetry captured over RockUSB (`VID 0x2207 / PID 0x110C`) in [`docs/comlog.txt`](docs/comlog.txt) and [`docs/live_hello_world_comlog.txt`](docs/live_hello_world_comlog.txt):

- **SoC:** `chip_id: 5256110300,0` → **Rockchip RV1103** (`ARM Cortex-A7 @ 1.2 GHz`, `MIDR = 0x410fc075`, integrated **64 MB DDR2 @ 924 MHz**).
- **Non-Volatile Storage State:** `sfc nor id: ff ff ff`, `sfc_nand id: ff ff ff`, `mmc2: SDC_RESP_TIMEOUT` — this board has **no populated SPI NAND / SPI NOR / eMMC** and no MicroSD card inserted, so it boots directly into **Rockchip BootROM Maskrom mode (`2207:110c`)** on every power-up.
- **Zero-Flash Solution:** Instead of requiring an SD card or onboard flash, [`dist/rv1103_hello_lafvin_loader.bin`](dist/rv1103_hello_lafvin_loader.bin) initializes the RV1103's 64 MB DDR2 (`CODE471`) and uploads our compiled bare-metal ARMv7 firmware (`CODE472`, [`poc/src/hello_lafvin.c`](poc/src/hello_lafvin.c)) straight into DDR2 RAM over USB-C in **~3 seconds**, keeping RockUSB alive for hands-free hot-reloads (`--reset`).

> **IMPORTANT:** Always load `dist/rv1103_hello_lafvin_loader.bin` with **RAM-only `DownloadBoot` (`db` / `boot_poc.py`)** — never `UpgradeLoader` (`ul`).

---

## 2. CRITICAL Electrical Compatibility & 1.8V Pin 31/32 Safety Warning

Can you use the **40-pin Luckfox Pico** with the **LAFVIN Pico Development Kit (LB005)**?

- **YES for all 3.3V digital peripherals** (`3.5" ST7796U IPS TFT`, `BTN1`/`BTN2`, `WS2812 RGB LED`, `Beeper`, `LED D1`/`D2`/`D3`/`D4`), **WITH ONE CRITICAL ANALOG VOLTAGE RULE:**
- **1.8V SARADC Hazard on Pins 31 & 32 (`GP26/ADC0`, `GP27/ADC1`):**
  - On a Raspberry Pi Pico (RP2040), `ADC0`/`ADC1` tolerate `3.3V`, so the LAFVIN LB005 baseboard wires its PSP analog joystick across `0V – 3.3V` (`~1.65V` resting center).
  - On the **Luckfox Pico (RV1103)**, Pins 31 & 32 (`GPIO4_C0`/`SARADC_IN0` and `GPIO4_C1`/`SARADC_IN1`) sit in the **`1.8V`-only `VCCIO2` (`SARADC_USB_AVDD1V8`)** domain (`1.8V` absolute nominal maximum).
  - **Before deflecting the joystick toward its 3.3V end-stop:** isolate Pins 31 & 32 (e.g., leave Pins 31/32 unseated via header riser or remove the LAFVIN joystick isolation 0Ω jumpers) and interpose a **`10kΩ + 10kΩ` resistor divider** (`0–3.3V` → `0–1.65V <= 1.8V`).
  - If our firmware detects resting `SARADC > 850/1023` (`> 1.50V`, un-divided center), it automatically displays a red **`WARN:>1.5V ADC! ADD 10K DIVIDER`** alert on both the 3.5" TFT and USB-C ComLog.
  - *(Note: Do **not** plug a 22-pin `Luckfox Pico Mini` into the 40-pin LAFVIN socket — its Pin 1 is `5V VBUS` rather than `GP0`. Full pin-by-pin matrix in [`docs/LAFVIN_COMPATIBILITY.md`](docs/LAFVIN_COMPATIBILITY.md).)*

---

## 3. One-Command Quickstart (macOS & Windows)

### macOS (Apple Silicon M1/M2/M3/M4 & Intel)

Plug the Luckfox Pico into your Mac via USB-C and run:

```bash
git clone https://github.com/s0wingseason/luckfox-pico-rv1103-poc.git
cd luckfox-pico-rv1103-poc
./scripts/run_mac.sh
```

- **Zero kernel drivers required on macOS:** `./scripts/run_mac.sh` automatically uses `rkdeveloptool` if installed, or sets up an isolated `.venv` (`pyusb==1.3.1`) + Homebrew `libusb` (`/opt/homebrew/lib/libusb-1.0.dylib`) and speaks Rockchip's Maskrom `0x0471`/`0x0472` + RockUSB Bulk `ResetDevice` protocol directly from Python!
- Re-running `./scripts/run_mac.sh` while the PoC is already running automatically soft-resets the RV1103 back to Maskrom over USB-C and hot-reloads RAM hands-free.

### Windows 11 (PowerShell)

With Rockchip `DriverAssitant` installed:

```powershell
.\scripts\run_windows.ps1
```

---

## 4. Interactive On-Screen & Peripheral Features

Once RAM-booted (~3 seconds), the board drives all peripherals simultaneously:

| Peripheral | LAFVIN Pin | Luckfox RV1103 Pin | Live PoC Behavior |
| :--- | :--- | :--- | :--- |
| **3.5" 320×480 IPS TFT (`ST7796U`)** | `GP2/3/5/6/7` (Pins 4,5,7,9,10) | `GPIO1_C7/C6/C4/D2/D3` | Full RGB565 **`HELLO WORLD!`** dashboard, DDR2 bandwidth badge, live 2D joystick radar, button/LED cards, RGB swatch, uptime & press counter |
| **Beeper / Buzzer** | `GP13` (Pin 17) | `GPIO0_A4` | 3-note `C5 → E5 → G5` startup chime + tactile `880 Hz` click (`BTN1`) and `660 → 990 Hz` 2-tone chirp (`BTN2`) |
| **WS2812 RGB LED** | `GP12` (Pin 16) | `GPIO1_C3` | Cycle-calibrated 800 kHz GRB color presets (`BTN1` steps colors manually; `BTN2` toggles auto-cycle) |
| **LEDs (`D1, D2, D3, D4` + `ACT`)** | `GP16, GP17, 3V3, 5V` | `GPIO4_B1, GPIO4_B0, GPIO3_C6` | `BTN1` toggles `D1`; `BTN2` toggles `D2`; `D3`/`D4` rail LEDs active; Luckfox green `ACT` LED blinks 1 Hz heartbeat |
| **Buttons (`BTN1`, `BTN2`)** | `GP15, GP14` (Pins 20,19) | `GPIO1_D1, GPIO1_D0` | Internal pull-up + auto-polarity calibration + 2-frame debounce |
| **2-Axis PSP Joystick** | `GP26, GP27` (Pins 31,32) | `SARADC_IN0, SARADC_IN1` | Live 10-bit `SARADCv2` radar cursor + `X`/`Y` digital readout |

---

## 5. Rebuilding Firmware from Source (macOS / Linux / WSL)

Requires `arm-none-eabi-gcc` (`brew install --cask gcc-arm-embedded` on macOS, or `apt install gcc-arm-none-eabi` on Ubuntu/WSL) and the 3 RV1106 `rkbin` blobs under `tools/rkbin/bin/rv11/`:

```bash
arm-none-eabi-gcc -mcpu=cortex-a7 -marm -O2 -ffreestanding -fno-builtin -nostdlib \
  -Wall -Wextra -Werror -T poc/src/link.ld \
  poc/src/entry.S poc/src/hello_lafvin.c -lgcc -o poc/build/hello_lafvin.elf
arm-none-eabi-objcopy -O binary poc/build/hello_lafvin.elf poc/build/hello_lafvin.bin

# Pure-Python CODE472 patcher + Rockchip LDR container builder (no x86 boot_merger needed!)
python3 scripts/patch_usbplug.py

# Run full verification & regression test suite
python3 tests/test_poc.py
```

---

## 6. 1 Hz Live Screen-to-HTTP Streamer & Multi-Transport Zero-Reboot OTA

- **1 Hz Live Screen-to-HTTP Streamer (`scripts/screen_stream.py`):**
  - Every pixel drawn to the `320×480` `ST7796U` TFT mirrors into a live DDR2 RGB565 framebuffer (`0x03580000`) with tear-free DMA snapshots (`0x03600000`, RockUSB opcode `0xEE`).
  - Streams 24-bit PNG screenshots every `1.0s` over HTTP (`POST /api/screenshot`), serving a live browser dashboard (`/`), `/latest.png`, and `/telemetry.json` on port `8787`:
    ```bash
    .venv/bin/python3 scripts/screen_stream.py --host 0.0.0.0 --port 8787 --interval 1.0
    ```
- **Hard Firmware Multi-Transport OTA Hot-Swap (`scripts/ota_push.py`):**
  - Stages incoming firmware at `0x03700000`, verifies Rockchip `0x04C10DB7` CRC-32 on the Cortex-A7, and atomically hot-swaps `0x03500000` via an ARMv7 cache-coherent trampoline (`0x03780000`) in `<0.6s` without dropping USB:
    ```bash
    # USB zero-reboot hot-swap (or add --full-loader for cold Maskrom LDR push)
    .venv/bin/python3 scripts/ota_push.py --transport usb --firmware poc/build/hello_lafvin.bin

    # Wi-Fi / LAN HTTP OTA push
    .venv/bin/python3 scripts/ota_push.py --transport wifi --wifi-url http://127.0.0.1:8787/api/ota

    # Bluetooth SPP / BLE-UART stream directly into RV1103 Hardware UART2 (Pins 1 & 2 = GP0/GP1)
    .venv/bin/python3 scripts/ota_push.py --transport bluetooth --bt-port /dev/cu.HC-05
    ```
