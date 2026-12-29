"""Prepare a user-provided logo PNG (opaque background) for in-app use.

Usage:
    python design/logo/prep_user_logo.py [--src <png>] [--sizes 512,128]

What it does:
  1. detects the badge bbox (non-white area of the source image)
  2. cuts the badge into a square and applies a circular alpha mask
     (corners become transparent so it sits cleanly on the dark rail)
  3. writes mark-<size>.png next to this script
"""

import argparse
import pathlib

from PIL import Image, ImageDraw, ImageFilter

ROOT = pathlib.Path(__file__).resolve().parent
DEFAULT_SRC = r"H:\Openpilot\example\pic\easypilot_logo.png"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--sizes", default="512,128")
    ap.add_argument("--threshold", type=int, default=200,
                    help="non-white threshold (0-255); the badge background is ~240-250")
    args = ap.parse_args()

    im = Image.open(args.src).convert("RGB")
    g = im.convert("L")
    mask = g.point(lambda v: 255 if v < args.threshold else 0)
    bbox = mask.getbbox()
    if bbox is None:
        raise SystemExit("no non-white area found")
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    size = max(w, h) + 2  # tiny safety margin
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    r = size / 2
    print(f"src={im.size} bbox={bbox} badge={w}x{h} -> square {int(size)}")

    # circular alpha (soft edge)
    alpha = Image.new("L", im.size, 0)
    d = ImageDraw.Draw(alpha)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    alpha = alpha.filter(ImageFilter.GaussianBlur(max(1.0, size / 400)))

    rgba = im.convert("RGBA")
    rgba.putalpha(alpha)

    sq = Image.new("RGBA", (int(size), int(size)), (0, 0, 0, 0))
    sq.paste(rgba, (int(round(r - cx)), int(round(r - cy))))

    for s in args.sizes.split(","):
        s = int(s)
        out = ROOT / f"mark-{s}.png"
        sq.resize((s, s), Image.LANCZOS).save(out)
        print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
