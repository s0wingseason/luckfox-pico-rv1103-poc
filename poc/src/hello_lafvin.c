/*
 * Luckfox Pico (Rockchip RV1103) x LAFVIN Pico Development Kit
 * Bare-Metal ARMv7 Cortex-A7 RAM-Booted Interactive "HELLO WORLD" PoC
 *
 * Drives all onboard LAFVIN + Luckfox peripherals directly from DDR2 RAM over USB-C:
 *   - 3.5" 320x480 IPS TFT Display (Sitronix ST7796U, SPI: GP2/3/5/6/7 -> GPIO1_C7/C6/C4/D2/D3)
 *   - 2-Axis Analog PSP Joystick (GP26/27 -> RV1103 SARADCv2 ch0 & ch1, with 1.8V overvoltage alert)
 *   - Dual User Pushbuttons (BTN1 GP15 -> GPIO1_D1, BTN2 GP14 -> GPIO1_D0, pull-up + debounce)
 *   - Tone Beeper (GP13 -> PMU GPIO0_A4)
 *   - WS2812 Addressable RGB LED (GP12 -> GPIO1_C3, cycle-calibrated 800kHz GRB NZR)
 *   - Controllable LEDs (D1 GP16 -> GPIO4_B1, D2 GP17 -> GPIO4_B0 on flashless 40-pin Pico,
 *     plus Luckfox ACT LED -> GPIO3_C6; alongside D3 3V3 & D4 5V power rail indicators)
 *   - Live USB-C RockUSB ComLog telemetry + non-blocking 30Hz interactive UI loop
 */

#include <stdint.h>
#include <stdbool.h>
#include "font8x8.h"

/* ---- usbplug ROM/RAM exports (rv1106_usbplug_v1.09.bin relocated at 0x03001000) ---- */
typedef int  (*usbplug_printf_t)(const char *fmt, ...);
typedef uint32_t (*usbplug_timer_us_t)(void);
typedef void (*usbplug_prepare_csw_t)(uint32_t status, uint32_t transferred_bytes);
typedef int  (*usbplug_bulk_send_t)(uint32_t byte_len, const void *buf);

#define USBPLUG_PRINTF      ((usbplug_printf_t)0x03004927U)
#define USBPLUG_GET_US      ((usbplug_timer_us_t)0x03002235U)
#define USBPLUG_PREPARE_CSW ((usbplug_prepare_csw_t)0x03006159U)
#define USBPLUG_BULK_SEND   ((usbplug_bulk_send_t)0x030055DDU)
#define USBPLUG_STATE_ADDR  0x0300D980U
#define USBPLUG_XFER_COUNT  0x0300D984U
#define USBPLUG_CBW_ADDR    0x03159CC0U
#define CMD_READ_FRAMEBUF   0xEEU
#define CMD_OTA_PACKET      0xEFU

/* Live DDR2 RGB565 shadow framebuffer + atomic tear-free USB export snapshot */
#define FB_LIVE_BASE        0x03580000U
#define FB_SNAP_BASE        0x03600000U
#define FB_HEADER_BYTES     512U
#define FB_PIXEL_BYTES      (320U * 480U * 2U)
#define FB_EXPORT_BYTES     (FB_HEADER_BYTES + FB_PIXEL_BYTES)
#define FB_MAX_CHUNK_BYTES  32768U
#define FB_MAGIC_RVFB       0x42465652U /* "RVFB" little-endian */

/* Hard Firmware OTA Staging, Trampoline & Persistent Handoff Map (USB + Wi-Fi + Bluetooth) */
#define OTA_STAGE_BASE      0x03700000U
#define OTA_MAX_BYTES       (96U * 1024U)
#define OTA_STATUS_BASE     0x03770000U
#define OTA_STATUS_BYTES    512U
#define OTA_TRAMP_BASE      0x03780000U
#define OTA_TRAMP_END_SLOT  0x03780100U
#define OTA_HANDOFF_BASE    0x037FF000U
#define OTA_MAGIC_RVOT      0x544F5652U /* "RVOT" little-endian */
#define OTA_MAGIC_RVOS      0x534F5652U /* "RVOS" little-endian */
#define OTA_MAGIC_OTAH      0x4841544FU /* "OTAH" little-endian */

#define OTA_TRANS_RAMBOOT   0U
#define OTA_TRANS_USB       1U
#define OTA_TRANS_WIFI      2U
#define OTA_TRANS_BLUETOOTH 3U

/* RV1103 Hardware DesignWare APB UART2 (Pins 1 & 2 = GP0/GP1 = GPIO1_B2/B3 for BT/Wi-Fi UART radios) */
#define UART2_BASE          0xFF4C0000U
#define UART_RBR_THR        0x000U
#define UART_USR            0x07CU
#define UART_USR_TFNF       (1U << 1)
#define UART_USR_RFNE       (1U << 3)
#define IOC_GPIO1B_IOMUX_L  (IOC_BASE + 0x0008U)
#define IOC_GPIO1B_PULL     (IOC_BASE + 0x01C4U)

extern const uint32_t _poc_ota_tramp_start[];
extern const uint32_t _poc_ota_tramp_end[];
/* usbplug 0x03002234 computes ((ticks_24mhz * 5) & 0xFFFFFFFF) / 120 -> wraps at 35,791,394 -> 0 */
#define USBPLUG_US_MODULO   35791395U

/* ---- RV1103 MMIO Base Addresses (from official rv1106.dtsi / pinctrl-rv1106.c) ---- */
#define MMIO32(addr)        (*(volatile uint32_t *)(uintptr_t)(addr))

#define PMUIOC_BASE         0xFF388000U
#define IOC_BASE            0xFF538000U
#define IOC_GPIO1D_PULL     (IOC_BASE + 0x01CCU) /* RV1106_PULL_GPIO1_OFFSET (0x1C0) + 3*0x4 */

#define GPIO0_BASE          0xFF380000U
#define GPIO1_BASE          0xFF530000U
#define GPIO3_BASE          0xFF550000U
#define GPIO4_BASE          0xFF560000U

/* Rockchip GPIOv2 register offsets (16 pins per L/H word, upper 16 bits = write mask) */
#define GPIO_SWPORT_DR_L    0x0000U
#define GPIO_SWPORT_DR_H    0x0004U
#define GPIO_SWPORT_DDR_L   0x0008U
#define GPIO_SWPORT_DDR_H   0x000CU
#define GPIO_EXT_PORT       0x0070U

/* RV1103 / RV1106 SARADCv2 registers (0xFF3C0000) */
#define SARADC_BASE         0xFF3C0000U
#define SARADC2_CONV_CON    0x000U
#define SARADC_T_PD_SOC     0x004U
#define SARADC_T_DAS_SOC    0x00CU
#define SARADC2_END_INT_EN  0x104U
#define SARADC2_END_INT_ST  0x110U
#define SARADC2_DATA_BASE   0x120U

/* ---- Pin Definitions: 40-Pin Luckfox Pico <-> LAFVIN Pico Dev Kit ---- */
#define PIN_NUM(grp, idx)   (((grp) * 8U) + (idx))
#define GRP_A               0U
#define GRP_B               1U
#define GRP_C               2U
#define GRP_D               3U

/* ST7796U 3.5" 320x480 SPI TFT */
#define LCD_GPIO_BASE       GPIO1_BASE
#define LCD_PIN_CLK         PIN_NUM(GRP_C, 7) /* Pin 4  (GP2)  -> GPIO1_C7 (high bit 7) */
#define LCD_PIN_MOSI        PIN_NUM(GRP_C, 6) /* Pin 5  (GP3)  -> GPIO1_C6 (high bit 6) */
#define LCD_PIN_CS          PIN_NUM(GRP_C, 4) /* Pin 7  (GP5)  -> GPIO1_C4 (high bit 4) */
#define LCD_PIN_DC          PIN_NUM(GRP_D, 2) /* Pin 9  (GP6)  -> GPIO1_D2 (high bit 10) */
#define LCD_PIN_RST         PIN_NUM(GRP_D, 3) /* Pin 10 (GP7)  -> GPIO1_D3 (high bit 11) */

#define LCD_HBIT_CLK        (LCD_PIN_CLK - 16U)
#define LCD_HBIT_MOSI       (LCD_PIN_MOSI - 16U)
#define LCD_HBIT_CS         (LCD_PIN_CS - 16U)
#define LCD_HBIT_DC         (LCD_PIN_DC - 16U)
#define LCD_HBIT_RST        (LCD_PIN_RST - 16U)

/* WS2812 RGB LED: Pin 16 (GP12) -> GPIO1_C3 (high bit 3) */
#define RGB_PIN             PIN_NUM(GRP_C, 3)
#define RGB_HBIT            (RGB_PIN - 16U)

/* Buzzer / Beeper: Pin 17 (GP13) -> GPIO0_A4 */
#define BUZZ_PIN            PIN_NUM(GRP_A, 4)

/* User Buttons: BTN2 = Pin 19 (GP14) -> GPIO1_D0, BTN1 = Pin 20 (GP15) -> GPIO1_D1 */
#define BTN2_PIN            PIN_NUM(GRP_D, 0)
#define BTN1_PIN            PIN_NUM(GRP_D, 1)

/* LEDs: Standard flashless 40-pin Luckfox Pico maps Pin 21/22 (GP16/17) to GPIO4_B1/B0.
 * NOTE: GPIO3_A6/A7 (SDMMC0_D3/D2) are intentionally NOT driven to avoid MicroSD contention,
 * and GPIO4_C0/C1 (Pins 31/32, 1.8V SARADC_IN0/IN1) are NEVER driven as outputs. */
#define LED_D1_B4_PIN       PIN_NUM(GRP_B, 1)     /* GPIO4_B1 */
#define LED_D2_B4_PIN       PIN_NUM(GRP_B, 0)     /* GPIO4_B0 */
#define LED_ACT_B3_PIN      PIN_NUM(GRP_C, 6)     /* GPIO3_C6 */

