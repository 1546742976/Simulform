"""Rasterize only solved triangles. Empty pixels stay transparent over cutouts."""

import numpy as np
from PySide6.QtGui import QImage

STOPS = ["#225bce", "#168ad6", "#0fc5af", "#88d77f", "#f2d65f", "#ff9139", "#ec3d4a"]
RGB = np.asarray([tuple(bytes.fromhex(c[1:])) for c in STOPS], dtype=float)
COLORMAP = np.vstack(
    [np.interp(np.linspace(0.0, len(STOPS) - 1, 256), np.arange(len(STOPS)), ch) for ch in RGB.T]
).T.astype(np.uint8)
TITLES = {
    "volts": ("电位", "V"),
    "drop": ("压降", "mV"),
    "density": ("电流密度", "A/mm²"),
    "loss": ("损耗密度", "mW/mm²"),
    "temp": ("板面温度", "°C"),
    "rise": ("温升", "°C"),
}


def raster(triangles, values, width, height):
    """Vectorized scan conversion in bounded batches of triangle bounding boxes."""
    image = np.full((height, width), np.nan, dtype=np.float32)
    mins = np.maximum(np.ceil(triangles.min(axis=1) - 0.5).astype(int), 0)
    maxs = np.minimum(np.floor(triangles.max(axis=1) - 0.5).astype(int), [width - 1, height - 1])
    wh = np.maximum(0, maxs - mins + 1)
    areas = wh[:, 0] * wh[:, 1]
    cumulative = areas.cumsum()
    i = 0
    while i < len(triangles):
        j = max(i + 1, int(cumulative.searchsorted((cumulative[i - 1] if i else 0) + 300000, side="right")))
        count = areas[i:j]
        ids = np.repeat(np.arange(i, j), count)
        if len(ids):
            offset = np.arange(len(ids)) - np.repeat(np.cumsum(count) - count, count)
            x = mins[ids, 0] + offset % wh[ids, 0]
            y = mins[ids, 1] + offset // wh[ids, 0]
            a, b, c = triangles[ids].transpose(1, 0, 2)
            u, v = b - a, c - a
            dx = x + 0.5 - a[:, 0]
            dy = y + 0.5 - a[:, 1]
            det = u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
            with np.errstate(divide="ignore", invalid="ignore"):
                s = (dx * v[:, 1] - dy * v[:, 0]) / det
                t = (u[:, 0] * dy - u[:, 1] * dx) / det
            ok = (s >= -1.0e-8) & (t >= -1.0e-8) & (s + t <= 1.00000001)
            if values.ndim == 2:
                va, vb, vc = values[ids[ok]].T
                data = va + (vb - va) * s[ok] + (vc - va) * t[ok]
            else:
                data = values[ids[ok]]
            image[y[ok], x[ok]] = data
        i = j
    return image


def field_image(board, run, kind, layer, resolution=1300):
    f = run.fields
    w, h = board.size
    if kind in ("temp", "rise"):
        if not run.meta["heat"]:
            return None
        image = f["temp"].copy()
        if kind == "rise":
            image -= run.meta["heat"]["ambient_c"]
    else:
        mask = f["layers"] == layer
        if not mask.any():
            return None
        a, b = board.outline.bounds[:2]
        values = f[kind][mask]
        width, height = max(1, int(w * resolution / max(w, h))), max(1, int(h * resolution / max(w, h)))
        triangles = (f["xy"][mask] - [a, b]) * [width / w, height / h]
        image = raster(triangles, values, width, height)
    valid = np.isfinite(image)
    if not valid.any():
        return None
    clean = image[valid]
    lo, hi = np.min(clean), np.max(clean)
    # Limit singular corner outliers on density maps only. The legend uses ≥.
    clipped = False
    if kind in ("loss", "density"):
        cutoff = np.percentile(clean, 99.7)
        if lo < cutoff and hi > cutoff * 1.08:
            clipped = True
            hi = cutoff
    # A microamp load can produce genuine loss gradients below 1e-13 mW/mm².
    # Only the temperature grid needs the ambient subtraction noise guard.
    if kind in ("temp", "rise") and hi - lo < 1e-13:
        hi = lo
    pixels = np.zeros((*image.shape, 4), dtype=np.uint8)
    if hi > lo:
        pixels[valid, :3] = COLORMAP[np.clip((clean - lo) * 255 / (hi - lo), 0, 255).astype(int)]
    else:
        pixels[valid, :3] = COLORMAP[0]
    pixels[valid, 3] = 255
    # With Cartesian world coordinates the first image row maps to the bottom.
    q = QImage(pixels.data, image.shape[1], image.shape[0], pixels.strides[0], QImage.Format_RGBA8888)
    return q.copy(), float(lo), float(hi), bool(clipped)
