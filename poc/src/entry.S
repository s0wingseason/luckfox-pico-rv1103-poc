    .syntax unified
    .arch armv7-a
    .arm

    .section .text.entry, "ax"
    .global _poc_start
    .global _poc_usb_hook
    .global _poc_ota_tramp_start
    .global _poc_ota_tramp_end
    .type _poc_start, %function
    .type _poc_usb_hook, %function

/*
 * Fixed 2-entry vector table at 0x03500000:
 *   +0x00 (0x03500000): _poc_start    — called from usbplug idle loop (0x03006ea4 Thumb-2 BLX)
 *   +0x04 (0x03500004): _poc_usb_hook — called from usbplug unknown-CBW fallback (0x03006618 Thumb-2 BLX)
 */
_poc_start:
    b       _poc_idle_body
_poc_usb_hook:
    b       _poc_usb_cbw_body

_poc_idle_body:
    push    {r0-r12, lr}

    /* Call original usbplug idle helper at 0x0300a4ac (Thumb) and preserve its r0 return */
    ldr     r12, =0x0300a4ad
    blx     r12
    str     r0, [sp, #0]

    /* Zero .bss once on first entry (unsigned comparison) */
    ldr     r0, =__bss_init_done
    ldr     r1, [r0]
    cmp     r1, #0
    bne     1f
    mov     r1, #1
    str     r1, [r0]

    ldr     r2, =__bss_start
    ldr     r3, =__bss_end
    mov     r4, #0
2:
    cmp     r2, r3
    strlo   r4, [r2], #4
    blo     2b

1:
    /* Defensively enforce 8-byte AAPCS stack alignment across C call.
     * poc_poll_tick() returns 0 normally, or 0x03780000 when a CRC-32 verified
     * OTA firmware image (USB / Wi-Fi / Bluetooth) is staged and ready to hot-swap! */
    mov     r4, sp
    bic     sp, sp, #7
    bl      poc_poll_tick
    mov     sp, r4
    cmp     r0, #0
    beq     3f

    ldr     r1, =0x03700000
    ldr     r2, =0x03500000
    ldr     r3, [r0, #0x100]
    bx      r0

3:
    pop     {r0-r12, lr}
    bx      lr

/*
 * Position-independent ARM32 hot-swap stub copied to 0x03780000 before execution.
 * Overwrites [0x03500000 .. r3) from 0x03700000, flushes ARMv7 I-cache & branch predictor,
 * restores exact CPSR, and returns directly to usbplug without touching old code frames.
 */
_poc_ota_tramp_start:
    mrs     r5, cpsr
    cpsid   if
4:
    cmp     r2, r3
    ldrlo   r4, [r1], #4
    strlo   r4, [r2], #4
    blo     4b

    mov     r4, #0
    dsb     sy
    mcr     p15, 0, r4, c7, c5, 0
    mcr     p15, 0, r4, c7, c5, 6
    dsb     sy
    isb     sy
    msr     cpsr_c, r5
    pop     {r0-r12, lr}
    bx      lr
_poc_ota_tramp_end:

/*
 * Entered from usbplug CBW switch fallback at 0x03006618 via Thumb-2 BLX (lr = 0x0300661d).
 * If C poc_handle_usb_cbw() returns non-zero (handled custom opcode 0xEE / 0xEF), advances lr by
 * +0x10c -> 0x03006729 (`0x03006728: pop.w {r4, r5, r6, r7, r8, r9, r10, pc}`).
 * Otherwise executes displaced `movs r1, #0; movs r0, #1` and returns to 0x0300661d (`b 0x3006760`).
 */
_poc_usb_cbw_body:
    push    {r2-r12, lr}
    ldr     r0, =__bss_init_done
    ldr     r1, [r0]
    cmp     r1, #0
    beq     _cbw_unhandled_pop

    mov     r4, sp
    bic     sp, sp, #7
    bl      poc_handle_usb_cbw
    mov     sp, r4
    cmp     r0, #0
    beq     _cbw_unhandled_pop

    pop     {r2-r12, lr}
    add     lr, lr, #0x10c
    bx      lr

_cbw_unhandled_pop:
    pop     {r2-r12, lr}
    mov     r1, #0
    mov     r0, #1
    bx      lr

    .section .data
    .align 2
__bss_init_done:
    .word   0
