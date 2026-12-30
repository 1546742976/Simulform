/* ESP32 (Xtensa LX6), CPU0 bare metal.
 * GPIO2 -> R -> GPIO4, C to ground. GPIO18 confirms an input interrupt.
 * Place image in IRAM and direct both level-1 exception vectors here.
 */
.section .text.start,"ax",@progbits
.align 4
.global _start, Reset
_start:
Reset:
    j boot
    .literal_position
boot:
    movi a2, 0x3ff44000
    movi a3, 0x3ff49000
    movi a4, 0x3ff00000
    movi a5, 0x40080000
    wsr.vecbase a5
    movi a5, 0x2000
    s32i a5, a3, 0x40
    s32i a5, a3, 0x70
    movi a5, 0x2200
    s32i a5, a3, 0x48
    movi a6, 0x3ff44500
    movi a5, 256
    s32i a5, a6, 0x38
    s32i a5, a6, 0x78
    movi a7, 0x40000
    movi a8, 4
    movi a9, 16
    movi a10, 0
    or a5, a7, a8
    s32i a5, a2, 0x20
    s32i a10, a2, 0x04
    movi a5, 0x2180
    s32i a5, a2, 0x98
    s32i a9, a2, 0x4c
    s32i a10, a4, 0x15c
    movi a5, 1
    wsr.intenable a5
    movi a11, 1000
    wsr.ps a10
    rsync
    movi a12, 0
rearm:
    rsr.ccount a5
    add a6, a5, a11
wait_clock:
    rsr.ccount a5
    bltu a5, a6, wait_clock
    s32i a8, a2, 0x04
    bnez a12, irq_return
idle:
    waiti 0
    j idle

handler:
    l32i a5, a2, 0x3c
    and a5, a5, a9
    s32i a9, a2, 0x4c
    movi a12, 1
    beqz a5, rearm
    s32i a7, a2, 0x04
irq_return:
    memw
    rfe

.org 0x300
    j handler
.org 0x340
    j handler
