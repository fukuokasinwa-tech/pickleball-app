"""参加費なしのチラシ（A4 縦に1枚）を作る。元は build_flyer.py の黒とオレンジのチラシ。

使い方:
    pip install segno playwright
    python flyer/build_flyer_a4_nofee.py
できるもの（flyer/ の中）:
    yamepick_flyer_A4_nofee.pdf  … 印刷用（A4 縦・1枚）
    yamepick_flyer_A4_nofee.png  … 確認用の画像
文章は build_flyer.py の CONTENT を使い、参加費の行だけ外しています。
"""

from __future__ import annotations

import os
import sys

import build_flyer as base

HERE = base.HERE
NAME = "yamepick_flyer_A4_nofee"
SCALE = 210 / 148.5  # A5 のデザインを A4 の大きさに拡大


def build() -> str:
    content = dict(base.CONTENT)
    content["info"] = [row for row in base.CONTENT["info"] if row[1] != "参加費"]
    base.LOGO_URI = base.data_uri(base.LOGO, "image/png")
    base.QR_ENTRY = base.qr_svg(base.ENTRY_URL)
    base.QR_INSTA = base.qr_svg(base.INSTAGRAM_URL)
    css = (base.CSS.replace("FONT_BOLD", base.data_uri(os.path.join(base.FONT_DIR, "MPLUSRounded1c-Bold.ttf"), "font/ttf"))
                   .replace("FONT_BLACK", base.data_uri(os.path.join(base.FONT_DIR, "MPLUSRounded1c-Black.ttf"), "font/ttf"))
                   .replace("@page { size: 297mm 210mm;", "@page { size: 210mm 297mm;")
                   .replace("html, body { width: 297mm; height: 210mm; }", "html, body { width: 210mm; height: 297mm; overflow: hidden; }"))
    css += f"\n.flyer {{ zoom: {SCALE:.4f}; }}\n"
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>YAME PICK チラシ（A4・参加費なし）</title>
<style>{css}</style></head>
<body>{base.flyer_html(content)}</body></html>"""


def main() -> None:
    from playwright.sync_api import sync_playwright

    html_path = os.path.join(HERE, NAME + ".html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build())
    exe = os.environ.get("CHROMIUM_PATH")
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": exe} if exe else {}))
        page = browser.new_page(viewport={"width": 794, "height": 1123}, device_scale_factor=3)
        page.goto("file://" + html_path)
        page.wait_for_timeout(1500)
        page.pdf(path=os.path.join(HERE, NAME + ".pdf"), width="210mm", height="297mm",
                 print_background=True, margin={"top": "0", "right": "0", "bottom": "0", "left": "0"})
        page.screenshot(path=os.path.join(HERE, NAME + ".png"), full_page=False)
        browser.close()
    os.remove(html_path)
    print("作成しました:", os.path.join(HERE, NAME + ".pdf"))


if __name__ == "__main__":
    sys.exit(main())
