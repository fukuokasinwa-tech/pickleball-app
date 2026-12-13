"""ピックルボールの公式ルール かんたんガイド（6枚の画像）を作る。

使い方:  python flyer/rules/build_rules.py
できるもの: assets/rules/rule_1.png 〜 rule_6.png（1080×1350・アプリの「公式ルール」で表示）
必要: pip install playwright（Chromium は CHROMIUM_PATH で指定できる）
"""

from __future__ import annotations

import os

from playwright.sync_api import sync_playwright

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FONT_DIR = os.path.join(ROOT, "assets", "fonts")
OUT_DIR = os.path.join(ROOT, "assets", "rules")

# ---- コートの図（上から見た図。横 44ft・たて 20ft を 20px/ft で描く） ----
def court(extra: str = "", w: int = 880) -> str:
    return f'''<svg viewBox="-40 -70 960 510" width="{w}" xmlns="http://www.w3.org/2000/svg" font-family="MPR" font-weight="900">
  <rect x="0" y="0" width="880" height="400" fill="#2E7D5B" stroke="#fff" stroke-width="6"/>
  <rect x="300" y="0" width="140" height="400" fill="#E9A23B"/>
  <rect x="440" y="0" width="140" height="400" fill="#E9A23B"/>
  <line x1="0" y1="200" x2="300" y2="200" stroke="#fff" stroke-width="6"/>
  <line x1="580" y1="200" x2="880" y2="200" stroke="#fff" stroke-width="6"/>
  <line x1="300" y1="0" x2="300" y2="400" stroke="#fff" stroke-width="6"/>
  <line x1="580" y1="0" x2="580" y2="400" stroke="#fff" stroke-width="6"/>
  <rect x="0" y="0" width="880" height="400" fill="none" stroke="#fff" stroke-width="6"/>
  <line x1="440" y1="-24" x2="440" y2="424" stroke="#111" stroke-width="12"/>
  <line x1="440" y1="-24" x2="440" y2="424" stroke="#fff" stroke-width="4" stroke-dasharray="6 6"/>
  {extra}
</svg>'''


SLIDES: list[str] = []

# 1. 表紙＋コート
SLIDES.append(f'''
<div class="head"><div class="kicker">YAME PICK ルールガイド ①</div>
<h1>ピックルボール<br><span>公式ルール</span>かんたんガイド</h1></div>
<div class="card">
  <h2>🏟️ コートの大きさ</h2>
  {court('''
  <text x="370" y="215" fill="#111" font-size="30" text-anchor="middle">キッチン</text>
  <text x="510" y="215" fill="#111" font-size="30" text-anchor="middle">キッチン</text>
  <text x="150" y="110" fill="#fff" font-size="30" text-anchor="middle">左サービス</text>
  <text x="150" y="310" fill="#fff" font-size="30" text-anchor="middle">右サービス</text>
  <text x="730" y="110" fill="#fff" font-size="30" text-anchor="middle">右サービス</text>
  <text x="730" y="310" fill="#fff" font-size="30" text-anchor="middle">左サービス</text>
  <text x="440" y="-30" fill="#111" font-size="28" text-anchor="middle">ネット</text>
  <text x="440" y="462" fill="#111" font-size="26" text-anchor="middle">← 長さ 13.41m →</text>
  ''')}
  <div class="facts">
    <div><b>13.41m × 6.10m</b><span>バドミントンのダブルスと同じ大きさ</span></div>
    <div><b>キッチン 2.13m</b><span>ネットから2.13mの場所（ノンボレーゾーン）</span></div>
    <div><b>ネットの高さ</b><span>真ん中 86cm・両はし 91cm</span></div>
  </div>
</div>
<div class="card dark">
  <h2>🔑 まずはこの3つだけ！</h2>
  <ol class="big">
    <li><b>サーブは下から</b>、ななめの相手コートへ</li>
    <li><b>2バウンドルール</b>：最初の2球はワンバウンドさせて打つ</li>
    <li><b>キッチンの中ではボレー禁止</b></li>
  </ol>
</div>''')

