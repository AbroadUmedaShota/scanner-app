"""Small generated practice pages. No device, profile or captured image access."""
import math
import time

import cv2 as cv
import numpy as np

from channel import clock, key_for
from scan_plan import DEFAULT_SHEETS, MAX_SHEETS, validate_sheets

SCENARIOS = ('normal', 'warning', 'missing_png', 'interrupted', 'mixed')
WIDE_SHEETS = (2, 4, 5, 7, 10, 13, 15, 17, 19)
W, H = 480, 720
INK, TEAL, CORAL = (62, 48, 21), (129, 133, 3), (66, 96, 223)
PAPER = (246, 251, 253)


def _page(n):
    """A fictional, numbered field journal. Side 24 is intentionally blank."""
    page = np.full((H, W, 3), PAPER, np.uint8)
    if n == 24:
        return page

    def label(text, x, y, size=.35, color=INK, font=cv.FONT_HERSHEY_SIMPLEX):
        cv.putText(page, text, (x, y), font, size, color, 1, cv.LINE_AA)

    def line(x, y, xx, yy, color=INK):
        cv.line(page, (x, y), (xx, yy), color, 1, cv.LINE_AA)

    # Masthead and a different section for each folio.
    title, unit = [('Tidal profiles', 'M'), ('Water velocity', 'M/S'),
                   ('Wave height', 'M'), ('Surface flux', 'W/M2')][(n - 1) % 4]
    for i in range(3):
        cv.ellipse(page, (48, 34 + i * 5), (12, 4), 0, 180, 360, TEAL, 2, cv.LINE_AA)
    label('PELAGIC', 70, 44, .55, font=cv.FONT_HERSHEY_DUPLEX)
    label(f'FIELD NOTES    /    {n:02}', 305, 44, .38)
    line(36, 60, 444, 60)
    label(f'OBSERVATION   {n:02}    /    NORTH BASIN', 36, 94, .39, TEAL)
    label(title, 32, 144, 1.42, font=cv.FONT_HERSHEY_TRIPLEX)
    label('Illustrative readings along a coastal transect', 36, 173, .44)
    # Cross-section plate: sun, atmospheric bands and four bathymetric layers.
    page[202:422, 36:444] = (212, 231, 243)
    sun = (117 + (n * 19) % 234, 265)
    cv.circle(page, sun, 43, (91, 142, 245), -1, cv.LINE_AA)
    for y in range(281, 311, 5):
        line(sun[0] - 46, y, sun[0] + 46, y, (212, 231, 243))
    for i, color in enumerate([(189, 191, 116), (165, 157, 37), (128, 107, 2), INK]):
        xs = np.arange(36, 444)
        ys = (294 + i * 26 + 15 * np.sin(xs / 64 + n * .36 + i * .7)
              + 7 * np.sin(xs / 22 + i) + 4 * np.cos(xs / 13 + n * .11))
        outline = np.vstack((np.column_stack((xs, ys)), [443, 421], [36, 421]))
        cv.fillPoly(page, [outline.astype(np.int32)], color, cv.LINE_AA)
    for i, x in enumerate(range(65, 435, 87)):
        for y in range(235, 385, 7):
            line(x, y, x, y + 2, PAPER)
        cv.circle(page, (x, 351 + round(9 * math.sin(i + n))), 4, PAPER, -1, cv.LINE_AA)
        label(f'S{i + 1}', x - 8, 406, .32, PAPER)
    label('FIG. 01    /    MOVING WATER', 36, 444, .34, TEAL)
    label('SIMULATED DATA', 350, 444, .31)
    line(36, 470, 444, 470)
    label('Daily sequence', 36, 502, .61, font=cv.FONT_HERSHEY_DUPLEX)
    label('Peak sample', 309, 502, .54, font=cv.FONT_HERSHEY_DUPLEX)
    values = [25 + (k * 41 + n * 3) % 61 for k in range(12)]
    for y in range(525, 616, 30):
        line(36, y, 278, y, (212, 222, 221))
    for k, value in enumerate(values):
        x = 40 + 20 * k
        page[615 - value:615, x:x + 12] = CORAL if value == max(values) else TEAL
    label('00', 36, 634)
    label('12', 155, 634)
    label('22', 260, 634)
    label(f'{max(values) / 10:.1f}', 305, 566, 1.35, CORAL, cv.FONT_HERSHEY_DUPLEX)
    label(unit, 393, 566)
    label('12 intervals', 309, 599, .42)
    label('2 hour resolution', 309, 621, .42)
    line(36, 659, 444, 659)
    label('PRACTICE PRINT    /    SYNTHETIC', 36 if n % 2 else 220, 688, .36)
    label(f'{n:02}', 416 if n % 2 else 36, 690, .62, font=cv.FONT_HERSHEY_DUPLEX)
    return page


