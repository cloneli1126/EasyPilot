"""Render the sidebar nav icons (from design/preview/index.html svgs) to 64px PNGs.

Usage:
    python design/icons/make_icons.py

Writes epl_nav_<name>.png next to this script (white strokes, transparent bg;
the app tints them at draw time).
"""

import pathlib

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent

HEAD = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="#ffffff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">')

ICONS = {
  "device": '<path d="M4 15.5h16M5.5 15.5 7 9.8A2 2 0 0 1 8.9 8.3h6.2a2 2 0 0 1 1.9 1.5l1.5 5.7"/>'
            '<circle cx="7.5" cy="17.6" r="1.6"/><circle cx="16.5" cy="17.6" r="1.6"/>',
  "assist": '<circle cx="12" cy="12" r="8.2"/><path d="M3.9 12h6.3M13.8 12h6.3M12 12v8.1"/>',
  "models": '<rect x="6.5" y="6.5" width="11" height="11" rx="2.2"/><rect x="9.8" y="9.8" width="4.4" height="4.4" rx="1"/>'
            '<path d="M9.4 3.2v3.3M14.6 3.2v3.3M9.4 17.5v3.3M14.6 17.5v3.3M3.2 9.4h3.3M3.2 14.6h3.3'
            'M17.5 9.4h3.3M17.5 14.6h3.3"/>',
  "toggles": '<circle cx="12" cy="12" r="4"/><path d="M12 2.6v2.2M12 19.2v2.2M2.6 12h2.2M19.2 12h2.2'
             'M5.4 5.4l1.6 1.6M17 17l1.6 1.6M18.6 5.4 17 7M7 17l-1.6 1.6"/>',
  "network": '<path d="M3.4 9.4a13 13 0 0 1 17.2 0M6.6 12.9a8.6 8.6 0 0 1 10.8 0M9.7 16.3a4.2 4.2 0 0 1 4.6 0"/>'
             '<circle cx="12" cy="19.6" r="1.1" fill="#ffffff" stroke="none"/>',
  "software": '<circle cx="12" cy="12" r="3.1"/><path d="M19.3 14.6a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83'
              'l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.11a1.7 1.7 0 0 0-1.11-1.56 '
              '1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.56-1.03'
              'H3a2 2 0 1 1 0-4h.11a1.7 1.7 0 0 0 1.56-1.11 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06'
              'a1.7 1.7 0 0 0 1.87.34H9.1a1.7 1.7 0 0 0 1.03-1.56V3a2 2 0 1 1 4 0v.11a1.7 1.7 0 0 0 1.03 1.56 '
              '1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.08a1.7 1.7 0 0 0 1.56 1.03'
              'H21a2 2 0 1 1 0 4h-.11a1.7 1.7 0 0 0-1.56 1.03z"/>',
  "firehose": '<path d="M12 3c1 3-2 4.5-2 7.5A3.8 3.8 0 0 0 13.8 14c1.5 0 2.4-1 2.6-2.4 1.8 1.5 2.6 3.4 2.6 5.2a7 7 0 0 1-14 0'
              'c0-4 3-6.6 4.2-8.6 1 1 1.8 1.6 2.4 3C12.4 8.5 12.6 5.6 12 3z"/>',
  "developer": '<path d="M9 7 4 12l5 5M15 7l5 5-5 5"/>',
  "visuals": '<path d="M2.8 12s3.3-6.4 9.2-6.4S21.2 12 21.2 12s-3.3 6.4-9.2 6.4S2.8 12 2.8 12z"/>'
             '<circle cx="12" cy="12" r="2.8"/>',
}


def main() -> int:
  from PIL import Image

  with sync_playwright() as p:
    b = None
    for kw in ({"channel": "chrome"}, {"channel": "msedge"}, {}):
      try:
        b = p.chromium.launch(**kw)
        break
      except Exception:
        b = None
    if b is None:
      raise SystemExit("no browser available")
    for name, body in ICONS.items():
      page = b.new_page(viewport={"width": 64, "height": 64}, device_scale_factor=1)
      html = (f'<body style="margin:0;background:#000"><style>svg{{width:64px;height:64px;display:block}}'
              f'</style>{HEAD}{body}</svg></body>')
      page.set_content(html)
      page.wait_for_timeout(150)
      tmp = ROOT / f"_tmp_{name}.png"
      page.screenshot(path=str(tmp))
      page.close()

      lum = Image.open(tmp).convert("L")
      rgba = Image.new("RGBA", lum.size, (255, 255, 255, 255))
      rgba.putalpha(lum)
      out = ROOT / f"epl_nav_{name}.png"
      rgba.save(out)
      tmp.unlink(missing_ok=True)
      print("wrote", out)
    b.close()
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
