# Luckfox Pico (RV1103) Bring-Up & Hello World PoC

Cross-platform (Windows + **macOS**) hardware bring-up, electrical compatibility analysis (with the **LAFVIN Pico Development Kit**), and Hello World Proof-of-Concept for the **Luckfox Pico Mini B (Rockchip RV1103)** SBC.

> **Live Status:** Repo actively updated during Windows bring-up for seamless handoff to macOS.

---

## 1. Live Hardware Telemetry (Verified via RockUSB `usbplug` Probe)

Detected over USB-C in Rockchip Maskrom mode (`VID_2207&PID_110C`, `REV_0100`):

- **SoC Die ID:** `chip_id: 5256110300,0` → **Rockchip RV1103** (ARM Cortex-A7 @ 1.2 GHz + RISC-V MCU + 0.5 TOPS NPU, 64 MB integrated DDR2)
- **ROM Version:** `0x30303256` (`V200`)
- **Physical Variant:** No MicroSD slot (`Luckfox Pico Mini B` form factor / RV1103 package)
- **Raw `usbplug` Boot Log:** Saved in [`docs/comlog.txt`](docs/comlog.txt)

---

## 2. Can You Use the Luckfox Pico with the LAFVIN Pico Development Kit?

**Short answer: NOT as a direct plug-in into the 40-pin socket — doing so risks permanent 1.8V over-voltage damage to the RV1103 SoC —, but YES for individual 3.3V digital peripherals via jumper wires + Linux drivers.**

See [`docs/LAFVIN_COMPATIBILITY.md`](docs/LAFVIN_COMPATIBILITY.md) for the full pin-by-pin & electrical breakdown:

1. **CRITICAL 1.8V ADC Hazard (`Pin 31 / Pin 32`):**
   - On a Raspberry Pi Pico (RP2040), all GPIOs and ADCs are **3.3V**. The LAFVIN Pico Development Kit (LB005 baseboard) wires its dual-axis analog PSP joystick directly to `GP26/ADC0` and `GP27/ADC1` with a **0V–3.3V** sweep.
   - On the **Luckfox Pico (RV1103)**, `SARADC_IN0` and `SARADC_IN1` sit in the **`VCCIO2` 1.8V-only analog domain (0V–1.8V absolute max)**. Feeding 3.3V into `SARADC_IN0`/`IN1` can permanently fry the RV1103 ADC block. Use a resistor voltage divider (e.g., `10kΩ + 10kΩ` to scale `3.3V -> 1.65V`) before connecting any 3.3V analog sensor/joystick.
2. **Physical Header Mismatch:**
   - The LAFVIN LB005 baseboard has a **40-pin** Raspberry Pi Pico socket, whereas the no-SD **Luckfox Pico Mini B** uses a compact **22-pad (2×9 pin + 4 end castellations)** layout.
   - If you have the **LAFVIN Pico Breadboard Starter Kit** (loose components + breadboard), you can wire components directly on the breadboard using 3.3V digital logic (and ≤1.8V divided analog inputs).
3. **Software Stack Difference:**
   - LAFVIN's `.uf2` / RP2040 MicroPython / PIO examples target bare-metal RP2040, whereas the Luckfox Pico runs **Embedded Linux (ARMv7 Cortex-A7)**. Peripherals (ST7796 SPI display, GT911 I2C touch, buttons, LEDs, PWM buzzer) are driven from Linux via C/Python/shell (`spidev`, `i2c-dev`, `sysfs`/`libgpiod`, `pwm`) configured with `luckfox-config` / Device Tree.

---

## 3. macOS Takeover Quickstart (Apple Silicon / Intel Mac)

When moving the USB-C cable from Windows to your Mac:

### Option A: Normal Linux Boot (ADB / RNDIS / SSH over USB-C)
Plug the Luckfox Pico into your Mac **without holding `BOOT`**.

```bash
# Install Android Platform Tools (ADB) on macOS if not installed
brew install --cask android-platform-tools

# Check if Luckfox ADB gadget is enumerated
adb devices -l

# Drop into root Linux shell on the Luckfox Pico
adb shell
```

If using USB Ethernet (RNDIS / CDC-ECM, default board IP `172.32.0.93`):
```bash
# Assign your Mac's USB Ethernet interface an IP in 172.32.0.0/16 (replace enX with the new interface from `ifconfig`)
sudo ifconfig enX 172.32.0.100 netmask 255.255.0.0 up
ping -c 3 172.32.0.93
ssh root@172.32.0.93   # default password: luckfox
```

### Option B: Maskrom / Flashing Mode on macOS (`rkdeveloptool` / `upgrade_tool`)
If holding `BOOT` while plugging into your Mac (`2207:110c` in `ioreg -p IOUSB -l`):

```bash
brew install rkdeveloptool
rkdeveloptool ld
```

---

## 4. Repository Layout

- `docs/LAFVIN_COMPATIBILITY.md` — Pinout & voltage safety matrix (Luckfox RV1103 vs Raspberry Pi Pico / LAFVIN kit)
- `docs/comlog.txt` — Captured RV1103 BootROM / `usbplug` hardware probe telemetry
- `poc/` — Hello World PoC (POSIX shell + C cross-compilable / standalone ARMv7 Linux PoC + automated test harness)
- `scripts/` — Windows (`.ps1`) and macOS (`.sh`) helper scripts to probe, deploy, and run the PoC
