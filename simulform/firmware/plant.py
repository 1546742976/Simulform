"""Exact RC state, common to the local CPU and the Renode IronPython monitor.

Pin writes can arrive between synchronization points. Integrate to each write
in order. A pin input is only driven at a synchronization point, never in the
past. Time is in ns here to match virtual device clocks.
"""

import math


class RCNode:
    def __init__(self, tau_ns, low, high, connected):
        self.tau = float(tau_ns)
        self.low = float(low)
        self.high = float(high)
        self.connected = connected
        self.t = 0
        self.level = 0.0
        self.gate = False
        self.sense = False
        self.input = False
        self.response = False
        self.log = [(0, "reset", 0)]
        self.unsent = 0
        self.missed = 0

    def record(self, t, channel, level):
        if len(self.log) >= 24000:
            raise ValueError("too many GPIO transitions")
        self.log.append((float(t), channel, int(level)))

    def advance(self, now):
        if now < self.t:
            raise ValueError("non-monotonic firmware clock")
        if now == self.t:
            return
        target = float(self.gate)
        final = target + (self.level - target) * math.exp(-(now - self.t) / self.tau)
        if (not self.sense and final >= self.high) or (self.sense and final <= self.low):
            threshold = self.low if self.sense else self.high
            hit = self.t - self.tau * math.log((threshold - target) / (self.level - target))
            self.sense = not self.sense
            self.unsent += 1
            self.record(max(self.t, min(hit, now)), "cross", self.sense)
        self.t = now
        self.level = final

    def drive(self, now, level, mark):
        self.advance(now)
        if self.gate != level:
            self.gate = level
            self.record(now, "out", level)
        if self.response != mark:
            self.response = mark
            self.record(now, "mark", mark)

    def sample(self, now, gated=None):
        self.advance(now)
        level = self.sense if gated is None else gated
        changed = self.connected and level != self.input
        # A single edge on a gated input may wait for its peer. More than
        # one transition in a step is still undersampling the comparator.
        missed = self.unsent - self.unsent % 2
        if self.connected and missed:
            self.missed += missed
            self.record(now, "miss", self.sense)
        self.unsent = 0
        if changed:
            self.input = level
            self.record(now, "in", self.input)
            return self.input
        return None
