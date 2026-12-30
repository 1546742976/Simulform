"""Small ESP32-C3 and ESP32 core/peripheral subsets for the supplied IRAM programs."""

from __future__ import annotations

from .core import MASK, Core, RiscV, signed


class EspIO:
    """GPIO4 drives the edge interrupt of the first processor."""

    def __init__(self, *args):
        super().__init__(*args)
        self.period = 8
        self.flags = 0
        self.io = {self.PORT + x: 0 for x in [4, 32, 60, 76, self.PIN, *self.MUX]}
        self.io.update({self.IOMUX + x: 0 for x in self.PADS})
        self.io.update({k: 0 for k in self.INTERRUPT})

    def read(self, a):
        if a not in self.io:
            self.invalid("读取地址", a)
        return self.io[a]

    def write(self, a, value):
        if a not in self.io:
            self.invalid("外设地址", a)
        if a == self.PORT + 76:
            self.flags &= ~value
        else:
            self.io[a] = value
        if a == self.PORT + 4:
            bits = value & self.io[self.PORT + 32]
            self.plant.drive(self.now, bool(bits & 1 << self.OUT), bool(bits & 1 << self.ACK))

    def inject(self, level):
        before = bool(self.io[self.PORT + 60] & 16)
        self.io[self.PORT + 60] = 16 if level else 0
        pin = self.io[self.PORT + self.PIN]
        if before != level and pin & 0x2000 and (pin >> 7) & 7 in (3, 1 if level else 2):
            self.flags |= 16


class C3Core(EspIO, RiscV):
    PORT = 0x60004000
    IOMUX = 0x60009000
    MAP = 0x600C2000
    PIN = 0x84
    PADS = (0x4C, 0x50, 0x14)
    MUX = (0x59C, 0x5A0)
    OUT, ACK = 18, 19
    INTERRUPT = (0x600C2040, 0x600C2118, 0x600C2194, 0x600C2108, 0x600C2104)

    def pending(self):
        if (
            self.flags & 16
            and self.csr.get(0x300, 0) & 8
            and self.io[self.MAP + 0x40] == 1
            and self.io[self.MAP + 0x104] & 2
            and self.io[self.MAP + 0x118] > self.io[self.MAP + 0x194]
        ):
            return 1
        return 0


class Xtensa(EspIO, Core):
    PORT = 0x3FF44000
    IOMUX = 0x3FF49000
    PIN = 0x98
    PADS = (0x40, 0x48, 0x70)
    MUX = (0x538, 0x578)
    OUT, ACK = 2, 18
    INTERRUPT = (0x3FF0015C,)

    def pending(self):
        if self.flags & 16 and self.csr.get(0xE4, 0) & 1 and self.io[self.INTERRUPT[0]] == 0:
            return int((self.csr.get(0xE6, 15) & 15) == 0)
        return 0

    def enter(self, irq):
        self.saved = self.pc
        self.pc = self.csr.get(0xE7, 0) + (0x340 if self.csr.get(0xE6, 0) & 0x20 else 0x300)

    def step(self):
        pc = self.pc
        b = pc - self.target.flash
        if not 0 <= b < len(self.code) - 1:
            self.invalid("指令地址", pc)
        word = int.from_bytes(self.code[b : b + 3], "little")
        op = word & 15
        t, s, r = (word >> 4) & 15, (word >> 8) & 15, (word >> 12) & 15
        v = self.reg
        size = 2 if op >= 8 else 3
        if b + size > len(self.code):
            self.invalid("截断的指令", pc)
        self.pc += size
        if op == 1:  # L32R
            v[t] = self.fetch(((pc + 3) & ~3) + 4 * ((word >> 8) - 65536))
        elif op == 2 and r == 10:
            v[t] = signed((s << 8) | (word >> 16), 12) & MASK
        elif op == 12 and not t & 8:  # MOVI.N
            num = (t << 4) | r
            v[s] = (num - 128 if num >= 96 else num) & MASK
        elif op == 12:
            if bool(v[s]) == bool(t & 4):
                self.pc = pc + 4 + ((t & 3) << 4) + r
        elif op in (8, 9) or op == 2 and r in (2, 6):
            addr = v[s] + 4 * ((word >> 16) if op == 2 else r)
            if op == 9 or (op == 2 and r == 6):
                self.write(addr, v[t])
            else:
                v[t] = self.read(addr)
        elif op == 10:  # ADD.N
            v[r] = (v[s] + v[t]) & MASK
        elif op == 0 and word >> 16 in (0x10, 0x20):
            v[r] = v[s] & v[t] if word >> 16 == 16 else v[s] | v[t]
        elif word >> 16 == 0x13 and op == 0:
            addr = (word >> 8) & 255
            if addr not in (0xE4, 0xE6, 0xE7):
                self.invalid("特殊寄存器", addr)
            self.csr[addr] = v[t]
        elif word & 0xFFFF0F == 0x03EA00:  # RSR.CCOUNT, 40 MHz
            v[t] = (self.now // 25) & MASK
        elif word & 63 == 6:
            self.pc = pc + 4 + signed(word >> 6, 18)
        elif op == 7 and r == 3:
            if v[s] < v[t]:
                self.pc = pc + 4 + signed(word >> 16, 8)
        elif word & 255 == 0x16:
            if v[s] == 0:
                self.pc = pc + 4 + signed(word >> 12, 12)
        elif word == 0x7000:
            self.sleeping = True
        elif word == 0x3000 and self.handler:
            self.handler = False
            self.pc = self.saved
        elif word not in (0x2010, 0x20C0):  # RSYNC, MEMW
            self.invalid("Xtensa 指令", word)