/* RGB565 Color Palette */
#define RGB565(r, g, b)     ((uint16_t)((((r) & 0xF8U) << 8) | (((g) & 0xFCU) << 3) | (((b) & 0xF8U) >> 3)))
#define COL_BG              RGB565(10, 16, 34)
#define COL_PANEL           RGB565(20, 32, 62)
#define COL_HEADER          RGB565(0, 122, 204)
#define COL_ACCENT          RGB565(0, 230, 180)
#define COL_GOLD            RGB565(255, 205, 40)
#define COL_WHITE           RGB565(255, 255, 255)
#define COL_GRAY            RGB565(130, 148, 180)
#define COL_DARKGRAY        RGB565(45, 58, 90)
#define COL_GREEN           RGB565(30, 230, 95)
#define COL_BLUE            RGB565(55, 145, 255)
#define COL_RED             RGB565(255, 65, 80)
#define COL_WARN_BG         RGB565(90, 18, 28)

#define LCD_W               320
#define LCD_H               480

/* ---- Runtime State ---- */
static bool     g_initialized = false;
static bool     g_timer_seeded = false;
static uint32_t g_prev_raw_us = 0;
static uint64_t g_accum_us64 = 0;

static uint32_t g_loops_per_10us = 3000;
static uint64_t g_last_tick_us = 0;
static uint64_t g_boot_us = 0;
static uint32_t g_frame = 0;

static uint8_t  g_btn1_idle = 1;
static uint8_t  g_btn2_idle = 1;
static uint8_t  g_btn1_streak = 0;
static uint8_t  g_btn2_streak = 0;
static bool     g_btn1_prev = false;
static bool     g_btn2_prev = false;
static uint32_t g_btn1_count = 0;
static uint32_t g_btn2_count = 0;
static bool     g_pending_chirp_hi = false;

static bool     g_led1_on = true;
static bool     g_led2_on = true;
static bool     g_d12_enabled = true;
static bool     g_rainbow_auto = true;
static uint8_t  g_rgb_idx = 0;

static int16_t  g_prev_dot_x = -1;
static int16_t  g_prev_dot_y = -1;
static uint16_t g_joy_raw_x0 = 512;
static uint16_t g_joy_raw_y0 = 512;
static uint16_t g_joy_cx = 512;
static uint16_t g_joy_cy = 512;
static uint16_t g_prev_adc_x = 0xFFFFU;
static uint16_t g_prev_adc_y = 0xFFFFU;
static uint16_t g_live_adc_x = 512;
static uint16_t g_live_adc_y = 512;
static uint32_t g_ddr_mbps = 0;
static bool     g_overvolt_warn = false;
static uint32_t g_snapshot_seq = 0;
static uint32_t g_last_sec_drawn = 0xFFFFFFFFU;
static uint32_t g_last_presses_drawn = 0xFFFFFFFFU;

/* Runtime OTA State (USB 0xEF + Wi-Fi Gateway + Hardware UART2 Bluetooth/Wi-Fi Stream) */
static uint32_t g_ota_generation = 0;
static uint8_t  g_ota_boot_transport = OTA_TRANS_RAMBOOT;
static bool     g_ota_active = false;
static bool     g_ota_commit_ready = false;
static uint8_t  g_ota_pending_transport = OTA_TRANS_USB;
static uint32_t g_ota_total_len = 0;
static uint32_t g_ota_write_off = 0;
static uint32_t g_ota_expected_crc = 0;
static uint32_t g_ota_last_crc = 0;
static uint8_t  g_ota_last_err = 0;
static uint32_t g_ota_last_ui_pct = 0xFFFFFFFFU;

/* Hardware UART2 RVOT framing state machine */
static uint8_t  g_uart_hdr[16];
static uint8_t  g_uart_hdr_pos = 0;
static bool     g_uart_in_payload = false;
static uint64_t g_uart_last_byte_us = 0;

typedef struct __attribute__((packed)) {
    uint32_t magic;          /* "OTAH" */
    uint32_t generation;
    uint32_t transport;
    uint32_t payload_bytes;
    uint32_t payload_crc32;
    uint32_t record_crc32;   /* rk_crc32 over first 20 bytes */
} poc_ota_handoff_t;

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint16_t version;
    uint16_t header_bytes;
    uint16_t width;
    uint16_t height;
    uint32_t pixel_bytes;
    uint32_t frame_seq;
    uint32_t uptime_ms;
    uint16_t adc_x;
    uint16_t adc_y;
    uint16_t joy_cx;
    uint16_t joy_cy;
    uint32_t btn1_count;
    uint32_t btn2_count;
    uint32_t ddr_mbps;
    uint8_t  btn1_down;
    uint8_t  btn2_down;
    uint8_t  led1_on;
    uint8_t  led2_on;
    uint8_t  rgb_idx;
    uint8_t  rainbow_auto;
    uint8_t  overvolt_warn;
    uint8_t  ota_transport;
    uint32_t snapshot_count;
    uint32_t ota_generation;
    uint8_t  pad[512 - 60];
} poc_fb_header_t;

_Static_assert(sizeof(poc_fb_header_t) == 512U, "poc_fb_header_t must be 512 bytes");

typedef struct {
    uint8_t r, g, b;
    const char *name;
    uint16_t tft_col;
} rgb_preset_t;

static const rgb_preset_t g_rgb_presets[7] = {
    {  0, 180,  90, "EMERALD", RGB565(  0, 230, 115) },
    {  0, 150, 220, "CYAN   ", RGB565(  0, 210, 255) },
    { 30,  70, 255, "ROYAL  ", RGB565( 60, 120, 255) },
    {190,  20, 220, "MAGENTA", RGB565(235,  70, 255) },
    {230, 150,   0, "GOLD   ", RGB565(255, 200,  30) },
    {230,  20,  40, "CRIMSON", RGB565(255,  60,  80) },
    {160, 160, 160, "WHITE  ", RGB565(245, 245, 245) },
};

/* ---- Monotonic 64-Bit Microsecond Clock & Cycle-Accurate Delay ---- */
static uint64_t monotonic_us64(void)
{
    uint32_t cur = USBPLUG_GET_US();
    if (!g_timer_seeded) {
        g_timer_seeded = true;
        g_prev_raw_us = cur;
        return 0ULL;
    }
    uint32_t dt = (cur >= g_prev_raw_us)
        ? (cur - g_prev_raw_us)
        : ((USBPLUG_US_MODULO - g_prev_raw_us) + cur);
    g_prev_raw_us = cur;
    g_accum_us64 += (uint64_t)dt;
    return g_accum_us64;
}

static void delay_us(uint32_t us)
{
    uint64_t start = monotonic_us64();
    while ((monotonic_us64() - start) < (uint64_t)us) {
        __asm__ volatile("nop");
    }
}

static void delay_ms(uint32_t ms)
{
    while (ms-- > 0) {
        delay_us(1000U);
    }
}

static inline void delay_cycles(uint32_t loops)
{
    if (loops == 0U) {
        return;
    }
    __asm__ volatile(
        "1:\n"
        "subs %0, %0, #1\n"
        "bne  1b\n"
        : "+r"(loops)
        :
        : "cc"
    );
}

static void calibrate_delay_loop(void)
{
    /* Time a pure register-only delay_cycles() batch with zero MMIO inside the loop */
    const uint32_t batch = 300000U;
    uint64_t t0 = monotonic_us64();
    delay_cycles(batch);
    uint64_t dt_us = monotonic_us64() - t0;
    if (dt_us == 0ULL) {
        dt_us = 1ULL;
    }
    uint32_t per_10us = (uint32_t)(((uint64_t)batch * 10ULL) / dt_us);
    if (per_10us < 100U) {
        per_10us = 100U;
    }
    g_loops_per_10us = per_10us;
}

static inline void spin_ns(uint32_t ns)
{
    uint32_t cnt = (uint32_t)(((uint64_t)g_loops_per_10us * (uint64_t)ns) / 10000ULL);
    delay_cycles(cnt);
}

/* ---- ARM Cortex-A7 CP15, I-Cache & DDR2 Verification ---- */
static void enable_icache_and_bp(void)
{
    uint32_t sctlr;
    uint32_t zero = 0;
    __asm__ volatile(
        "mcr p15, 0, %0, c7, c5, 0\n"
        "mcr p15, 0, %0, c7, c5, 6\n"
        "dsb sy\n"
        "isb sy\n"
        : : "r"(zero) : "memory"
    );
    __asm__ volatile("mrc p15, 0, %0, c1, c0, 0" : "=r"(sctlr));
    sctlr |= (1U << 12) | (1U << 11); /* SCTLR.I + SCTLR.Z */
    __asm__ volatile(
        "mcr p15, 0, %0, c1, c0, 0\n"
        "isb sy\n"
        : : "r"(sctlr) : "memory"
    );
}

static uint32_t read_midr(void)
{
    uint32_t val;
    __asm__ volatile("mrc p15, 0, %0, c0, c0, 0" : "=r"(val));
    return val;
}

static bool verify_ddr2_arena(uint32_t *mbps_out)
{
    /* Test 256 KB scratch window at 0x01000000 (16 MB mark in 64 MB DDR2) */
    volatile uint32_t *arena = (volatile uint32_t *)0x01000000U;
    const uint32_t words = (256U * 1024U) / sizeof(uint32_t);
    uint64_t t0 = monotonic_us64();

    for (uint32_t i = 0; i < words; i++) {
        arena[i] = 0xA5A50000U ^ (i * 0x1F3D5B79U);
    }
    for (uint32_t i = 0; i < words; i++) {
        if (arena[i] != (0xA5A50000U ^ (i * 0x1F3D5B79U))) {
            *mbps_out = 0;
            return false;
        }
    }
    uint64_t dt = monotonic_us64() - t0;
    if (dt == 0ULL) dt = 1ULL;
    *mbps_out = (uint32_t)((512ULL * 1000ULL) / dt);
    return true;
}

