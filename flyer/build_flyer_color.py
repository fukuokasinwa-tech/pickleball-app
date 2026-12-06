"""カラー版チラシ（A4横に A5 縦×2）。インク節約版をもとに、うすい色（パステル）を足して明るくしたもの。

使い方:
    pip install segno playwright
    python flyer/build_flyer_color.py
できるもの（flyer/ の中）:
    yamepick_flyer_color_A4.pdf  … 印刷用（A4横・真ん中で切ると A5 が2枚）
    yamepick_flyer_color_A4.png  … 確認用の画像
"""
import base64, os, sys
import segno
OUT = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(OUT)
u = lambda p, m: f"data:{m};base64," + base64.b64encode(open(p, "rb").read()).decode()
BOLD = u(f"{ROOT}/assets/fonts/MPLUSRounded1c-Bold.ttf", "font/ttf")
BLACK = u(f"{ROOT}/assets/fonts/MPLUSRounded1c-Black.ttf", "font/ttf")
qr = lambda url: segno.make(url, error="m").svg_inline(scale=4, dark="#111", light="#fff", border=2, omitsize=True)
QR_ENTRY = qr("https://fukuokasinwa-tech.github.io/pickleball-app/")
QR_INSTA = qr("https://www.instagram.com/yamepick/")
LOGO = u(f"{ROOT}/assets/logo.png", "image/png")

# 線だけで描くロゴ風マーク（塗りなし＝インクが少ない）
MARK = """<svg viewBox="0 0 120 120" class="mark"><circle cx="60" cy="60" r="56" fill="none" stroke="#111" stroke-width="3"/>
<circle cx="60" cy="60" r="50" fill="none" stroke="#F08C00" stroke-width="1.6" stroke-dasharray="3 3"/>
<g transform="rotate(-35 60 70)"><ellipse cx="60" cy="58" rx="20" ry="24" fill="none" stroke="#111" stroke-width="3"/>
<rect x="56" y="82" width="8" height="20" rx="3" fill="none" stroke="#111" stroke-width="3"/></g>
<circle cx="80" cy="40" r="11" fill="none" stroke="#111" stroke-width="3"/>
<g fill="#111"><circle cx="80" cy="40" r="2"/><circle cx="75" cy="35" r="1.6"/><circle cx="85" cy="35" r="1.6"/><circle cx="75" cy="45" r="1.6"/><circle cx="85" cy="45" r="1.6"/></g></svg>"""

POINTS = [("🔰", "はじめてでも大丈夫", "ルールは5分で覚えられる。経験者がやさしく教えます"),
          ("🏓", "パドル無料貸出", "道具はいりません。動ける服で来るだけ"),
          ("👨‍👩‍👧", "親子・シニアも", "世代をこえて、みんなで楽しめる")]
INFO = [("📅 日時", "毎月開催！ 最新の日程は下のQRから"),
        ("📍 場所", "旧忠見小学校 体育館（八女市忠見980）"),
        ("💰 参加費", "はじめての方 1,000円 ／ 2回目から 500円"),
        ("👟 持ち物", "動きやすい服装・室内シューズ・飲み物"),
        ("🙆 参加", "<b>1回だけの単発参加もOK！</b> 見学（無料）もどうぞ")]

def flyer():
    pts = "".join(f'<div class="pt" style="background:{bg}"><div class="no">{ic}</div><div><div class="t">{t}</div><div class="d">{d}</div></div></div>'
                  for (ic, t, d), bg in zip(POINTS, ["#FFE9C7", "#DDF5E4", "#FFE3EE"]))
    info = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in INFO)
    return f"""<section class="flyer"><div class="card">
<header><div class="ht"><div class="kicker">PICKLEBALL COMMUNITY in 八女</div>
<h1><span class="o">ピックルボール、</span><br>はじめよう！</h1><p class="lead">いま話題の新スポーツを、八女で。</p></div><img class="logo" src="{LOGO}"></header>
<div class="what"><h2>ピックルボールってなに？</h2>
<p>テニス・卓球・バドミントンのいいところを集めた、アメリカ生まれのラケットスポーツ。コートが小さく、ボールもゆっくり。
運動が久しぶりの人でも、<b>その日のうちにラリーが続く！</b></p></div>
<div class="pts">{pts}</div>
<div class="theme">テーマは <span>楽しむ</span><span>つながる</span><span>健康になる</span></div>
<table class="info">{info}</table>
<div class="cta"><div class="ct"><div class="c1">日程チェック＆参加登録は</div><div class="c2">スマホでQRを読み取るだけ！</div>
<div class="c3">はじめての方も、まずは見学からどうぞ</div></div>
<div class="qr">{QR_ENTRY}<div>日程・参加登録</div></div><div class="qr">{QR_INSTA}<div>Instagram</div></div></div>
<footer>YAME PICK ─ 八女でピックルボールを楽しむコミュニティ</footer></div></section>"""