def _transect(plate, n):
    """Draw an original coastal plate on a fixed 840 x 448 grid in either edition."""
    plate[:] = np.linspace((212, 232, 244), (155, 204, 250), 448)[:, None, :]
    sun = 193 + (n * 23) % 280
    cv.circle(plate, (sun, 126), 85, (84, 143, 247), -1, cv.LINE_AA)
    for y in range(116, 198, 10):
        cv.line(plate, (sun - 86, y), (sun + 86, y), (198, 226, 248), 1 + (y - 116) // 24)
    x = np.arange(840)

    def layer(y, color):
        points = np.column_stack((x, y.round())).astype(np.int32)
        cv.fillPoly(plate, [np.vstack((points, [[839, 447], [0, 447]]))], color, cv.LINE_AA)

    # Receding ridges, a narrow horizon, and three depth contours.
    for i, color in enumerate(((189, 194, 161), (169, 174, 111), (143, 138, 52))):
        ridge = (147 + i * 31 + 29 * np.sin(x / 120 + i * 1.8 + n * .1)
                 + 11 * np.sin(x / 34 + i * 4) + 6 * np.cos(x / 17 + n)
                 + 2 * np.sin(x / 4.8) + np.cos(x / 1.6))
        layer(ridge, color)
    plate[223:] = (191, 194, 99)
    for i in range(67):
        u, y = i * 157 % 840, 224 + i * 29 % 53
        cv.line(plate, (u, y), (u + 10 + i * 19 % 58, y), (207, 220, 168), 1)
    for i, color in enumerate(((165, 157, 37), (126, 108, 3), INK)):
        water = (268 + i * 55 + 19 * np.sin(x / 101 + n * .41 + i)
                 + 8 * np.sin(x / 52 + i * .7))
        layer(water, color)
        for inset in (6, 13):
            path = np.column_stack((x, water + inset)).astype(np.int32)
            cv.polylines(plate, [path], False, (178, 177, 79), 1, cv.LINE_AA)
    # Sloop and the five submerged sampling stations.
    u = 591 + n * 11 % 125
    cv.line(plate, (u, 169), (u, 244), INK, 2)
    for sail in (((2, 171), (2, 237), (44, 237)), ((-4, 187), (-4, 237), (-32, 237))):
        cv.fillConvexPoly(plate, np.int32(sail) + (u, 0), PAPER, cv.LINE_AA)
    cv.fillConvexPoly(plate, np.int32([[-40, 242], [50, 242], [39, 253], [-30, 253]]) + (u, 0), INK, cv.LINE_AA)
    for i in range(5):
        u = 76 + i * 172
        for y in range(261, 400, 12):
            cv.line(plate, (u, y), (u, y + 4), PAPER, 2)
        y = 325 + round(16 * math.sin(i + n))
        cv.circle(plate, (u, y), 9, PAPER, -1, cv.LINE_AA)
        cv.circle(plate, (u, y), 5, CORAL, -1, cv.LINE_AA)
        cv.putText(plate, f'S{i + 1}', (u - 15, 430), cv.FONT_HERSHEY_SIMPLEX, .72, PAPER, 2, cv.LINE_AA)


def _mixed_page(n, width, height):
    """Typeset directly at the final resolution, without cropped text or scaled panels."""
    page = np.full((height, width, 3), PAPER, np.uint8)
    if n == 24:
        return page
    wide = width > height
    right = width - 60
    bold, serif = cv.FONT_HERSHEY_DUPLEX, cv.FONT_HERSHEY_TRIPLEX
    muted, grid = (107, 93, 70), (211, 218, 212)

    def text(value, x, y, size=18, color=INK, font=cv.FONT_HERSHEY_SIMPLEX, *, align_right=False):
        scale = cv.getFontScaleFromHeight(font, size, 2)
        if align_right:
            x -= cv.getTextSize(value, font, scale, 2)[0][0]
        cv.putText(page, value, (x, y), font, scale, color, 2, cv.LINE_AA)

    def rule(x1, x2, y, color=INK):
        cv.line(page, (x1, y), (x2, y), color, 2, cv.LINE_AA)

    title, unit = [('Tidal profiles', 'm'), ('Water velocity', 'm/s'),
                   ('Wave height', 'm'), ('Surface flux', 'W/m2')][(n - 1) % 4]
    for y in (56, 66, 76):
        cv.ellipse(page, (84, y), (23, 7), 0, 180, 360, TEAL, 5, cv.LINE_AA)
    text('PELAGIC', 124, 75, 29, font=bold)
    text(f'FIELD NOTES    /    {n:02}', right, 72, 19, align_right=True)
    rule(60, right, 104)
    rule(60, 100, 153, CORAL)
    text(f'NORTH BASIN    /    OBSERVATION  {n:02}', 118, 161, 18, TEAL, bold)
    text(title, 54, 248, 66, font=serif)
    text('A two-hour sampling series along the northern shore.', 60, 308, 20, muted)
    _transect(page[344:792, 60:900], n)
    text(f'FIG. {n:02}    /    COASTAL TRANSECT', 60, 837, 17, TEAL, bold)
    text('STATIONS  1 - 5', 900, 837, 16, muted, align_right=True)

    # The same summary reads down the right column or across the lower band.
    values = [25 + (k * 41 + n * 3) % 61 for k in range(12)]
    peak = max(values)
    px, py = (966, 161) if wide else (60, 951)
    gx, gy = (966, 464) if wide else (428, 951)
    if wide:
        cv.line(page, (933, 144), (933, 840), grid, 2)
    else:
        rule(60, right, 882)
    text('Peak sample', px, py, 26, font=bold)
    text(f'{peak / 10:.1f}', px - 4, py + 115, 79, CORAL, bold)
    text(unit, px + 198, py + 113, 24, CORAL, bold)
    text(f'At {values.index(peak) * 2:02}:00 local time', px, py + 169, 20, muted)
    rule(px, right if wide else 374, py + 220, grid)
    if not wide:
        text('Mean reading', px, py + 271, 20, muted)
        text(f'{sum(values) / 120:.1f} {unit}', px, py + 335, 34, font=bold)
    text('Daily sequence', gx, gy, 26, font=bold)
    step = (right - gx) // 12
    base = gy + 258
    for y in range(base - 180, base + 1, 60):
        rule(gx, right, y, grid)
    for i, value in enumerate(values):
        x = gx + i * step + 6
        page[base - value * 2:base, x:x + step - 11] = CORAL if value == peak else TEAL
        if i % 2 == 0:
            text(f'{i * 2:02}', x - 3, base + 36, 16, muted)
    text('12 intervals   /   2 h resolution', gx, base + 99, 17, muted)
    rule(60, right, height - 79)
    text('PRACTICE PRINT    /    SYNTHETIC', 60 if n % 2 else right, height - 32,
         16, muted, align_right=not n % 2)
    text(f'{n:02}', right if n % 2 else 60, height - 30, 23, font=bold, align_right=bool(n % 2))
    return page


class _DemoPairs:
    """Known pairing from the generator only. No physical side inference."""
    def __init__(self, sheets=DEFAULT_SHEETS):
        self.sheets = sheets
        self.received = 0
        self.pairs, self.failures, self.events = [], [], []

    def observe(self, row, raw):
        n = row['n']
        self.received = n
        if n % 2 == 0:
            self.pairs.append(dict(sheet=n // 2, sides=[key_for(n - 2), key_for(n - 1)],
                                   completed_at=row['received_at'], status='consistent',
                                   simulated=True, used=[]))

    def summary(self):
        sheets = self.sheets if self.sheets is not None else (self.received + 1) // 2
        missing = list(range(len(self.pairs) + 1, sheets + 1))
        return dict(version='demo', simulated=True, pairs=self.pairs, events=[], alerts=[],
                    missing=missing, uncertain=[], order_review=[], failures=self.failures,
                    review_required=bool(self.sheets is None or missing or self.failures))


class DemoSource:
    VERSION = 'practice-bmp-v1'

    def __init__(self, scenario, *, replay=False, paced=False, sheets=DEFAULT_SHEETS,
                 loaded_sheets=None):
        if scenario not in SCENARIOS:
            raise ValueError('Unknown practice case')
        self.sheets = validate_sheets(sheets)
        if loaded_sheets is not None and (sheets is not None or type(loaded_sheets) is not int
                                          or not 0 <= loaded_sheets <= MAX_SHEETS):
            raise ValueError('Invalid simulated feeder load')
        self.loaded_sheets = (sheets if sheets is not None else
                              DEFAULT_SHEETS if loaded_sheets is None else loaded_sheets)
        self.total_faces = 2 * self.loaded_sheets
        self.profile = dict(synthetic=self.VERSION, scenario=scenario)
        self.scenario = scenario
        self.replay = replay
        self.paced = paced
        self.monitor = _DemoPairs(sheets)
        self.transfers = []
        self.started = None
        self.closed = False

    def _dimensions(self, n):
        if self.scenario != 'mixed':
            return W, H
        return (2 * H, 2 * W) if (n + 1) // 2 in WIDE_SHEETS else (2 * W, 2 * H)

    def _frame_format(self, n, bmp_width=None):
        w, h = self._dimensions(n)
        if self.scenario == 'mixed':
            # Earlier archives have half-size pages, margins and linear interpolation.
            if self.replay and bmp_width == w // 2 + 96:
                return w // 2, h // 2, 96, 100, cv.INTER_LINEAR
            return w, h, 192, 200, cv.INTER_CUBIC
        return w, h, 96, 100, cv.INTER_LINEAR

    def start(self, mode):
        if mode != 'Synthetic' or self.replay or self.started is not None:
            raise ValueError('Practice only')
        self.started = clock()

    def get(self, i):
        if i != len(self.transfers) or self.closed:
            raise ValueError('Unexpected practice event')
        if i >= self.total_faces or (self.scenario == 'interrupted' and i == min(29, self.total_faces - 1)):
            return None
        before = clock()
        n = i + 1
        if self.paced:
            # Give operators time to see progress and request a stop during practice.
            time.sleep(max(0, self.started + n * .12 - before))
        w, h, pad_x, pad_y, interpolation = self._frame_format(n)
        skew = 4.8 if self.scenario in ('warning', 'mixed') and n in (
            min(7, self.total_faces), 18, 33) else 1.9
        matrix = cv.getRotationMatrix2D((w / 2, h / 2), skew if n % 2 else -skew, 1)
        matrix[:, 2] += [pad_x // 2, pad_y // 2]
        page = _mixed_page(n, w, h) if self.scenario == 'mixed' else _page(n)
        frame = cv.warpAffine(page, matrix, (w + pad_x, h + pad_y), borderValue=(57, 47, 42),
                              flags=interpolation)
        bmp = cv.imencode('.bmp', frame)[1].tobytes()
        ticks = (before, clock(), clock())
        self.transfers.append([n, *(round((t - self.started) * 1000) for t in ticks)])
        return bmp, tuple(round(t * 1e9) for t in ticks), n

    def close(self):
        self.closed = True

    def measure(self, live):
        if live:
            raise ValueError('Practice only')
        return dict(start=self.started, hz=10**9, closed=self.closed,
                    pending=0, transfers=self.transfers,
                    feeder_empty=self.closed and len(self.transfers) == self.total_faces)

    def correct(self, raw, n):
        """Deskew a reduced practice frame. Never substitute for scanner geometry."""
        if self.scenario == 'missing_png' and n == min(15, self.total_faces) and not self.replay:
            raise ValueError('Simulated correction failure')
        bmp_width = int.from_bytes(raw[18:22], 'little')
        w, h, pad_x, pad_y, interpolation = self._frame_format(n, bmp_width)
        if (len(raw) != 54 + (w + pad_x) * (h + pad_y) * 3 or raw[:2] != b'BM'
                or bmp_width != w + pad_x
                or int.from_bytes(raw[22:26], 'little') != h + pad_y):
            raise ValueError('Unexpected practice frame')
        frame = np.frombuffer(raw, np.uint8, offset=54).reshape(h + pad_y, w + pad_x, 3)[::-1]
        mask = (frame[:, :, 1] > 160).astype('uint8')
        edges = cv.findContours(mask, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)[0]
        points = cv.approxPolyDP(max(edges, key=cv.contourArea), 2, True).reshape(4, 2)
        top, bottom = np.split(points[np.argsort(points[:, 1])], 2)
        corners = np.float32([*sorted(top, key=lambda p: p[0]), *sorted(bottom, key=lambda p: -p[0])])
        target = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
        matrix = cv.getPerspectiveTransform(corners, target)
        angle = math.degrees(math.atan2(*(corners[1] - corners[0])[::-1]))
        return cv.warpPerspective(frame, matrix, (w, h), flags=interpolation), dict(
            source_dims=[w, h], angle_method='practice_edges', matrix=matrix.tolist(),
            angle=round(angle, 2), angle_review=abs(angle) > 3, target_px=[w, h], simulated=True)
