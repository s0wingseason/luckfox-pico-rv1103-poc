# Engineering Decision & Audit Log (§11)

Append-only engineering log for `s0wingseason/luckfox-pico-rv1103-poc`.

---

## 1. Phase 0 — Triage & Tier Assignment

- **Assigned Tier:** **High-Risk** (`RULE[user_global]` §2)
- **Rationale:** Direct USB BootROM/MMIO hardware manipulation on an attached Rockchip RV1103 SBC (`VID_2207&PID_110C`), mixed `3.3V` / `1.8V` (`VCCIO2` `SARADC_IN0`/`IN1`) electrical domain exposure with the LAFVIN LB005 baseboard, cross-platform Windows + macOS USB protocol tooling, and public GitHub publication.
- **Agents Spawned (§3 Roster):**
  1. **Builder / Implementer** (Lead engineering build context)
  2. **Code Reviewer** (`Senior Embedded Code Reviewer`, independent subagent)
  3. **Adversarial QA / Breaker** (`Adversarial Embedded QA Breaker`, independent subagent)
  4. **Security / Safety Auditor** (`Hardware and Repo Security Auditor`, independent subagent)
  5. **Integration / Regression Sentinel** (Full `tests/test_poc.py` suite + live RV1103 silicon USB-C boot & `RCL` hardware telemetry verification)
  6. **Arbiter / Release Gatekeeper** (Final exit-gate synthesis)

---

## 2. Hardware Discovery Evidence

- **USB Enumeration:** `USB\VID_2207&PID_110C&REV_0100` (`Maskrom` mode).
- **Silicon Die Readback (`docs/comlog.txt`):**
  - `chip_id: 5256110300,0` (`Rockchip RV1103`, ARM Cortex-A7 `MIDR = 0x410fc075`, 64 MB integrated DDR2 @ 924 MHz).
  - `sfc nor id: ff ff ff`, `sfc_nand id: ff ff ff`, `mmc2: SDC_RESP_TIMEOUT` — no populated onboard flash and no MicroSD card present.
- **Architectural Decision:** Implement a **zero-flash DDR2 RAM-booted** bare-metal ARMv7 Cortex-A7 interactive GUI + peripheral firmware (`CODE471` DDR init + patched `CODE472` `usbplug` + relocated ARMv7 payload at `0x03500000`) that boots over USB-C in ~3 seconds on both Windows and macOS while keeping RockUSB active for hands-free `--reset` hot-reloads.

---

## 3. Round-by-Round Defect Trend (§4 Convergence)

