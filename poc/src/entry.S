    .syntax unified
    .arch armv7-a
    .arm

    .section .text.entry, "ax"
    .global _poc_start
    .type _poc_start, %function

/*
 * Entered from usbplug's main USB polling loop (0x03006ea4 hook) via Thumb->ARM bx.
 * Preserves all caller registers, invokes original 0x0300a4ac helper first,
 * then calls our C poc_poll_tick(), and returns cleanly to usbplug (0x03006ea8).
 */
_poc_start:
    push    {r0-r12, lr}

    /* Call original usbplug idle helper at 0x0300a4ac (Thumb) */
    ldr     r12, =0x0300a4ad
    blx     r12

    /* Zero .bss once on first entry */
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
    strlt   r4, [r2], #4
    blt     2b

1:
    /* Call our C interactive LAFVIN + Hello World tick */
    bl      poc_poll_tick

    pop     {r0-r12, lr}
    bx      lr

    .section .data
    .align 2
__bss_init_done:
    .word   0