CSS = f"""@font-face{{font-family:MPR;font-weight:700;src:url("{BOLD}")}} @font-face{{font-family:MPR;font-weight:900;src:url("{BLACK}")}}
@page{{size:297mm 210mm;margin:0}}
*{{box-sizing:border-box;margin:0;padding:0}}
:root{{--ink:#111;--acc:#FE971A;--light:#FFF4E5;--y:#FFF3B8;--g:#DDF5E4;--b:#DDEEFF;--p:#FFE3EE}}
html,body{{width:297mm;height:210mm;background:#fff}}
body{{font-family:MPR,"Noto Color Emoji",sans-serif;font-weight:700;color:var(--ink);display:flex;-webkit-print-color-adjust:exact;print-color-adjust:exact}}
.flyer{{width:148.5mm;height:210mm;padding:6mm}}
.card{{height:100%;border:.7mm solid var(--ink);border-radius:5mm;padding:4mm 5mm 0;background:#FFFDF7;display:flex;flex-direction:column;gap:2.6mm}}
header{{display:flex;justify-content:space-between;align-items:flex-start;gap:3mm;background:linear-gradient(135deg,#FFE9C7,#FFF6D6);border:.6mm solid var(--ink);border-radius:4mm;padding:3mm 3.5mm}}
.kicker{{color:var(--acc);font-size:2.8mm;letter-spacing:.12em;font-weight:900}}
h1{{font-size:10mm;line-height:1.18;font-weight:900;margin-top:1.6mm}}
h1{{color:var(--ink)}} h1 .o{{color:var(--acc)}}
.lead{{font-size:3.8mm;margin-top:1.6mm}}
.logo{{width:27mm;flex:none;transform:rotate(-8deg)}}
.what{{background:var(--b);border:.5mm solid var(--ink);border-radius:3.5mm;padding:2.4mm 3.6mm;box-shadow:1mm 1.2mm 0 var(--acc)}}
h2{{font-size:4.4mm;font-weight:900;margin-bottom:1mm}} h2::before{{content:"🏓 "}}
.what p{{font-size:3.2mm;line-height:1.7}}
b{{font-weight:900;border-bottom:.6mm solid var(--acc)}}
.pts{{display:grid;grid-template-columns:repeat(3,1fr);gap:2.2mm}}
.pt{{background:var(--light);border:.5mm solid var(--ink);text-align:center;align-items:center;border-radius:3.5mm;padding:2mm 2.2mm;display:flex;flex-direction:column;gap:1mm}}
.no{{font-size:6mm;line-height:1}}
.pt .t{{font-size:3.4mm;font-weight:900}}.pt .d{{font-size:2.5mm;line-height:1.45;margin-top:.4mm}}
.theme{{text-align:center;font-size:3.3mm;font-weight:900}}
.theme span{{display:inline-block;color:var(--ink);background:var(--y);border:.4mm solid var(--ink);border-radius:99mm;padding:.4mm 2.6mm;margin:0 .6mm}}
.info{{width:100%;border-collapse:collapse;font-size:3.1mm;line-height:1.5;background:#fff;border:.5mm solid var(--ink);border-radius:3.5mm;overflow:hidden}}.info tr:nth-child(odd){{background:#FFF8EC}}.info th{{padding-left:2.5mm !important}}
.info th{{text-align:left;white-space:nowrap;padding:1.3mm 3mm 1.3mm 0;font-weight:900;vertical-align:top;width:18mm}}
.info td{{padding:1.3mm 0}}
.info tr{{border-bottom:.25mm dashed #999}}
.cta{{display:flex;gap:2.4mm;align-items:center;background:var(--y);border:.7mm solid var(--ink);box-shadow:1mm 1.2mm 0 var(--acc);border-radius:3.5mm;padding:2.2mm 2.6mm}}
.ct{{flex:1}}.c1{{font-size:3.1mm}}.c2{{font-size:4.1mm;font-weight:900;margin-top:.4mm;color:#E60012}}.c3{{font-size:2.5mm;color:#444;margin-top:.8mm}}
.qr{{background:#fff;border-radius:2mm;padding:1mm;width:20mm;text-align:center;font-size:2.1mm;font-weight:900;line-height:1.2}}.qr svg{{width:100%;height:auto;display:block}}
footer{{margin-top:auto;background:var(--acc);border-radius:3mm 3mm 0 0;font-weight:900;text-align:center;font-size:2.7mm;padding:2mm 0}}"""

html = f"<!doctype html><html lang=ja><head><meta charset=utf-8><style>{CSS}</style></head><body>{flyer()}{flyer()}</body></html>"
html_path = os.path.join(OUT, "flyer_color.html")
open(html_path, "w", encoding="utf-8").write(html)

if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    exe = os.environ.get("CHROMIUM_PATH")  # 入っているブラウザを使うときに指定
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": exe} if exe else {}))
        page = browser.new_page(viewport={"width": 1123, "height": 794}, device_scale_factor=3)
        page.goto("file://" + html_path)
        page.wait_for_timeout(1500)
        page.pdf(path=os.path.join(OUT, "yamepick_flyer_color_A4.pdf"), width="297mm", height="210mm",
                 print_background=True, margin={"top": "0", "right": "0", "bottom": "0", "left": "0"})
        page.screenshot(path=os.path.join(OUT, "yamepick_flyer_color_A4.png"))
        browser.close()
    print("作成しました:", os.path.join(OUT, "yamepick_flyer_color_A4.pdf"))
