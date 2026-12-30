/* ESP32-C3. GPIO18 charges the capacitor, GPIO4 senses it, GPIO19 marks response.
 * Runs from IRAM. The virtual cycle counter sets the rearm interval.
 */
.section .text.start,"ax",@progbits
.option norvc
.option norelax
.balign 4
.global _start, Reset
_start:
Reset:
    csrci mstatus, 8
    la t0, vect
    ori t0, t0, 1
    csrw mtvec, t0
    li s0, 0x60004000
    li s1, 0x600c2000
    li s3, 16
    li t0, 0x60009000
    li t1, 0x1000
    sw t1, 0x4c(t0)
    sw t1, 0x50(t0)
    li t1, 0x1200
    sw t1, 0x14(t0)
    li t0, 128
    sw t0, 0x59c(s0)
    sw t0, 0x5a0(s0)
    li t0, 0xc0000
    sw t0, 32(s0)
    sw zero, 4(s0)
    li t0, 0x2180
    sw t0, 0x84(s0)
    sw s3, 0x4c(s0)
    li t0, 1
    sw t0, 0x40(s1)
    sw t0, 0x118(s1)
    sw zero, 0x194(s1)
    sw zero, 0x108(s1)
    li t0, 2
    sw t0, 0x104(s1)
    li t0, 0x800
    csrw mie,t0
    csrsi mstatus,8
    jal ra, rearm
idle:
    wfi
    j idle
rearm:
    li t1,10000
    rdcycle t2
    add t1,t1,t2
delay:
    rdcycle t0
    bltu t0,t1,delay
    li t0,0x40000
    sw t0,4(s0)
    ret

.balign 256
vect:
    .rept 32
    j trap
    .endr
trap:
    lw t0, 0x3c(s0)
    and t0,t0,s3
    sw s3,0x4c(s0)
    beqz t0, falling
    li t0,0x80000
    sw t0,4(s0)
    mret
falling:
    jal ra,rearm
    mret
