/* Simulform. Bare metal STM32F407 loop: PA6 -> R -> PA0, C from PA0 to GND.
 * PA7 marks a serviced high input. SysTick re-arms after a falling edge.
 * Run under the documented 72 MHz virtual SysTick. Uses only Thumb-1 opcodes.
 */
.syntax unified
.thumb
.cpu cortex-m4
.section .text.start,"ax",%progbits
.balign 4
.global vectors
vectors:
    .word 0x20010000
    .word Reset
    .rept 13
    .word stop
    .endr
    .word tick
    .rept 6
    .word stop
    .endr
    .word input_change

.thumb_func
.global Reset
Reset:
    ldr r0, =0x40023830        /* RCC AHB1ENR */
    movs r1, #1
    str r1, [r0]
    ldr r2, [r0]
    ldr r0, =0x40020000        /* GPIOA */
    ldr r2, =0xa8005000        /* outputs 6 and 7, keep SWD mode */
    str r2, [r0]
    movs r2, #0
    str r2, [r0, #20]
    ldr r0, =0x40013c00        /* EXTI0 defaults to PA0 */
    str r1, [r0, #20]          /* PR */
    str r1, [r0, #8]           /* RTSR */
    str r1, [r0, #12]          /* FTSR */
    str r1, [r0, #0]           /* IMR */
    ldr r0, =0xe000e100        /* NVIC IRQ6 */
    movs r1, #64
    str r1, [r0]
    ldr r0, =0xe000e010
    ldr r1, =719
    str r1, [r0, #4]
    str r2, [r0, #8]
    movs r1, #7
    str r1, [r0]
idle:
    wfi
    b idle

.thumb_func
tick:
    ldr r0, =0xe000e010
    movs r1, #0
    str r1, [r0]
    ldr r0, =0x40020000
    movs r1, #64               /* start charging */
    str r1, [r0, #20]
    bx lr

.thumb_func
input_change:
    ldr r0, =0x40013c00
    movs r1, #1
    str r1, [r0, #20]
    ldr r0, =0x40020000
    ldr r2, [r0, #16]
    tst r2, r1
    beq rearm
    movs r1, #128              /* stop charging and assert PA7 */
    str r1, [r0, #20]
    bx lr
rearm:
    ldr r0, =0xe000e010
    movs r1, #7
    str r1, [r0, #8]
    str r1, [r0]
    bx lr

.thumb_func
stop:
    b stop
.ltorg
.global _start
.thumb_set _start, Reset
