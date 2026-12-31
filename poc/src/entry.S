    .syntax unified
    .arch armv7-a
    .arm

    .section .text.entry, "ax"
    .global _poc_start
    .type _poc_start, %function

/*
 * Entered from usbplug's main USB polling loop (0x03006ea4 hook) via Thumb-2 BLX.
 * Preserves caller registers, forwards 0x0300a4ac's r0 return value, guarantees
 * 8-byte AAPCS stack alignment, zeroes .bss once, and invokes C poc_poll_tick().
 */
_poc_start:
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
    /* Defensively enforce 8-byte AAPCS stack alignment across C call */
    mov     r4, sp
    bic     sp, sp, #7
    bl      poc_poll_tick
    mov     sp, r4

    pop     {r0-r12, lr}
    bx      lr

    .section .data
    .align 2
__bss_init_done:
    .word   0
