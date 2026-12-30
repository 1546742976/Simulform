ENTRY(Reset)
PHDRS { program PT_LOAD FLAGS(5); }
SECTIONS
{
    . = BASE_ADDRESS;
    .text : { KEEP(*(.text.start)) *(.text*) *(.rodata*) } :program
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.eh_frame*) *(.comment) }
}
