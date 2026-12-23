"""Render the logo preview and screenshot it (dev helper).

Usage:
    python design/logo/shoot.py [--out <png>]

Needs playwright with a chromium build (same as design/preview/shoot.py).
"""

import argparse
import pathlib

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "shots" / "mark.png"))
    ap.add_argument("--width", type=int, default=760)
    ap.add_argument("--height", type=int, default=380)
    args = ap.parse_args()

    url = (ROOT / "preview.html").as_uri()
    pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = None
        for kw in ({"channel": "chrome"}, {"channel": "msedge"}, {}):
            try:
                b = p.chromium.launch(**kw)
                break
            except Exception:
                b = None
        if b is None:
            raise SystemExit("no browser available (install playwright chromium or Chrome/Edge)")
        page = b.new_page(viewport={"width": args.width, "height": args.height}, device_scale_factor=2)
        page.goto(url)
        page.wait_for_timeout(300)
        page.screenshot(path=args.out)
        b.close()
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
