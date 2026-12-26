"""Small generated practice pages. No device, profile or captured image access."""
import math
import time

import cv2 as cv
import numpy as np

from channel import BATCH, clock, key_for

SCENARIOS = ('normal', 'warning', 'missing_png', 'interrupted')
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


class _DemoPairs:
    """Known pairing from the generator only. No physical side inference."""
    def __init__(self):
        self.pairs, self.failures, self.events = [], [], []

    def observe(self, row, raw):
        n = row['n']
        if n % 2 == 0:
            self.pairs.append(dict(sheet=n // 2, sides=[key_for(n - 2), key_for(n - 1)],
                                   completed_at=row['received_at'], status='consistent',
                                   simulated=True, used=[]))

    def summary(self):
        missing = list(range(len(self.pairs) + 1, BATCH // 2 + 1))
        return dict(version='demo', simulated=True, pairs=self.pairs, events=[], alerts=[],
                    missing=missing, uncertain=[], order_review=[], failures=self.failures,
                    review_required=bool(missing or self.failures))


class DemoSource:
    VERSION = 'practice-bmp-v1'

    def __init__(self, scenario, *, replay=False, paced=False):
        if scenario not in SCENARIOS:
            raise ValueError('Unknown practice case')
        self.profile = dict(synthetic=self.VERSION, scenario=scenario)
        self.scenario = scenario
        self.replay = replay
        self.paced = paced
        self.monitor = _DemoPairs()
        self.transfers = []
        self.started = None
        self.closed = False

    def start(self, mode):
        if mode != 'Synthetic' or self.replay or self.started is not None:
            raise ValueError('Practice only')
        self.started = clock()

    def get(self, i):
        if i != len(self.transfers) or self.closed:
            raise ValueError('Unexpected practice event')
        if i >= BATCH or (self.scenario == 'interrupted' and i == 29):
            return None
        before = clock()
        n = i + 1
        if self.paced:
            # Give operators time to see progress and request a stop during practice.
            time.sleep(max(0, self.started + n * .12 - before))
        skew = 4.8 if self.scenario == 'warning' and n in (7, 18, 33) else 1.9
        matrix = cv.getRotationMatrix2D((W / 2, H / 2), skew if n % 2 else -skew, 1)
        matrix[:, 2] += [48, 50]
        frame = cv.warpAffine(_page(n), matrix, (576, 820), borderValue=(57, 47, 42))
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
                    pending=0, transfers=self.transfers)

    def correct(self, raw, n):
        """Deskew a reduced practice frame. Never substitute for scanner geometry."""
        if self.scenario == 'missing_png' and n == 15 and not self.replay:
            raise ValueError('Simulated correction failure')
        if len(raw) != 54 + 576 * 820 * 3 or raw[:2] != b'BM':
            raise ValueError('Unexpected practice frame')
        frame = np.frombuffer(raw, np.uint8, offset=54).reshape(820, 576, 3)[::-1]
        mask = (frame[:, :, 1] > 160).astype('uint8')
        edges = cv.findContours(mask, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)[0]
        points = cv.approxPolyDP(max(edges, key=cv.contourArea), 2, True).reshape(4, 2)
        top, bottom = np.split(points[np.argsort(points[:, 1])], 2)
        corners = np.float32([*sorted(top, key=lambda p: p[0]), *sorted(bottom, key=lambda p: -p[0])])
        target = np.float32([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]])
        matrix = cv.getPerspectiveTransform(corners, target)
        angle = math.degrees(math.atan2(*(corners[1] - corners[0])[::-1]))
        return cv.warpPerspective(frame, matrix, (W, H)), dict(
            source_dims=[W, H], angle_method='practice_edges', matrix=matrix.tolist(),
            angle=round(angle, 2), angle_review=abs(angle) > 3, target_px=[W, H], simulated=True)
