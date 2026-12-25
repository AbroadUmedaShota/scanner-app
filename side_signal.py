"""Read-only geometry and folio signals for one 300 dpi portrait scan."""
import struct

import cv2 as cv
import numpy as np

from correction import SIZE, unpack
from finish import intersect


def _invalid(reason):
    return dict(valid=False, reason=reason, top_shift=None, bottom_shift=None,
                top_y=None, folio='unknown')


def _line(u, strip, origin, direction):
    # Each row crosses one paper edge, starting in the black overscan.
    hits = (strip > 85).argmax(axis=1)
    mid = hits.clip(10, strip.shape[1] - 11)
    row = np.arange(len(u))
    contrast = strip[row, mid + 10].astype(int) - strip[row, mid - 10]
    good = (hits == mid) & (contrast > 55)
    v = origin + direction * (hits - .5)
    keep = good
    for _ in range(3):
        if keep.mean() < .88:
            raise ValueError('weak_edge')
        fit = np.polyfit(u[keep], v[keep], 1)
        keep = good & (np.abs(v - np.polyval(fit, u)) <= 4)
    if keep.mean() < .88 or abs(fit[0]) > .08:
        raise ValueError('unstable_edge')
    return fit


def _corners(g):
    # Coarse location only; sample full resolution in narrow strips around it.
    step = 12
    mask = (g[::step, ::step] > 85).astype('uint8')
    outlines = sorted(cv.findContours(mask, cv.RETR_EXTERNAL,
                                      cv.CHAIN_APPROX_SIMPLE)[0],
                      key=cv.contourArea, reverse=True)
    if not outlines or cv.contourArea(outlines[0]) * step**2 < .85 * SIZE.prod():
        raise ValueError('no_sheet')
    if len(outlines) > 1 and cv.contourArea(outlines[1]) > .05 * cv.contourArea(outlines[0]):
        raise ValueError('multiple_sheets')
    x, y, w, h = (v * step for v in cv.boundingRect(outlines[0]))
    if min(x, y, g.shape[1] - x - w, g.shape[0] - y - h) < 24:
        raise ValueError('missing_border')
    if cv.contourArea(outlines[0]) * step**2 < .85 * w * h:
        raise ValueError('irregular_shape')
    xs = slice(x + w // 10, x + w - w // 10, 5)
    ys = slice(y + h // 10, y + h - h // 10, 5)
    u, v = np.arange(xs.start, xs.stop, 5), np.arange(ys.start, ys.stop, 5)
    top = _line(u, g[y-24:y+160, xs].T, y-24, 1)
    bottom = _line(u, g[y+h+23:y+h-161:-1, xs].T, y+h+23, -1)
    left = _line(v, g[ys, x-24:x+220], x-24, 1)
    right = _line(v, g[ys, x+w+23:x+w-221:-1], x+w+23, -1)
    q = np.array([intersect(left, top), intersect(right, top),
                  intersect(right, bottom), intersect(left, bottom)])
    sizes = np.linalg.norm(q - np.roll(q, -1, axis=0), axis=1).reshape(2, 2)
    if (np.max(abs(sizes.mean(0) / SIZE - 1)) > .025 or
            np.max(abs(sizes[0] - sizes[1]) / SIZE) > .04):
        raise ValueError('unexpected_size')
    return q


def _folio_mark(g, a, b, direction):
    # Look for two opposing curved brackets with isolated ink between them.
    # The narrow strip excludes the paper edge and the main body text.
    x, y = np.rint(a * .2 + b * .8).astype(int)
    strip = np.ascontiguousarray(g[y-240:y+240, x+direction*36:x+direction*174:direction])
    ink = (cv.subtract(cv.blur(strip, (15, 15)), strip) > 28).astype('uint8')
    _, labels, stats, _ = cv.connectedComponentsWithStats(ink)
    opens, closes = [], []
    for idx, (u, v, w, h, area) in enumerate(stats[1:], 1):
        if not (16 <= w <= 34 and 6 <= h <= 18 and area > 32 and w > 1.25*h):
            continue
        yy, xx = np.nonzero(labels[v:v+h, u:u+w] == idx)
        outer = yy[(xx < w*.22) | (xx >= w*.78)]
        inner = yy[(xx >= w*.35) & (xx < w*.65)]
        if not outer.size or not inner.size:
            continue
        curve = outer.mean() - inner.mean()
        if abs(curve) >= 2:
            (opens if curve > 0 else closes).append((u + w//2, v, v+h))
    for x1, y1, end in opens:
        for x2, start, y2 in closes:
            if abs(x1-x2) > 8 or not 45 <= start-y1 <= 150:
                continue
            band = ink[:, max(0, min(x1,x2)-17):max(x1,x2)+18]
            if (band[end:start].sum() >= 35 and
                    band[max(0, y1-25):y1].sum() < 18 and band[y2:y2+25].sum() < 18):
                return True
    return False


def extract(raw: bytes) -> dict:
    """Return native, JSON-safe values. No correction or side assignment."""
    try:
        g = unpack(raw)[:, :, 1]
    except (ValueError, TypeError, struct.error):
        return _invalid('bad_bmp')
    try:
        q = _corners(g)
    except ValueError as exc:
        return _invalid(str(exc))
    center = q[:2].mean(0)
    delta = q[2:].mean(0) - center

    def shift(edge):
        return round(float(delta @ edge / np.linalg.norm(edge)), 3)

    left = _folio_mark(g, q[0], q[3], 1)
    right = _folio_mark(g, q[1], q[2], -1)
    folio = 'unknown' if left == right else ('left' if left else 'right')
    return dict(valid=True, reason='ok', top_shift=shift(q[1]-q[0]),
                bottom_shift=shift(q[2]-q[3]), top_y=round(float(center[1]), 3),
                folio=folio)
