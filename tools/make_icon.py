"""Draws the app's icon, web/icon.ico, used by the window and the Start menu shortcut.

From 48 px up it's "ng", a middle dot, "pc" on one line: white letters with an orange middle dot, after the
Harmony-NG h·ng mark (alexdelprete/ha-harmony-ng, MIT). At 16-32 px (title bars, small Start
menu entries) one line would leave about 3 px per letter, so those sizes show "ng" over "pc"
with the dot, on a dark rounded tile that reads on light and dark title bars.

    py -3.13 tools/make_icon.py <path to GlacialIndifference-Bold.otf>

Glacial Indifference is under the SIL Open Font License; it isn't included here. Needs Pillow.
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
WHITE, ORANGE, TILE = (255, 255, 255, 255), (254, 185, 57, 255), (34, 34, 38, 255)
# Proportions measured on the 256 px h·ng mark: x-height 66, dot 14, 19 px either side of the dot.
XH, DOT, GAP = 66, 14, 19
MARGIN = 14          # px at 256 kept clear at the left and right
SMALL = (16, 20, 24, 32)
LARGE = (48, 64, 128, 256)
SS = 8               # drawn this many times larger, then scaled down


def one_line(font_path, scale, n, left="ng", right="pc"):
    probe = ImageFont.truetype(font_path, 1000)
    xh_em = -probe.getbbox("x", anchor="ls")[1] / 1000
    font = ImageFont.truetype(font_path, max(1, round(XH * scale * n / 256 / xh_em)))
    xh, gap, dot = (v * scale * n / 256 for v in (XH, GAP, DOT))
    l0, _, l1, _ = font.getbbox(left, anchor="ls")
    r0, _, r1, _ = font.getbbox(right, anchor="ls")
    x = (n - ((l1 - l0) + 2 * gap + dot + (r1 - r0))) / 2
    base = n / 2 + xh / 2
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.text((x - l0, base), left, font=font, fill=WHITE, anchor="ls")
    cx, cy = x + (l1 - l0) + gap + dot / 2, base - xh / 2
    d.ellipse((cx - dot / 2, cy - dot / 2, cx + dot / 2, cy + dot / 2), fill=ORANGE)
    d.text((cx + dot / 2 + gap - r0, base), right, font=font, fill=WHITE, anchor="ls")
    return im


def fitted_scale(font_path):
    lo, hi = 0.2, 1.0
    for _ in range(30):
        mid = (lo + hi) / 2
        box = one_line(font_path, mid, 1024).getchannel("A").getbbox()
        if box[0] >= MARGIN * 4 and box[2] <= 1024 - MARGIN * 4:
            lo = mid
        else:
            hi = mid
    return lo


def stacked(font_path, size):
    """ng over pc, left-aligned, with the dot after ng between the lines, on a dark rounded tile."""
    n = size * SS
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, n - 1, n - 1), radius=n * 0.22, fill=TILE)
    font = ImageFont.truetype(font_path, int(n * 0.58))
    xh = -font.getbbox("x", anchor="ls")[1]
    r = n * 0.062                                            # the dot's radius
    # Centre the two lines as a block, from the top of "ng" to the bottom of p's descender, so
    # nothing is cut off at the tile's edge.
    step = n * 0.44                                          # baseline to baseline; g stays clear of p
    top = font.getbbox("ng", anchor="ls")[1]
    bottom = font.getbbox("pc", anchor="ls")[3]
    first = (n - (step + bottom - top)) / 2 - top
    b = font.getbbox("ng", anchor="ls")
    x = (n - (b[2] - b[0])) / 2 - b[0] - r * 1.2             # centred, less room for the dot
    d.text((x, first), "ng", font=font, fill=WHITE, anchor="ls")
    d.text((x, first + step), "pc", font=font, fill=WHITE, anchor="ls")   # same left edge as ng
    # The dot sits after ng, halfway down the gap between the two lines.
    cx, cy = x + b[2] + r * 1.7, first + (step - xh) / 2
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ORANGE)
    return im.resize((size, size), Image.LANCZOS)


def main(font_path):
    big = one_line(font_path, fitted_scale(font_path), 1024)
    frames = [stacked(font_path, s) for s in SMALL] + [big.resize((s, s), Image.LANCZOS) for s in LARGE]
    frames[-1].save(ROOT / "web" / "icon.ico", sizes=[f.size for f in frames], append_images=frames[:-1])
    print("wrote web/icon.ico: stacked at", ", ".join(map(str, SMALL)), "px; one line at", ", ".join(map(str, LARGE)), "px")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