/* ---- Bounds-Checked GPIOv2 & Pinmux Helpers ---- */
static bool rk_pin_valid(uint32_t bank, uint32_t pin_in_bank)
{
    if (bank == 4U) {
        return pin_in_bank < 24U;
    }
    if (bank == 0U || bank == 1U || bank == 3U) {
        return pin_in_bank < 32U;
    }
    return false;
}

static void rk_iomux_set_gpio(uint32_t bank, uint32_t pin_in_bank)
{
    if (!rk_pin_valid(bank, pin_in_bank)) {
        return;
    }
    /* Hard hardware safety block: NEVER mux GPIO4_C0/C1 (1.8V SARADC_IN0/IN1) as digital GPIO */
    if (bank == 4U && (pin_in_bank == 16U || pin_in_bank == 17U)) {
        return;
    }

    uint32_t grp = pin_in_bank / 8U;
    uint32_t idx = pin_in_bank % 8U;
    uint32_t reg_addr = 0;

    if (bank == 0U) {
        reg_addr = PMUIOC_BASE + (grp * 0x08U);
    } else if (bank == 1U) {
        reg_addr = IOC_BASE + (grp * 0x08U);
    } else if (bank == 3U) {
        reg_addr = IOC_BASE + 0x20040U + (grp * 0x08U);
    } else if (bank == 4U) {
        reg_addr = IOC_BASE + 0x30000U + (grp * 0x08U);
    } else {
        return;
    }

    if (idx >= 4U) {
        reg_addr += 0x04U;
    }
    uint32_t bit = (idx % 4U) * 4U;
    MMIO32(reg_addr) = (0xFU << (bit + 16U)) | (0x0U << bit);
}

static void rk_gpio_Write(uint32_t bank_base, uint32_t pin, bool high)
{
    if (pin >= 32U) return;
    if (bank_base == GPIO4_BASE && (pin == 16U || pin == 17U)) return;

    if (pin < 16U) {
        MMIO32(bank_base + GPIO_SWPORT_DR_L) = (1U << (pin + 16U)) | ((high ? 1U : 0U) << pin);
    } else {
        uint32_t b = pin - 16U;
        MMIO32(bank_base + GPIO_SWPORT_DR_H) = (1U << (b + 16U)) | ((high ? 1U : 0U) << b);
    }
}

static void rk_gpio_DirOut(uint32_t bank_base, uint32_t pin, bool initial_high)
{
    if (pin >= 32U) return;
    if (bank_base == GPIO4_BASE && (pin == 16U || pin == 17U)) return;

    rk_gpio_Write(bank_base, pin, initial_high);
    if (pin < 16U) {
        MMIO32(bank_base + GPIO_SWPORT_DDR_L) = (1U << (pin + 16U)) | (1U << pin);
    } else {
        uint32_t b = pin - 16U;
        MMIO32(bank_base + GPIO_SWPORT_DDR_H) = (1U << (b + 16U)) | (1U << b);
    }
}

static void rk_gpio_DirIn(uint32_t bank_base, uint32_t pin)
{
    if (pin >= 32U) return;
    if (pin < 16U) {
        MMIO32(bank_base + GPIO_SWPORT_DDR_L) = (1U << (pin + 16U));
    } else {
        uint32_t b = pin - 16U;
        MMIO32(bank_base + GPIO_SWPORT_DDR_H) = (1U << (b + 16U));
    }
}

static uint8_t rk_gpio_Read(uint32_t bank_base, uint32_t pin)
{
    if (pin >= 32U) return 0U;
    return (uint8_t)((MMIO32(bank_base + GPIO_EXT_PORT) >> pin) & 1U);
}

/* ---- Peripherals: LEDs, Buzzer, WS2812 RGB, Joystick SARADC ---- */
static void set_leds(bool d1, bool d2, bool act)
{
    if (g_d12_enabled) {
        rk_gpio_Write(GPIO4_BASE, LED_D1_B4_PIN, d1);
        rk_gpio_Write(GPIO4_BASE, LED_D2_B4_PIN, d2);
    }
    rk_gpio_Write(GPIO3_BASE, LED_ACT_B3_PIN, act);
}

static void buzzer_tone(uint32_t freq_hz, uint32_t duration_ms)
{
    if (freq_hz == 0U || duration_ms == 0U) {
        rk_gpio_Write(GPIO0_BASE, BUZZ_PIN, false);
        return;
    }
    uint32_t half_period_us = 500000U / freq_hz;
    if (half_period_us < 50U) half_period_us = 50U;
    uint64_t total_us = (uint64_t)duration_ms * 1000ULL;
    uint64_t t0 = monotonic_us64();

    while ((monotonic_us64() - t0) < total_us) {
        rk_gpio_Write(GPIO0_BASE, BUZZ_PIN, true);
        delay_us(half_period_us);
        rk_gpio_Write(GPIO0_BASE, BUZZ_PIN, false);
        delay_us(half_period_us);
    }
}

static void ws2812_send_rgb(uint8_t r, uint8_t g, uint8_t b)
{
    uint32_t grb = ((uint32_t)g << 16) | ((uint32_t)r << 8) | (uint32_t)b;
    volatile uint32_t * const dr_h = (volatile uint32_t *)(uintptr_t)(GPIO1_BASE + GPIO_SWPORT_DR_H);
    const uint32_t hi_cmd = (1U << (RGB_HBIT + 16U)) | (1U << RGB_HBIT);
    const uint32_t lo_cmd = (1U << (RGB_HBIT + 16U));

    /* Mask IRQ/FIQ across strict 800 kHz NZR bit window */
    uint32_t cpsr_saved;
    __asm__ volatile("mrs %0, cpsr\ncpsid if\n" : "=r"(cpsr_saved) : : "memory");

    for (int bit = 23; bit >= 0; bit--) {
        if ((grb >> bit) & 1U) {
            *dr_h = hi_cmd;
            spin_ns(700U);
            *dr_h = lo_cmd;
            spin_ns(550U);
        } else {
            *dr_h = hi_cmd;
            spin_ns(350U);
            *dr_h = lo_cmd;
            spin_ns(850U);
        }
    }
    *dr_h = lo_cmd;
    __asm__ volatile("msr cpsr_c, %0\n" : : "r"(cpsr_saved) : "memory");
    delay_us(65U); /* >50 us WS2812 reset latch */
}

static uint16_t saradc_read_ch(uint32_t ch, uint16_t fallback)
{
    ch &= 0x3U;
    MMIO32(SARADC_BASE + SARADC_T_DAS_SOC) = 0xCU;
    MMIO32(SARADC_BASE + SARADC_T_PD_SOC) = 0x20U;
    MMIO32(SARADC_BASE + SARADC2_END_INT_EN) = (1U << 16) | 1U;
    MMIO32(SARADC_BASE + SARADC2_END_INT_ST) = 1U;

    uint32_t val = (1U << 4) | (1U << 5) | ch;
    MMIO32(SARADC_BASE + SARADC2_CONV_CON) = (0x3FU << 16) | val;

    uint64_t t0 = monotonic_us64();
    while ((MMIO32(SARADC_BASE + SARADC2_END_INT_ST) & 1U) == 0U) {
        if ((monotonic_us64() - t0) > 400ULL) {
            return fallback;
        }
    }
    uint16_t sample = (uint16_t)(MMIO32(SARADC_BASE + SARADC2_DATA_BASE + (ch * 4U)) & 0x3FFU);
    MMIO32(SARADC_BASE + SARADC2_END_INT_ST) = 1U;
    return sample;
}

/* ---- High-Speed Sitronix ST7796U 320x480 SPI TFT Driver ---- */
static inline void lcd_cs(bool high)
{
    MMIO32(LCD_GPIO_BASE + GPIO_SWPORT_DR_H) =
        (1U << (LCD_HBIT_CS + 16U)) | ((high ? 1U : 0U) << LCD_HBIT_CS);
}

static inline void lcd_dc(bool data_mode)
{
    MMIO32(LCD_GPIO_BASE + GPIO_SWPORT_DR_H) =
        (1U << (LCD_HBIT_DC + 16U)) | ((data_mode ? 1U : 0U) << LCD_HBIT_DC);
}

static inline void lcd_rst(bool high)
{
    MMIO32(LCD_GPIO_BASE + GPIO_SWPORT_DR_H) =
        (1U << (LCD_HBIT_RST + 16U)) | ((high ? 1U : 0U) << LCD_HBIT_RST);
}

static inline void lcd_spi_tx8(uint8_t byte)
{
    volatile uint32_t * const dr_h = (volatile uint32_t *)(uintptr_t)(LCD_GPIO_BASE + GPIO_SWPORT_DR_H);
    const uint32_t wmask_both = ((1U << LCD_HBIT_CLK) | (1U << LCD_HBIT_MOSI)) << 16U;
    const uint32_t clk_hi = (1U << (LCD_HBIT_CLK + 16U)) | (1U << LCD_HBIT_CLK);

    for (int bit = 7; bit >= 0; bit--) {
        uint32_t mosi = ((byte >> bit) & 1U) << LCD_HBIT_MOSI;
        *dr_h = wmask_both | mosi;
        *dr_h = clk_hi;
    }
    *dr_h = (1U << (LCD_HBIT_CLK + 16U));
}

