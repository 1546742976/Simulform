"""Small instruction interpreters for the supplied GPIO fixtures.

Models a fixed virtual clock, one instruction per tick, zero exception
entry penalty. Only explicitly implemented operations/registers are available.
The local firmware reader accepts raw bytes, never host code.
"""

from __future__ import annotations

import struct

from ..board import DesignError
from ..signals.schema import check_abort

MASK = (1 << 32) - 1
INF = 1 << 63


def signed(x, n):
    bit = 1 << (n - 1)
    return (x & (bit - 1)) - (x & bit)


class Core:
    def __init__(self, target, code, entry, plant):
        self.target = target
        self.code = code
        self.pc = entry & ~1 if target.isa == 40 else entry
        self.plant = plant
        self.now = 0
        self.io = {}
        self.reg = [0] * 32
        self.csr = {}
        self.sleeping = False
        self.handler = False
        self.instructions = 0
        self.interrupts = 0
        self.timer = INF
        self.period = 10

    def fetch(self, addr, size=4):
        loc = addr - self.target.flash
        if loc < 0 or loc + size > len(self.code) or addr % min(size, 2):
            raise DesignError(f"指令或常量超出程序段 0x{addr:x}")
        return struct.unpack_from("<H" if size == 2 else "<I", self.code, loc)[0]

    def invalid(self, kind, addr):
        raise DesignError(f"内置内核不支持{kind} 0x{addr:x}，PC=0x{self.pc:x}。可改用对应外部模拟器。")

    def run_to(self, end):
        while self.now < end:
            if not self.handler:
                irq = self.pending()
                if irq:
                    self.handler = True
                    self.sleeping = False
                    self.interrupts += 1
                    self.plant.advance(self.now)
                    self.plant.record(self.now, "irq", irq)
                    self.enter(irq)
                elif self.sleeping:
                    self.now = min(end, self.timer if self.timer > self.now else INF)
                    continue
            self.step()
            self.now += self.period
            self.instructions += 1
            if self.instructions > 500000:
                raise DesignError("超过内置演示内核的指令预算，请缩短时长或选用外部模拟器")

    def simulate(self, until, step, cancel):
        for i, start in enumerate(range(0, until, step)):
            if not i % 64:
                check_abort(cancel)
            stop = min(start + step, until)
            self.run_to(stop)
            event = self.plant.sample(stop)
            if event is not None:
                self.inject(event)
        return self.plant.log, dict(instructions=self.instructions, interrupts=self.interrupts)


