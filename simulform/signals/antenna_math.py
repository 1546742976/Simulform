"""Free-space element, linear array and rectangular TM10 patch calculations.

Lengths are in metres and frequencies in hertz here. The +x axis is the
polarization axis, +y the direction of the array, +z the broadside direction.
Power patterns are normalized to their full-space peak, not per cut.
"""

from __future__ import annotations

from functools import lru_cache
from math import pi

import numpy as np
from scipy.constants import c, epsilon_0, mu_0
from scipy.special import j0, roots_legendre, sici

from ..board import DesignError

ETA = mu_0 * c


@lru_cache(maxsize=12)
def _gauss(n=80):
    return roots_legendre(n)


def wire_pattern(u, kl):
    """Power per squared feed current with the common field constant removed.

    u is the direction cosine along the wire. A product of sines avoids
    subtracting nearly equal cosines on-axis and for electrically short wires.
    """
    a = kl / 4
    numerator = 2 * np.sin(a * (1 - u)) * np.sin(a * (1 + u))
    d = (1 - u * u) * np.sin(2 * a) ** 2
    return np.divide(numerator**2, d, out=np.zeros_like(numerator), where=d > 0)


def wire_impedance(f, length, radius):
    """Feed-point radiation resistance from radiated power and induced-EMF X."""
    kl = 2 * pi * length * np.asarray(f) / c
    u, w = _gauss()
    # Integrate over the complete sphere with ux as the polar variable.
    resistance = ETA / (2 * pi) * np.sum(w * wire_pattern(u, kl[..., None]), axis=-1)
    si, ci = sici(kl)
    si2, ci2 = sici(2 * kl)
    _, ci_radius = sici(2 * kl * (radius / length) ** 2)
    x = 2 * si + np.cos(kl) * (2 * si - si2) + np.sin(kl) * (ci_radius + ci2 - 2 * ci)
    return resistance + 1j * (ETA / (4 * pi)) * x / np.sin(kl / 2) ** 2


def array_pattern(kl, kd, n, scan_deg, taper, angles):
    """Return two normalized cuts and directivity with full-sphere integration.

    The squared array factor contains one cosine for each pair separation.
    Its azimuthal average around x is J0(m kd sqrt(1-ux²)) times the
    excitation phase cosine. This avoids estimating total power from two cuts.
    """
    target = np.sin(np.deg2rad(scan_deg))
    weights = np.hamming(n) if taper == "hamming" else np.ones(n)
    weights /= weights.sum()
    coeff = np.correlate(weights, weights, mode="full")[n - 1 :]
    m = np.arange(1, n)
    u, w = _gauss(max(96, 12 * int(np.ceil(n * kd / (2 * pi)))))
    avg = coeff[0] + np.sum(
        2 * coeff[1:] * np.cos(m * kd * target) * j0(np.outer(np.sqrt(1 - u * u), m * kd)), axis=-1
    )
    mean = 0.5 * np.dot(w, wire_pattern(u, kl) * avg)
    if mean <= 0:
        raise DesignError("阵列积分无效，请减小阵元间距或数量")
    peak = wire_pattern(np.float64(0), kl)

    def af(direction):
        phase = np.outer(np.atleast_1d(direction) - target, np.arange(n) * kd)
        return np.abs(np.sum(weights * np.exp(1j * phase), axis=1)) ** 2

    plane = np.sin(np.deg2rad(angles))
    e = wire_pattern(plane, kl) / peak * af(0.0)[0]
    h = af(plane)
    return e, h, float(peak / mean)


def effective_length(length, width, height, er):
    """Simple quasi-static fringing correction for a wide thin patch."""
    eff = 0.5 * (er + 1 + (er - 1) / np.sqrt(1 + 12 * height / width))
    aspect = width / height
    extension = 0.412 * height * (eff + 0.3) * (aspect + 0.264) / ((eff - 0.258) * (aspect + 0.8))
    return length + 2 * extension, eff


def slots(f, length, width):
    """Two in-phase slots above an infinite ground.

    With uy as polar coordinate, averaging cos²(k L ux/2) in the front
    hemisphere leaves (1 + J0(k L sqrt(1−uy²))) / 2. G includes both
    self and mutual conductances. The unilluminated back has zero power.
    """
    u, w = _gauss()
    k = (2 * pi / c) * np.asarray(f)[..., None]
    b = 0.5 * k * width
    weight = (1 - u * u) * np.sinc(b * u / pi) ** 2 * (1 + j0(k * length * np.sqrt(1 - u * u)))
    integral = np.sum(w * weight, axis=-1)
    g = 2 * np.squeeze(b, axis=-1) ** 2 * integral / (ETA * pi)
    directivity = 8 / integral
    return g, directivity


def patch_response(f, length, width, height, feed, er, tan_delta, ref_freq):
    """Single TM10 equivalent shunt resonator, referred to the feed location.

    Use the integral of the squared modal voltage for the equivalent C.
    A constant substrate conductivity is used here and in the FDTD model.
    """
    l_eff, ee = effective_length(length, width, height, er)
    resonance = c / (2 * l_eff * np.sqrt(ee))
    g, directivity = slots(f, length, width)
    capacitance = epsilon_0 * er * width * length / (2 * height)
    loss = 2 * pi * ref_freq * capacitance * tan_delta
    susceptance = 2 * pi * capacitance * (f - resonance**2 / f)
    z = np.sin(pi * feed / length) ** 2 / (g + loss + 1j * susceptance)
    return z, np.asarray(g / (g + loss)), directivity, float(resonance)


def patch_pattern(hz, length, width, angles):
    t = np.deg2rad(angles)
    u = np.sin(t)
    k = 2 * pi * hz / c
    front = np.cos(t) >= -1e-12
    e = front * np.cos(k * length * u / 2) ** 2
    h = front * (1 - u * u) * np.sinc(k * width * u / (2 * pi)) ** 2
    return e, h


def beamwidth(power):
    """Width of the lobe including the sampled peak, with circular wrap-around."""
    p = np.asarray(power, dtype=float)[:-1]
    if p.max() < 1e-14 or p.min() >= p.max() / 2:
        return None
    p = np.roll(p, -int(np.argmax(p)))
    step = 360 / len(p)

    def width(y):
        j = np.flatnonzero(y < p[0] / 2)[0]
        return step * (j - 1 + (y[j - 1] - p[0] / 2) / (y[j - 1] - y[j]))

    return float(width(p) + width(np.r_[p[0], p[:0:-1]]))
