# Luckfox Pico (RV1103) + LAFVIN Pico Development Kit Compatibility Guide

## Executive Verdict

| Usage Mode | Compatible? | Details |
| :--- | :--- | :--- |
| **Direct plug-in to LAFVIN LB005 40-pin socket** | **NO (Electrical + Physical Hazard)** | 1) No-SD **Luckfox Pico Mini B** has a 2×9 (18-pin + 4 end pads) header, not 40 pins.<br>2) Even on 40-pin Luckfox variants, LAFVIN LB005 feeds **0–3.3V** from the analog joystick directly into `ADC0`/`ADC1`, exceeding the RV1103's **1.8V maximum SARADC limit**. |
| **Wiring individual LAFVIN peripherals / breadboard sensors via jumper wires** | **YES (with 3.3V digital / ≤1.8V analog rules)** | SPI TFT (`ST7796U`), I2C capacitive touch (`GT911`), buttons, LEDs, buzzer, I2C sensors, and servos work from Linux on the Luckfox Pico once pinmuxed via `luckfox-config`. |
| **Running LAFVIN `.uf2` / RP2040 MicroPython firmware directly** | **NO** | LAFVIN code targets RP2040 bare-metal/MicroPython (including RP2040 PIO for WS2812). Luckfox Pico runs **ARMv7 Embedded Linux** (`sh`, C/C++, Python, `spidev`, `i2c-dev`, `pwm`, `gpio`). |

---

## Critical Electrical Rules

1. **ADC Inputs (`SARADC_IN0`, `SARADC_IN1`) are STRICTLY `0V – 1.8V` (`VCCIO2` domain):**
   - Never connect a 3.3V potentiometer, analog joystick (`X`/`Y`), or 3.3V analog sensor output directly to Luckfox `ADC0`/`ADC1`.
   - **Safe fix:** Use a 2-resistor voltage divider (`10kΩ` top + `10kΩ` bottom to `GND`), scaling `0–3.3V` down to `0–1.65V` (`<= 1.8V`).
2. **Digital GPIOs are `3.3V` (NOT `5V` tolerant):**
   - Never feed 5V logic outputs (e.g., 5V HC-SR04 ultrasonic `ECHO` or 5V I2C pull-ups) directly into Luckfox GPIOs without a 3.3V level shifter or resistor divider.
3. **WS2812 RGB LED Timing:**
   - RP2040 kits use the RP2040 hardware PIO state machine for WS2812 800 kHz single-wire timing. On Luckfox Linux, drive WS2812 via the **SPI MOSI waveform trick** (`spidev` @ ~2.4–3.2 MHz) or the RV1103's secondary **RISC-V MCU** core for jitter-free timing.

---

## Peripheral Mapping Guide (LAFVIN Peripherals -> Luckfox Linux)

| LAFVIN Peripheral | Interface | Voltage Rule | Luckfox Linux Driver / Interface |
| :--- | :--- | :--- | :--- |
| **3.5" IPS Display (`ST7796U`)** | SPI (`SCK`, `MOSI`, `CS`, `DC`, `RST`, `BL`) | 3.3V logic OK | `/dev/spidev0.0` (user-space Python/C) or Linux `fbtft` / DRM panel overlay |
| **Capacitive Touch (`GT911`)** | I2C (`SDA`, `SCL`, `INT`, `RST`) | 3.3V logic OK | `/dev/i2c-*` (`i2cdetect` @ `0x5D` or `0x14`) or `goodix` kernel input driver |
| **Buttons (`BTN1`, `BTN2`)** | Digital GPIO input | 3.3V pull-up OK | `/sys/class/gpio` or `libgpiod` (`gpiodetect` / `gpioget`) |
| **Passive/Active Buzzer** | PWM output | 3.3V logic OK | `/sys/class/pwm/pwmchip*/pwm0` |
| **Status LEDs / Breadboard LEDs** | Digital GPIO output (+ series resistor) | 3.3V logic OK | `/sys/class/gpio` (`gpioset`) |
| **PSP 2-Axis Analog Joystick** | 2x Analog (`X`, `Y`) | **MUST divide 3.3V -> <=1.8V** | `/sys/bus/iio/devices/iio:device0/in_voltage0_raw` & `in_voltage1_raw` |
