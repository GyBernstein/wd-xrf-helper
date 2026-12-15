"""Read the owner-drawn Stage line at the measured Windows display scale."""

from itertools import groupby
import re

from .core import decimal


# Character samples from the M4 status font, centered on an 8 x 10 canvas.
# One hex digit per pixel, from background (0) to dark ink (f).
_GLYPHS = {
    "0": "03bdda20088668800a4115a00a2003a00a2003a00a2003a00a2003a00a3114a00975589003ceeb20",
    "1": "00066200059c8200048b820000077200000772000007720000077200000772000249953007deeea0",
    "2": "39ddc820476678612310267200002662000158610014872001576200257620005a9644316deeeeb4",
    "3": "09dddb4008656890041016b000135780003bd810000136a0000004a0040014b0095457900beeeb20",
    "4": "0000386200027a72002589720156676214743662275126624bcabcc626889bb50000266200002662",
    "5": "28cddda438865541375100003785431039dffc51012236830000047312101473365457733adeea41",
    "6": "0049dd9004885530087400000b7444200deffe800a5224a0094001900951019008754590019dee60",
    "7": "0cddddd0055558c00000259000004750000169100005860000188200005860000197300004b50000",
    "8": "029ddd50087667900a5103a00864458003aeed5007522580093001800a5001900a85459003beee60",
    "9": "14add9403776677338401474374002743861137426bddec502455795000026730134686216bec620",
    "X": "87100169695114872784377303788851005bc610005cc710048998512785487368511586a710016a",
    "Y": "97200268784114863763376314877841027bb6100038720000277100002771000027710000276100",
    "Z": "7ddddddd255557ac000015960000488100039710003a720003973000378200006b7444449eeeeeee",
}
_TEMPLATES = {key: tuple(int(ch, 16) for ch in data) for key, data in _GLYPHS.items()}
_ROW = re.compile(r"X:(\d{1,3}\.\d{2})mmY:(\d{1,3}\.\d{2})mmZ:(\d{1,3}\.\d{2})mm")


def _classify(rows, left, right, threshold):
    width = right - left + 1
    ink = [y for y, row in enumerate(rows) if min(row[left:right + 1]) < threshold]
    if width <= 3:
        if ink[0] >= 7:
            return "."
        if 2 <= ink[0] <= 4 and ink[-1] >= 8 and 5 not in ink:
            return ":"
        return None
    if 10 <= width <= 13 and 2 <= ink[0] <= 4 and ink[-1] >= 8:
        return "m"
    if not (4 <= width <= 9 and ink[0] <= 1 and ink[-1] >= 8):
        return None

    # Average adjacent samples for glyphs whose center falls between pixels.
    sample = []
    for row in rows:
        for column in range(8):
            x = left + right - 7 + 2 * column
            brightness = sum(row[i] if left <= i <= right else 708 for i in (x // 2, (x + 1) // 2))
            sample.append(max(0, 15 - brightness // 90))
    scores = sorted((sum((a - b) ** 2 for a, b in zip(sample, template)), char)
                    for char, template in _TEMPLATES.items())
    best, char = scores[0]
    if best > 475 or scores[1][0] - best < 100:
        return None
    return char


def read_stage_digits(rect, pixel):
    """Require all three labels, decimal points and units. Never guess a target."""
    left, top, right, bottom = rect
    rows = []
    for y in range(top, bottom):
        row = []
        for x in range(left, right):
            value = pixel(x, y)
            if value == 0xFFFFFFFF:
                return None
            row.append((value & 255) + ((value >> 8) & 255) + ((value >> 16) & 255))
        rows.append(row)
    text_rows = [y for y, row in enumerate(rows) if sum(v < 480 for v in row) >= 20]
    if len(text_rows) != 10 or text_rows[-1] - text_rows[0] != 9:
        return None
    rows = rows[text_rows[0]:text_rows[-1] + 1]
    minima = [min(column) for column in zip(*rows)]
    positions = set()
    # Different subpixel phases can join adjacent characters at one threshold.
    for threshold in (415, 390, 440):
        columns = [x for x, value in enumerate(minima) if value < threshold]
        chars = []
        for _, group in groupby(enumerate(columns), key=lambda pair: pair[1] - pair[0]):
            xs = [x for _, x in group]
            char = _classify(rows, xs[0], xs[-1], threshold)
            if char is None:
                break
            chars.append(char)
        else:
            match = _ROW.fullmatch("".join(chars))
            if match:
                positions.add(tuple(map(decimal, match.groups())))
    return positions.pop() if len(positions) == 1 else None
