"""Render the HTML preview, run the interaction selftest, and shoot screenshots.

Usage:
    python design/preview/shoot.py [--out-dir <dir>] [--width 1180] [--height 720] [--no-shots]
"""
import argparse
import json
import pathlib
import sys

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / "shots"))
    ap.add_argument("--width", type=int, default=1180)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--no-shots", action="store_true")
    args = ap.parse_args()

    url = (ROOT / "index.html").as_uri()
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        b = None
        last = None
        for kw in ({}, {"channel": "msedge"}, {"channel": "chrome"}):
            try:
                b = p.chromium.launch(**kw)
                break
            except Exception as e:  # noqa: BLE001
                last = e
        if b is None:
            raise SystemExit(f"no usable chromium: {last}\nrun: playwright install chromium")

        pg = b.new_page(viewport={"width": args.width, "height": args.height}, device_scale_factor=2)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append("console: " + m.text) if m.type == "error" else None)

        # 1) interaction selftest
        pg.goto(url + "?selftest=1")
        pg.wait_for_timeout(700)
        title = pg.title()
        if not title.startswith("SELFTEST "):
            if errors:
                raise SystemExit("browser errors: " + "\n".join(errors))
            raise SystemExit("selftest did not run: " + title)
        result = json.loads(title[len("SELFTEST "):])
        print("selftest:", json.dumps(result, ensure_ascii=False))
        if not result.get("pass"):
            raise SystemExit("selftest failed")
        if errors:
            raise SystemExit("browser errors: " + "\n".join(errors))

        if args.no_shots:
            b.close()
            return 0

        def shot(name: str, wait: int = 350) -> None:
            pg.wait_for_timeout(wait)
            pg.screenshot(path=str(out_dir / name))

        def scroll_section(text: str) -> None:
            pg.evaluate(
                """t => {
                  const content = document.getElementById('content');
                  const els = [...document.querySelectorAll('#content .panel.active .sec-title, #content .panel.active .row .txt b')];
                  const el = els.find(e => e.textContent.includes(t));
                  if (el) {
                    const delta = el.getBoundingClientRect().top - content.getBoundingClientRect().top;
                    content.scrollTop = Math.max(0, content.scrollTop + delta - 10);
                  }
                }""",
                text,
            )
            pg.wait_for_timeout(220)

        # 2) onroad scenarios
        pg.goto(url)
        pg.wait_for_timeout(500)
        for scen in ("default", "lanechange", "blindspot", "standstill", "tuning", "calib", "overspeed"):
            pg.click(f"#scenarios button[data-scen={scen}]")
            shot(f"onroad-{scen}.png", 500)

        # 3) settings panels
        pg.click("#tabs button[data-goto=settings]")
        for panel in ("assist", "trip", "visuals", "vehicle", "models", "developer", "device", "software", "toggles"):
            pg.click(f".rail button[data-panel={panel}]")
            shot(f"settings-{panel}.png", 300)

        # scrolled views so the P2 additions are visible in the shots too
        pg.click(".rail button[data-panel=assist]")
        for idx, text in enumerate(("起步 / 停车", "扭矩横向控制", "日志与数据", "原地标定"), 1):
            scroll_section(text)
            shot(f"settings-assist-part{idx}.png", 250)

        pg.click(".rail button[data-panel=models]")
        scroll_section("NNLC 神经网络横向")
        shot("settings-models-nnlc.png", 250)

        pg.click(".rail button[data-panel=visuals]")
        scroll_section("限速与巡航")
        shot("settings-visuals-part2.png", 250)

        pg.click(".rail button[data-panel=developer]")
        scroll_section("显示调参曲线")
        shot("settings-developer-part2.png", 250)

        # force offline/online: confirm dialog + active state
        pg.click(".rail button[data-panel=device]")
        pg.click("#offroadBtn")
        shot("settings-force-offline-confirm.png", 250)
        pg.click("#offroadConfirm")
        shot("settings-force-offline-active.png", 250)
        pg.click("#offroadBtn")
        pg.click("#offroadConfirm")

        # 4) overlays
        pg.click(".rail button[data-panel=assist]")
        pg.click("#openTorque")
        shot("settings-torque-modal.png", 300)
        pg.click("#torqueBack")

        pg.click(".rail button[data-panel=developer]")
        pg.click("#openCrash")
        shot("settings-crash-modal.png", 300)
        pg.click("#crashClose")

        # external storage cycle: mounted -> no drive -> needs format -> confirm dialog
        pg.click("#storageBtn")
        pg.click("#storageBtn")
        pg.click("#storageBtn")
        shot("settings-storage-format.png", 2400)
        pg.click("#formatCancel")

        b.close()
    print("saved to", out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