class Thumb(Core):
    """Cortex-M4 demo subset, SysTick and EXTI0."""

    SYST = 0xE000E010
    PORT = 0x40020000
    EXT = 0x40013C00
    NVIC = 0xE000E100
    RCC = 0x40023830

    def __init__(self, *args):
        super().__init__(*args)
        self.reg[13] = self.fetch(self.target.flash)
        self.zero = False
        self.io = {
            a: 0
            for a in [
                self.RCC,
                self.NVIC,
                self.PORT,
                self.PORT + 16,
                self.PORT + 20,
                self.PORT + 24,
                self.SYST,
                self.SYST + 4,
                self.SYST + 8,
                self.EXT,
                self.EXT + 8,
                self.EXT + 12,
                self.EXT + 20,
            ]
        }

    def inject(self, level):
        self.io[self.PORT + 16] = int(level)
        if self.io[self.EXT + (8 if level else 12)] & 1:
            self.io[self.EXT + 20] |= 1

    def pending(self):
        if self.io[self.EXT + 20] & self.io[self.EXT] & 1 and self.io[self.NVIC] & (1 << 6):
            return 22
        if self.timer <= self.now and self.io[self.SYST] & 2:
            return 15
        return 0

    def enter(self, irq):
        self.saved = (self.pc, self.reg[:], self.zero)
        self.pc = self.fetch(self.target.flash + irq * 4) & ~1
        if irq == 15:
            self.timer = INF

    def write(self, a, val):
        if a not in self.io:
            self.invalid("外设地址", a)
        if a == self.EXT + 20:
            self.io[a] &= ~val
            return
        self.io[a] = val
        if a == self.SYST:
            self.timer = self.now + round(((self.io[a + 4] & 0xFFFFFF) + 1) * 1000 / 72) if val & 1 else INF
        if a == self.PORT + 24:
            val = (self.io[self.PORT + 20] | (val & 0xFFFF)) & ~(val >> 16)
            self.io[self.PORT + 20] = val
        if a in (self.PORT + 20, self.PORT + 24):
            enabled = self.io[self.RCC] & 1 and (self.io[self.PORT] >> 12) & 15 == 5
            if enabled:
                self.plant.drive(self.now, bool(val & 64), bool(val & 128))

    def step(self):
        pc = self.pc
        op = self.fetch(pc, 2)
        self.pc += 2
        r = self.reg
        d = (op >> 8) & 7
        if op & 0xF800 == 0x4800:  # LDR literal
            r[d] = self.fetch(((pc + 4) & ~3) + 4 * (op & 255))
        elif op & 0xFBF0 == 0xF240:  # MOVW
            h = self.fetch(self.pc, 2)
            self.pc += 2
            r[(h >> 8) & 15] = ((op & 15) << 12) | ((op & 0x400) << 1) | ((h & 0x7000) >> 4) | (h & 255)
        elif op & 0xF800 == 0x2000:
            r[d] = op & 255
            self.zero = not r[d]
        elif op & 0xF000 == 0x6000:
            addr = r[(op >> 3) & 7] + 4 * ((op >> 6) & 31)
            if op & 0x800:
                if addr not in self.io:
                    self.invalid("读取地址", addr)
                r[op & 7] = self.io[addr]
            else:
                self.write(addr, r[op & 7])
        elif op & 0xFFC0 == 0x4200:  # TST
            self.zero = not (r[op & 7] & r[(op >> 3) & 7])
        elif op & 0xFE00 == 0xD000:  # BEQ/BNE
            if self.zero != bool(op & 0x100):
                self.pc = pc + 4 + 2 * signed(op, 8)
        elif op & 0xF800 == 0xE000:
            self.pc = pc + 4 + 2 * signed(op, 11)
        elif op == 0xBF30:
            self.sleeping = True
        elif op == 0x4770 and self.handler:
            self.pc, self.reg, self.zero = self.saved
            self.handler = False
        elif op != 0xBF00:
            self.invalid("Thumb 指令", op)


class RiscV(Core):
    """RV32I and machine CSR instructions used by the bare-metal fixtures."""

    def enter(self, irq):
        self.csr[0x341] = self.pc
        self.csr[0x342] = 0x80000000 | irq
        vec = self.csr.get(0x305, 0)
        self.pc = (vec & ~3) + (4 * irq if vec & 1 else 0)

    def step(self):
        pc = self.pc
        word = self.fetch(pc)
        self.pc += 4
        op = word & 127
        rd = (word >> 7) & 31
        fn = (word >> 12) & 7
        rs = (word >> 15) & 31
        r = self.reg
        a, b = r[rs], r[(word >> 20) & 31]
        imm = signed(word >> 20, 12)
        value = 0
        if op == 0x37:
            value = word & 0xFFFFF000
        elif op == 0x17:
            value = pc + (word & 0xFFFFF000)
        elif op == 0x13:
            if fn == 0:
                value = a + imm
            elif fn == 1:
                value = a << (imm & 31)
            elif fn == 4:
                value = a ^ imm
            elif fn == 6:
                value = a | imm
            elif fn == 7:
                value = a & imm
            elif fn == 5:
                value = (signed(a, 32) if imm & 1024 else a) >> (imm & 31)
            elif fn == 2:
                value = int(signed(a, 32) < imm)
            else:
                value = int(a < (imm & MASK))
        elif op == 0x33 and word >> 25 == 0 and fn in (0, 4, 6, 7):
            value = {0: a + b, 4: a ^ b, 6: a | b, 7: a & b}[fn]
        elif op == 0x03 and fn == 2:  # LW
            addr = (a + imm) & MASK
            value = (
                self.fetch(addr)
                if self.target.flash <= addr < self.target.flash + len(self.code)
                else self.read(addr)
            )
        elif op == 0x23 and fn == 2:  # SW
            self.write((a + signed(((word >> 25) << 5) | rd, 12)) & MASK, b)
            return
        elif op == 0x63 and fn in (0, 1, 4, 5, 6, 7):
            cond = {
                0: a == b,
                1: a != b,
                4: signed(a, 32) < signed(b, 32),
                5: signed(a, 32) >= signed(b, 32),
                6: a < b,
                7: a >= b,
            }[fn]
            if cond:
                delta = ((word >> 31) << 12) | ((rd & 1) << 11) | (((word >> 25) & 63) << 5) | (rd & 30)
                self.pc = pc + signed(delta, 13)
            return
        elif op == 0x6F:
            delta = (
                ((word >> 31) << 20)
                | (word & 0xFF000)
                | (((word >> 20) & 1) << 11)
                | (((word >> 21) & 1023) << 1)
            )
            value = self.pc
            self.pc = pc + signed(delta, 21)
        elif op == 0x67 and fn == 0:
            value = self.pc
            self.pc = ((a + imm) & MASK) & ~1
        elif word == 0x10500073:
            self.sleeping = True
            return
        elif word == 0x30200073 and self.handler:
            self.handler = False
            self.pc = self.csr[0x341]
            return
        elif op == 0x73 and fn in (1, 2, 3, 5, 6, 7):
            addr = word >> 20
            if addr == 0xC00 and fn == 2 and rs == 0 and self.target.part == "esp32c3":
                if rd:
                    r[rd] = self.now & MASK
                return
            if addr not in (0x300, 0x304, 0x305, 0x341, 0x342, 0x344):
                self.invalid("CSR", addr)
            mask = rs if fn >= 5 else a
            value = self.csr.get(addr, 0)
            self.csr[addr] = {1: mask, 2: value | mask, 3: value & ~mask}[fn & 3]
        elif op == 0x0F:
            return
        else:
            self.invalid("RV32 指令", word)
        if rd:
            r[rd] = value & MASK


