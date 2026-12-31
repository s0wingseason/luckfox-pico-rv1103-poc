OUTPUT_FORMAT("elf32-littlearm", "elf32-littlearm", "elf32-littlearm")
OUTPUT_ARCH(arm)
ENTRY(_poc_start)

/*
 * Relocated at boot from staging 0x00010020 to 0x03500000 (53 MB mark in 64 MB DDR2),
 * completely above usbplug (.text/.data/.bss/stacks end < 0x034e0000) and within
 * direct 4-byte Thumb-2 BLX (+/-16 MB) range of usbplug's 0x03006ea4 idle hook.
 */
MEMORY
{
    RAM (rwx) : ORIGIN = 0x03500000, LENGTH = 128K
}

SECTIONS
{
    .text 0x03500000 : {
        KEEP(*(.text.entry))
        *(.text*)
        . = ALIGN(4);
    } > RAM

    .rodata : {
        *(.rodata*)
        . = ALIGN(4);
    } > RAM

    .data : {
        *(.data*)
        . = ALIGN(4);
    } > RAM

    .bss (NOLOAD) : {
        __bss_start = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(8);
        __bss_end = .;
    } > RAM
}