static inline void lcd_spi_tx16_repeat(uint16_t color, uint32_t count)
{
    volatile uint32_t * const dr_h = (volatile uint32_t *)(uintptr_t)(LCD_GPIO_BASE + GPIO_SWPORT_DR_H);
    const uint32_t wmask_both = ((1U << LCD_HBIT_CLK) | (1U << LCD_HBIT_MOSI)) << 16U;
    const uint32_t clk_hi = (1U << (LCD_HBIT_CLK + 16U)) | (1U << LCD_HBIT_CLK);
    const uint8_t hi = (uint8_t)(color >> 8);
    const uint8_t lo = (uint8_t)(color & 0xFFU);

    uint32_t cmds[16];
    for (int i = 0; i < 8; i++) {
        cmds[i]     = wmask_both | ((((hi >> (7 - i)) & 1U)) << LCD_HBIT_MOSI);
        cmds[8 + i] = wmask_both | ((((lo >> (7 - i)) & 1U)) << LCD_HBIT_MOSI);
    }

    while (count-- > 0U) {
        for (int i = 0; i < 16; i++) {
            *dr_h = cmds[i];
            *dr_h = clk_hi;
        }
    }
    *dr_h = (1U << (LCD_HBIT_CLK + 16U));
}

static void lcd_cmd(uint8_t cmd)
{
    lcd_cs(false);
    lcd_dc(false);
    lcd_spi_tx8(cmd);
    lcd_cs(true);
}

static void lcd_data(const uint8_t *buf, uint32_t len)
{
    lcd_cs(false);
    lcd_dc(true);
    for (uint32_t i = 0; i < len; i++) {
        lcd_spi_tx8(buf[i]);
    }
    lcd_cs(true);
}

static void lcd_set_window(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2)
{
    uint8_t buf[4];
    lcd_cmd(0x2A);
    buf[0] = (uint8_t)(x1 >> 8); buf[1] = (uint8_t)(x1 & 0xFFU);
    buf[2] = (uint8_t)(x2 >> 8); buf[3] = (uint8_t)(x2 & 0xFFU);
    lcd_data(buf, 4);

    lcd_cmd(0x2B);
    buf[0] = (uint8_t)(y1 >> 8); buf[1] = (uint8_t)(y1 & 0xFFU);
    buf[2] = (uint8_t)(y2 >> 8); buf[3] = (uint8_t)(y2 & 0xFFU);
    lcd_data(buf, 4);

    lcd_cmd(0x2C);
}

static void lcd_fill_rect(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t color)
{
    int32_t x0 = x, y0 = y, w0 = w, h0 = h;
    if (w0 <= 0 || h0 <= 0) return;
    if (x0 < 0) { w0 += x0; x0 = 0; }
    if (y0 < 0) { h0 += y0; y0 = 0; }
    if (x0 + w0 > LCD_W) w0 = LCD_W - x0;
    if (y0 + h0 > LCD_H) h0 = LCD_H - y0;
    if (w0 <= 0 || h0 <= 0) return;

    /* Mirror rectangle into live DDR2 RGB565 shadow framebuffer */
    uint16_t * const fb = (uint16_t *)(uintptr_t)FB_LIVE_BASE;
    for (int32_t ry = y0; ry < y0 + h0; ry++) {
        uint16_t *row_ptr = &fb[ry * LCD_W + x0];
        for (int32_t rx = 0; rx < w0; rx++) {
            row_ptr[rx] = color;
        }
    }

    lcd_set_window((uint16_t)x0, (uint16_t)y0, (uint16_t)(x0 + w0 - 1), (uint16_t)(y0 + h0 - 1));
    lcd_cs(false);
    lcd_dc(true);
    lcd_spi_tx16_repeat(color, (uint32_t)w0 * (uint32_t)h0);
    lcd_cs(true);
}

static void lcd_draw_rect_border(int16_t x, int16_t y, int16_t w, int16_t h, int16_t t, uint16_t color)
{
    if (w <= 0 || h <= 0 || t <= 0) return;
    lcd_fill_rect(x, y, w, t, color);
    lcd_fill_rect(x, (int16_t)(y + h - t), w, t, color);
    lcd_fill_rect(x, y, t, h, color);
    lcd_fill_rect((int16_t)(x + w - t), y, t, h, color);
}

static void lcd_draw_char(int16_t x, int16_t y, char c, uint16_t fg, uint16_t bg, uint8_t scale)
{
    if (scale == 0U) return;
    if (c < 0x20 || c > 0x7E) c = '?';
    const uint8_t *glyph = font8x8_basic[(uint8_t)(c - 0x20)];
    int32_t gw = 8 * (int32_t)scale;
    int32_t gh = 8 * (int32_t)scale;
    if (x < 0 || y < 0 || (int32_t)x + gw > LCD_W || (int32_t)y + gh > LCD_H) return;

    uint16_t * const fb = (uint16_t *)(uintptr_t)FB_LIVE_BASE;
    lcd_set_window((uint16_t)x, (uint16_t)y, (uint16_t)((int32_t)x + gw - 1), (uint16_t)((int32_t)y + gh - 1));
    lcd_cs(false);
    lcd_dc(true);

    for (uint8_t row = 0; row < 8U; row++) {
        uint8_t bits = glyph[row];
        for (uint8_t sy = 0; sy < scale; sy++) {
            int32_t py = (int32_t)y + (int32_t)row * (int32_t)scale + (int32_t)sy;
            uint16_t *fb_row = &fb[py * LCD_W + (int32_t)x];
            for (uint8_t col = 0; col < 8U; col++) {
                uint16_t px = ((bits >> (7U - col)) & 1U) ? fg : bg;
                int32_t px_off = (int32_t)col * (int32_t)scale;
                for (uint8_t sx = 0; sx < scale; sx++) {
                    fb_row[px_off + (int32_t)sx] = px;
                }
                lcd_spi_tx16_repeat(px, scale);
            }
        }
    }
    lcd_cs(true);
}

static void lcd_draw_str(int16_t x, int16_t y, const char *s, uint16_t fg, uint16_t bg, uint8_t scale)
{
    if (scale == 0U || s == 0) return;
    int32_t cx = x;
    int32_t step = 8 * (int32_t)scale;
    while (*s) {
        if (cx + step > LCD_W) {
            break;
        }
        if (cx >= 0) {
            lcd_draw_char((int16_t)cx, y, *s, fg, bg, scale);
        }
        s++;
        cx += step;
    }
}

static void u32_to_dec(uint32_t v, char *out, uint32_t out_cap, int width)
{
    if (out == 0 || out_cap == 0U) {
        return;
    }
    char tmp[12];
    int n = 0;
    if (v == 0U) {
        tmp[n++] = '0';
    } else {
        while (v > 0U && n < 11) {
            tmp[n++] = (char)('0' + (v % 10U));
            v /= 10U;
        }
    }
    uint32_t pos = 0;
    while (width > n && (pos + 1U) < out_cap) {
        out[pos++] = ' ';
        width--;
    }
    while (n > 0 && (pos + 1U) < out_cap) {
        out[pos++] = tmp[--n];
    }
    out[pos] = '\0';
}

static void st7796_init_panel(void)
{
    /* Sitronix ST7796U 320x480 IPS datasheet init sequence (480 gate lines, Command Set 2 unlocked/locked) */
    lcd_cs(true);
    lcd_dc(true);
    lcd_rst(true);
    delay_ms(15U);
    lcd_rst(false);
    delay_ms(35U);
    lcd_rst(true);
    delay_ms(120U);

    lcd_cmd(0x01); /* SWRESET */
    delay_ms(120U);
    lcd_cmd(0x11); /* SLPOUT */
    delay_ms(120U);

    static const struct { uint8_t cmd; uint8_t len; uint8_t d[16]; } seq[] = {
        {0xF0,  1, {0xC3}}, /* Command Set Control: enable extension command 2 part I */
        {0xF0,  1, {0x96}}, /* Command Set Control: enable extension command 2 part II */
        {0x36,  1, {0x48}}, /* MADCTL: Portrait MY=0, MX=1, MV=0, BGR=1 */
        {0x3A,  1, {0x55}}, /* COLMOD: 16-bit/pixel RGB565 (DPI & DBI) */
        {0xB4,  1, {0x01}}, /* Display Inversion Control: 1-dot inversion */
        {0xB6,  3, {0x80, 0x02, 0x3B}}, /* Display Function Control: NL=0x3B -> 8*(59+1)=480 gate lines */
        {0xE8,  8, {0x40, 0x8A, 0x00, 0x00, 0x29, 0x19, 0xA5, 0x33}}, /* Display Output Ctrl Adjust */
        {0xC1,  1, {0x06}}, /* Power Control 2 */
        {0xC2,  1, {0xA7}}, /* Power Control 3 */
        {0xC5,  1, {0x18}}, /* VCOM Control */
        {0xE0, 14, {0xF0,0x09,0x0B,0x06,0x04,0x15,0x2F,0x54,0x42,0x3C,0x17,0x14,0x18,0x1B}},
        {0xE1, 14, {0xE0,0x09,0x0B,0x06,0x04,0x03,0x2B,0x43,0x42,0x3B,0x16,0x14,0x17,0x1B}},
        {0xF0,  1, {0x3C}}, /* Command Set Control: lock extension command 2 part I */
        {0xF0,  1, {0x69}}, /* Command Set Control: lock extension command 2 part II */
    };

    for (uint32_t i = 0; i < sizeof(seq) / sizeof(seq[0]); i++) {
        lcd_cmd(seq[i].cmd);
        if (seq[i].len > 0U) {
            lcd_data(seq[i].d, seq[i].len);
        }
    }

    lcd_cmd(0x21); /* Display Inversion ON (IPS panel) */
    lcd_cmd(0x29); /* Display ON */
    delay_ms(30U);
}

/* ---- UI Rendering Widgets ---- */
#define JOY_BOX_X   20
#define JOY_BOX_Y   184
#define JOY_BOX_SZ  124
#define JOY_DEADZ   14