| Round | New `S1` | New `S2` | Open `S1`/`S2` After Fix | Summary of Findings & Fixes |
| :--- | :---: | :---: | :---: | :--- |
| **Round 1** (Initial live boot `3a59aac`) | 5 | 8 | 0 | **Fixed all 13 `S1`/`S2` items** surfaced across Reviewer, Breaker, and Security Auditor:<br>• Driverless macOS `pyusb` `wValue=0, wIndex=0x0471/0x0472`, Rockchip LFSR `CRC_CCITT`, 4094/4095/4096 framing, Apple Silicon `/opt/homebrew/lib/libusb-1.0.dylib` lookup, Bulk `DEVICE_RESET` (`0xFF`) + post-boot re-enumeration check.<br>• Monotonic 64-bit clock (`monotonic_us64`) eliminating `usbplug`'s 35.79 s (`35,791,395 µs`) timer wraparound.<br>• Post-`QSAK` `0x0294` stage-0 relocator with `ICIALLU` + `DSB`.<br>• Register-only inline-asm WS2812 delay calibration (`LOOPS_10US=1336..1500` on silicon) + `CPSR` IRQ/FIQ masking.<br>• Genuine Sitronix ST7796U 320×480 IPS init table (`NL=0x3B` 480 lines, `0xF0` unlock/lock).<br>• Bounds-checked `u32_to_dec`, smooth deadzone-subtracted `map_joy_axis`, centered Hero banner & `PRESSES` coordinate fixes.<br>• Hard `GPIO4_C0`/`C1` (`1.8V` SARADC) output block + red TFT/ComLog `>1.50V` divider alert, `GPIO3_A6`/`A7` SDMMC contention removal, pinned SHA-256 `upgrade_tool.exe` download + `$LASTEXITCODE` propagation, pure-Python `LDR ` builder + Rockchip `0x04C10DB7` `CRC_32` verification. |
| **Round 2** (Re-audit `9486954` / `2191ce9`) | 1 | 2 | 0 | Code Reviewer: **APPROVED (`0 × S1, 0 × S2, 0 × S3`)**.<br>Security & Hardware Safety Auditor: **CLEARED (`0 × S1, 0 × S2`)**.<br>Adversarial Breaker found `R2-S1-01` (`usbplug` `.rodata` USB PID `0x320C` vs `0x110C`), `R2-S2-01` (unconfigured macOS vendor-class `bConfigurationValue == 0` with `bcdDevice == 0x0100`), and `R2-S2-02` (`IOC_GPIO1D_PULL = +0x01CCU`). All 3 resolved (`RV1103_PIDS = (0x110C, 0x320C)`, `dev[0]` static descriptor check + `set_configuration()`/`claim_interface()`, `0x01CCU` pull offset, 72-byte full ARMv7-A `DSB->ICIALLU+BPIALL->DSB->ISB` relocator, and `995` joystick upper clamp) with unconfigured-device regression lock in `tests/test_poc.py`. |
| **Round 3** (Final verification) | **0** | **0** | **0** | Final full-suite + live RV1103 silicon verification + Breaker Round 3 sign-off. |

---

## 4. Exit Gates Checklist (§7)

- [x] **Build / compile / lint / type-check:** `arm-none-eabi-gcc -Wall -Wextra -Werror` clean (`0` warnings, `0` errors).
- [x] **Full relevant test suite:** `python tests/test_poc.py` — `16 / 16` passing (`0.099s`).
- [x] **Regression-lock coverage:** Dedicated unit tests cover `wIndex=0x0471/0x0472`, Rockchip `CRC_CCITT`, 4094/4095/4096 packet framing, Rockchip `LDR` `CRC_32` tamper detection, Bulk `DEVICE_RESET` (`0xFF`), post-`QSAK` `0x0294` hook, empty/oversized payload rejection, LF line endings on `run_mac.sh`, SHA-256 + exit-code propagation on `run_windows.ps1`, and repository secret scanning.
- [x] **Real runtime path exercised:** Booted repeatedly on physical Rockchip RV1103 hardware over USB-C via `scripts/run_windows.ps1 --reset`, with live die ComLog captured in [`docs/live_hello_world_comlog.txt`](live_hello_world_comlog.txt).
- [x] **Zero open `S1` / `S2` defects** and **zero TODO/FIXME/stub placeholders** in shipped path.

---

## 5. Residual Notes & Accepted Hardware Caveats

1. **Physical `1.8V` SARADC Joystick Divider (`RES-01`):** Firmware blocks digital output drive on Pins 31/32 (`GPIO4_C0`/`C1`) and alerts when resting `SARADC > 1.50V`, but cannot physically attenuate external `3.3V`. Isolate Pins 31/32 or add a `10kΩ + 10kΩ` voltage divider before deflecting the LAFVIN joystick toward its `3.3V` rail.
2. **Flashless 40-Pin `Luckfox Pico` Target (`RES-01`):** `LED D1`/`D2` drive `GPIO4_B1`/`B0` (Pins 21/22 on flashless 40-pin `Luckfox Pico`). Do not run unmodified on SPI-NAND-populated SKUs (`Pico Plus`, `Pro/Max`, `Mini B`) where `GPIO4_B0`/`B1` serve `FSPI_CS0N`/`FSPI_CLK`.
3. **Git Commit Author Attribution (`RES-03`):** Public commits use the machine's global Git author identity (`Calvin D. Roberts <calvin@falconinsagency.com>`); history was not rewritten per §10.
