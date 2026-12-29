"""Export the leopard-head mark SVG to PNG files.

Usage:
    python design/logo/export.py [--size 512] [--out <png>]

Renders epl-mark.svg through a headless browser (Chrome/Edge fallback) and
writes PNG files under design/logo/.
"""

import argparse
import pathlib

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent


def _launch(p):
  for kw in ({"channel": "chrome"}, {"channel": "msedge"}, {}):
    try:
      return p.chromium.launch(**kw)
    except Exception:
      continue
  raise SystemExit("no browser available (install playwright chromium or Chrome/Edge)")


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--size", type=int, default=512)
  ap.add_argument("--out", default="")
  args = ap.parse_args()

  out = pathlib.Path(args.out) if args.out else ROOT / f"mark-{args.size}.png"
  svg = (ROOT / "epl-mark.svg").read_text(encoding="utf-8")

  with sync_playwright() as p:
    b = _launch(p)
    page = b.new_page(viewport={"width": args.size, "height": args.size}, device_scale_factor=1)
    page.set_content(f'<body style="margin:0"><style>svg{{width:{args.size}px;height:{args.size}px}}</style>{svg}</body>')
    page.wait_for_timeout(200)
    page.screenshot(path=str(out))
    b.close()
  print("wrote", out)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