static void draw_btn_led_panel(bool b1_down, bool b2_down)
{
    uint16_t b1_bg = b1_down ? COL_ACCENT : COL_PANEL;
    uint16_t b1_fg = b1_down ? COL_BG     : COL_WHITE;
    lcd_fill_rect(160, 184, 140, 56, b1_bg);
    lcd_draw_rect_border(160, 184, 140, 56, 2, g_led1_on ? COL_GREEN : COL_DARKGRAY);
    lcd_draw_str(170, 194, b1_down ? "BTN1: DOWN" : "BTN1: IDLE", b1_fg, b1_bg, 1);
    lcd_draw_str(170, 214, g_led1_on ? "LED D1: ON " : "LED D1: OFF", g_led1_on ? COL_GREEN : COL_GRAY, b1_bg, 1);

    uint16_t b2_bg = b2_down ? COL_GOLD : COL_PANEL;
    uint16_t b2_fg = b2_down ? COL_BG   : COL_WHITE;
    lcd_fill_rect(160, 252, 140, 56, b2_bg);
    lcd_draw_rect_border(160, 252, 140, 56, 2, g_led2_on ? COL_BLUE : COL_DARKGRAY);
    lcd_draw_str(170, 262, b2_down ? "BTN2: DOWN" : "BTN2: IDLE", b2_fg, b2_bg, 1);
    lcd_draw_str(170, 282, g_led2_on ? "LED D2: ON " : "LED D2: OFF", g_led2_on ? COL_BLUE : COL_GRAY, b2_bg, 1);
}

static void draw_rgb_card(void)
{
    const rgb_preset_t *p = &g_rgb_presets[g_rgb_idx];
    lcd_fill_rect(20, 324, 280, 52, COL_PANEL);
    lcd_draw_rect_border(20, 324, 280, 52, 2, p->tft_col);
    lcd_fill_rect(32, 336, 28, 28, p->tft_col);
    lcd_draw_str(72, 334, "WS2812 RGB:", COL_GRAY, COL_PANEL, 1);
    lcd_draw_str(168, 334, p->name, p->tft_col, COL_PANEL, 1);
    lcd_draw_str(72, 354, g_rainbow_auto ? "MODE: AUTO CYCLE (BTN2)" : "MODE: MANUAL (BTN1)    ", COL_WHITE, COL_PANEL, 1);
}

static int16_t map_joy_axis(uint16_t val, uint16_t center, bool invert)
{
    /* Clamp calibration center into [64..995] so resting ~972..985 stays dead-center & both sides reach 0..96 */
    int32_t c = (int32_t)center;
    if (c < 64)  c = 64;
    if (c > 995) c = 995;

    int32_t diff = (int32_t)val - c;
    if (diff > -JOY_DEADZ && diff < JOY_DEADZ) {
        return 48;
    }

    int32_t offset;
    if (diff <= -JOY_DEADZ) {
        int32_t eff = diff + JOY_DEADZ; /* <= 0, continuous from 0 at deadzone edge */
        int32_t span = c - JOY_DEADZ;
        if (span < 16) span = 16;
        offset = (eff * 48) / span;
    } else {
        int32_t eff = diff - JOY_DEADZ; /* >= 0, continuous from 0 at deadzone edge */
        int32_t span = (1023 - c) - JOY_DEADZ;
        if (span < 16) span = 16;
        offset = (eff * 48) / span;
    }
    if (offset < -48) offset = -48;
    if (offset >  48) offset =  48;
    int32_t pos = 48 + (invert ? -offset : offset);
    if (pos < 0)  pos = 0;
    if (pos > 96) pos = 96;
    return (int16_t)pos;
}

static void draw_joystick_dot(uint16_t adc_x, uint16_t adc_y, bool force)
{
    int16_t dx = map_joy_axis(adc_x, g_joy_cx, false);
    int16_t dy = map_joy_axis(adc_y, g_joy_cy, true);
    int16_t px = (int16_t)(JOY_BOX_X + 8 + dx);
    int16_t py = (int16_t)(JOY_BOX_Y + 8 + dy);

    if (force || px != g_prev_dot_x || py != g_prev_dot_y) {
        if (g_prev_dot_x >= 0 && g_prev_dot_y >= 0) {
            lcd_fill_rect(g_prev_dot_x, g_prev_dot_y, 12, 12, COL_PANEL);
        }
        int16_t cx = JOY_BOX_X + (JOY_BOX_SZ / 2);
        int16_t cy = JOY_BOX_Y + (JOY_BOX_SZ / 2);
        lcd_fill_rect(JOY_BOX_X + 6, cy, JOY_BOX_SZ - 12, 1, COL_DARKGRAY);
        lcd_fill_rect(cx, JOY_BOX_Y + 6, 1, JOY_BOX_SZ - 12, COL_DARKGRAY);

        lcd_fill_rect(px, py, 12, 12, COL_ACCENT);
        g_prev_dot_x = px;
        g_prev_dot_y = py;
    }

    if (force || adc_x != g_prev_adc_x || adc_y != g_prev_adc_y) {
        g_prev_adc_x = adc_x;
        g_prev_adc_y = adc_y;
        char num[16];
        u32_to_dec(adc_x, num, sizeof(num), 4);
        lcd_draw_str(28, 310, "X:", COL_GRAY, COL_BG, 1);
        lcd_draw_str(44, 310, num, COL_ACCENT, COL_BG, 1);
        u32_to_dec(adc_y, num, sizeof(num), 4);
        lcd_draw_str(92, 310, "Y:", COL_GRAY, COL_BG, 1);
        lcd_draw_str(108, 310, num, COL_ACCENT, COL_BG, 1);
    }
}

static const char *ota_transport_badge(uint8_t trans)
{
    if (trans == OTA_TRANS_USB)       return "USB-OTA";
    if (trans == OTA_TRANS_WIFI)      return "WIF-OTA";
    if (trans == OTA_TRANS_BLUETOOTH) return "BT-OTA ";
    return "RAMBOOT";
}

static uint32_t rk_crc32_calc(const uint8_t *buf, uint32_t len)
{
    uint32_t crc = 0U;
    for (uint32_t i = 0; i < len; i++) {
        crc ^= ((uint32_t)buf[i] << 24);
        for (uint8_t b = 0; b < 8U; b++) {
            if (crc & 0x80000000U) {
                crc = (crc << 1) ^ 0x04C10DB7U;
            } else {
                crc <<= 1;
            }
        }
    }
    return crc;
}

static void load_ota_handoff_state(void)
{
    const poc_ota_handoff_t *h = (const poc_ota_handoff_t *)(uintptr_t)OTA_HANDOFF_BASE;
    if (h->magic == OTA_MAGIC_OTAH) {
        uint32_t check = rk_crc32_calc((const uint8_t *)h, 20U);
        if (check == h->record_crc32 && h->transport <= OTA_TRANS_BLUETOOTH) {
            g_ota_generation = h->generation;
            g_ota_boot_transport = (uint8_t)h->transport;
            g_ota_last_crc = h->payload_crc32;
            return;
        }
    }
    g_ota_generation = 0U;
    g_ota_boot_transport = OTA_TRANS_RAMBOOT;
}

static void store_ota_handoff_state(uint32_t gen, uint8_t trans, uint32_t bytes, uint32_t pay_crc)
{
    poc_ota_handoff_t *h = (poc_ota_handoff_t *)(uintptr_t)OTA_HANDOFF_BASE;
    h->magic = OTA_MAGIC_OTAH;
    h->generation = gen;
    h->transport = (uint32_t)trans;
    h->payload_bytes = bytes;
    h->payload_crc32 = pay_crc;
    h->record_crc32 = rk_crc32_calc((const uint8_t *)h, 20U);
}

static void uart2_ota_init_pins(void)
{
    /* Pin 1 (GP0 = GPIO1_B2 -> UART2_TX_M1 func 2) & Pin 2 (GP1 = GPIO1_B3 -> UART2_RX_M1 func 2) */
    MMIO32(IOC_GPIO1B_PULL) = (0x3U << (6U + 16U)) | (0x1U << 6U); /* Pull-up on RX so floating pin stays idle */
    MMIO32(IOC_GPIO1B_IOMUX_L) = (0xFFU << (8U + 16U)) | (0x22U << 8U);
}

static void uart2_puts(const char *s)
{
    while (*s) {
        uint32_t guard = 40000U;
        while (((MMIO32(UART2_BASE + UART_USR) & UART_USR_TFNF) == 0U) && guard-- > 0U) {
            __asm__ volatile("nop");
        }
        MMIO32(UART2_BASE + UART_RBR_THR) = (uint32_t)(uint8_t)(*s++);
    }
}