class Fe310(RiscV):
    PORT = 0x10012000
    MTIME = 0x0200BFF8
    CMP = 0x02004000
    SOURCE = 26
    PRI = 0xC000068
    IE = 0xC002000
    THRESH = 0xC200000
    CLAIM = 0xC200004
    SENSE = 1 << 18

    def __init__(self, *args):
        super().__init__(*args)
        self.io = {k: 0 for k in (self.PRI, self.IE, self.THRESH, self.CLAIM)}
        self.io.update({self.PORT + i: 0 for i in range(0, 40, 4)})
        self.io.update({self.CMP: MASK, self.CMP + 4: MASK})

    def pending(self):
        if not self.csr.get(0x300, 0) & 8:
            return 0
        ie = self.csr.get(0x304, 0)
        irq = any(self.io[self.PORT + k] & self.io[self.PORT + k + 4] & self.SENSE for k in (24, 32))
        if (
            irq
            and ie & 0x800
            and self.io[self.IE] & (1 << self.SOURCE)
            and self.io[self.PRI] > self.io[self.THRESH]
        ):
            return 11
        return 7 if ie & 0x80 and self.timer <= self.now else 0

    def inject(self, level):
        if self.io[self.PORT + 4] & self.SENSE and not self.io[self.PORT + 8] & self.SENSE:
            self.io[self.PORT] = self.SENSE if level else 0
            self.io[self.PORT + (28 if level else 36)] |= self.SENSE

    def read(self, a):
        if a == self.MTIME:
            return (self.now * 62 // 1000) & MASK
        if a == self.CLAIM:
            return self.SOURCE if self.pending() == 11 else 0
        if a not in self.io:
            self.invalid("读取地址", a)
        return self.io[a]

    def write(self, a, val):
        if a not in self.io:
            self.invalid("外设地址", a)
        if a in (self.PORT + 28, self.PORT + 36):
            self.io[a] &= ~val
            return
        self.io[a] = val
        if a in (self.CMP, self.CMP + 4):
            when = (self.io[self.CMP + 4] << 32) | self.io[self.CMP]
            self.timer = (when * 1000 + 61) // 62
        if a == self.PORT + 12:
            val &= self.io[self.PORT + 8]
            self.plant.drive(self.now, bool(val & (1 << 16)), bool(val & (1 << 17)))
