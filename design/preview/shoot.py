"""Render the settings preview and shoot the new MADS section (dev helper).

Usage:
    python design/preview/shoot.py [--out <png>]
"""
import argparse
import pathlib
import sys

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "shots" / "settings-mads.png"))
    ap.add_argument("--width", type=int, default=1180)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args()

    url = (ROOT / "index.html").as_uri()
    pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = None
        for kw in ({}, {"channel": "msedge"}, {"channel": "chrome"}):
            try:
                b = p.chromium.launch(**kw)
                break
            except Exception as e:                      # noqa: BLE001
                last = e
        if b is None:
            raise SystemExit(f"no usable chromium: {last}\nrun: playwright install chromium")
        pg = b.new_page(viewport={"width": args.width, "height": args.height}, device_scale_factor=2)
        pg.goto(url)
        pg.wait_for_timeout(500)
        pg.keyboard.press("2")            # jump to the settings screen
        pg.wait_for_timeout(300)
        pg.evaluate("document.getElementById('sec-mads').scrollIntoView({block:'start'})")
        pg.wait_for_timeout(600)
        pg.screenshot(path=args.out)
        b.close()
    print("saved", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())