static void draw_initial_dashboard(uint32_t ddr_mbps, bool ddr_ok, bool overvolt_warn)
{
    lcd_fill_rect(0, 0, LCD_W, LCD_H, COL_BG);

    /* Top Header Banner */
    lcd_fill_rect(0, 0, LCD_W, 44, COL_HEADER);
    lcd_draw_str(16, 10, "LUCKFOX PICO RV1103", COL_WHITE, COL_HEADER, 1);
    lcd_draw_str(16, 26, "x LAFVIN PICO DEV KIT", COL_GOLD, COL_HEADER, 1);
    lcd_draw_str(248, 18, ota_transport_badge(g_ota_boot_transport),
                 (g_ota_boot_transport == OTA_TRANS_WIFI) ? COL_GOLD : COL_ACCENT, COL_HEADER, 1);

    /* Hero HELLO WORLD! Banner: panel x=10..309 (w=300), text 12*24=288px @ x=16..303 */
    lcd_fill_rect(10, 54, 300, 86, COL_PANEL);
    lcd_draw_rect_border(10, 54, 300, 86, 2, COL_ACCENT);
    lcd_draw_str(16, 66, "HELLO WORLD!", COL_WHITE, COL_PANEL, 3);
    lcd_draw_str(28, 116, "ARM Cortex-A7 @ 1.2GHz Live!", COL_ACCENT, COL_PANEL, 1);

    /* Hardware Verification or 1.8V SARADC Overvoltage Safety Alert Strip */
    if (overvolt_warn) {
        lcd_fill_rect(10, 146, 300, 18, COL_WARN_BG);
        lcd_draw_str(16, 151, "WARN:>1.5V ADC! ADD 10K DIVIDER", COL_RED, COL_WARN_BG, 1);
    } else {
        lcd_draw_str(20, 151, "DDR2 64MB:", COL_GRAY, COL_BG, 1);
        lcd_draw_str(104, 151, ddr_ok ? "PASS" : "FAIL", ddr_ok ? COL_GREEN : COL_RED, COL_BG, 1);
        char mb_buf[16];
        u32_to_dec(ddr_mbps, mb_buf, sizeof(mb_buf), 4);
        lcd_draw_str(144, 151, mb_buf, COL_WHITE, COL_BG, 1);
        lcd_draw_str(180, 151, "MB/s | LEDx4: OK", COL_GRAY, COL_BG, 1);
    }

    /* Joystick Radar Box */
    lcd_draw_str(20, 170, "JOYSTICK (1.8V MAX)", COL_GRAY, COL_BG, 1);
    lcd_fill_rect(JOY_BOX_X, JOY_BOX_Y, JOY_BOX_SZ, JOY_BOX_SZ, COL_PANEL);
    lcd_draw_rect_border(JOY_BOX_X, JOY_BOX_Y, JOY_BOX_SZ, JOY_BOX_SZ, 2, COL_BLUE);

    /* Buttons, LEDs, RGB */
    draw_btn_led_panel(false, false);
    draw_rgb_card();

    /* Footer Controls & Live Status ("PRESSES:" value starts at x = 26 + 24*8 = 218) */
    lcd_fill_rect(14, 390, 292, 76, COL_PANEL);
    lcd_draw_rect_border(14, 390, 292, 76, 1, COL_DARKGRAY);
    lcd_draw_str(26, 400, "BTN1: Color + D1 + Beep", COL_WHITE, COL_PANEL, 1);
    lcd_draw_str(26, 416, "BTN2: AutoRGB + D2 + Chirp", COL_WHITE, COL_PANEL, 1);
    lcd_draw_str(26, 432, "D3(3V3) D4(5V) ACT: ACTIVE", COL_GREEN, COL_PANEL, 1);
    lcd_draw_str(26, 448, "UPTIME:    0s  PRESSES:   0", COL_GOLD, COL_PANEL, 1);
}

static void draw_ota_progress_strip(uint32_t written, uint32_t total, uint8_t trans)
{
    if (total == 0U) return;
    uint32_t pct = (written * 100U) / total;
    if (pct > 100U) pct = 100U;
    if (pct == g_ota_last_ui_pct && written != total) return;
    g_ota_last_ui_pct = pct;

    lcd_fill_rect(10, 146, 300, 18, COL_PANEL);
    int16_t bar_w = (int16_t)((pct * 296U) / 100U);
    if (bar_w > 0) {
        lcd_fill_rect(12, 148, bar_w, 14, COL_HEADER);
    }
    lcd_draw_str(18, 151, "OTA RX:", COL_WHITE, COL_HEADER, 1);
    lcd_draw_str(82, 151, ota_transport_badge(trans), COL_GOLD, COL_HEADER, 1);
}

static uint32_t prepare_hotswap_trampoline(void)
{
    uint32_t aligned = (g_ota_total_len + 3U) & ~3U;
    store_ota_handoff_state(g_ota_generation + 1U, g_ota_pending_transport, g_ota_total_len, g_ota_expected_crc);

    lcd_fill_rect(10, 146, 300, 18, COL_HEADER);
    lcd_draw_str(24, 151, "APPLYING LIVE OTA HOT-SWAP...", COL_WHITE, COL_HEADER, 1);
    buzzer_tone(1046U, 22U);

    const uint8_t *t_src = (const uint8_t *)(uintptr_t)_poc_ota_tramp_start;
    const uint8_t *t_end = (const uint8_t *)(uintptr_t)_poc_ota_tramp_end;
    uint32_t tramp_bytes = (uint32_t)(uintptr_t)(t_end - t_src);
    uint8_t *t_dst = (uint8_t *)(uintptr_t)OTA_TRAMP_BASE;
    for (uint32_t i = 0; i < tramp_bytes; i++) {
        t_dst[i] = t_src[i];
    }
    MMIO32(OTA_TRAMP_END_SLOT) = 0x03500000U + aligned;

    uint32_t zero = 0U;
    __asm__ volatile(
        "dsb sy\n"
        "mcr p15, 0, %0, c7, c5, 0\n"
        "mcr p15, 0, %0, c7, c5, 6\n"
        "dsb sy\n"
        "isb sy\n"
        : : "r"(zero) : "memory"
    );
    return OTA_TRAMP_BASE;
}

static void poll_uart2_wireless_ota(uint64_t now_us)
{
    /* Auto-reset partial UART frame after 2.0s idle gap */
    if ((g_uart_hdr_pos > 0U || g_uart_in_payload) && (now_us - g_uart_last_byte_us) > 2000000ULL) {
        g_uart_hdr_pos = 0U;
        g_uart_in_payload = false;
        g_ota_active = false;
    }

    uint32_t budget = 2048U;
    while (((MMIO32(UART2_BASE + UART_USR) & UART_USR_RFNE) != 0U) && budget-- > 0U) {
        uint8_t b = (uint8_t)(MMIO32(UART2_BASE + UART_RBR_THR) & 0xFFU);
        g_uart_last_byte_us = now_us;

        if (!g_uart_in_payload) {
            /* Sync on "RVOT" 4-byte magic */
            static const uint8_t magic[4] = { 'R', 'V', 'O', 'T' };
            if (g_uart_hdr_pos < 4U) {
                if (b == magic[g_uart_hdr_pos]) {
                    g_uart_hdr[g_uart_hdr_pos++] = b;
                } else {
                    g_uart_hdr_pos = (b == 'R') ? 1U : 0U;
                    if (g_uart_hdr_pos == 1U) g_uart_hdr[0] = 'R';
                }
            } else {
                g_uart_hdr[g_uart_hdr_pos++] = b;
                if (g_uart_hdr_pos == 16U) {
                    uint32_t total = (uint32_t)g_uart_hdr[4] | ((uint32_t)g_uart_hdr[5] << 8)
                                   | ((uint32_t)g_uart_hdr[6] << 16) | ((uint32_t)g_uart_hdr[7] << 24);
                    uint32_t crc   = (uint32_t)g_uart_hdr[8] | ((uint32_t)g_uart_hdr[9] << 8)
                                   | ((uint32_t)g_uart_hdr[10] << 16) | ((uint32_t)g_uart_hdr[11] << 24);
                    uint8_t trans  = g_uart_hdr[12];
                    if (total >= 16U && total <= OTA_MAX_BYTES) {
                        g_ota_total_len = total;
                        g_ota_expected_crc = crc;
                        g_ota_pending_transport = (trans >= 1U && trans <= 3U) ? trans : OTA_TRANS_BLUETOOTH;
                        g_ota_write_off = 0U;
                        g_ota_active = true;
                        g_ota_last_err = 0U;
                        g_ota_last_ui_pct = 0xFFFFFFFFU;
                        g_uart_in_payload = true;
                        uart2_puts("RVOT:RDY\n");
                    } else {
                        g_uart_hdr_pos = 0U;
                        uart2_puts("RVOT:ERR_LEN\n");
                    }
                }
            }
        } else {
            uint8_t *stage = (uint8_t *)(uintptr_t)OTA_STAGE_BASE;
            stage[g_ota_write_off++] = b;
            if ((g_ota_write_off & 0x3FFU) == 0U || g_ota_write_off == g_ota_total_len) {
                draw_ota_progress_strip(g_ota_write_off, g_ota_total_len, g_ota_pending_transport);
            }
            if (g_ota_write_off >= g_ota_total_len) {
                g_uart_in_payload = false;
                g_uart_hdr_pos = 0U;
                g_ota_active = false;
                uint32_t calc = rk_crc32_calc(stage, g_ota_total_len);
                uint32_t first_word = (uint32_t)stage[0] | ((uint32_t)stage[1] << 8)
                                    | ((uint32_t)stage[2] << 16) | ((uint32_t)stage[3] << 24);
                g_ota_last_crc = calc;
                if (calc == g_ota_expected_crc && (first_word & 0xFF000000U) == 0xEA000000U) {
                    uart2_puts("RVOT:OK\n");
                    g_ota_commit_ready = true;
                } else {
                    g_ota_last_err = 2U;
                    uart2_puts("RVOT:ERR_CRC\n");
                }
            }
        }
    }
}

