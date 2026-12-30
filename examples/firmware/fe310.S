/* Simulform. HiFive1 (FE310): GPIO16 -> R -> GPIO18, C to ground.
 * GPIO17 marks the high-input interrupt. CLINT ticks at 62 MHz in Renode's
 * FE310 description. Adjust counts when targeting a different time base.
 */
.section .text.start,"ax",@progbits
.option norvc
.option norelax
.balign 4
.globl Reset
Reset:
    la t0, trap
    csrw mtvec, t0
    li s0, 0x10012000          /* GPIO */
    li s1, 0x40000             /* input 18 */
    li s2, 0x02000000          /* CLINT */
    li s3, 0x0c200004          /* PLIC claim and complete */
    sw s1, 4(s0)
    li t0, 0x30000
    sw t0, 8(s0)
    sw zero, 12(s0)
    sw s1, 28(s0)
    sw s1, 36(s0)
    sw s1, 24(s0)
    sw s1, 32(s0)
    li t0, 0x0c000068          /* PLIC priority GPIO18 = source 26 */
    li t1, 1
    sw t1, 0(t0)
    li t0, 0x0c002000
    li t1, 0x4000000
    sw t1, 0(t0)
    sw zero, -4(s3)
    li t0, 0x880
    csrw mie, t0
    jal ra, arm_timer
    csrsi mstatus, 8
idle:
    wfi
    j idle

arm_timer:
    li t0, 0x0200bff8
    lw t1, 0(t0)
    addi t1, t1, 620
    li t0, 0x02004000
    sw t1, 0(t0)
    sw zero, 4(t0)
    ret

.balign 4
trap:
    csrr t0, mcause
    li t1, 0x80000007
    beq t0, t1, timer
    li t1, 0x8000000b
    bne t0, t1, stop
    lw t2, 0(s3)
    lw t0, 0(s0)
    and t0, t0, s1
    sw s1, 28(s0)
    sw s1, 36(s0)
    sw t2, 0(s3)
    beqz t0, falling
    li t0, 0x20000
    sw t0, 12(s0)
    mret
falling:
    jal ra, arm_timer
    mret
timer:
    li t0, 0x02004000
    li t1, -1
    sw t1, 4(t0)
    li t0, 0x10000
    sw t0, 12(s0)
    mret
stop:
    j stop
.global _start
.set _start, Reset