# 2. サーブ
SLIDES.append(f'''
<div class="head"><div class="kicker">YAME PICK ルールガイド ②</div><h1>🎾 <span>サーブ</span>のルール</h1></div>
<div class="card">
  {court('''
  <rect x="0" y="200" width="300" height="200" fill="#FE971A" opacity=".35"/>
  <rect x="580" y="0" width="300" height="200" fill="#FFE14D" opacity=".55"/>
  <circle cx="-14" cy="300" r="20" fill="#FFE14D" stroke="#111" stroke-width="4"/>
  <path d="M 10 300 Q 400 40 730 110" fill="none" stroke="#111" stroke-width="8" stroke-dasharray="18 10" marker-end="url(#ar)"/>
  <defs><marker id="ar" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#111"/></marker></defs>
  <text x="730" y="70" fill="#111" font-size="34" text-anchor="middle">ここに入れる</text>
  <text x="510" y="330" fill="#E60012" font-size="80" text-anchor="middle">✕</text>
  <text x="150" y="380" fill="#111" font-size="26" text-anchor="middle">サーブする人</text>
  ''', 630)}
  <div class="cap">ななめ（対角線）の相手コートへ。<b>キッチンに落ちたら失敗</b>（キッチンのラインに乗ってもアウト）</div>
</div>
<div class="grid2">
  <div class="card mini"><div class="ic">⬇️</div><b>下から打つ</b><span>パドルは<em>おへそより下</em>でボールに当てる。下から上へ振る</span></div>
  <div class="card mini"><div class="ic">🦶</div><b>足はラインの後ろ</b><span>打つときは<em>ベースラインを踏まない</em>。片足は後ろに</span></div>
  <div class="card mini"><div class="ic">☝️</div><b>サーブは1回だけ</b><span>テニスのような<em>2回目はない</em>。失敗したら交代</span></div>
  <div class="card mini"><div class="ic">🕸️</div><b>ネットにさわってもOK</b><span>ネットに当たって正しい場所に入れば<em>そのまま続ける</em></span></div>
</div>
<div class="card dark slim"><b>💡 ドロップサーブもOK</b>　ボールを手から落として、<em>ワンバウンドさせてから</em>打ってもよい（打ち方は自由）</div>''')

# 3. 2バウンドルール
SLIDES.append(f'''
<div class="head"><div class="kicker">YAME PICK ルールガイド ③</div><h1>⚡ <span>2バウンド</span>ルール</h1></div>
<div class="lead">サーブのあと、<b>最初の2球は必ずワンバウンド</b>させて打ちます。<br>そのあとはノーバウンド（ボレー）で打ってもOK！</div>
<div class="card">
  {court('''
  <defs><marker id="a2" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#111"/></marker></defs>
  <path d="M 20 300 Q 400 60 700 120" fill="none" stroke="#111" stroke-width="7" marker-end="url(#a2)"/>
  <circle cx="700" cy="120" r="16" fill="#FFE14D" stroke="#111" stroke-width="4"/>
  <path d="M 760 130 Q 440 380 160 300" fill="none" stroke="#E60012" stroke-width="7" marker-end="url(#a2)"/>
  <circle cx="160" cy="300" r="16" fill="#FFE14D" stroke="#111" stroke-width="4"/>
  <path d="M 110 300 Q 420 120 630 250" fill="none" stroke="#1565C0" stroke-width="7" marker-end="url(#a2)"/>
  <circle cx="30" cy="250" r="32" fill="#111"/><text x="30" y="262" fill="#FE971A" font-size="36" text-anchor="middle">1</text>
  <circle cx="820" cy="80" r="32" fill="#E60012"/><text x="820" y="92" fill="#fff" font-size="36" text-anchor="middle">2</text>
  <circle cx="90" cy="360" r="32" fill="#1565C0"/><text x="90" y="372" fill="#fff" font-size="36" text-anchor="middle">3</text>
  ''', 740)}
</div>
<div class="steps">
  <div class="st"><div class="n k">1</div><div><b>サーブ</b><span>相手コートでワンバウンド</span></div></div>
  <div class="st"><div class="n r">2</div><div><b>リターン（2球目）</b><span>相手は<em>ワンバウンドさせてから</em>打つ</span></div></div>
  <div class="st"><div class="n b">3</div><div><b>3球目</b><span>サーブ側も<em>ワンバウンドさせてから</em>打つ</span></div></div>
  <div class="st go"><div class="n g">4</div><div><b>4球目から自由！</b><span>ノーバウンド（ボレー）もOK。ただしキッチンの中ではボレー禁止</span></div></div>
</div>''')