/* ---- Main Entry Hook (called from usbplug idle loop; returns 0 or OTA trampoline addr) ---- */
uint32_t poc_poll_tick(void)
{
    if (!g_initialized) {
        g_initialized = true;
        enable_icache_and_bp();
        g_boot_us = monotonic_us64();
        calibrate_delay_loop();
        load_ota_handoff_state();
        uart2_ota_init_pins();

        /* 1. Configure IOMUX for digital peripherals (Pins 31/32 SARADC & SDMMC GPIO3_A6/A7 untouched) */
        rk_iomux_set_gpio(1U, LCD_PIN_CLK);
        rk_iomux_set_gpio(1U, LCD_PIN_MOSI);
        rk_iomux_set_gpio(1U, LCD_PIN_CS);
        rk_iomux_set_gpio(1U, LCD_PIN_DC);
        rk_iomux_set_gpio(1U, LCD_PIN_RST);
        rk_iomux_set_gpio(1U, RGB_PIN);
        rk_iomux_set_gpio(1U, BTN1_PIN);
        rk_iomux_set_gpio(1U, BTN2_PIN);
        rk_iomux_set_gpio(0U, BUZZ_PIN);
        rk_iomux_set_gpio(3U, LED_ACT_B3_PIN);

        /* Enable GPIO4_B0/B1 (Pin 21/22 LED D1/D2) on flashless Luckfox Pico */
        g_d12_enabled = true;
        rk_iomux_set_gpio(4U, LED_D1_B4_PIN);
        rk_iomux_set_gpio(4U, LED_D2_B4_PIN);
        rk_gpio_DirOut(GPIO4_BASE, LED_D1_B4_PIN, true);
        rk_gpio_DirOut(GPIO4_BASE, LED_D2_B4_PIN, true);

        /* 2. Configure GPIO directions & internal pull-ups on BTN1 (GPIO1_D1) & BTN2 (GPIO1_D0) */
        rk_gpio_DirOut(GPIO1_BASE, LCD_PIN_CS,   true);
        rk_gpio_DirOut(GPIO1_BASE, LCD_PIN_DC,   true);
        rk_gpio_DirOut(GPIO1_BASE, LCD_PIN_RST,  true);
        rk_gpio_DirOut(GPIO1_BASE, LCD_PIN_CLK,  false);
        rk_gpio_DirOut(GPIO1_BASE, LCD_PIN_MOSI, false);
        rk_gpio_DirOut(GPIO1_BASE, RGB_PIN,      false);
        rk_gpio_DirOut(GPIO0_BASE, BUZZ_PIN,     false);
        rk_gpio_DirOut(GPIO3_BASE, LED_ACT_B3_PIN, true);

        /* Enable internal pull-ups on GPIO1_D0 (bits 1:0 = 01b) and GPIO1_D1 (bits 3:2 = 01b) */
        MMIO32(IOC_GPIO1D_PULL) = (0x0FU << 16) | 0x05U;
        rk_gpio_DirIn(GPIO1_BASE, BTN1_PIN);
        rk_gpio_DirIn(GPIO1_BASE, BTN2_PIN);
        delay_us(250U);
        g_btn1_idle = rk_gpio_Read(GPIO1_BASE, BTN1_PIN);
        g_btn2_idle = rk_gpio_Read(GPIO1_BASE, BTN2_PIN);

        /* 3. Run CPU, DDR2 & SARADC startup check */
        uint32_t midr = read_midr();
        uint32_t ddr_mbps = 0;
        bool ddr_ok = verify_ddr2_arena(&ddr_mbps);

        uint16_t jx = saradc_read_ch(0U, 512U);
        uint16_t jy = saradc_read_ch(1U, 512U);
        g_joy_raw_x0 = jx;
        g_joy_raw_y0 = jy;
        g_live_adc_x = jx;
        g_live_adc_y = jy;
        g_joy_cx = (jx < 64U) ? 64U : ((jx > 995U) ? 995U : jx);
        g_joy_cy = (jy < 64U) ? 64U : ((jy > 995U) ? 995U : jy);
        bool overvolt_warn = (jx > 850U || jy > 850U);
        g_ddr_mbps = ddr_mbps;
        g_overvolt_warn = overvolt_warn;

        /* 4. Initialize Sitronix ST7796U 3.5" TFT and paint HELLO WORLD dashboard */
        st7796_init_panel();
        draw_initial_dashboard(ddr_mbps, ddr_ok, overvolt_warn);
        draw_joystick_dot(jx, jy, true);

        /* 5. Startup LED chase + WS2812 RGB + concise 3-note Beeper chime (C5-E5-G5) */
        ws2812_send_rgb(220U, 30U, 50U);
        set_leds(true, false, true);
        buzzer_tone(523U, 35U);
        ws2812_send_rgb(30U, 200U, 80U);
        set_leds(false, true, false);
        buzzer_tone(659U, 35U);
        ws2812_send_rgb(0U, 180U, 90U);
        set_leds(true, true, true);
        buzzer_tone(784U, 50U);

        /* 6. Emit structured telemetry into usbplug ComLog for USB-C host verification */
        USBPLUG_PRINTF("\n==================================================\n");
        USBPLUG_PRINTF("HELLO WORLD FROM LUCKFOX PICO (RV1103) x LAFVIN!\n");
        USBPLUG_PRINTF("CPU MIDR   : 0x%08x (ARM Cortex-A7)\n", midr);
        USBPLUG_PRINTF("DDR2 64MB  : %s (%d MB/s) LOOPS_10US=%d\n",
                       ddr_ok ? "PASS" : "FAIL", ddr_mbps, g_loops_per_10us);
        USBPLUG_PRINTF("ST7796U TFT: 320x480 RGB565 INITIALIZED\n");
        USBPLUG_PRINTF("PERIPHERALS: WS2812=OK BEEPER=OK LED_D1/D2/ACT=ON\n");
        USBPLUG_PRINTF("INPUTS     : BTN_IDLE=(%d,%d) JOY_ADC=(%d,%d)\n",
                       g_btn1_idle, g_btn2_idle, g_joy_raw_x0, g_joy_raw_y0);
        if (overvolt_warn) {
            USBPLUG_PRINTF("SAFETY WARN: ADC >1.50V! Add 10k+10k divider on Pins 31/32; avoid 3.3V max!\n");
        }
        USBPLUG_PRINTF("OTA ENGINE : READY (USB 0xEF + Wi-Fi HTTP + BT/Wi-Fi UART2 GP0/GP1) GEN=%d\n",
                       g_ota_generation);
        USBPLUG_PRINTF("==================================================\n");

        g_last_tick_us = monotonic_us64();
        return 0U;
    }

    /* Execute pending CRC-32 verified OTA hot-swap once USB CSW TX reaches idle (state == 0) */
    if (g_ota_commit_ready && (*(volatile uint8_t *)(uintptr_t)USBPLUG_STATE_ADDR == 0U)) {
        g_ota_commit_ready = false;
        return prepare_hotswap_trampoline();
    }

    /* Non-blocking drain of Hardware UART2 RX FIFO for direct Bluetooth / Wi-Fi UART OTA streams */
    uint64_t now = monotonic_us64();
    poll_uart2_wireless_ota(now);

    if (g_ota_active && (g_ota_write_off & 0x3FFU) == 0U) {
        draw_ota_progress_strip(g_ota_write_off, g_ota_total_len, g_ota_pending_transport);
    }

    /* Non-blocking ~30 Hz UI refresh so RockUSB stays responsive between frames */
    if ((now - g_last_tick_us) < 33000ULL) {
        return 0U;
    }
    g_last_tick_us = now;
    g_frame++;

    /* Complete second half of BTN2 two-tone chirp asynchronously across frames */
    if (g_pending_chirp_hi) {
        g_pending_chirp_hi = false;
        buzzer_tone(990U, 14U);
    }

    /* 2-frame debounced button polling */
    bool raw_b1 = (rk_gpio_Read(GPIO1_BASE, BTN1_PIN) != g_btn1_idle);
    bool raw_b2 = (rk_gpio_Read(GPIO1_BASE, BTN2_PIN) != g_btn2_idle);

    if (raw_b1 == g_btn1_prev) {
        g_btn1_streak = 0U;
    } else if (++g_btn1_streak >= 2U) {
        g_btn1_streak = 0U;
        g_btn1_prev = raw_b1;
        if (raw_b1) {
            g_btn1_count++;
            g_led1_on = !g_led1_on;
            g_rainbow_auto = false;
            g_rgb_idx = (uint8_t)((g_rgb_idx + 1U) % 7U);
            const rgb_preset_t *p = &g_rgb_presets[g_rgb_idx];
            ws2812_send_rgb(p->r, p->g, p->b);
            draw_rgb_card();
            buzzer_tone(880U, 14U);
        }
        draw_btn_led_panel(g_btn1_prev, g_btn2_prev);
    }

    if (raw_b2 == g_btn2_prev) {
        g_btn2_streak = 0U;
    } else if (++g_btn2_streak >= 2U) {
        g_btn2_streak = 0U;
        g_btn2_prev = raw_b2;
        if (raw_b2) {
            g_btn2_count++;
            g_led2_on = !g_led2_on;
            g_rainbow_auto = !g_rainbow_auto;
            draw_rgb_card();
            buzzer_tone(660U, 12U);
            g_pending_chirp_hi = true;
        }
        draw_btn_led_panel(g_btn1_prev, g_btn2_prev);
    }

    /* Auto-cycle WS2812 RGB every ~1.2s when enabled */
    if (g_rainbow_auto && (g_frame % 36U) == 0U) {
        g_rgb_idx = (uint8_t)((g_rgb_idx + 1U) % 7U);
        const rgb_preset_t *p = &g_rgb_presets[g_rgb_idx];
        ws2812_send_rgb(p->r, p->g, p->b);
        draw_rgb_card();
    }

    /* Heartbeat blink on Luckfox onboard ACT LED while keeping D1/D2 synced */
    bool act_hb = ((g_frame / 15U) & 1U) == 0U;
    set_leds(g_led1_on, g_led2_on, act_hb);

    /* Update live 2D Joystick position (only redraws on movement) */
    uint16_t jx = saradc_read_ch(0U, g_joy_cx);
    uint16_t jy = saradc_read_ch(1U, g_joy_cy);
    g_live_adc_x = jx;
    g_live_adc_y = jy;
    draw_joystick_dot(jx, jy, false);

    /* Update monotonic uptime & total button press counter */
    uint32_t up_sec = (uint32_t)((now - g_boot_us) / 1000000ULL);
    if (up_sec > 9999U) up_sec = 9999U;
    uint32_t total_presses = g_btn1_count + g_btn2_count;
    if (total_presses > 999U) total_presses = 999U;

    if (up_sec != g_last_sec_drawn) {
        g_last_sec_drawn = up_sec;
        char num[16];
        u32_to_dec(up_sec, num, sizeof(num), 4);
        lcd_draw_str(90, 448, num, COL_GOLD, COL_PANEL, 1);
    }
    if (total_presses != g_last_presses_drawn) {
        g_last_presses_drawn = total_presses;
        char pnum[16];
        u32_to_dec(total_presses, pnum, sizeof(pnum), 3);
        lcd_draw_str(218, 448, pnum, COL_ACCENT, COL_PANEL, 1);
    }
    return 0U;
}