# 4. キッチン
SLIDES.append(f'''
<div class="head"><div class="kicker">YAME PICK ルールガイド ④</div><h1>🍳 <span>キッチン</span>のルール</h1></div>
<div class="lead">キッチン＝ネットから2.13mの場所（ノンボレーゾーン）。<br><b>キッチンの中では、ノーバウンド（ボレー）で打てません。</b></div>
<div class="grid2 tall">
  <div class="card mini ng"><div class="mk">✕</div><b>キッチンの中でボレー</b><span>足がキッチンに入ったまま、ノーバウンドで打つのは反則</span></div>
  <div class="card mini ng"><div class="mk">✕</div><b>ラインを踏んでボレー</b><span>キッチンの<em>ラインもキッチンの一部</em>。踏んでいてもダメ</span></div>
  <div class="card mini ng"><div class="mk">✕</div><b>ボレーのあと勢いで入る</b><span>打ったあと止まれずキッチンに入ったり、<em>パドルを落としても</em>反則</span></div>
  <div class="card mini ok"><div class="mk">○</div><b>バウンドした球はOK</b><span>ワンバウンドした球なら、キッチンに入って打ってよい</span></div>
</div>
<div class="card dark slim"><b>💡 打ったらすぐ外へ</b>　キッチンに入るのはいつでもOK。バウンドした球を打ったら、ボレーに備えてキッチンの外に戻ろう</div>
<div class="card dark slim"><b>🏓 ディンク</b>　キッチン同士でやさしく落とし合う打ち方。ピックルボールの大事な技です</div>''')

# 5. 点数の数え方
SLIDES.append(f'''
<div class="head"><div class="kicker">YAME PICK ルールガイド ⑤</div><h1>🔢 <span>点数</span>の数え方（ダブルス）</h1></div>
<div class="grid2">
  <div class="card mini"><div class="ic">🎯</div><b>点が入るのはサーブ側だけ</b><span>サーブを受けた側がラリーに勝ったら、サーブ権が移るだけ</span></div>
  <div class="card mini"><div class="ic">🏆</div><b>11点先取</b><span>ただし<em>2点差</em>がつくまで続ける（10-10なら12-10まで）</span></div>
</div>
<div class="card">
  <h2 style="margin-bottom:8px">📣 サーブの前に3つの数字を言う</h2>
  <div class="score"><div><b>5</b><span>自分たちの点</span></div><i>－</i><div><b>3</b><span>相手の点</span></div><i>－</i><div><b>1</b><span>サーバー番号<br>（1人目か2人目）</span></div></div>
  <div class="cap">試合の始まりは <b>「0 − 0 − 2」</b>。最初にサーブするチームは、1人目のサーブだけでスタートします</div>
</div>
<div class="flow">
  <div class="fl"><b>サーブ側がラリーに勝った</b><span>➡ 1点入る。<em>同じ人</em>が左右を入れかえてサーブを続ける</span></div>
  <div class="fl"><b>サーブ側が負けた（1人目）</b><span>➡ <em>パートナー</em>（2人目）にサーブ交代</span></div>
  <div class="fl"><b>2人目も負けた</b><span>➡ <em>相手チーム</em>にサーブ権が移る（サイドアウト）</span></div>
</div>
<div class="card dark slim"><b>💡 立ち位置の目安</b>　自分たちの点が<em>偶数</em>なら、試合の最初に右にいた人が右側にいる</div>''')

# 6. よくある反則
SLIDES.append(f'''
<div class="head"><div class="kicker">YAME PICK ルールガイド ⑥</div><h1>🚩 よくある<span>反則</span>（フォルト）</h1></div>
<div class="lead">反則をすると、そのラリーは<b>相手の勝ち</b>になります。</div>
<div class="list">
  <div class="li"><div class="mk">✕</div><div><b>アウト</b><span>コートの外に落ちる。<em>ラインに少しでもかかればイン</em>（サーブのキッチンラインはアウト）</span></div></div>
  <div class="li"><div class="mk">✕</div><div><b>ネット</b><span>ネットを越えない・ネットにかかって自分のコートに落ちる</span></div></div>
  <div class="li"><div class="mk">✕</div><div><b>2回バウンド</b><span>自分のコートで2回バウンドしてから打つ</span></div></div>
  <div class="li"><div class="mk">✕</div><div><b>2バウンドルール違反</b><span>リターン（2球目）や3球目を、ノーバウンドで打つ</span></div></div>
  <div class="li"><div class="mk">✕</div><div><b>キッチンでボレー</b><span>キッチンの中やラインの上からノーバウンドで打つ</span></div></div>
  <div class="li"><div class="mk">✕</div><div><b>ネットにさわる</b><span>ラリー中に、体・服・パドルがネットやポストにさわる</span></div></div>
  <div class="li"><div class="mk">✕</div><div><b>体に当たる</b><span>ボールが体や服に当たったら、当たった人の失点</span></div></div>
</div>
<div class="card dark slim"><b>🤝 判定は自分たちで</b>　自分のコート側のラインは、自分たちで判定。迷ったら「イン」にして、気持ちよくプレー！</div>''')