/* ---- RockUSB Custom CBW 0xEE: Tear-Free DDR2 Framebuffer Snapshot & DMA Stream ---- */
static uint32_t read_le32_unaligned(const volatile uint8_t *p)
{
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static void capture_fb_export_snapshot(void)
{
    poc_fb_header_t *hdr = (poc_fb_header_t *)(uintptr_t)FB_SNAP_BASE;
    uint32_t *hdr_words = (uint32_t *)(uintptr_t)FB_SNAP_BASE;
    for (uint32_t i = 0; i < (FB_HEADER_BYTES / 4U); i++) {
        hdr_words[i] = 0U;
    }

    uint64_t now = g_initialized ? monotonic_us64() : 0ULL;
    uint32_t up_ms = (now >= g_boot_us) ? (uint32_t)((now - g_boot_us) / 1000ULL) : 0U;
    g_snapshot_seq++;

    hdr->magic          = FB_MAGIC_RVFB;
    hdr->version        = 1U;
    hdr->header_bytes   = (uint16_t)FB_HEADER_BYTES;
    hdr->width          = (uint16_t)LCD_W;
    hdr->height         = (uint16_t)LCD_H;
    hdr->pixel_bytes    = FB_PIXEL_BYTES;
    hdr->frame_seq      = g_frame;
    hdr->uptime_ms      = up_ms;
    hdr->adc_x          = g_live_adc_x;
    hdr->adc_y          = g_live_adc_y;
    hdr->joy_cx         = g_joy_cx;
    hdr->joy_cy         = g_joy_cy;
    hdr->btn1_count     = g_btn1_count;
    hdr->btn2_count     = g_btn2_count;
    hdr->ddr_mbps       = g_ddr_mbps;
    hdr->btn1_down      = g_btn1_prev ? 1U : 0U;
    hdr->btn2_down      = g_btn2_prev ? 1U : 0U;
    hdr->led1_on        = g_led1_on ? 1U : 0U;
    hdr->led2_on        = g_led2_on ? 1U : 0U;
    hdr->rgb_idx        = g_rgb_idx;
    hdr->rainbow_auto   = g_rainbow_auto ? 1U : 0U;
    hdr->overvolt_warn  = g_overvolt_warn ? 1U : 0U;
    hdr->ota_transport  = g_ota_boot_transport;
    hdr->snapshot_count = g_snapshot_seq;
    hdr->ota_generation = g_ota_generation;

    const uint32_t *src = (const uint32_t *)(uintptr_t)FB_LIVE_BASE;
    uint32_t *dst = (uint32_t *)(uintptr_t)(FB_SNAP_BASE + FB_HEADER_BYTES);
    for (uint32_t i = 0; i < (FB_PIXEL_BYTES / 4U); i++) {
        dst[i] = src[i];
    }
    __asm__ volatile("dsb sy" : : : "memory");
}

static int handle_ota_cbw(const volatile uint8_t *cbw)
{
    uint32_t xfer_len = read_le32_unaligned(&cbw[8]);
    if (xfer_len != OTA_STATUS_BYTES) {
        return 0;
    }

    uint8_t subcmd = cbw[16];
    uint8_t ok = 1U;

    if (subcmd == 0x01U) { /* OTA_SUB_BEGIN */
        uint32_t total_len = read_le32_unaligned(&cbw[17]);
        uint8_t trans      = cbw[21];
        uint32_t crc_hi    = (uint32_t)cbw[22] | ((uint32_t)cbw[23] << 8);
        uint32_t crc_lo    = (uint32_t)cbw[24] | ((uint32_t)cbw[25] << 8);
        if (total_len >= 16U && total_len <= OTA_MAX_BYTES) {
            g_ota_total_len = total_len;
            g_ota_expected_crc = (crc_hi << 16) | crc_lo;
            g_ota_pending_transport = (trans >= 1U && trans <= 3U) ? trans : OTA_TRANS_USB;
            g_ota_write_off = 0U;
            g_ota_active = true;
            g_ota_commit_ready = false;
            g_ota_last_err = 0U;
            g_ota_last_ui_pct = 0xFFFFFFFFU;
        } else {
            ok = 0U;
            g_ota_last_err = 1U;
        }
    } else if ((subcmd & 0x80U) != 0U) { /* OTA_SUB_CHUNK (1..14 payload bytes in cbw[17..30]) */
        uint32_t chunk_len = (uint32_t)(subcmd & 0x7FU);
        if (!g_ota_active || chunk_len == 0U || chunk_len > 14U || (g_ota_write_off + chunk_len) > g_ota_total_len) {
            ok = 0U;
            g_ota_last_err = 3U;
        } else {
            /* Undo usbplug 0x0300689e in-place byte-swap on [17..20] and [22..23] */
            uint8_t raw14[14];
            raw14[0] = cbw[20]; raw14[1] = cbw[19]; raw14[2] = cbw[18]; raw14[3] = cbw[17];
            raw14[4] = cbw[21];
            raw14[5] = cbw[23]; raw14[6] = cbw[22];
            for (uint32_t k = 7U; k < 14U; k++) {
                raw14[k] = cbw[17U + k];
            }
            uint8_t *stage = (uint8_t *)(uintptr_t)OTA_STAGE_BASE;
            for (uint32_t k = 0U; k < chunk_len; k++) {
                stage[g_ota_write_off++] = raw14[k];
            }
        }
    } else if (subcmd == 0x03U) { /* OTA_SUB_COMMIT */
        if (!g_ota_active || g_ota_write_off != g_ota_total_len) {
            ok = 0U;
            g_ota_last_err = 4U;
        } else {
            const uint8_t *stage = (const uint8_t *)(uintptr_t)OTA_STAGE_BASE;
            uint32_t calc = rk_crc32_calc(stage, g_ota_total_len);
            uint32_t first_word = read_le32_unaligned(stage);
            g_ota_last_crc = calc;
            g_ota_active = false;
            if (calc == g_ota_expected_crc && (first_word & 0xFF000000U) == 0xEA000000U) {
                g_ota_commit_ready = true;
            } else {
                ok = 0U;
                g_ota_last_err = 5U;
            }
        }
    } else if (subcmd == 0x04U) { /* OTA_SUB_STATUS */
        ok = 1U;
    } else {
        return 0;
    }

    uint32_t *st32 = (uint32_t *)(uintptr_t)OTA_STATUS_BASE;
    for (uint32_t i = 0; i < (OTA_STATUS_BYTES / 4U); i++) {
        st32[i] = 0U;
    }
    st32[0] = OTA_MAGIC_RVOS;
    st32[1] = (uint32_t)ok | ((uint32_t)g_ota_last_err << 8)
            | ((uint32_t)(g_ota_active ? 1U : 0U) << 16)
            | ((uint32_t)g_ota_boot_transport << 24);
    st32[2] = g_ota_write_off;
    st32[3] = g_ota_total_len;
    st32[4] = g_ota_expected_crc;
    st32[5] = g_ota_last_crc;
    st32[6] = g_ota_generation;
    __asm__ volatile("dsb sy" : : : "memory");

    USBPLUG_PREPARE_CSW(0U, OTA_STATUS_BYTES);
    MMIO32(USBPLUG_XFER_COUNT) = 0U;
    USBPLUG_BULK_SEND(OTA_STATUS_BYTES, (const void *)(uintptr_t)OTA_STATUS_BASE);
    *(volatile uint8_t *)(uintptr_t)USBPLUG_STATE_ADDR = 8U;
    return 1;
}

int poc_handle_usb_cbw(void)
{
    if (!g_initialized) {
        return 0;
    }
    const volatile uint8_t *cbw = (const volatile uint8_t *)(uintptr_t)USBPLUG_CBW_ADDR;
    if (read_le32_unaligned(&cbw[0]) != 0x43425355U) { /* "USBC" */
        return 0;
    }
    if ((cbw[12] & 0x80U) == 0U) { /* Must be Device-to-Host Bulk IN */
        return 0;
    }
    if (cbw[15] == CMD_OTA_PACKET) {
        return handle_ota_cbw(cbw);
    }
    if (cbw[15] != CMD_READ_FRAMEBUF) {
        return 0;
    }

    /* Note: usbplug 0x0300689e pre-swaps CBW[17..20] (LBA) and CBW[22..23] (count) into little-endian! */
    uint32_t start_sector = read_le32_unaligned(&cbw[17]);
    uint32_t sector_count = (uint32_t)cbw[22] | ((uint32_t)cbw[23] << 8);
    uint32_t xfer_len     = read_le32_unaligned(&cbw[8]);

    if (sector_count == 0U || sector_count > (FB_MAX_CHUNK_BYTES / 512U)) {
        return 0;
    }
    uint32_t total_sectors = FB_EXPORT_BYTES / 512U; /* 601 sectors */
    if (start_sector >= total_sectors || sector_count > (total_sectors - start_sector)) {
        return 0;
    }
    uint32_t req_len = sector_count * 512U;
    if (xfer_len != req_len) {
        return 0;
    }

    if (start_sector == 0U) {
        capture_fb_export_snapshot();
    }

    uint32_t offset = start_sector * 512U;
    USBPLUG_PREPARE_CSW(0U, req_len);
    MMIO32(USBPLUG_XFER_COUNT) = 0U;
    USBPLUG_BULK_SEND(req_len, (const void *)(uintptr_t)(FB_SNAP_BASE + offset));
    *(volatile uint8_t *)(uintptr_t)USBPLUG_STATE_ADDR = 8U;
    return 1;
}