CSS = """
@font-face { font-family: "MPR"; font-weight: 700; src: url("FONT_BOLD"); }
@font-face { font-family: "MPR"; font-weight: 900; src: url("FONT_BLACK"); }
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: #555; }
.slide { width: 1080px; height: 1350px; background: #F2F2EE; font-family: "MPR", "Noto Color Emoji", sans-serif; font-weight: 700;
  color: #111; padding: 0 56px 40px; position: relative; overflow: hidden; display: flex; flex-direction: column; gap: 16px; }
.slide::after { content: "YAME PICK"; position: absolute; right: 40px; bottom: 18px; font-weight: 900; font-size: 22px; color: #FE971A; letter-spacing: .14em; }
.head { background: #111; color: #fff; margin: 0 -56px; padding: 30px 56px 24px; border-bottom: 8px solid #FE971A; }
.kicker { color: #FE971A; font-weight: 900; font-size: 26px; letter-spacing: .12em; }
h1 { font-weight: 900; font-size: 58px; line-height: 1.2; margin-top: 6px; }
h1 span { color: #FE971A; }
h2 { font-weight: 900; font-size: 36px; margin-bottom: 12px; }
.card { background: #fff; border: 4px solid #111; border-radius: 28px; padding: 22px 26px; box-shadow: 6px 8px 0 #FE971A; }
.card svg { display: block; margin: 0 auto; }
.card.dark { background: #111; color: #fff; box-shadow: none; }
.card.slim { padding: 18px 24px; font-size: 27px; line-height: 1.5; }
.card.slim b { color: #FE971A; }
em { font-style: normal; color: #E60012; font-weight: 900; }
.card.dark em { color: #FFE14D; }
.facts { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; margin-top: 10px; }
.facts div { background: #FFF1DE; border-radius: 16px; padding: 12px 14px; }
.facts b { display: block; font-weight: 900; font-size: 28px; }
.facts span { display: block; font-size: 20px; line-height: 1.4; margin-top: 4px; color: #444; }
ol.big { padding-left: 1.4em; font-size: 34px; line-height: 1.6; }
ol.big b { color: #FE971A; }
.cap { font-size: 28px; line-height: 1.5; margin-top: 10px; text-align: center; }
.cap b { color: #E60012; }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
.card.mini { padding: 18px 22px; }
.card.mini .ic { font-size: 50px; line-height: 1; }
.card.mini b { display: block; font-weight: 900; font-size: 32px; margin-top: 6px; }
.card.mini span { display: block; font-size: 25px; line-height: 1.45; margin-top: 6px; color: #333; }
.grid2.tall .card.mini { padding: 22px 24px; }
.mk { display: inline-flex; width: 64px; height: 64px; border-radius: 50%; align-items: center; justify-content: center;
  font-weight: 900; font-size: 42px; color: #fff; background: #E60012; }
.ok .mk { background: #0a8a3a; }
.card.ng { box-shadow: 6px 8px 0 #E60012; } .card.ok { box-shadow: 6px 8px 0 #0a8a3a; }
.lead { font-size: 32px; line-height: 1.55; }
.lead b { color: #E60012; }
.steps { display: flex; flex-direction: column; gap: 14px; }
.st { display: flex; align-items: center; gap: 20px; background: #fff; border: 4px solid #111; border-radius: 22px; padding: 14px 20px; }
.st.go { background: #FFF1DE; }
.st b { display: block; font-weight: 900; font-size: 32px; }
.st span { display: block; font-size: 26px; color: #333; }
.n { flex: none; width: 66px; height: 66px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-weight: 900; font-size: 38px; color: #fff; }
.n.k { background: #111; color: #FE971A; } .n.r { background: #E60012; } .n.b { background: #1565C0; } .n.g { background: #0a8a3a; }
.score { display: flex; align-items: center; justify-content: center; gap: 14px; margin: 0; }
.score div { background: #111; color: #FE971A; border-radius: 22px; width: 250px; text-align: center; padding: 10px 8px 14px; }
.score div b { display: block; font-weight: 900; font-size: 78px; line-height: 1.05; }
.score div span { display: block; font-size: 21px; color: #fff; line-height: 1.3; }
.score i { font-style: normal; font-weight: 900; font-size: 60px; }
.flow { display: flex; flex-direction: column; gap: 10px; }
.fl { background: #fff; border: 4px solid #111; border-left: 18px solid #FE971A; border-radius: 18px; padding: 8px 20px; }
.fl b { display: block; font-weight: 900; font-size: 30px; }
.fl span { display: block; font-size: 26px; color: #333; margin-top: 2px; }
.list { display: flex; flex-direction: column; gap: 10px; }
.li { display: flex; align-items: center; gap: 20px; background: #fff; border: 4px solid #111; border-radius: 20px; padding: 12px 20px; }
.li .mk { flex: none; width: 58px; height: 58px; font-size: 36px; }
.li b { display: block; font-weight: 900; font-size: 32px; }
.li span { display: block; font-size: 25px; color: #333; line-height: 1.4; }
"""


def build() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    css = (CSS.replace("FONT_BOLD", "file://" + os.path.join(FONT_DIR, "MPLUSRounded1c-Bold.ttf"))
              .replace("FONT_BLACK", "file://" + os.path.join(FONT_DIR, "MPLUSRounded1c-Black.ttf")))
    html = f"<!doctype html><html><head><meta charset='utf-8'><style>{css}</style></head><body>" + \
        "".join(f'<div class="slide" id="s{i}">{s}</div>' for i, s in enumerate(SLIDES, 1)) + "</body></html>"
    tmp = os.path.join(OUT_DIR, "_rules.html")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(html)
    with sync_playwright() as p:
        kw = {"executable_path": os.environ["CHROMIUM_PATH"]} if os.environ.get("CHROMIUM_PATH") else {}
        b = p.chromium.launch(**kw)
        page = b.new_page(viewport={"width": 1080, "height": 1350})
        page.goto("file://" + tmp)
        page.wait_for_timeout(800)
        for i in range(1, len(SLIDES) + 1):
            el = page.locator(f"#s{i}")
            over = el.evaluate("e => e.scrollHeight - e.clientHeight")
            if over > 1:
                print(f"⚠ rule_{i}: {over}px はみ出しています")
            el.screenshot(path=os.path.join(OUT_DIR, f"rule_{i}.png"))
        b.close()
    os.remove(tmp)
    print("done:", OUT_DIR)


if __name__ == "__main__":
    build()
