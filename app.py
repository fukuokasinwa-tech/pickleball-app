"""YAME PICK 参加確認 (Streamlit + Google スプレッドシート)

起動:  streamlit run app.py
設定:  .streamlit/secrets.toml (secrets.toml.example を参照)
  - admin_password        管理者パスワード
  - [gsheets] spreadsheet  スプレッドシートのURLまたはキー
  - [gcp_service_account]  サービスアカウントのJSONキーの中身
"""

from __future__ import annotations

import base64
import calendar
import csv
import hashlib
import html
import io
import json
import os
import re
import smtplib
import threading
import time
import uuid
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import quote
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import gspread
import streamlit as st

import importlib

import matchmaker
import post_images
import sales_report


def _fresh(mod):
    """アプリを更新したとき、サーバーに前の版の部品（matchmaker など）が残っていたら読み直す。"""
    try:
        mt = os.path.getmtime(mod.__file__)
        if getattr(mod, "_loaded_mtime", None) != mt:
            mod = importlib.reload(mod)
            mod._loaded_mtime = mt
    except Exception:
        pass
    return mod


matchmaker = _fresh(matchmaker)
post_images = _fresh(post_images)
sales_report = _fresh(sales_report)

JST = ZoneInfo("Asia/Tokyo")
WEEKDAYS = ["月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日"]
SOURCES = ["友人・知人の紹介", "家族", "Instagram/SNS", "Web検索", "チラシ・ポスター", "体験会", "その他"]
# (必要な参加回数, レベル名, アイコン)
LEVELS = [(0, "ビギナー", "🌱"), (1, "ルーキー", "🥚"), (6, "プレイヤー", "🏓"), (15, "エース", "🔥"), (30, "レジェンド", "👑")]
# 練習会の時間の選択肢（15分おき・6:00〜22:00）
TIME_SLOTS = [f"{h:02d}:{m:02d}" for h in range(6, 23) for m in (0, 15, 30, 45) if (h, m) <= (22, 0)]
NEWS_CATEGORIES = {"お知らせ": ("📣", "info"), "大会情報": ("🏆", "event"), "その他": ("📝", "other")}

SHEETS = {
    "members": ["id", "name", "pin_hash", "family_of", "source", "referrer", "created_at", "gender"],
    # gachi = "1" なら「ガチ枠」の人だけに見せる練習会（ガチ練・ガチ試合）
    "events": ["id", "date", "title", "tag", "time", "place", "capacity", "fee", "description", "kind", "gachi",
               "cancel"],  # cancel = お休みにした理由（空欄なら開催。理由なしでお休みは「-」）
    "attendance": ["id", "event_id", "member_id", "status", "updated_at"],
    "news": ["id", "date", "category", "title", "body"],
    # 写真・動画（Instagram などのリンク）。start/end は掲載期間（空欄なら制限なし）
    "gallery": ["id", "date", "url", "caption", "start", "end"],
    "settings": ["id", "value"],  # id = 設定名（howto_title など）
    # アプリの「お問い合わせ」から届いた声。done = 対応済みなら "1"
    # reply = 主催者からの返信、seen = 本人が返信を見たら "1"
    # 練習会の感想。kind = "stamp"（value はスタンプの種類・1人1つ）か "comment"（value はひとこと）
    "feedback": ["id", "event_id", "member_id", "kind", "value", "created_at"],
    # 自分ノート（本人だけが見る「意識すること」メモ）。done = できるようになったら "1"
    "notes": ["id", "member_id", "body", "done", "created_at"],
    "inquiries": ["id", "created_at", "member_id", "name", "body", "done", "reply", "replied_at", "seen"],
    # アップロードした写真。1枚＝1行で、JPEG を base64 にして d1〜d20 のマスに分けて入れる
    # （1マス5万字までのため）。重いので、ふだんの一括読み込みには含めない
    "photos": ["id"] + [f"d{i}" for i in range(1, 21)],
}
LAZY_SHEETS = {"photos"}
PHOTO_CHUNK = 45000  # 1マスに入れる文字数
# 「使い方はかんたん！」の初期の文。管理者メニューで書き換えると settings シートに保存される
HOWTO_DEFAULT = {
    "howto_title": "📖 使い方はかんたん！",
    "howto_steps": "お名前と好きな数字を登録\n行ける日の「🏓 参加する」をタップ\n予定が変わったら、もう一度タップで不参加に",
    "howto_note": "別のスマホやブラウザで開いても、同じお名前と数字でログインできます。右上の × でこの案内を閉じられます。",
}
# 「テーマ」欄の初期の文。管理者メニューで書き換えると settings シートに保存される
THEME_DEFAULT = {
    "theme_title": "🎯 テーマ",
    "theme_body": "八女でピックルボールを楽しもう‼️\n"
                  "初心者・未経験者・ちょっとやってみたい方も大歓迎🙌\n"
                  "テーマは「楽しむ」「つながる」「健康になる」",
}
# 「ACCESS」欄の初期値。管理者メニューの「📍 場所」で書き換えると settings シートに保存される
ACCESS_DEFAULT = {
    "access_name": "旧忠見小学校",
    "access_address": "八女市忠見980",
    "access_note": "",
}
CACHE_TTL = 15  # 秒。他の人の出欠が画面に反映されるまでの最大遅延
INSTAGRAM_URL = "https://www.instagram.com/yamepick/"
LINE_OPENCHAT_URL = "https://line.me/ti/g2/lI5qNXBDUgrYGVbNnEHCYTvY1x9LxBRGIxSt4Q?utm_source=invitation&utm_medium=link_copy&utm_campaign=default"


def now() -> datetime:
    return datetime.now(JST)


def today() -> str:
    return now().date().isoformat()


def secret(key: str, default: str = "") -> str:
    try:
        return str(st.secrets[key])
    except (KeyError, FileNotFoundError):
        return os.environ.get(key.upper(), default)


def admin_password() -> str:
    return secret("admin_password", "1234")


def new_id() -> str:
    return uuid.uuid4().hex[:10]


# ---------------------------------------------------------------------------
# データ層 (Google スプレッドシート)
# ---------------------------------------------------------------------------

def _service_account_info() -> dict:
    if "gcp_service_account" in st.secrets:
        return dict(st.secrets["gcp_service_account"])
    # JSON キーファイルの中身をそのまま貼り付ける形式にも対応
    return json.loads(st.secrets["gcp_service_account_json"])


def missing_settings() -> list[str]:
    """Secrets に足りない設定項目の名前を返す。"""
    try:
        missing = []
        if "gsheets" not in st.secrets or "spreadsheet" not in st.secrets["gsheets"]:
            missing.append("[gsheets] spreadsheet（スプレッドシートのURL）")
        if "gcp_service_account" not in st.secrets and "gcp_service_account_json" not in st.secrets:
            missing.append("gcp_service_account_json（Google の鍵 JSON）")
        return missing
    except FileNotFoundError:
        return ["Secrets がまったく設定されていません"]


@st.cache_resource(show_spinner=False)
def _spreadsheet() -> gspread.Spreadsheet:
    client = gspread.service_account_from_dict(_service_account_info())
    target = st.secrets["gsheets"]["spreadsheet"]
    sh = client.open_by_url(target) if target.startswith("http") else client.open_by_key(target)
    _ensure_sheets(sh)
    return sh


def _ensure_sheets(sh: gspread.Spreadsheet) -> None:
    """必要なシートとヘッダー行がなければ作り、新規作成時はサンプルを入れる。"""
    existing = {ws.title: ws for ws in sh.worksheets()}
    created = False
    for title, cols in SHEETS.items():
        ws = existing.get(title) or sh.add_worksheet(title=title, rows=500, cols=len(cols))
        if ws.row_values(1) != cols:
            if ws.col_count < len(cols):  # 列が足りないときは先に増やす（新しい項目を足したとき）
                ws.add_cols(len(cols) - ws.col_count)
            ws.update(values=[cols], range_name="A1", value_input_option="RAW")
            created = True
    if created and len(sh.worksheet("events").get_all_values()) <= 1:
        _seed(sh)


def _call(fn, *args, **kwargs):
    """Google の読み書き回数の上限（1分あたり）に当たったら、少し待って再試行する。"""
    for wait in (1, 2, 4, 8):
        try:
            return fn(*args, **kwargs)
        except gspread.exceptions.APIError as e:
            if e.response.status_code not in (429, 500, 502, 503):
                raise
            time.sleep(wait)
    return fn(*args, **kwargs)


@st.cache_resource(show_spinner=False)
def _worksheets() -> dict[str, gspread.Worksheet]:
    """シート名 → ワークシート。毎回 Google に問い合わせないよう覚えておく。"""
    return {ws.title: ws for ws in _call(_spreadsheet().worksheets)}


def _refresh_worksheets() -> None:
    # 接続はキャッシュされるので、アプリ更新でシートが増えたときや、
    # シートを消してしまったときはここで作り直す
    _ensure_sheets(_spreadsheet())
    _worksheets.clear()


def _ws(name: str) -> gspread.Worksheet:
    if name not in _worksheets():
        _refresh_worksheets()
    return _worksheets()[name]


def _to_row(rec: dict, name: str) -> list:
    return [rec.get(c, "") for c in SHEETS[name]]


def _read_all() -> dict[str, list[list[str]]]:
    """全シートを1回のリクエストでまとめて読む。"""
    names = [n for n in SHEETS if n not in LAZY_SHEETS]
    for name in SHEETS:
        _ws(name)  # シートが無ければ作る（覚えている間は通信なし）
    ranges = [f"'{n}'" for n in names]
    try:
        resp = _call(_spreadsheet().values_batch_get, ranges)
    except gspread.exceptions.APIError as e:
        if e.response.status_code != 400:  # 400 = シートを手で消した等で範囲が見つからない
            raise
        _refresh_worksheets()
        resp = _call(_spreadsheet().values_batch_get, ranges)
    out = {n: vr.get("values", []) for n, vr in zip(names, resp["valueRanges"])}
    for n, values in out.items():
        # アプリ更新で列が増えたシートは、見出し行に新しい列名を書き足す（既存のデータはそのまま）
        if values and values[0] != SHEETS[n] and SHEETS[n][:len(values[0])] == values[0]:
            _call(_ws(n).update, values=[SHEETS[n]], range_name="A1", value_input_option="RAW")
            values[0] = list(SHEETS[n])
    return out


def _rows(values: list[list[str]]) -> list[dict]:
    """全行を文字列のまま辞書にする (get_all_records は数値っぽいIDを変換してしまうため使わない)。"""
    if not values:
        return []
    header = values[0]
    rows = [dict(zip(header, r + [""] * (len(header) - len(r)))) for r in values[1:]]
    return [r for r in rows if r.get("id")]


def _fresh_data() -> dict:
    data = {name: _rows(values) for name, values in _read_all().items()}
    for e in data["events"]:
        try:
            e["capacity"] = int(float(e.get("capacity") or 0))
        except ValueError:
            e["capacity"] = 0
    # 作った順（シートの下に足していくので、シートの並び＝作った順）を覚えておく
    data["events_created"] = [e["id"] for e in data["events"]]
    # 日付の順。同じ日は開始時刻の早い順（第1部 → 第2部）
    data["events"].sort(key=lambda e: (e["date"], split_time(e.get("time", ""))[0]))
    data["news"].sort(key=lambda n: n["date"], reverse=True)
    data["gallery"].sort(key=lambda g: g["date"], reverse=True)
    return data


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def load_data() -> dict:
    return _fresh_data()


def _append(name: str, rec: dict) -> None:
    _call(_ws(name).append_row, _to_row(rec, name), value_input_option="RAW")
    load_data.clear()


def _update(name: str, rec_id: str, changes: dict) -> None:
    ws = _ws(name)
    ids = _call(ws.col_values, 1)
    if rec_id not in ids:
        return
    idx = ids.index(rec_id) + 1
    header = SHEETS[name]
    row = _call(ws.row_values, idx)
    current = dict(zip(header, row + [""] * (len(header) - len(row)))) | changes
    _call(ws.update, values=[_to_row(current, name)], range_name=f"A{idx}", value_input_option="RAW")
    load_data.clear()


def _set_column(name: str, col: str, values: dict[str, str]) -> None:
    """たくさんの人の1つの項目（例：男性・女性）を、1回の書き込みでまとめて直す（1人ずつだと回数制限で止まるため）。"""
    ws = _ws(name)
    rows = _call(ws.get_all_values)
    if not rows:
        return
    header = rows[0]
    if col not in header:
        return
    ci, ii = header.index(col), header.index("id")
    cells = [[values.get(r[ii] if len(r) > ii else "", r[ci] if len(r) > ci else "")] for r in rows[1:]]
    if ws.col_count < ci + 1:
        _call(ws.add_cols, ci + 1 - ws.col_count)
    a1 = gspread.utils.rowcol_to_a1(2, ci + 1)
    _call(ws.update, values=cells, range_name=f"{a1}:{gspread.utils.rowcol_to_a1(len(rows), ci + 1)}",
          value_input_option="RAW")
    load_data.clear()


def _delete(name: str, values: set[str], col: str = "id") -> None:
    ws = _ws(name)
    keys = _call(ws.col_values, SHEETS[name].index(col) + 1)
    # 下から消すと行番号がずれない
    for idx in sorted((i + 1 for i, k in enumerate(keys) if i > 0 and k in values), reverse=True):
        _call(ws.delete_rows, idx)
    load_data.clear()


def _seed(sh: gspread.Spreadsheet) -> None:
    """初回のみ投入するサンプルデータ（管理者メニューから削除できます）。"""
    t = now().date()
    d1 = date.fromordinal(t.toordinal() + ((5 - t.weekday()) % 7 or 7))  # 次の土曜
    d2 = date.fromordinal(d1.toordinal() + 1)
    past = date.fromordinal(d1.toordinal() - 7)
    events = [
        {"id": new_id(), "date": past.isoformat(), "title": "ゆるピックDAY", "tag": "", "time": "09:00〜11:00",
         "place": "北野体育館", "capacity": 20, "fee": "1,000円/人（2回目から500円/人）", "description": ""},
        {"id": new_id(), "date": d1.isoformat(), "title": "ゆるピックDAY", "tag": "", "time": "09:00〜11:00",
         "place": "北野体育館", "capacity": 20, "fee": "1,000円/人（2回目から500円/人）",
         "description": "体験会あり！はじめての方・親子も大歓迎🏓"},
        {"id": new_id(), "date": d2.isoformat(), "title": "ガチDAY", "tag": "経験者メイン", "time": "09:00〜11:00",
         "place": "北野体育館", "capacity": 16, "fee": "500円/人", "description": "試合形式でがっつり練習します💪"},
    ]
    names = [("サンプル太郎", "", ""), ("サンプル花子", "", ""), ("サンプル次郎", "", ""),
             ("はじめて一郎", "友人・知人の紹介", "サンプル太郎"), ("おやすみ三郎", "", "")]
    members = [{"id": new_id(), "name": n, "pin_hash": "", "family_of": "", "source": s, "referrer": r,
                "created_at": now().isoformat(timespec="seconds")} for n, s, r in names]
    att = []
    for m in members[:3]:  # 3人は前回も参加 → リピーター
        att.append({"id": new_id(), "event_id": events[0]["id"], "member_id": m["id"], "status": "attending"})
    for m in members[:4]:
        att.append({"id": new_id(), "event_id": events[1]["id"], "member_id": m["id"], "status": "attending"})
    att.append({"id": new_id(), "event_id": events[1]["id"], "member_id": members[4]["id"], "status": "absent"})
    for a in att:
        a["updated_at"] = now().isoformat(timespec="seconds")
    news = [
        {"id": new_id(), "date": t.isoformat(), "category": "お知らせ",
         "title": "🏓 パドル（ラケット）試打できるようになりました！",
         "body": "練習の日に、いろいろなパドルを自由に試打できます。\n自分に合う1本を見つけてください！"},
        {"id": new_id(), "date": t.isoformat(), "category": "大会情報", "title": "🏆 第1回 大会 詳細決定！",
         "body": "日時：未定\n場所：未定\n参加費：1,000円\n\n⏰ 参加締切：未定"},
    ]
    for name, rows in (("events", events), ("members", members), ("attendance", att), ("news", news)):
        sh.worksheet(name).append_rows([_to_row(r, name) for r in rows], value_input_option="RAW")


# ---------------------------------------------------------------------------
# 集計ヘルパー
# ---------------------------------------------------------------------------

def norm(name: str) -> str:
    return name.strip().replace("　", " ").lower()


def find(rows: list[dict], rec_id: str) -> dict | None:
    return next((r for r in rows if r["id"] == rec_id), None)


def event_rows(data: dict, event_id: str, status: str) -> list[dict]:
    rows = [a for a in data["attendance"] if a["event_id"] == event_id and a["status"] == status]
    return sorted(rows, key=lambda a: a["updated_at"])


def status_of(data: dict, event_id: str, member_id: str) -> str | None:
    a = next((a for a in data["attendance"] if a["event_id"] == event_id and a["member_id"] == member_id), None)
    return a["status"] if a else None


def attended_dates(data: dict, member_id: str) -> list[str]:
    dates = {e["id"]: e["date"] for e in data["events"]}
    return [dates[a["event_id"]] for a in data["attendance"]
            if a["member_id"] == member_id and a["status"] == "attending" and a["event_id"] in dates]


def play_count(data: dict, member_id: str) -> int:
    """終了した練習会への参加回数。"""
    return sum(d < today() for d in attended_dates(data, member_id))


EXPERIENCED_KEY = "experienced_ids"


def experienced_ids(data: dict) -> set[str]:
    """管理者が「参加経験あり」にした人（アプリを使う前に参加していた人など）。settings に「,」区切りで保存。"""
    row = find(data["settings"], EXPERIENCED_KEY)
    return {x for x in (row["value"] if row else "").split(",") if x}


def is_first_time(data: dict, member_id: str, event: dict) -> bool:
    """この日より前の練習会に参加していなければ初参加（「参加経験あり」にした人は初参加にしない）。"""
    if member_id in experienced_ids(data):
        return False
    return not any(d < event["date"] for d in attended_dates(data, member_id))


def level_of(count: int) -> tuple[tuple, tuple | None]:
    cur = [lv for lv in LEVELS if count >= lv[0]][-1]
    nxt = next((lv for lv in LEVELS if lv[0] > count), None)
    return cur, nxt


def family_of(data: dict, member_id: str) -> list[dict]:
    return [m for m in data["members"] if m["family_of"] == member_id]


# ---------------------------------------------------------------------------
# 書き込み操作
# ---------------------------------------------------------------------------

def login_token(member: dict) -> str:
    key = secret("token_secret", admin_password())
    return hashlib.sha256(f"{key}:{member['id']}:{member['pin_hash']}".encode()).hexdigest()[:16]


def pin_hash(member_id: str, pin: str) -> str:
    return hashlib.sha256(f"{member_id}:{pin}".encode()).hexdigest()


def login_or_register(name: str, pin: str, source: str, referrer: str, gender: str = "") -> tuple[str, dict | None]:
    """お名前と好きな数字でログイン。未登録なら新規登録する。

    'ok' / 'new' / 'badpin'（数字ちがい）/ 'family'（家族として登録済み）/ 'needgender'（新規なのに男女が未選択）を返す。
    """
    data = _fresh_data()
    m = next((m for m in data["members"] if norm(m["name"]) == norm(name)), None)
    if m:
        if m["family_of"]:
            return "family", None
        if not m["pin_hash"]:
            # 数字なしで登録済みの人（数字機能が無かった頃の登録・管理者のリセット後）：今回の数字を設定
            h = pin_hash(m["id"], pin)
            ch = {"pin_hash": h} | ({"gender": gender} if gender and not m.get("gender") else {})
            _update("members", m["id"], ch)
            return "ok", m | ch
        if m["pin_hash"] != pin_hash(m["id"], pin):
            return "badpin", None
        if gender and not m.get("gender"):  # まだ男女が入っていない人は、選んでくれたら保存
            _update("members", m["id"], {"gender": gender})
            m = m | {"gender": gender}
        return "ok", m
    if gender not in ("m", "w"):
        return "needgender", None
    mid = new_id()
    m = {"id": mid, "name": name.strip(), "pin_hash": pin_hash(mid, pin), "family_of": "",
         "source": source, "referrer": referrer.strip() if source in ("友人・知人の紹介", "家族") else "",
         "created_at": now().isoformat(timespec="seconds"), "gender": gender}
    _append("members", m)
    notify_new_member(m, "本人がアプリで登録")
    return "new", m


def _send_mail(subject: str, body: str) -> None:
    """Gmail から通知メールを送る（secrets に mail_from / mail_app_password / mail_to があるときだけ）。"""
    sender, password = secret("mail_from"), secret("mail_app_password").replace(" ", "")
    to = [a.strip() for a in secret("mail_to").split(",") if a.strip()]
    if not (sender and password and to):
        return
    msg = EmailMessage()
    # 受け取った人がひと目で分かるよう、送り主の名前と本文の先頭にも「やめピック」と入れる
    msg["Subject"], msg["From"], msg["To"] = subject, formataddr(("やめピック（YAME PICK）", sender)), ", ".join(to)
    msg.set_content("── やめピック（YAME PICK）参加確認アプリからのお知らせ ──\n\n" + body)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
            s.login(sender, password)
            s.send_message(msg)
    except Exception as e:  # メールが送れなくても、登録そのものは止めない
        print("通知メールを送れませんでした:", e)


def notify_new_member(m: dict, how: str) -> None:
    """新しいメンバーが入ったことを、決めた人にメールで知らせる（画面を待たせないよう裏で送る）。"""
    src = source_label(m)
    body = (f"YAME PICK 参加確認アプリに新しいメンバーが登録されました。\n\n"
            f"お名前：{m['name']}\n登録のしかた：{how}\n"
            f"知ったきっかけ：{src or '（未回答）'}\n登録日時：{now():%Y/%m/%d %H:%M}\n\n"
            f"アプリ：{secret('app_url', 'https://pickleball-app-4vdhbkkfrztdscguvjgqja.streamlit.app')}\n")
    threading.Thread(target=_send_mail, args=(f"【やめピック】新しいメンバー：{m['name']} さん", body),
                     daemon=True).start()


def source_label(m: dict) -> str:
    """知ったきっかけの表示（例：友人・知人の紹介（紹介：のり）／家族（のりさんの家族））。"""
    src, ref = m.get("source", ""), m.get("referrer", "")
    if not ref:
        return src
    return f"{src}（{ref}さんの家族）" if src == "家族" else f"{src}（紹介：{ref}）"


def rel_of(m: dict) -> str:
    """家族として追加した人か、知り合いとして追加した人か（自分のスマホから出欠を入れる人）。"""
    return "知り合い" if m.get("source") == "友人・知人の紹介" else "家族"


def fam_label(data: dict, m: dict) -> str:
    """「（のりさんの家族）」「（のりさんの知り合い）」。自分でログインする人は空。"""
    p = find(data["members"], m["family_of"]) if m.get("family_of") else None
    return f"（{p['name']}さんの{rel_of(m)}）" if p else ""


def update_profile(member_id: str, name: str, referrer: str) -> str:
    """お名前と「紹介してくれた人」を直す。ログインは登録IDと好きな数字で結びついているので、名前を変えてもそのまま使える。
    うまくいったら ""、だめなときは理由の文を返す。"""
    name, referrer = name.strip(), referrer.strip()
    data = _fresh_data()
    m = find(data["members"], member_id)
    if m is None:
        return "メンバーが見つかりませんでした。"
    if not name:
        return "お名前を入力してください。"
    if any(norm(o["name"]) == norm(name) and o["id"] != member_id for o in data["members"]):
        return f"「{name}」はほかの方が使っています。「{name}（八女）」のように少し変えてください。"
    changes = {"name": name, "referrer": referrer}
    if referrer and not m.get("source"):
        changes["source"] = "友人・知人の紹介"
    _update("members", member_id, changes)
    return ""


def add_member(name: str, family_of: str = "", source: str = "", referrer: str = "", gender: str = "") -> str | None:
    """家族・代理登録用。名前が重複したら None。"""
    if any(norm(m["name"]) == norm(name) for m in _fresh_data()["members"]):
        return None
    mid = new_id()
    m = {"id": mid, "name": name.strip(), "pin_hash": "", "family_of": family_of,
         "source": source, "referrer": referrer, "created_at": now().isoformat(timespec="seconds"), "gender": gender}
    _append("members", m)
    notify_new_member(m, f"{referrer} さんの{rel_of(m)}として追加" if family_of else "管理者が代理で登録")
    return mid


def notify_attendance(data: dict, ev: dict, member_id: str, joined: bool, count: int, by: str) -> None:
    """参加者が増えた・減ったことを、決めた人にメールで知らせる。"""
    m = find(data["members"], member_id)
    if m is None:
        return
    d = date.fromisoformat(ev["date"])
    when = f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()][0]}）{ev.get('time', '')}".strip()
    cap = f" / 定員{ev['capacity']}人" if ev.get("capacity") else ""
    word = "参加" if joined else "不参加"
    body = (f"YAME PICK の練習会の参加者が{'増え' if joined else '減り'}ました。\n\n"
            f"練習会：{when} {ev['title']}\nお名前：{m['name']}\n変更：{word}（{by}）\n"
            f"参加予定：{count}人{cap}\n変更日時：{now():%Y/%m/%d %H:%M}\n\n"
            f"アプリ：{secret('app_url', 'https://pickleball-app-4vdhbkkfrztdscguvjgqja.streamlit.app')}\n")
    subject = f"【やめピック】{'➕' if joined else '➖'}{word}：{m['name']} さん（{d.month}/{d.day} 参加{count}人）"
    threading.Thread(target=_send_mail, args=(subject, body), daemon=True).start()


def notify_watch(data: dict, ev: dict, member_id: str, on: bool, by: str) -> None:
    """見学の申しこみ・取り消しを、決めた人にメールで知らせる。"""
    m = find(data["members"], member_id)
    if m is None:
        return
    d = date.fromisoformat(ev["date"])
    when = f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()][0]}）{ev.get('time', '')}".strip()
    n_watch = sum(1 for a in data["attendance"] if a["event_id"] == ev["id"] and a["status"] == "watch"
                  and a["member_id"] != member_id) + (1 if on else 0)
    word = "見学の申しこみ" if on else "見学の取り消し"
    body = (f"YAME PICK の練習会に{word}がありました。\n\n"
            f"練習会：{when} {ev['title']}\nお名前：{m['name']}\n変更：{word}（{by}）\n"
            f"見学予定：{n_watch}人\n変更日時：{now():%Y/%m/%d %H:%M}\n\n"
            f"アプリ：{secret('app_url', 'https://pickleball-app-4vdhbkkfrztdscguvjgqja.streamlit.app')}\n")
    subject = f"【やめピック】{'👀' if on else '➖'}{word}：{m['name']} さん（{d.month}/{d.day} 見学{n_watch}人）"
    threading.Thread(target=_send_mail, args=(subject, body), daemon=True).start()


def set_status(event_id: str, member_id: str, status: str | None, by: str = "本人") -> str:
    """出欠を登録。status=None で未回答に戻す。'ok' / 'full' を返す。参加者が増えた・減ったらメールで知らせる。"""
    data = _fresh_data()
    ev = find(data["events"], event_id)
    if ev is None:
        return "notfound"
    others = [a for a in event_rows(data, event_id, "attending") if a["member_id"] != member_id]
    if status == "attending" and ev["capacity"]:
        if len(others) >= ev["capacity"]:
            return "full"
    row = next((a for a in data["attendance"] if a["event_id"] == event_id and a["member_id"] == member_id), None)
    was, will = bool(row and row["status"] == "attending"), status == "attending"
    if will and not was:  # 参加が増えたとき
        notify_attendance(data, ev, member_id, True, len(others) + 1, by)
    elif was and not will:  # 参加をやめた（不参加・見学に変更・削除）とき
        notify_attendance(data, ev, member_id, False, len(others), by)
    w_was, w_will = bool(row and row["status"] == "watch"), status == "watch"
    if w_was != w_will:  # 見学の申しこみ・取り消し
        notify_watch(data, ev, member_id, w_will, by)
    stamp = now().isoformat(timespec="seconds")
    if status is None:
        if row:
            _delete("attendance", {row["id"]})
    elif row:
        _update("attendance", row["id"], {"status": status, "updated_at": stamp})
    else:
        _append("attendance", {"id": new_id(), "event_id": event_id, "member_id": member_id,
                               "status": status, "updated_at": stamp})
    return "ok"


# ---------------------------------------------------------------------------
# スタイル
# ---------------------------------------------------------------------------

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=M+PLUS+Rounded+1c:wght@400;700;800;900&family=Noto+Sans+JP:wght@900&display=swap');
:root { --ink:#111; --brand:#FE971A; --brand-light:#FEDC5C; --red:#E60012; --bg:#F2F2EE; --pill:#F1F1EC; --sub:#555; }
.stApp, .stApp button, .stApp input, .stApp textarea, .stApp label {
  font-family: 'M PLUS Rounded 1c', 'Hiragino Maru Gothic ProN', sans-serif !important;
}
.stApp { background: var(--bg); color: var(--ink); }
header[data-testid="stHeader"], #MainMenu, footer { display: none !important; }
.block-container { max-width: 640px; padding: 0 16px 60px !important; }

/* ---- ヒーロー ---- */
.st-key-hero {
  background: var(--ink); margin: 0 -16px 26px !important; padding: 40px 22px 28px;
  width: auto !important; max-width: none !important; align-self: stretch;
  border-radius: 0 0 28px 28px; position: relative; overflow: hidden;
}
.pk-logo {
  position: absolute; top: 18px; right: 22px; width: 150px; height: 150px; z-index: 1;
  transform: rotate(-8deg); pointer-events: none;
  filter: drop-shadow(0 0 22px rgba(254, 151, 26, .45)) drop-shadow(4px 6px 0 rgba(0, 0, 0, .55));
}
.pk-glow {
  position: absolute; top: -120px; right: -120px; width: 300px; height: 300px; border-radius: 50%;
  background: radial-gradient(circle, rgba(254, 151, 26, .28) 0%, rgba(254, 151, 26, 0) 70%);
  pointer-events: none;
}
.pk-hero-text { position: relative; z-index: 1; }
.pk-kicker { color: var(--brand); font-weight: 900; letter-spacing: .2em; font-size: .85rem; }
.pk-title { color: #fff; font-weight: 900; font-size: 2.9rem; line-height: 1.12; margin-top: 10px; }
.pk-title .y { color: var(--brand); }
.pk-sub { color: #cfcfcf; margin-top: 14px; font-weight: 700; }
/* トップの黒いエリアの中のテーマ */
.pk-hinfo { background: #fff; border: 3px solid var(--ink); border-radius: 22px; padding: 12px 14px 14px;
            box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink); margin: 0 8px 20px 0; }
.pk-hinfo-t { font-weight: 900; font-size: 1rem; margin-bottom: 8px; color: var(--ink); }
.pk-hinfo-l { list-style: none; margin: 0; padding: 0; }
.pk-hinfo-l li { font-weight: 800; font-size: .95rem; line-height: 1.5; padding: 5px 0; border-bottom: 1.5px dashed #ddd; }
.pk-hinfo-l li:last-child { border-bottom: none; }
.pk-hinfo-l li:first-child { color: #C45A00; }
.pk-htheme { position: relative; margin-top: 44px; padding: 12px 14px; border-radius: 16px;
             background: rgba(255,255,255,.07); border: 1.5px solid rgba(254,151,26,.55); }
.pk-htheme-t { color: var(--brand); font-weight: 900; font-size: .95rem; margin-bottom: 4px; }
.pk-htheme-b { color: #f2f2f2; font-weight: 700; font-size: .92rem; line-height: 1.65; }
.pk-hmark { color: var(--brand); font-weight: 900; }
.pk-hinsta-row { margin-top: 10px; }  /* Instagram ボタンは前と同じ色（グラデーション） */
.pk-hinsta-row a.pk-insta { border-color: #fff; box-shadow: 3px 4px 0 rgba(255,255,255,.35); }
.st-key-hero_actions { position: relative; z-index: 1; margin-top: 6px; align-items: center; }
.pk-count-chip {
  display: inline-flex; align-items: center; gap: 4px; white-space: nowrap;
  color: #fff; font-weight: 800; font-size: .9rem; line-height: 1.4; padding: 0 2px;
}
.pk-count-chip b { color: var(--brand); font-size: 1.05rem; }
.st-key-hero_actions > div { align-self: center; }
.st-key-hero_actions [data-testid="stMarkdown"], .st-key-hero_actions [data-testid="stMarkdownContainer"] { margin: 0 !important; }
@media (max-width: 480px) {
  /* スマホでも「名前・家族を追加・メンバー人数」が1行に並ぶよう小さめにする（入りきらなければ折り返す） */
  .st-key-hero { padding-left: 12px !important; padding-right: 12px !important; }
  .st-key-hero_actions { gap: 5px !important; }
  .st-key-hero_actions > div { flex: 0 0 auto !important; width: auto !important; }
  .st-key-hero_actions button div:has(> span > [data-testid="stIconMaterial"]) { display: none; }  /* ⌄ の矢印 */
  .st-key-hero .st-key-hero_actions button { padding: 5px 8px !important; min-height: 0 !important; }
  .st-key-hero .st-key-hero_actions button p { font-size: .78rem !important; white-space: nowrap; }
  .pk-count-chip { font-size: .72rem; gap: 2px; padding: 0; }
  .pk-count-chip b { font-size: 1em; }
}

.st-key-hero button {
  background: #222 !important; color: #fff !important; border: 2px solid #555 !important;
  border-radius: 999px !important; font-weight: 800 !important; padding: 6px 18px !important;
}

/* ---- 白カード（レベル・使い方・ログイン） ---- */
.pk-q { background: #F3F3EF; border-radius: 14px; padding: 8px 12px; margin: 8px 0 4px; font-weight: 700; }
.pk-reply { background: #FFF1DE; border: 2px solid var(--brand); border-radius: 14px; padding: 8px 12px; margin: 4px 0 10px 18px; font-weight: 700; }
.pk-reply.wait { background: #fafafa; border-color: #ddd; color: #888; }
.pk-card, .st-key-howto, .st-key-theme, .st-key-login, .st-key-replies, .st-key-inq_alert {
  background: #fff; border: 3px solid var(--ink); border-radius: 22px; padding: 16px 20px;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink);
  margin: 0 8px 26px 0; color: var(--ink); font-weight: 800;
}
.st-key-howto { position: relative; padding: 20px 22px; }
.st-key-howto_close { position: absolute !important; top: 8px; right: 10px; z-index: 2; width: auto !important; }
.st-key-howto_close button { border: none !important; background: transparent !important; color: #999 !important; font-size: 1.3rem !important; }
.pk-howto-title { font-size: 1.2rem; font-weight: 900; margin-bottom: 6px; }
.pk-step { display: flex; align-items: center; gap: 12px; font-weight: 900; font-size: 1.08rem; margin: 12px 0; }
.pk-step .n {
  flex: none; width: 34px; height: 34px; border-radius: 50%; background: var(--brand);
  border: 2.5px solid var(--ink); display: grid; place-items: center; font-size: .95rem;
}
.pk-howto-note { color: var(--sub); font-weight: 700; font-size: .92rem; line-height: 1.7; margin-top: 10px; }
.pk-login-title { font-size: 1.2rem; font-weight: 900; }
.st-key-theme { padding: 20px 22px; }
.pk-theme-body { font-weight: 800; font-size: 1.05rem; line-height: 1.95; margin-top: 4px; }
.pk-mark { background: linear-gradient(transparent 58%, rgba(254, 151, 26, .55) 58%); padding: 0 1px; white-space: nowrap; }

/* ---- 見出し ---- */
/* ---- トップのすぐ下の「すぐ移動」ボタン ---- */
/* スクロールしても画面の上にずっと出ている（2段・小さめのボタン） */
[data-testid="stElementContainer"]:has(> div .pk-nav), [data-testid="stElementContainer"]:has(.pk-nav) {
  position: sticky; top: 0; z-index: 50; background: var(--bg, #F2F2EE); padding: 6px 0 4px; margin-bottom: 14px;
  box-shadow: 0 6px 10px -8px rgba(0,0,0,.35); }
.pk-navtitle { background: var(--ink); color: #fff; font-weight: 900; font-size: 1rem; letter-spacing: .04em; text-align: center;
  border-radius: 12px; padding: 5px 8px; margin: 0 8px 6px 0; }
.pk-navtitle b { color: var(--brand); }
.pk-nav { display: grid; grid-template-columns: repeat(6, 1fr); gap: 4px; margin: 0 8px 18px 0; }
a.pk-nav-i { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 0; padding: 4px 1px 3px; border-radius: 11px;
             background: #fff; border: 2px solid var(--ink); box-shadow: 2px 2px 0 var(--ink); color: var(--ink) !important;
             font-weight: 900; font-size: .6rem; line-height: 1.25; text-decoration: none !important; white-space: nowrap; overflow: hidden; letter-spacing: -.02em; }
a.pk-nav-i:active { transform: translate(1px, 2px); box-shadow: 0 0 0 var(--ink); }
@media (max-width: 360px) { a.pk-nav-i { font-size: .5rem; letter-spacing: -.06em; padding: 4px 0 3px; } }
a.pk-nav-i span { font-size: 1.05rem; line-height: 1.2; }
[id^="sec-"] { scroll-margin-top: 150px; }
.pk-howto-pop { display: none; position: relative; background: #fff; border: 3px solid var(--ink); border-radius: 22px;
  padding: 18px 20px 14px; box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink); margin: 0 8px 22px 0;
  font-weight: 800; }
.pk-howto-pop:target { display: block; }
a.pk-howto-close { display: block; text-align: center; margin-top: 10px; padding: 8px; border-radius: 999px;
  border: 2px solid var(--ink); color: var(--ink) !important; font-weight: 900; text-decoration: none !important; }
button.pk-save { width: 100%; padding: 12px; border-radius: 999px; border: 2.5px solid var(--ink); background: var(--brand);
  color: var(--ink); font-weight: 900; font-size: 1rem; box-shadow: 3px 4px 0 var(--ink); cursor: pointer; font-family: inherit; }
button.pk-save:active { transform: translate(2px, 3px); box-shadow: 1px 1px 0 var(--ink); }
.pk-save-st { font-size: .85rem; color: #555; margin-top: 4px; font-weight: 700; }
.ev-kind { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; margin: 10px 14px 0; padding: 8px 12px;
  border-radius: 14px; border: 2px solid var(--ink); font-size: .85rem; font-weight: 800; line-height: 1.45; }
.ev-kind b { font-weight: 900; font-size: .95rem; }
.ev-kind.enjoy { background: #E3F8E8; } .ev-kind.gachi { background: #FFE1E1; } .ev-kind.mix { background: #FFF1DE; } .ev-kind.joint { background: #E1ECFF; }
[class*="st-key-famx_"] { margin: 0 14px 10px; }
[class*="st-key-famx_"] summary p { font-weight: 900 !important; font-size: .9rem !important; }
[class*="st-key-famrow_"] { border-bottom: 1px dashed #ddd; padding: 4px 0; }
[class*="st-key-famrow_"] > div:first-child { flex: 1 1 auto !important; min-width: 0 !important; }
.fam-name { font-weight: 900; font-size: .95rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
[class*="st-key-fgo_"] button[kind="primary"] { background: var(--brand) !important; color: var(--ink) !important; }
[class*="st-key-fwatch_"] button[kind="primary"] { background: #111 !important; color: #E8C978 !important; border-color: #C8A24A !important; }
[class*="st-key-fgo_"] button, [class*="st-key-fwatch_"] button { min-height: 0 !important; padding: 4px 12px !important;
  border-radius: 999px !important; font-size: .82rem !important; font-weight: 900 !important; border: 2px solid var(--ink) !important; }
/* 時間は角ばった太い字（丸ゴシックではなく）で、赤く目立たせる */
.ev-time { color: #E60012; font-family: 'Noto Sans JP', 'Hiragino Kaku Gothic ProN', 'Yu Gothic', sans-serif !important;
  font-weight: 900 !important; font-size: 1.12em; letter-spacing: .01em; font-variant-numeric: tabular-nums;
  -webkit-text-stroke: .3px #E60012; }
.ev-watch-note { position: relative; margin: 14px 14px 12px; padding: 18px 14px 12px; border-radius: 18px;
  background: linear-gradient(150deg, #1c1c1c 0%, #0b0b0b 65%, #24180a 100%); border: 2px solid #C8A24A;
  font-size: .86rem; font-weight: 800; line-height: 1.5; color: #e9e9e9; box-shadow: 0 6px 14px rgba(0,0,0,.18); }
.ev-watch-note::before { content: ""; position: absolute; top: -9px; left: 50%; width: 16px; height: 16px; transform: translateX(-50%) rotate(45deg);
  background: #1c1c1c; border-left: 2px solid #C8A24A; border-top: 2px solid #C8A24A; }
.ev-watch-note .wn-badge { position: absolute; top: -13px; left: 14px; background: #C8A24A; color: #111; border-radius: 6px;
  padding: 2px 12px 3px; font-size: .78rem; font-weight: 900; letter-spacing: .04em; }
.ev-watch-note .wn-badge b { color: #111; font-weight: 900; }
.ev-watch-note .wn-row { display: flex; align-items: center; gap: 10px; padding: 4px 0; border-bottom: 1px solid rgba(200,162,74,.25); }
.ev-watch-note .wn-row:last-child { border-bottom: none; }
.ev-watch-note .wn-ic { flex: none; width: 26px; height: 26px; border-radius: 8px; border: 1.5px solid #C8A24A;
  display: grid; place-items: center; font-size: .82rem; }
.ev-watch-note .wn-row b, .ev-watch-note .wn-one b { font-weight: 900; color: #E8C978; }
.ev-watch-note .wn-one { text-align: center; line-height: 1.6; white-space: nowrap; font-size: .9rem; }
/* ガチ枠の練習会：ステップアップメンバーと同じ配色（黒＋金） */
[class*="st-key-evcard_"][class*="_gachi"] { background: linear-gradient(150deg, #1c1c1c 0%, #0b0b0b 60%, #241708 100%) !important;
  border-color: #C8A24A !important; box-shadow: 5px 7px 0 0 #C8A24A, 0 10px 24px rgba(0,0,0,.28) !important; color: #fff; }
[class*="_gachi"] .ev-top { border-bottom-color: #C8A24A; }
[class*="_gachi"] .ev-date { background: #C8A24A; color: #111; border-right-color: #C8A24A; }
[class*="_gachi"] .ev-title { color: #E8C978; }
[class*="_gachi"] .ev-info { color: #ddd; }
[class*="_gachi"] .ev-count, [class*="_gachi"] .ev-count .of { color: #fff; }
[class*="_gachi"] .ev-first, [class*="_gachi"] .ev-note, [class*="_gachi"] .ev-hint, [class*="_gachi"] .ev-empty { color: #cfcfcf !important; }
[class*="_gachi"] .ev-kind { background: rgba(255,255,255,.06) !important; border-color: #C8A24A !important; color: #ddd !important; }
[class*="_gachi"] .ev-kind b { color: #E8C978 !important; }
[class*="_gachi"] .ev-kind span { color: #ddd !important; }
[class*="_gachi"] .ev-chip.yes { background: #C8A24A; color: #111; }
/* ガチ練の参加者の名前：白い文字で見えにくかったので、うすい金色＋黒い文字に */
[class*="_gachi"] .pk-pill { background: #FFF3D6; color: #111; border-color: #C8A24A; box-shadow: 1px 2px 0 #C8A24A; }
[class*="_gachi"] .pk-pill.me { background: var(--brand); color: #111; }
[class*="_gachi"] .pk-pill.first { background: var(--red); color: #fff; }
[class*="_gachi"] .pk-pill.watch { background: #06C755; color: #fff; }
[class*="_gachi"] .ev-gachi-note { background: rgba(255,255,255,.06); border-color: #C8A24A; color: #E8C978; }
.ev-gachi { display: inline-block; background: #C8A24A; color: #111; font-size: .8rem; font-weight: 900; border-radius: 6px;
  padding: 2px 8px; margin-left: 6px; vertical-align: 3px; }
.ev-gachi-note { background: #FFF8E6; border: 2px solid #C8A24A; border-radius: 12px; padding: 8px 12px; font-weight: 800; margin: 8px 0; }
.ev-watch { margin-top: 10px; padding: 10px 12px 12px; border: 2.5px dashed #C8A24A; border-radius: 16px; background: #FFF8E6; }
.ev-watch-h { display: inline-block; background: #C8A24A; color: #111; font-weight: 900; font-size: .95rem; border-radius: 8px; padding: 3px 10px; }
.ev-watch .pk-roster { margin: 10px 0 0; }
.pk-pill.watch { background: #06C755; color: #fff; }  /* 見学の方は自分ノートと同じ緑でぬりつぶし（参加者と色で見分ける） */
.pk-pill.watch.me { background: #048A3B; }
.pk-pill .mi { background: #fff; color: #048A3B; font-size: .66rem; border-radius: 4px; padding: 0 4px; }
.cal-chip.part { background: #FFE14D; color: #111; border-color: #111; }
.cal-chip.k-enjoy { background: #E3F8E8; } .cal-chip.k-gachi { background: #FFE1E1; } .cal-chip.k-mix { background: #FFF1DE; } .cal-chip.k-joint { background: #E1ECFF; }
.pk-join-tip { background: #FFF1DE; border: 2px dashed var(--brand); border-radius: 14px; padding: 8px 12px;
  font-size: .88rem; font-weight: 700; line-height: 1.6; margin: -4px 8px 16px 0; }
.pk-join-tip b { font-weight: 900; }
.pk-h { display: flex; align-items: center; gap: 14px; font-weight: 900; letter-spacing: .18em; font-size: 1.1rem; margin: 30px 0 16px; }
.pk-h::after { content: ""; flex: 1; height: 4px; background: var(--ink); border-radius: 2px; }

/* ---- ニュース ---- */
.pk-news {
  background: var(--ink); color: #fff; border-radius: 26px; padding: 22px 22px 18px; margin: 0 8px 26px 0;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink);
}
.pk-badge { display: inline-block; font-weight: 900; font-size: .88rem; letter-spacing: .12em; padding: 5px 12px; border-radius: 6px; }
.pk-badge.info { background: var(--brand); color: var(--ink); }
.pk-badge.event { background: var(--red); color: #fff; }
.pk-badge.other { background: #fff; color: var(--ink); }
.pk-news-title { color: var(--brand); font-weight: 900; font-size: 1.35rem; line-height: 1.45; margin: 12px 0 10px; }
.pk-news-body { white-space: pre-wrap; line-height: 1.85; font-size: 1rem; }
.pk-news-date { color: #999; margin-top: 12px; font-weight: 700; }

/* ---- 同じ日の練習会をまとめたカード ---- */
[class*="st-key-daygrp_"] { background: #fff; border: 3px solid var(--ink); border-radius: 24px; overflow: hidden;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink); margin: 0 8px 30px 0; gap: 0 !important; }
.dg-head { display: flex; align-items: center; gap: 14px; background: var(--brand); padding: 12px 16px; }
.dg-date { font-size: 2.2rem; font-weight: 900; line-height: 1; white-space: nowrap; }
.dg-date span { font-size: 1rem; }
.dg-note { font-size: .85rem; font-weight: 800; line-height: 1.5; }
.dg-note b { font-weight: 900; }
/* 第1部・第2部それぞれの上に、まっすぐな黒線を引く（見出しとの境目・部と部の境目） */
[class*="st-key-daygrp_"] [class*="st-key-evcard_"] { border: none !important; border-top: 3px solid var(--ink) !important;
  border-radius: 0 !important; box-shadow: none !important; margin: 0 !important; }
[class*="st-key-daygrp_"] > div { margin: 0 !important; }
/* 見出しの高さがはみ出して下の部に重ならないよう、見出しの入れ物を中身の高さに合わせる */
[class*="st-key-daygrp_"] > div:first-child, [class*="st-key-daygrp_"] > div:first-child * { margin-bottom: 0 !important; }
[class*="st-key-daygrp_"] > div:first-child { height: auto !important; overflow: hidden; }
.ev-date.ev-slot { background: #FFE14D; color: #111; }
.ev-date.ev-slot .d { font-size: 2.6rem; }

/* ---- 練習会カード ---- */
[class*="st-key-evcard_"] {
  background: #fff; border: 3px solid var(--ink); border-radius: 24px; overflow: hidden;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink);
  margin: 0 8px 30px 0; gap: 0 !important;
}
.ev-top { display: grid; grid-template-columns: 98px 1fr; border-bottom: 3px solid var(--ink); }
.ev-date { background: var(--brand); border-right: 3px solid var(--ink); display: flex; flex-direction: column;
  align-items: center; justify-content: center; font-weight: 900; padding: 14px 4px; }
.ev-date .m { font-size: 1rem; }
.ev-date .d { font-size: 3.1rem; line-height: 1; margin: 4px 0; }
.ev-date .w { font-size: .95rem; }
.ev-info { padding: 16px 18px; font-weight: 800; color: var(--sub); line-height: 1.7; }
.ev-title { color: var(--ink); font-size: 1.45rem; font-weight: 900; margin-bottom: 4px; }
.ev-tag { display: inline-block; vertical-align: middle; background: var(--red); color: #fff; font-size: .85rem;
  border-radius: 7px; padding: 2px 10px; margin-left: 6px; }
.ev-desc { color: #B45300; font-weight: 800; background: #FFF3D6; border-left: 4px solid #FE971A; border-radius: 8px; padding: 6px 10px; margin-top: 6px; }
.ev-body { padding: 18px 18px 10px; }
.ev-count { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; font-weight: 900; }
.ev-count .n { font-size: 2.7rem; line-height: 1; }
.ev-count .of { font-size: 1.3rem; }
.ev-chip { border: 2.5px solid var(--ink); border-radius: 999px; padding: 4px 14px; font-size: 1rem; }
.ev-chip.ask { background: var(--brand); }
.ev-chip.yes { background: var(--ink); color: var(--brand); }
.ev-chip.no { background: #fff; color: var(--sub); }
.ev-chip.full { background: var(--red); color: #fff; }
.ev-chip.off { background: var(--red); color: #fff; }
/* お休みにした練習会：上の内容は薄くして、赤い「今回はお休みです」の帯を出す */
[class*="_yasumi"] .ev-top, [class*="_yasumi"] .ev-kind { opacity: .45; }
.ev-cancel { margin: 12px 14px 4px; padding: 14px 12px; border: 3px solid var(--red); border-radius: 14px;
             background: #FFECEC; text-align: center; color: var(--red); }
.ev-cancel b { display: block; font-size: 1.35rem; font-weight: 900; }
.ev-cancel span { display: block; margin-top: 4px; color: var(--ink); font-weight: 700; }
.ev-cancel small { display: block; margin-top: 6px; color: var(--sub); font-size: .8rem; }
.cal-grid .cal-ev.off { background: #fff; color: var(--red); box-shadow: inset 0 0 0 2px var(--red); }
.ev-first { color: var(--sub); font-weight: 800; }
/* 参加者の名前：小さめにして、たくさん並んでもスクロールが短くなるように */
.pk-roster { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 8px; }
.pk-pill { display: inline-flex; align-items: center; gap: 4px; background: var(--pill); border: 2px solid var(--ink);
  border-radius: 999px; padding: 2px 10px; font-weight: 900; font-size: .85rem; line-height: 1.5; }
.pk-pill.me { background: var(--brand); }
.pk-pill.first { background: var(--red); color: #fff; }
.pk-pill .lv { font-size: .72rem; border-radius: 5px; padding: 1px 5px; margin-left: 4px; font-weight: 900; }
.lv.lv1 { background: #2E7D32; color: #fff; } .lv.lv2 { background: #F9A825; color: #111; } .lv.lv3 { background: #E65100; color: #fff; }
.ev-lvbox { font-size: .85rem; font-weight: 800; background: #FFF6E8; border: 2px dashed #111; border-radius: 10px; padding: 6px 10px; margin: 6px 0; line-height: 1.8; }
[class*="st-key-taisenbtn_"] a { background: #FFE14D !important; color: #111 !important; border: 2.5px solid #111 !important;
  border-radius: 999px !important; font-weight: 900 !important; box-shadow: 2px 3px 0 #111; }
[class*="st-key-taisenbtn_"] a p { font-weight: 900 !important; color: #111 !important; }
[class*="st-key-taisenbtn_"] { padding: 0 18px 22px; }
/* アプリにのせた対戦表 */
[class*="st-key-tsx_"] { margin: 0 0 10px; }
[class*="st-key-tsx_"] summary p { font-weight: 900 !important; font-size: 1.05rem !important; }
.ts-wrap { display: grid; gap: 8px; }
.ts-round { border: 2px solid var(--ink); border-radius: 12px; overflow: hidden; background: #fff; }
.ts-round.ts-mine { border-color: var(--brand); box-shadow: 0 0 0 2px var(--brand); }
.ts-h { background: var(--ink); color: var(--brand); font-weight: 900; padding: 3px 10px; font-size: .9rem; }
.ts-court { display: grid; grid-template-columns: auto 1fr auto 1fr; gap: 6px; align-items: center; padding: 5px 8px;
  border-bottom: 1.5px dashed #ddd; font-weight: 800; font-size: .95rem; }
.ts-court:last-child { border-bottom: none; }
.ts-c { background: #FFE14D; border: 1.5px solid var(--ink); border-radius: 6px; font-size: .72rem; padding: 0 5px; white-space: nowrap; }
.ts-c::before { content: "コート"; }
.ts-t:first-of-type { text-align: right; }
.ts-court .ts-t:nth-child(2) { text-align: right; }
.ts-vs { color: var(--red); font-weight: 900; font-size: .8rem; }
.ts-me { background: var(--brand); border-radius: 5px; padding: 0 4px; }
.ts-rest { font-size: .8rem; color: #555; padding: 3px 10px 5px; font-weight: 700; }
.pk-watch-roster { margin-top: -4px; }
.ev-watch-wrap { padding: 4px 18px 22px; }
[class*="st-key-lvtap_"] { margin: 4px 0 20px; padding: 0 18px; flex-wrap: wrap; }
[class*="st-key-lvtap_"] button { background: var(--pill); color: var(--ink); border: 2.5px solid var(--ink); border-radius: 999px;
  min-height: 0; padding: 7px 15px; }
[class*="st-key-lvtap_"] button p { font-weight: 900; font-size: 1.05rem; }
/* 管理者だけの色分け：自分（家族）＝オレンジ、男性＝青、女性＝ピンク、未設定＝いつもの色 */
[class*="st-key-lvbme_"] button { background: var(--brand); }
[class*="st-key-lvbm_"] button { background: #1E6FD9; color: #fff; }
[class*="st-key-lvbw_"] button { background: #FF9CC6; color: var(--ink); }
.ev-lvbox .lv { font-size: .75rem; border-radius: 5px; padding: 1px 6px; }
.pk-pill .hatsu { background: var(--ink); color: #fff; font-size: .66rem; border-radius: 4px; padding: 0 4px; }
.pk-pill .src { font-size: .7rem; font-weight: 800; }
.ev-note { color: var(--sub); font-weight: 700; line-height: 1.7; margin: 8px 0; }
.ev-empty { color: #888; font-weight: 700; margin: 14px 0; }
.ev-who { font-weight: 900; margin: 8px 18px 0; }
[class*="st-key-evbtn_"] { padding: 6px 14px 12px; }
/* 参加ボタン（参加する／参加予定／満員です）は文字が収まる大きさにして中央に置く */
/* 参加と見学は横に2つ並べる（同じ幅で半分ずつ） */
[class*="st-key-evbtn_"] { justify-content: center; }
[class*="st-key-evbtn_"] > div { flex: 1 1 0 !important; min-width: 0 !important; }
[class*="st-key-evbtn_"] > div button { width: 100% !important; }
[class*="st-key-evbtn_"] button p { white-space: nowrap !important; }
[class*="st-key-evbtn_"] button {
  min-height: 0 !important; padding: 8px 6px !important; border-radius: 999px !important;
  border: 3px solid var(--ink) !important; box-shadow: 3px 4px 0 var(--ink);
  font-weight: 900 !important; background: #fff !important; color: var(--ink) !important;
}
[class*="st-key-evbtn_"] button p { font-size: .95rem !important; font-weight: 900 !important; }
[class*="st-key-evbtn_"] button[kind="primary"] { background: var(--brand) !important; }
[class*="st-key-go_on_"] button { background: var(--ink) !important; color: var(--brand) !important; }
[class*="st-key-evbtn_"] button:disabled { background: #e6e6e6 !important; color: #999 !important; box-shadow: none; }
.ev-hint { color: var(--sub); font-size: .85rem; font-weight: 700; text-align: center; margin: 4px 0 22px; }
.ev-spacer { height: 14px; }

/* ---- カレンダー ---- */
.st-key-cal_nav { justify-content: space-between; margin-bottom: 8px; }
.st-key-cal_nav button {
  border: 2px solid var(--ink) !important; border-radius: 999px !important; background: #fff !important;
  font-weight: 800 !important; padding: 4px 14px !important; min-height: 0 !important;
}
.cal-title { font-size: 1.35rem; font-weight: 900; text-align: center; }
.cal-grid {
  display: grid; grid-template-columns: repeat(7, 1fr); gap: 3px; background: #fff;
  border: 3px solid var(--ink); border-radius: 18px; padding: 8px;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink); margin: 0 8px 14px 0;
}
.cal-wd { text-align: center; font-weight: 900; font-size: .8rem; padding: 2px 0 4px; color: var(--sub); }
.cal-wd.sun, .cal-num.sun { color: #E60012; }
.cal-wd.sat, .cal-num.sat { color: #1565C0; }
.cal-day { min-height: 58px; border-radius: 8px; padding: 3px 2px 4px; background: #F7F7F3; overflow: hidden; }
/* マスの中の練習会：時間（上）と短い名前（下）を大きめに */
.cal-ev:has(.cal-t) { display: block; -webkit-line-clamp: unset; padding: 2px 3px; line-height: 1.2; }
.cal-ev .cal-t { display: block; font-size: .7rem; font-weight: 900; letter-spacing: -.02em; }
.cal-ev .cal-n { display: block; font-size: .68rem; font-weight: 900; white-space: nowrap; overflow: hidden; text-overflow: clip; letter-spacing: -.04em; }
.cal-ev .cal-n.long { font-size: .56rem; letter-spacing: -.08em; }
.cal-legend { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 8px 18px 0; font-size: .72rem; font-weight: 800; }
.cal-legend span { border: 1.5px solid var(--ink); border-radius: 6px; padding: 1px 6px; }
.cal-legend .k-enjoy { background: #BFEFC9; } .cal-legend .k-gachi { background: #FFC9C9; }
.cal-legend .k-joint { background: #C7DAFF; } .cal-legend .k-none { background: var(--brand); }
.cal-day.out { opacity: .35; }
.cal-day.has { background: #FFF1DE; }
.cal-day.today { outline: 2.5px solid var(--ink); outline-offset: -2px; }
.cal-num { font-weight: 900; font-size: .85rem; line-height: 1.2; }
.cal-ev {
  margin-top: 2px; background: var(--brand); color: var(--ink); border-radius: 5px; padding: 1px 3px;
  font-size: .62rem; font-weight: 800; line-height: 1.25;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; word-break: break-all;
}
.cal-ev.k-enjoy { background: #BFEFC9; } .cal-ev.k-gachi { background: #FFC9C9; } .cal-ev.k-mix { background: #FFE0B5; } .cal-ev.k-joint { background: #C7DAFF; }
/* ガチ練（ガチ枠だけの練習会）は、練習会のカードと同じ黒と金 */
.cal-ev.gachi { background: #111; color: #E8C978; box-shadow: inset 0 0 0 1.5px #C8A24A; }
.cal-ev.past { background: #ddd; color: #777; box-shadow: none; }
/* カレンダーから練習会のカードへ飛ぶリンク */
a.pk-jump, a.pk-jump:hover, a.pk-jump:visited { color: inherit !important; text-decoration: none !important; display: block; }
a.pk-jump.cal-row { display: flex; }
/* 2部制など：第1部・第2部を横に並べる */
.cal-multi-row .cal-row-body { flex: 1; }
.cal-parts { display: grid; grid-template-columns: repeat(auto-fit, minmax(122px, 1fr)); gap: 6px; margin-top: 4px; }
a.pk-jump.cal-part { border: 2px solid var(--ink); border-radius: 10px; padding: 3px 6px; background: #FFF8EC; line-height: 1.35; }
a.pk-jump.cal-part .ev-time { font-size: .8rem; font-weight: 900; white-space: nowrap; }
a.pk-jump.cal-part .cal-chip { margin: 0 4px 0 0; font-size: .66rem; padding: 0 5px; }
a.pk-jump.cal-part .cal-row-sub { font-size: .74rem; white-space: nowrap; }
.cal-part-t { font-weight: 900; font-size: .85rem; }
a.pk-jump.cal-part:active { transform: scale(.97); filter: brightness(.92); }
a.pk-jump.cal-part.gachi { background: #111; border-color: #C8A24A; color: #fff !important; }
a.pk-jump.cal-part.gachi .cal-row-sub { color: #ddd; }
a.pk-jump .cal-ev:active, a.pk-jump .cal-row:active { transform: scale(.97); filter: brightness(.92); }

.cal-row.gachi { background: linear-gradient(150deg, #1c1c1c 0%, #0b0b0b 60%, #241708 100%); border-color: #C8A24A; color: #fff; }
.cal-row.gachi .cal-row-date { background: #C8A24A; border-color: #C8A24A; color: #111; }
.cal-row.gachi b { color: #E8C978; }
.cal-row.gachi .cal-row-sub { color: #ddd; }
.cal-row.gachi .cal-chip { background: transparent; color: #E8C978; border-color: #C8A24A; }
.cal-multi { display: inline-block; margin-top: 2px; background: #FFE14D; color: #111; border: 1px solid #111; border-radius: 4px; padding: 0 4px;
  font-size: .58rem; font-weight: 900; line-height: 1.4; }
.cal-list { margin: 0 8px 10px 0; }
.cal-row {
  display: flex; gap: 12px; align-items: center; background: #fff; border: 2.5px solid var(--ink);
  border-radius: 14px; padding: 8px 12px; margin-bottom: 8px;
}
.cal-row.past { opacity: .55; }
.cal-row-date {
  flex: none; width: 58px; text-align: center; background: var(--brand); border: 2px solid var(--ink);
  border-radius: 10px; font-weight: 900; font-size: 1.05rem; line-height: 1.2; padding: 4px 0;
}
.cal-row-date span { display: block; font-size: .7rem; }
.cal-row-body { font-weight: 700; line-height: 1.5; min-width: 0; }
.cal-row-sub { color: var(--sub); font-size: .85rem; }
.cal-row-sub .nw { white-space: nowrap; }
.cal-chip {
  display: inline-block; margin-left: 6px; border: 2px solid var(--ink); border-radius: 999px;
  padding: 0 8px; font-size: .72rem; font-weight: 900; background: #fff; vertical-align: middle;
}
.cal-chip.full { background: var(--red); color: #fff; }
.cal-chip.end { background: #eee; color: #777; border-color: #bbb; }
@media (min-width: 600px) {
  .cal-day { min-height: 74px; }
  .cal-ev { font-size: .72rem; }
}

/* ---- 場所 ---- */
.st-key-access {
  background: #fff; border: 3px solid var(--ink); border-radius: 22px; padding: 16px 16px 10px;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink); margin: 0 8px 22px 0;
}
.st-key-access iframe { border-radius: 12px; border: 2px solid var(--ink) !important; }
.pk-acc-name { font-size: 1.25rem; font-weight: 900; }
.pk-acc-addr { font-weight: 800; color: var(--sub); margin: 2px 0 4px 1.6em; }
.pk-acc-note { font-weight: 700; line-height: 1.7; margin: 6px 0 4px; }
a.pk-map-btn {
  display: inline-block; padding: 8px 20px; border-radius: 999px; background: var(--brand);
  color: var(--ink) !important; font-weight: 900; text-decoration: none !important; white-space: nowrap;
  border: 2.5px solid var(--ink); box-shadow: 3px 4px 0 var(--ink); font-size: .95rem;
}

/* ---- 対戦表 ---- */
.mt-round { background: #fff; border: 2.5px solid var(--ink); border-radius: 14px; padding: 8px 12px; margin: 0 6px 10px 0;
            box-shadow: 3px 4px 0 var(--brand); }
.mt-no { font-weight: 900; margin-bottom: 4px; }
.mt-court { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; padding: 4px 0; border-top: 1px dashed #ddd;
            font-weight: 800; }
.mt-cno { background: var(--brand); border: 2px solid var(--ink); border-radius: 999px; padding: 0 8px; font-size: .78rem; }
.mt-team { white-space: nowrap; }
.mt-vs { color: var(--red); font-weight: 900; font-size: .85rem; }
.mt-rest { color: var(--sub); font-size: .85rem; font-weight: 700; margin-top: 4px; }
.mt-note { color: var(--sub); font-size: .75rem; font-weight: 700; }
.mt-pair { display: inline-block; background: var(--ink); color: var(--brand); border-radius: 6px; padding: 0 6px;
           margin-right: 4px; font-size: .8rem; font-weight: 900; }

/* ---- ギャラリー ---- */
[class*="st-key-gal_"] {
  background: #fff; border: 3px solid var(--ink); border-radius: 22px; padding: 14px 14px 10px;
  box-shadow: 5px 7px 0 0 var(--brand), 5px 7px 0 3px var(--ink); margin: 0 8px 22px 0;
}
[class*="st-key-gal_"] iframe { border-radius: 12px; }
.pk-gal-cap { font-weight: 800; line-height: 1.6; padding: 0 4px; }
.pk-score-btn { display: block; text-align: center; text-decoration: none !important; color: #111 !important; background: #FFE14D;
  border: 3px solid #111; border-radius: 18px; box-shadow: 4px 5px 0 #FE971A; padding: 14px 10px; margin: 14px 0 6px;
  font-weight: 900; font-size: 1.15rem; line-height: 1.4; }
.pk-score-btn small { display: block; font-size: 0.8rem; font-weight: 700; color: #333; }
.pk-rules-lead { font-weight: 700; line-height: 1.6; padding: 0 4px 6px; font-size: 0.92rem; }

/* ---- お問い合わせ（入力欄まで出して、説明は「詳しく」に） ---- */
/* LINE オープンチャットの枠と同じ形で、色は赤 */
.st-key-contact { background: #fff; border: 3px solid var(--ink); border-radius: 22px; box-shadow: 6px 7px 0 #E60012;
                  padding: 14px 16px 6px; margin: 6px 0 22px; }
.pk-contact-title { font-weight: 900; font-size: 1.02rem; line-height: 1.45; text-align: center; margin-bottom: 2px; }
.pk-contact-sub { font-size: .88rem; color: #333; font-weight: 800; line-height: 1.5; text-align: center; margin-bottom: 8px; }
/* お問い合わせの欄の文字は全体に太く（入力欄・送るボタン・詳しく） */
.st-key-contact p, .st-key-contact textarea, .st-key-contact input, .st-key-contact button,
.st-key-contact summary, .st-key-contact [data-testid="stCaptionContainer"] { font-weight: 900 !important; }
.st-key-contact textarea::placeholder, .st-key-contact input::placeholder { font-weight: 800; }
.st-key-contact [data-testid="stCaptionContainer"] { color: #444 !important; }
.st-key-contact details { border: none !important; }
.st-key-contact button[kind="primaryFormSubmit"], .st-key-contact [data-testid="stBaseButton-primaryFormSubmit"] {
  background: #E60012 !important; border: 2.5px solid var(--ink) !important; color: #fff !important; font-weight: 900 !important;
  border-radius: 999px !important; box-shadow: 3px 4px 0 var(--ink) !important; font-size: 1.02rem !important;
}
.st-key-contact button[kind="primaryFormSubmit"]:hover { background: #C4000F !important; border-color: #C4000F !important; }
.st-key-contact summary { padding: 2px 0 !important; font-size: .85rem; color: #666; }

/* ---- 練習会の感想 ---- */
[class*="st-key-fbcard_"] {  /* 終わった練習会＝感想を書くカード（明るく華やかに） */
  background: linear-gradient(160deg, #FFF8E1 0%, #FFE9D2 45%, #FFE3EE 100%);
  border: 3px solid var(--ink); border-radius: 22px; padding: 14px 14px 6px;
  box-shadow: 5px 7px 0 0 #FF6FA8, 5px 7px 0 3px var(--ink); margin: 0 8px 24px 0; gap: 8px;
}
.st-key-fb_archive { background: #fff; border: 3px solid #FF6FA8; border-radius: 22px; padding: 8px 10px; margin: 4px 8px 22px 0; }
.st-key-fb_arc_nav { justify-content: space-between; }
.st-key-fb_arc_nav > div:nth-child(2) { flex: 1 1 auto !important; }
.pk-fb-arc-now { text-align: center; font-weight: 900; font-size: 1.05rem; color: #E0457F; }
.st-key-fb_arc_nav [data-testid="stMarkdownContainer"], .st-key-fb_arc_nav [data-testid="stMarkdown"] { margin: 0 !important; }
.st-key-fb_arc_nav .pk-fb-arc-now { line-height: 2.4rem; }
.pk-fb-arc-now span { margin-left: 6px; font-size: .75rem; color: #888; font-weight: 800; }
.st-key-fb_prev button, .st-key-fb_next button { border: 2px solid var(--ink) !important; border-radius: 999px !important;
  font-weight: 900 !important; background: #FFE0EE !important; }
.st-key-fb_archive [class*="st-key-fbcard_"] { margin-right: 0; box-shadow: none; }
a.pk-voice-jump { display: flex; align-items: center; justify-content: center; gap: 8px; margin: 0 8px 18px 0;
  padding: 12px 14px; border-radius: 999px; color: #fff !important; text-decoration: none !important;
  font-weight: 900; font-size: 1.02rem; border: 3px solid var(--ink); box-shadow: 4px 5px 0 var(--ink);
  background: linear-gradient(120deg, #FE971A 0%, #FF6FA8 55%, #A66CFF 100%); text-shadow: 0 1px 0 rgba(0,0,0,.2); }
a.pk-voice-jump:active { transform: translate(2px, 3px); box-shadow: 1px 1px 0 var(--ink); }
a.pk-voice-jump span { font-size: .8rem; }
[class*="st-key-fbwho_"] details { background: #fff !important; border: 2px solid #111 !important; border-radius: 14px !important; }
[class*="st-key-fbwho_"] summary p { font-weight: 900 !important; font-size: .85rem !important; }
.fb-who { display: flex; flex-direction: column; gap: 6px; }
.fb-who-row { display: flex; gap: 10px; align-items: baseline; border-bottom: 1px dashed #ddd; padding-bottom: 5px; }
.fb-who-row:last-child { border-bottom: none; }
.fb-who-st { flex: none; width: 9.5em; font-weight: 900; font-size: .85rem; }
.fb-who-n { font-weight: 800; font-size: .85rem; color: #333; line-height: 1.5; }
.pk-fb-banner { margin: -4px 8px 18px 0; padding: 14px 16px; border-radius: 22px; text-align: center; color: #fff;
  background: linear-gradient(120deg, #FE971A 0%, #FF6FA8 55%, #A66CFF 100%); border: 3px solid var(--ink);
  box-shadow: 5px 7px 0 0 var(--ink); }
.pk-fb-banner-t { font-size: 1.45rem; font-weight: 900; letter-spacing: .04em; text-shadow: 0 2px 0 rgba(0,0,0,.18); }
.pk-fb-banner-s { font-size: .9rem; font-weight: 900; margin-top: 4px; text-shadow: 0 1px 0 rgba(0,0,0,.15); }
.pk-fb-head { display: flex; gap: 12px; align-items: center; }
.pk-fb-head .cal-chip { margin-left: 6px; }
.pk-fb-head b { font-weight: 900; font-size: 1.08rem; letter-spacing: .01em; }
.pk-fb-mem { font-weight: 900; font-size: .85rem; margin-top: 8px; color: #555; }
.pk-fb-names { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 22px; }
.pk-fb-name { background: #fff; border: 1.5px solid #FF6FA8; border-radius: 999px; padding: 2px 10px;
              font-weight: 800; font-size: .82rem; }
.pk-fb-none { color: #999; font-size: .82rem; }
[class*="st-key-fbrow_"] > div { flex: 1 1 0 !important; min-width: 0 !important; }
[class*="st-key-fb_st_"] button { white-space: pre-line !important; line-height: 1.25 !important; padding: 6px 2px !important;
  border-radius: 14px !important; font-weight: 900 !important; font-size: .82rem !important; min-height: 58px;
  border: 2px solid var(--ink) !important; background: #fff !important; color: var(--ink) !important; }
[class*="st-key-fb_st_"][class*="_fun"] button { background: #FFF3B0 !important; }
[class*="st-key-fb_st_"][class*="_sweat"] button { background: #D9F5E5 !important; }
[class*="st-key-fb_st_"][class*="_up"] button { background: #DCEBFF !important; }
[class*="st-key-fb_st_"][class*="_again"] button { background: #FFE0EE !important; }
[class*="st-key-fbcard_"] [data-testid="stFormSubmitButton"] button { background: linear-gradient(135deg, #FE971A, #FF6FA8) !important;
  color: #fff !important; border: 2px solid var(--ink) !important; font-weight: 900 !important; }
[class*="st-key-fb_st_"] button[kind="primary"] { background: linear-gradient(135deg, #FE971A, #FF6FA8) !important;
  color: #fff !important; transform: translateY(-2px); box-shadow: 0 4px 0 var(--ink) !important; }
[class*="st-key-fb_st_"] button p { white-space: normal !important; overflow: visible !important; text-overflow: clip !important;
  word-break: keep-all; font-size: .82rem !important; font-weight: 900 !important; }
[class*="st-key-fb_del_"] { margin-top: -10px; }
[class*="st-key-fb_del_"] button { border: none !important; background: transparent !important; padding: 0 4px !important;
  min-height: 0 !important; color: #999 !important; font-size: .75rem !important; }
[class*="st-key-fbcard_"] [data-testid="stTextInputRootElement"],
.st-key-contact [data-testid="stTextAreaRootElement"],
.st-key-contact [data-testid="stTextInputRootElement"] {
  border: 2.5px solid var(--ink) !important; border-radius: 14px !important; background: #fff !important;
  overflow: hidden;
}
.st-key-contact textarea { border-radius: 12px !important; }
[class*="st-key-fbcard_"] [data-testid="stTextInput"] input, .st-key-contact textarea, .st-key-contact input {
  background: #fff !important; font-weight: 700; }
/* 感想のカードの文字は全体に太く */
[class*="st-key-fbcard_"], [class*="st-key-fbcard_"] p, [class*="st-key-fbcard_"] input,
[class*="st-key-fbcard_"] button, .st-key-fb_archive { font-weight: 900 !important; }
[class*="st-key-fbcard_"] .cal-chip.end { font-weight: 900; color: #555; border-color: #888; }
[class*="st-key-fbcard_"] .pk-fb-mem { color: #333; }
[class*="st-key-fbcard_"] input::placeholder { font-weight: 800; }
.pk-fb { background: #fff; border: 2px solid #FFC2DA; font-weight: 900 !important; border-radius: 16px 16px 16px 4px; padding: 6px 12px; font-weight: 700; line-height: 1.5; margin-bottom: 6px; }
.pk-fb b { color: #E0457F; }

/* ---- 管理者向け：未対応のお問い合わせ ---- */
.st-key-inq_alert { border-color: #E60012 !important; box-shadow: 5px 7px 0 0 #E60012, 5px 7px 0 3px var(--ink) !important; }

/* ---- YAME PICK ステップアップメンバーのグループLINE（ステップアップDAYの参加者だけ） ---- */
.pk-kyouka { background: linear-gradient(150deg, #1c1c1c 0%, #0b0b0b 60%, #241708 100%); color: #fff;
  border: 2px solid #C8A24A; border-radius: 22px; box-shadow: 0 10px 24px rgba(0,0,0,.28), inset 0 0 0 1px rgba(255,255,255,.06);
  padding: 16px 18px 18px; margin: 6px 0 22px; text-align: center; position: relative; overflow: hidden; }
.pk-kyouka::before { content: ""; position: absolute; inset: 0; pointer-events: none;
  background: repeating-linear-gradient(-30deg, transparent 0 26px, rgba(200,162,74,.07) 26px 28px); }
.pk-kyouka > * { position: relative; }
.pk-kyouka-t { font-weight: 900; font-size: 1.05rem; letter-spacing: .04em; color: #E8C978; }
.pk-kyouka-s { font-size: .85rem; font-weight: 800; color: #cfcfcf; margin: 6px 0 12px; line-height: 1.55; }
.pk-kyouka-l { list-style: none; margin: 0 0 16px !important; padding: 0 !important; text-align: left; display: flex; flex-direction: column; gap: 8px; }
.pk-kyouka-l li { margin: 0 !important; background: rgba(255,255,255,.06); border: 1px solid rgba(200,162,74,.45); border-radius: 14px; padding: 9px 12px; }
.pk-kyouka-l b { display: block; color: #E8C978; font-weight: 900; font-size: .92rem; }
.pk-kyouka-l span { display: block; color: #ddd; font-weight: 700; font-size: .8rem; line-height: 1.5; margin-top: 2px; }
a.pk-kyouka-b { display: flex; align-items: center; justify-content: center; gap: 10px; padding: 11px 16px; border-radius: 999px;
  background: #06C755; color: #fff !important; font-weight: 900; text-decoration: none !important;
  border: 2px solid #C8A24A; box-shadow: 0 4px 0 #000; }
a.pk-kyouka-b span { background: #fff; color: #06C755; border-radius: 8px; padding: 1px 7px; font-size: .78rem; }

/* ---- マイページ（自分の参加回数・自分ノート） ---- */
/* 自分ノート：オープンチャットと同じ LINE の緑 */
.st-key-mypage { background: #fff; border: 3px solid var(--ink); border-radius: 22px; padding: 8px 10px;
  box-shadow: 6px 7px 0 #06C755; margin: 0 8px 22px 0; }
.st-key-mypage details { border: none !important; }
.st-key-mypage summary { background: #06C755 !important; color: #fff !important; border-radius: 14px !important; }
.st-key-mypage summary p, .st-key-mypage summary span { color: #fff !important; font-weight: 900 !important; }
.st-key-mypage summary svg { fill: #fff !important; color: #fff !important; }
.st-key-mypage [class*="st-key-noterow_"] { background: #EAF9EF; }
.st-key-mypage summary { border-bottom: none !important; }
.pk-my-head { font-weight: 900; font-size: 1.05rem; }
.pk-my-stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-top: 10px; }
.pk-my-s { background: #FFF1DE; border: 2px solid var(--ink); border-radius: 16px; padding: 8px 4px; text-align: center; }
.pk-my-s b { font-size: 1.9rem; font-weight: 900; line-height: 1; font-variant-numeric: tabular-nums; }
.pk-my-s span { font-weight: 900; font-size: .85rem; margin-left: 2px; }
.pk-my-s small { display: block; font-size: .72rem; font-weight: 800; color: #555; margin-top: 4px; }
.pk-my-s:nth-child(3) { background: #222; color: #E8C978; border-color: #C8A24A; }
.pk-my-s:nth-child(3) small { color: #ccc; }
.pk-my-next { margin-top: 10px; font-size: .88rem; font-weight: 800; }
.st-key-my_notes [data-testid="stFormSubmitButton"] button { background: #06C755 !important; color: #fff !important;
  border: 2px solid var(--ink) !important; font-weight: 900 !important; }
.pk-my-empty { font-size: .85rem; font-weight: 700; color: #777; line-height: 1.7; margin-bottom: 6px; }
[class*="st-key-noterow_"] { background: #EAF9EF; border-radius: 14px; padding: 6px 8px; margin-bottom: 4px; }
[class*="st-key-noterow_"] > div:first-child { flex: 1 1 auto !important; min-width: 0 !important; }
[class*="st-key-noterow_"] label p { font-weight: 800 !important; line-height: 1.5; white-space: normal; }
[class*="st-key-noterow_ok_"] label p { color: #999; text-decoration: line-through; }
[class*="st-key-note_del_"] button { border: none !important; background: transparent !important;
  padding: 0 4px !important; min-height: 0 !important; font-size: 1.1rem !important; }

/* ---- LINE オープンチャット ---- */
.pk-line-box { background: #fff; border: 3px solid var(--ink); border-radius: 22px; box-shadow: 6px 7px 0 #06C755;
               padding: 14px 16px 16px; margin: 6px 0 18px; text-align: center; }
.pk-line-title { font-weight: 900; font-size: 1.02rem; line-height: 1.45; }
.pk-line-name { white-space: nowrap; }
.pk-line-sub { font-size: .88rem; color: #333; font-weight: 800; margin: 4px 0 12px; line-height: 1.5; }
a.pk-line {
  display: flex; align-items: center; justify-content: center; gap: 10px; padding: 11px 16px; border-radius: 999px;
  background: #06C755; color: #fff !important; font-weight: 900; font-size: 1.02rem; text-decoration: none !important;
  border: 2.5px solid var(--ink); box-shadow: 3px 4px 0 var(--ink);
}
a.pk-line:hover { filter: brightness(1.05); }
a.pk-line .ln { background: #fff; color: #06C755; border-radius: 8px; padding: 1px 7px; font-size: .78rem; letter-spacing: .02em; }

/* ---- Instagram へのリンク ---- */
.pk-insta-row { text-align: center; margin: 14px 0 6px; }
.pk-insta-bottom { margin: 4px 8px 28px 0; }
a.pk-insta {
  display: inline-flex; align-items: center; gap: 8px; padding: 8px 20px; border-radius: 999px;
  white-space: nowrap; font-size: .95rem; line-height: 1.4;
  background: linear-gradient(45deg, #feda75, #fa7e1e 30%, #d62976 60%, #962fbf 80%, #4f5bd5);
  color: #fff !important; font-weight: 900; text-decoration: none !important; border: 2.5px solid var(--ink);
  box-shadow: 3px 4px 0 var(--ink);
}
a.pk-insta:hover { filter: brightness(1.05); }
a.pk-insta .ig { font-size: 1.1rem; }
.pk-gal-date {
  display: inline-block; background: var(--brand); border: 2px solid var(--ink); border-radius: 999px;
  padding: 0 10px; margin-right: 8px; font-size: .85rem;
}
.st-key-login_js, div:has(> .st-key-login_js) { display: none !important; }
.st-key-ptr_js, div:has(> .st-key-ptr_js) { display: none !important; }
.pk-fx { position: fixed; z-index: 9999; font-size: 26px; pointer-events: none; will-change: transform, opacity; }
[class*="st-key-fb_st_"] button:active { transform: scale(.92) !important; }
#pk-ptr { position: fixed; top: 10px; left: 50%; transform: translate(-50%, 0); z-index: 9999; opacity: 0; pointer-events: none;
          background: var(--ink); color: #fff; font-weight: 900; font-size: .85rem; padding: 8px 16px; border-radius: 999px;
          border: 2px solid var(--brand); transition: opacity .15s; }

/* ---- 管理者メニューのタブ：スマホでも全部見えるよう折り返して並べる ---- */
.stTabs [role="tablist"] { flex-wrap: wrap; gap: 6px 8px; overflow: visible !important; padding-bottom: 6px; }
.stTabs [role="tab"] {
  border: 2px solid var(--ink); border-radius: 999px; padding: 4px 12px !important;
  height: auto !important; margin: 0 !important; background: #fff;
}
.stTabs [role="tab"][aria-selected="true"] { background: var(--brand); color: var(--ink) !important; }
.stTabs [role="tab"]::after, .stTabs [role="tab"]::before { display: none !important; }
.stTabs [role="tab"] p { font-weight: 800; color: var(--ink) !important; }
.stTabs .react-aria-SelectionIndicator { display: none !important; }  /* 選択中タブの赤い下線 */
[data-testid="stTabsScrollRight"], [data-testid="stTabsScrollLeft"] { display: none !important; }

@media (max-width: 480px) {
  .pk-title { font-size: 2.3rem; }
  .pk-logo { width: 128px; height: 128px; top: 16px; right: 10px; }
  .pk-sub { max-width: calc(100% - 128px); }  /* ロゴに重ならないよう折り返す */
  .ev-top { grid-template-columns: 72px 1fr; }
  .ev-date { padding: 10px 2px; }
  .ev-date .m, .ev-date .w { font-size: .9rem; }
  .ev-date .d { font-size: 2.3rem; margin: 2px 0; }
  /* 練習会のカードを小さく：スクロールを短く */
  .ev-info { padding: 10px 12px; line-height: 1.45; font-size: .95rem; }
  .ev-title { font-size: 1.2rem; line-height: 1.3; margin-bottom: 4px; }
  .ev-desc { padding: 4px 8px; margin-top: 4px; }
  .ev-body { padding: 12px 12px 8px; }
  .ev-count .n { font-size: 2.2rem; }
  .ev-count .of { font-size: 1.1rem; }
}
</style>
"""


# ---------------------------------------------------------------------------
# 表示
# ---------------------------------------------------------------------------

LOGO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
FLYER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flyer")  # 配布用チラシ（PDF と確認用 PNG）


@st.cache_data(show_spinner=False)
def logo_data_uri() -> str:
    with open(os.path.join(LOGO_DIR, "logo.webp"), "rb") as f:
        return "data:image/webp;base64," + base64.b64encode(f.read()).decode()


def esc(s) -> str:
    return html.escape(str(s or ""))


def md(s: str) -> None:
    st.markdown(s, unsafe_allow_html=True)


LOGIN_COOKIE = "yamepick_me"  # ブラウザに保存するログイン情報（ID.トークン）


def login_value(m: dict) -> str:
    return f"{m['id']}.{login_token(m)}"


def member_from_login(data: dict, value: str | None) -> dict | None:
    if not value or "." not in value:
        return None
    mid, tok = value.split(".", 1)
    m = find(data["members"], mid)
    return m if m and not m["family_of"] and tok == login_token(m) else None


# ---------------------------------------------------------------------------
# ガチ枠（管理者が選んだメンバーだけに見せる練習会：ガチ練・ガチ試合）
# ---------------------------------------------------------------------------

GACHI_KEY = "gachi_ids"  # settings シート：ガチ枠のメンバーID（カンマ区切り）


def gachi_ids(data: dict) -> set[str]:
    row = find(data["settings"], GACHI_KEY)
    return {i for i in (row["value"] if row else "").split(",") if i and find(data["members"], i)}


GENDER_CODE = {"男性": "m", "女性": "w"}
GENDER_NAME = {"m": "男性", "w": "女性"}
LEVEL_KEY = "member_levels"  # 管理者だけが見る、メンバーのレベル（設定シートに「id:1,id:3」の形で保存）
LEVEL_NAMES = {1: "初級", 2: "中級", 3: "上級"}
TAISEN_URL = "https://fukuokasinwa-tech.github.io/pickleball-app/taisen/"


def member_levels(data: dict) -> dict[str, int]:
    row = find(data["settings"], LEVEL_KEY)
    out = {}
    for part in (row["value"] if row else "").split(","):
        i, _, v = part.partition(":")
        if i and v in ("1", "2", "3"):
            out[i] = int(v)
    return out


LEVEL_START = "2026-12-14"  # この日からあとに登録した人は、レベルを決めるまで初級


def skill_of(data: dict, m: dict, lvs: dict[str, int]) -> int:
    """メンバーのレベル（1初級・2中級・3上級）。管理者が決めていない人は、
    はじめて参加の人（この日以降に登録した人・まだ一度も参加していない人）は初級、それ以外は中級。"""
    if m["id"] in lvs:
        return lvs[m["id"]]
    new = (m.get("created_at") or "")[:10] >= LEVEL_START
    never = m["id"] not in experienced_ids(data) and play_count(data, m["id"]) == 0
    return 1 if new or never else 2


def set_member_level(data: dict, member_id: str, lv: int) -> None:
    lvs = member_levels(data)
    lvs[member_id] = lv
    save_setting(data, LEVEL_KEY, ",".join(f"{i}:{v}" for i, v in lvs.items()))


NEXT_LEVEL = {2: 3, 3: 1, 1: 2}  # タップするたびに 中級 → 上級 → 初級 → 中級


def taisen_import_url(title: str, people: list[tuple[str, int, str]], event_id: str = "") -> str:
    """対戦表のページに、参加者の名前・レベル・男女を渡すURL（初級→中級→上級の順に番号をつける）。
    e（練習会）と a（このアプリのURL）も渡すと、対戦表のページに「📲 アプリにのせる」ボタンが出る。"""
    people = sorted(people, key=lambda x: x[1])  # 同じレベルの中は参加した順のまま
    payload = json.dumps({"t": title, "p": [list(x) for x in people], "e": event_id, "a": APP_URL},
                         ensure_ascii=False, separators=(",", ":"))
    return TAISEN_URL + "#imp=" + base64.urlsafe_b64encode(payload.encode("utf-8")).decode().rstrip("=")


APP_URL = "https://pickleball-app-4vdhbkkfrztdscguvjgqja.streamlit.app"
TAISEN_SHARE = "taisen_share_"  # settings シート：練習会ごとに、のせた対戦表（JSON）


def handle_taisen_share(data: dict, me: dict | None) -> None:
    """対戦表のページの「📲 アプリにのせる」から来たとき（?tsn=…）、その練習会に対戦表を保存する（管理者だけ）。"""
    q = st.query_params.get("tsn")
    if not q:
        return
    if not is_admin_view(data, me):  # ログインしていない・管理者ではない：URLは残しておき、ログインしたらのせる
        st.session_state["flash_warn"] = "対戦表をのせるには、管理者のお名前でログインしてください（ログインすると自動でのります）"
        return
    st.query_params.pop("tsn", None)
    try:
        obj = json.loads(base64.urlsafe_b64decode(q + "=" * (-len(q) % 4)).decode("utf-8"))
        ev = find(data["events"], str(obj.get("e", "")))
        if not ev or not obj.get("r"):
            raise ValueError
    except Exception:
        st.session_state["flash_warn"] = "対戦表を読みこめませんでした。対戦表のページからもう一度「アプリにのせる」を押してください"
        return
    obj["at"] = now().isoformat(timespec="minutes")
    save_setting(data, TAISEN_SHARE + ev["id"], json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    st.session_state["flash"] = f"📋 対戦表をアプリにのせました（{date.fromisoformat(ev['date']).month}/{date.fromisoformat(ev['date']).day} {ev['title']}）"
    st.session_state["open_taisen"] = ev["id"]
    st.rerun()


def render_taisen_share(data: dict, ev: dict, me: dict | None, admin: bool) -> None:
    """のせた対戦表を、練習会のカードの中に出す（その練習会が終わるまでの一時的な表示）。"""
    row = find(data["settings"], TAISEN_SHARE + ev["id"])
    if not row or is_done(ev):
        return
    try:
        obj = json.loads(row["value"])
    except Exception:
        return
    names = obj.get("n", {})
    mine = {me["name"]} | {f["name"] for f in family_of(data, me["id"])} if me else set()
    def who(p) -> str:
        n = names.get(str(p), str(p))
        return f'<b class="ts-me">{esc(n)}</b>' if n in mine else esc(n)
    rounds = obj.get("r", [])
    html = []
    for i, rd in enumerate(rounds):
        lines = "".join(f'<div class="ts-court"><span class="ts-c">{c}</span><span class="ts-t">{"・".join(who(x) for x in a)}</span>'
                        f'<span class="ts-vs">vs</span><span class="ts-t">{"・".join(who(x) for x in b)}</span></div>'
                        for c, a, b in rd.get("c", []))
        rest = f'<div class="ts-rest">休み：{"、".join(who(x) for x in rd.get("s", []))}</div>' if rd.get("s") else ""
        has_me = any(names.get(str(x)) in mine for c, a, b in rd.get("c", []) for x in a + b)
        html.append(f'<div class="ts-round{" ts-mine" if has_me else ""}"><div class="ts-h">第{i + 1}試合</div>{lines}{rest}</div>')
    try:
        d = date.fromisoformat(str(ev["date"]))
        when = "今日" if d == now().date() else f"{d.month}/{d.day}"
    except Exception:
        when = ""
    with st.expander(f"📋 {when} {ev['title']} の対戦表",
                     expanded=st.session_state.get("open_taisen") == ev["id"], key=f"tsx_{ev['id']}"):
        if mine:
            st.caption("🟧 オレンジの枠・名前 ＝ 自分が出る試合です")
        md(f'<div class="ts-wrap">{"".join(html)}</div>')
        st.caption("練習会が終わると、この対戦表は自動で消えます。")
        if admin and st.button("🗑 この対戦表を消す", key=f"tsdel_{ev['id']}"):
            _delete("settings", {TAISEN_SHARE + ev["id"]})
            st.session_state["flash"] = "対戦表を消しました"
            st.rerun()


def render_taisen_top(data: dict, me: dict | None) -> None:
    """トップの自分ノートの上に、のせた対戦表を出す（練習会が終わるまで）。"""
    admin = is_admin_view(data, me)
    for ev in sorted(data["events"], key=lambda e: str(e["date"])):
        render_taisen_share(data, ev, me, admin)


def is_gachi_event(e: dict) -> bool:
    return str(e.get("gachi", "")) == "1"


def is_admin_view(data: dict, me: dict | None) -> bool:
    return bool((me is not None and me["id"] in admin_member_ids(data)) or st.session_state.get("is_admin"))


def can_see_gachi(data: dict, me: dict | None) -> bool:
    """ガチ枠の練習会が見えるか：管理者、ガチ枠の人、ガチ枠の家族がいる人。"""
    if is_admin_view(data, me):
        return True
    if me is None:
        return False
    ids = gachi_ids(data)
    return me["id"] in ids or any(m["family_of"] == me["id"] and m["id"] in ids for m in data["members"])


def public_view(data: dict, me: dict | None) -> dict:
    """ガチ枠の練習会は、ガチ枠の人と管理者にだけ見せる（ほかの人の予定・カレンダー・感想には出さない）。"""
    if can_see_gachi(data, me):
        return data
    return data | {"events": [e for e in data["events"] if not is_gachi_event(e)]}


def current_member(data: dict) -> dict | None:
    """セッション → URLの ?me=（以前のブックマーク用）→ ブラウザに保存したログイン情報 の順で復元する。"""
    if mid := st.session_state.get("me"):
        return find(data["members"], mid)
    if q := st.query_params.get("me"):
        st.query_params.pop("me", None)  # 他の人に貼られないようURLからは消す
        if m := member_from_login(data, q):
            sign_in(m)
            return m
    if m := member_from_login(data, st.context.cookies.get(LOGIN_COOKIE)):
        st.session_state["me"] = m["id"]
        return m
    return None


def sign_in(m: dict) -> None:
    st.session_state["me"] = m["id"]
    # 次回以降も名前を覚えておくよう、ブラウザに保存する（remember_login で書き込む）
    st.session_state["_save_login"] = login_value(m)


def sign_out() -> None:
    st.session_state.pop("me", None)
    # 次にログインする人に管理者の状態を引き継がない
    st.session_state.pop("is_admin", None)
    st.session_state.pop("auto_admin_done", None)
    st.query_params.pop("me", None)
    st.session_state["_clear_login"] = True


PULL_TO_REFRESH_JS = """
(function () {
  if (window.__pkPTR) return;           // 画面が更新されるたびに何度も付けない
  window.__pkPTR = true;
  const THRESHOLD = 80;                 // これだけ下に引っ張ったら更新
  const ind = document.createElement('div');
  ind.id = 'pk-ptr';
  ind.textContent = '↓ 引っ張って更新';
  document.body.appendChild(ind);
  const scroller = () => document.querySelector('[data-testid="stMain"]') || document.scrollingElement;
  let y0 = null, dy = 0;
  document.addEventListener('touchstart', (e) => {
    y0 = (scroller().scrollTop <= 0 && e.touches.length === 1) ? e.touches[0].clientY : null;
    dy = 0;
  }, { passive: true });
  document.addEventListener('touchmove', (e) => {
    if (y0 === null) return;
    dy = e.touches[0].clientY - y0;
    if (dy <= 0 || scroller().scrollTop > 0) { ind.style.opacity = 0; return; }
    ind.style.opacity = Math.min(dy / THRESHOLD, 1);
    ind.style.transform = 'translate(-50%, ' + Math.min(dy, 140) / 2 + 'px)';
    ind.textContent = dy > THRESHOLD ? '↻ はなすと更新' : '↓ 引っ張って更新';
  }, { passive: true });
  document.addEventListener('touchend', () => {
    if (y0 !== null && dy > THRESHOLD && scroller().scrollTop <= 0) {
      ind.textContent = '更新しています…';
      location.reload();
    } else {
      ind.style.opacity = 0;
      ind.style.transform = 'translate(-50%, 0)';
    }
    y0 = null; dy = 0;
  }, { passive: true });
})();
"""


TAP_FX_JS = """
(function () {
  if (window.__pkFX) return;             // 1回だけ付ける
  window.__pkFX = true;
  // 押したボタンから、絵文字がはじけて飛ぶ演出
  function burst(el, emojis) {
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    for (let i = 0; i < 14; i++) {
      const p = document.createElement('span');
      p.className = 'pk-fx';
      p.textContent = emojis[i % emojis.length];
      p.style.left = cx + 'px';
      p.style.top = cy + 'px';
      document.body.appendChild(p);
      const ang = (Math.PI * 2 * i) / 14 + Math.random() * 0.5;
      const dist = 60 + Math.random() * 70;
      const dx = Math.cos(ang) * dist, dy = Math.sin(ang) * dist - 60;
      p.animate([
        { transform: 'translate(-50%,-50%) scale(.4) rotate(0deg)', opacity: 1 },
        { transform: `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px)) scale(1.3) rotate(${(Math.random() - .5) * 120}deg)`, opacity: 1, offset: .6 },
        { transform: `translate(calc(-50% + ${dx}px), calc(-50% + ${dy + 70}px)) scale(.9)`, opacity: 0 }
      ], { duration: 1100 + Math.random() * 300, easing: 'cubic-bezier(.2,.8,.3,1)' }).onfinish = () => p.remove();
    }
  }
  document.addEventListener('click', (e) => {
    const stamp = e.target.closest('[class*="st-key-fb_st_"] button');
    if (stamp && !stamp.disabled) {
      const em = (stamp.innerText.trim().match(/^\\S+/) || ['✨'])[0];
      burst(stamp, [em, '✨', em, '🎉']);
      return;
    }
    const btn = e.target.closest('button');
    if (btn && !btn.disabled && /参加する/.test(btn.innerText) && !/参加予定/.test(btn.innerText)) {
      burst(btn, ['🎉', '🏓', '✨', '🎊']);
    }
  }, true);
})();
"""


NAV_JUMP_JS = """
(function () {
  if (window.__pkNav) return;
  window.__pkNav = true;
  // 上に固定したボタンを押したら、その場所の「見出し」がボタンのすぐ下に来るように移動する。
  // 写真などがあとから読みこまれて位置がずれても、少し待って何回か合わせ直す。
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a.pk-nav-i, a.pk-jump');
    if (!a) return;
    const id = (a.getAttribute('href') || '').replace('#', '');
    if (!id || id === 'sec-howto') return;      // 使い方は今まで通り（その場で開く）
    const el = document.getElementById(id);
    if (!el) return;
    e.preventDefault();
    const go = (smooth) => {
      const nav = document.querySelector('.pk-nav');
      const h = nav ? nav.getBoundingClientRect().bottom : 0;
      el.style.scrollMarginTop = (h + 12) + 'px';
      el.scrollIntoView({ block: 'start', behavior: smooth ? 'smooth' : 'auto' });
    };
    go(true);
    [450, 900, 1500].forEach((t) => setTimeout(() => go(false), t));
  }, true);
})();
"""


def pull_to_refresh() -> None:
    """スマホで画面のいちばん上を下に引っ張ると、ページを読み込み直す。"""
    with st.container(key="ptr_js"):  # 画面には何も出さない（CSSで非表示）
        st.html(f"<script>{PULL_TO_REFRESH_JS}{TAP_FX_JS}{NAV_JUMP_JS}</script>", unsafe_allow_javascript=True)


def remember_login(me: dict | None) -> None:
    """ブラウザのクッキーと localStorage にログイン情報を保存・削除する。

    クッキーはサーバー側（st.context.cookies）で読む。localStorage は予備で、
    クッキーが届かなかったときは ?me= を付けて1回だけ開き直す。
    """
    cookie = f"{LOGIN_COOKIE}=' + v + '; path=/; max-age=31536000; SameSite=Lax' + (location.protocol === 'https:' ? '; Secure' : '')"
    if value := st.session_state.pop("_save_login", None):
        js = f"""const v = {json.dumps(value)};
document.cookie = '{cookie};
try {{ localStorage.setItem('{LOGIN_COOKIE}', v); sessionStorage.removeItem('yp_tried'); }} catch (e) {{}}"""
    elif st.session_state.pop("_clear_login", None):
        js = f"""document.cookie = '{LOGIN_COOKIE}=; path=/; max-age=0';
try {{ localStorage.removeItem('{LOGIN_COOKIE}'); }} catch (e) {{}}"""
    elif me is None:
        js = f"""try {{
  const v = localStorage.getItem('{LOGIN_COOKIE}');
  if (v && !sessionStorage.getItem('yp_tried')) {{
    sessionStorage.setItem('yp_tried', '1');
    // URLの ?me= で渡す（サーバーがすぐにURLから消す）。クッキーが届かない環境でも復元できる
    const u = new URL(location.href);
    u.searchParams.set('me', v);
    location.replace(u.toString());
  }} else if (v) {{
    localStorage.removeItem('{LOGIN_COOKIE}');  // 無効になったログイン情報
  }}
}} catch (e) {{}}"""
    else:
        return
    with st.container(key="login_js"):  # 画面には何も出さない（CSSで非表示）
        st.html(f"<script>{js}</script>", unsafe_allow_javascript=True)


def render_hero(data: dict, me: dict | None) -> None:
    with st.container(key="hero"):
        md(f"""<div class="pk-glow"></div><img class="pk-logo" src="{logo_data_uri()}" alt="YAME PICK">
<div class="pk-hero-text">
  <div class="pk-kicker">PICKLEBALL COMMUNITY</div>
  <div class="pk-title">YAME <span class="y">PICK</span><br>参加確認</div>
</div>{hero_theme_html(data)}""")
        if not me:
            return
        with st.container(key="hero_actions", horizontal=True, gap="small"):
            with st.popover(f"🟠 {me['name']} 変更"):
                st.write(f"**{me['name']}** さんでログイン中")
                with st.form("self_profile", border=False):
                    md("**✏️ 登録内容を直す**")
                    new_ref = st.text_input("紹介してくれた人（いれば）", value=me.get("referrer", ""), max_chars=20,
                                            key="self_ref", placeholder="例：のり")
                    new_name = st.text_input("自分のお名前（表示名）", value=me["name"], max_chars=20, key="self_name")
                    st.caption("好きな数字はそのままです。別のスマホでは、新しいお名前と同じ数字でログインできます。")
                    if st.form_submit_button("保存する", type="primary", width="stretch"):
                        err = update_profile(me["id"], new_name, new_ref)
                        if err:
                            st.session_state["flash_warn"] = err
                        else:
                            st.session_state["flash"] = "登録内容を直しました！"
                        st.rerun()
                st.caption("別の人に切り替えるときはログアウトしてください。")
                if st.button("ログアウト", key="logout"):
                    sign_out()
                    st.rerun()
            fam = family_of(data, me["id"])
            with st.popover("👨‍👩‍👧 家族・知り合いを追加"):
                st.caption("ご家族や、スマホを持っていない知り合いの方の分も、このスマホから出欠を登録できます。")
                for f in fam:
                    c1, c2 = st.columns([3, 1])
                    c1.write(f"👤 {f['name']}（{rel_of(f)}）")
                    if c2.button("削除", key=f"famdel_{f['id']}"):
                        _delete("attendance", {f["id"]}, col="member_id")
                        _delete("members", {f["id"]})
                        st.rerun()
                rel = st.radio("どなたですか？", ["家族", "知り合い"], horizontal=True, key="fam_rel")
                name = st.text_input("お名前", key="fam_name", max_chars=20,
                                     placeholder="例: のり娘" if rel == "家族" else "例: やまだ")
                fg = st.radio("男性・女性", ["男性", "女性"], index=None, horizontal=True, key="fam_gender")
                if st.button("追加する", key="fam_add", type="primary"):
                    if not name.strip():
                        st.warning("お名前を入力してください。")
                    elif not fg:
                        st.warning("男性・女性を選んでください。")
                    elif add_member(name, family_of=me["id"], source="家族" if rel == "家族" else "友人・知人の紹介",
                                    referrer=me["name"], gender=GENDER_CODE[fg]) is None:
                        st.warning("その名前はすでに使われています。")
                    else:
                        st.session_state["flash"] = f"{name.strip()} さんを{rel}として追加しました！"
                        st.rerun()
            # 登録メンバーの人数（家族として追加した人も含む）
            md(f'<div class="pk-count-chip">👥 YAME PICK登録メンバー <b>{len(data["members"])}</b>人</div>')


def render_login() -> None:
    with st.container(key="login"):
        md('<div class="pk-login-title">👋 お名前と好きな数字を登録</div>')
        if who := st.session_state.get("need_pin"):
            st.info(f"{who} さん、好きな数字の登録をお願いします 🙏 下にお名前と好きな数字を入れて「はじめる」を押してください。")
        st.caption("一度登録すると、このスマホ（ブラウザ）では次回から自動でログインします。"
                   "別のスマホでは、同じお名前と数字を入れてください。")
        name = st.text_input("お名前（表示名）", value=st.session_state.get("need_pin", ""), max_chars=20, placeholder="例: のり")
        pin = st.text_input("好きな数字（4〜8桁）", max_chars=8, type="password", placeholder="例: 0123",
                            help="同じ名前の人と見分けるための数字です。忘れたときは管理者がリセットできます。")
        gsel = st.radio("男性・女性（はじめての方は必ず選んでください）", ["男性", "女性"], index=None, horizontal=True,
                        key="login_gender", help="試合の組み合わせ（ミックスなど）に使います。ほかの方には表示されません。")
        with st.expander("はじめての方はこちらも教えてください"):
            source = st.selectbox("YAME PICKを知ったきっかけ", ["（選択しない）"] + SOURCES, index=0, key="login_source")
            if source == "友人・知人の紹介":
                referrer = st.text_input("紹介してくれた人", max_chars=20)
            elif source == "家族":
                referrer = st.text_input("誰のご家族ですか？（お名前）", max_chars=20, key="login_family_of",
                                         placeholder="例：のり")
            else:
                referrer = ""
            # 「その他」は空欄から自分で書いてもらう
            other = (st.text_input("きっかけを教えてください", value="", max_chars=40, key="login_source_other",
                                   placeholder="例：体育館で見かけた")
                     if source == "その他" else "")
        if st.button("はじめる 🏓", type="primary", width="stretch"):
            pin = pin.strip()
            if not name.strip():
                st.warning("お名前を入力してください。")
            elif not (pin.isdigit() and 4 <= len(pin) <= 8):
                st.warning("好きな数字を4〜8桁で入力してください。")
            else:
                src = "" if source.startswith("（") else source
                if source == "その他" and other.strip():
                    src = f"その他：{other.strip()}"
                res, m = login_or_register(name, pin, src, referrer, GENDER_CODE.get(gsel or "", ""))
                if res == "needgender":
                    st.warning("はじめての方は「男性・女性」を選んでください。")
                elif res in ("ok", "new"):
                    st.session_state.pop("need_pin", None)
                    sign_in(m)
                    st.session_state["flash"] = ("ようこそ！登録しました 🎉" if res == "new"
                                                 else f"おかえりなさい、{m['name']} さん！")
                    st.rerun()
                elif res == "badpin":
                    st.error(f"「{name.strip()}」さんの数字がちがいます。"
                             "同じ名前の別の方は、「田中（八女）」のように少し変えた名前で登録してください。"
                             "数字を忘れたときは管理者に「数字のリセット」をお願いしてください。")
                else:
                    st.error("この名前はご家族・お知り合いとして登録されています。登録した方のスマホから出欠を入れてください。")


def setting(data: dict, key: str) -> str:
    row = find(data["settings"], key)
    return row["value"] if row else (HOWTO_DEFAULT | THEME_DEFAULT | ACCESS_DEFAULT)[key]


def save_setting(data: dict, key: str, value: str) -> None:
    if find(data["settings"], key):
        _update("settings", key, {"value": value})
    else:
        _append("settings", {"id": key, "value": value})


def howto_html(title: str, steps: str, note: str) -> str:
    lines = [ln.strip() for ln in steps.splitlines() if ln.strip()]
    step_html = "".join(f'<div class="pk-step"><span class="n">{i}</span>{esc(ln)}</div>'
                        for i, ln in enumerate(lines, 1))
    note_html = f'<div class="pk-howto-note">{esc(note).replace(chr(10), "<br>")}</div>' if note.strip() else ""
    return f'<div class="pk-howto-title">{esc(title)}</div>{step_html}{note_html}'


def render_howto(data: dict) -> None:
    if st.session_state.get("hide_howto") or st.query_params.get("guide") == "off":
        return
    with st.container(key="howto"):
        if st.button("×", key="howto_close", help="この案内を閉じる"):
            st.session_state["hide_howto"] = True
            st.query_params["guide"] = "off"
            st.rerun()
        md(howto_html(*(setting(data, k) for k in HOWTO_DEFAULT)))


def theme_html(title: str, body: str) -> str:
    # 「楽しむ」のようにカギカッコで囲んだ言葉にはマーカーを引く
    body_html = re.sub(r"「([^」]+)」", r'<span class="pk-mark">「\1」</span>', esc(body)).replace("\n", "<br>")
    return f'<div class="pk-howto-title">{esc(title)}</div><div class="pk-theme-body">{body_html}</div>'


def instagram_link(text: str) -> str:
    return (f'<a class="pk-insta" href="{INSTAGRAM_URL}" target="_blank" rel="noopener">'
            f'<span class="ig">📷</span>{esc(text)}</a>')


def line_link(text: str) -> str:
    return (f'<a class="pk-line" href="{LINE_OPENCHAT_URL}" target="_blank" rel="noopener">'
            f'<span class="ln">LINE</span>{esc(text)}</a>')


NAV_ITEMS = [("schedule", "🏓", "参加する"), ("calendar", "📅", "カレンダー"), ("voice", "😆", "感想"),
             ("news", "📣", "お知らせ"), ("gallery", "📸", "ギャラリー"), ("rules", "📘", "ルール"), ("score", "🔢", "得点"), ("access", "📍", "場所"), ("line", "💬", "オプチャ"),
             ("contact", "📮", "問い合わせ")]


def render_nav(data: dict, me: dict | None = None) -> None:
    """トップのすぐ下に、各コーナーへ飛べるボタンを並べる（押すとその場所までスクロール）。
    お知らせ・ギャラリー・場所は、中身があるときだけ出す。
    ログイン後は「📖 使い方」も出す（押すとすぐ下に使い方が開く。CSS の :target で表示を切り替える）。"""
    shown = {"news": bool(data["news"]), "voice": any(is_done(e) for e in data["events"]),
             "gallery": any(gallery_status(g) == "on" for g in data["gallery"]),
             "access": any(setting(data, k).strip() for k in list(ACCESS_DEFAULT)[:2])}
    links = "".join(f'<a class="pk-nav-i" href="#sec-{k}"><span>{i}</span>{t}</a>'
                    for k, i, t in NAV_ITEMS if shown.get(k, True))
    howto = ""
    if me:
        links += '<a class="pk-nav-i" href="#sec-howto"><span>📖</span>使い方</a>'
        title, steps, note = (setting(data, k) for k in HOWTO_DEFAULT)
        note = re.sub(r"右上の\s*[×✕xX]\s*でこの案内を閉じられます。?", "", note)  # ここでは下の「閉じる」で閉じる
        howto = (f'<div class="pk-howto-pop" id="sec-howto">{howto_html(title, steps, note)}'
                 f'<a class="pk-howto-close" href="#sec-nav">閉じる ✕</a></div>')
    # いちばん上の「YAME PICK 参加確認」も、ボタンといっしょにスクロールしても上に残す
    md(f'<div class="pk-navtitle">YAME <b>PICK</b> 参加確認</div><nav class="pk-nav" id="sec-nav">{links}</nav>')
    if howto:  # 使い方は、上に固定するボタンとは別に出す（固定の中に入らないように）
        md(howto)


def render_line() -> None:
    """LINE オープンチャットへの入口（お問い合わせのすぐ上に、だれにでも表示）。"""
    md(f'''<div class="pk-line-box" id="sec-line">
  <div class="pk-line-title">💬 オープンチャット<br><span class="pk-line-name">「YAME PICK（ピックルボール）」</span></div>
  <div class="pk-line-sub">練習会のお知らせや情報交換はこちら。LINEの友だち追加なしで、ニックネームで参加できます。</div>
  {line_link("オープンチャットに参加する")}
</div>''')


# トップの「参加確認」のすぐ下に出す、持ち物などの案内
HERO_INFO = ["🏓 パドル（ラケット）は無料で貸し出しています",
             "👟 動きやすい服装・運動靴",
             "🧺 タオル・飲み物",
             "🥤 体育館に自動販売機があります"]
# トップの黒いエリアのすぐ下に出す
HERO_INFO_HTML = ('<div class="pk-hinfo"><div class="pk-hinfo-t">🎒 練習の日の持ち物・ご案内</div><ul class="pk-hinfo-l">'
                  + "".join(f"<li>{t}</li>" for t in HERO_INFO) + "</ul></div>")


def hero_theme_html(data: dict) -> str:
    """トップの黒いエリアに入れるテーマ（管理者メニューの「🎯 テーマ」で書き換えられる）。"""
    title, body = (setting(data, k).strip() for k in THEME_DEFAULT)
    # 以前の文に残っている「体験会・練習会の情報は…」「※パドル無料貸出」の行は消す（1回だけ保存し直す）
    old_lines = ("体験会・練習会の情報はここで発信", "※パドル無料貸出")
    if any(x in body for x in old_lines):
        body = "\n".join(l for l in body.split("\n") if not l.strip().startswith(old_lines)).strip()
        save_setting(data, "theme_body", body)
    if not (title or body):
        return ""
    body_html = re.sub(r"「([^」]+)」", r'<span class="pk-hmark">「\1」</span>', esc(body)).replace("\n", "<br>")
    return (f'<div class="pk-htheme"><div class="pk-htheme-t">{esc(title)}</div>'
            f'<div class="pk-htheme-b">{body_html}</div>'
            f'<div class="pk-hinsta-row">{instagram_link("@yamepick をフォロー")}</div></div>')


def render_theme(data: dict) -> None:
    title, body = (setting(data, k) for k in THEME_DEFAULT)
    if not (title.strip() or body.strip()):
        return
    with st.container(key="theme"):
        md(theme_html(title, body) + f'<div class="pk-insta-row">{instagram_link("@yamepick をフォロー")}</div>')


def render_news(data: dict) -> None:
    if not data["news"]:
        return
    md('<div class="pk-h" id="sec-news">NEWS</div>')

    def card(n: dict) -> str:
        icon, cls = NEWS_CATEGORIES.get(n["category"], NEWS_CATEGORIES["その他"])
        d = date.fromisoformat(n["date"]) if n["date"] else None
        return f"""<div class="pk-news">
  <span class="pk-badge {cls}">{icon} {esc(n['category'] or 'その他')}</span>
  <div class="pk-news-title">{esc(n['title'])}</div>
  <div class="pk-news-body">{esc(n['body'])}</div>
  <div class="pk-news-date">{f"{d.month}/{d.day}" if d else ""}</div>
</div>"""

    for n in data["news"][:3]:
        md(card(n))
    if len(data["news"]) > 3:
        with st.expander(f"過去のお知らせ（{len(data['news']) - 3}件）"):
            for n in data["news"][3:]:
                md(card(n))


def compress_photo(raw: bytes) -> bytes:
    """スマホの写真を、向きを直して長い辺1280pxの JPEG に縮める。"""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    im = im.convert("RGB")
    im.thumbnail((1280, 1280))
    for quality in (80, 70, 60, 50):  # 20マスに収まるまで画質を下げる
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
        if len(base64.b64encode(buf.getvalue())) <= PHOTO_CHUNK * 20:
            return buf.getvalue()
    raise ValueError("写真が大きすぎます")


def save_photo(jpeg: bytes) -> str:
    pid = new_id()
    b64 = base64.b64encode(jpeg).decode()
    chunks = [b64[i:i + PHOTO_CHUNK] for i in range(0, len(b64), PHOTO_CHUNK)]
    _call(_ws("photos").append_row, [pid] + chunks, value_input_option="RAW")
    return pid


@st.cache_data(ttl=3600, max_entries=60, show_spinner=False)
def photo_bytes(pid: str) -> bytes | None:
    """写真を1枚だけ読む（写真は書き換えないので長めに覚えておく）。"""
    ws = _ws("photos")
    ids = _call(ws.col_values, 1)
    if pid not in ids:
        return None
    row = _call(ws.row_values, ids.index(pid) + 1)
    return base64.b64decode("".join(row[1:]))


def media_of(url: str) -> tuple[str, str] | None:
    """貼られたリンクから (種類, 表示用URL) を作る。対応していないリンクは None。"""
    url = (url or "").strip()
    if m := re.fullmatch(r"photo:([0-9a-f]+)", url):  # アプリからアップロードした写真
        return "photo", m[1]
    if m := re.search(r"instagram\.com/(?:[\w.]+/)?(p|reels?|tv)/([\w-]+)", url):
        kind = "p" if m[1] == "p" else "reel"
        return f"instagram_{kind}", f"https://www.instagram.com/{kind}/{m[2]}/embed/"
    if m := re.search(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([\w-]{6,})", url):
        return "youtube", f"https://www.youtube.com/watch?v={m[1]}"
    if m := re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?id=)([\w-]+)", url):
        return "image", f"https://drive.google.com/thumbnail?id={m[1]}&sz=w1200"
    if re.match(r"https://\S+\.(?:jpe?g|png|webp|gif)(?:\?\S*)?$", url, re.I):
        return "image", url
    return None


def render_media(url: str) -> None:
    media = media_of(url)
    if media is None:
        st.caption("（表示できないリンクです）")
        return
    kind, src = media
    if kind.startswith("instagram"):
        # Instagram の埋め込みは高さを自動で合わせられないので、投稿とリールで目安の高さにする
        st.iframe(src, height=720 if kind == "instagram_reel" else 600)
    elif kind == "youtube":
        st.video(src)
    elif kind == "photo":
        if data := photo_bytes(src):
            st.image(data, width="stretch")
        else:
            st.caption("（写真が見つかりません）")
    else:
        st.image(src, width="stretch")


def short_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.month}/{d.day}"


def gallery_status(g: dict) -> str:
    """'on'（掲載中）/ 'before'（開始前）/ 'after'（終了）"""
    t = today()
    if g.get("start") and t < g["start"]:
        return "before"
    if g.get("end") and t > g["end"]:
        return "after"
    return "on"


def map_query(address: str) -> str:
    # 地図で探しやすいよう、県名がなければ「福岡県」を付ける
    return address if re.search(r"[都道府県]", address) else f"福岡県{address}"


def render_access(data: dict) -> None:
    name, address, note = (setting(data, k).strip() for k in ACCESS_DEFAULT)
    if not (name or address):
        return
    md('<div class="pk-h" id="sec-access">ACCESS</div>')
    q = quote(map_query(address or name))
    with st.container(key="access"):
        note_html = f'<div class="pk-acc-note">{esc(note).replace(chr(10), "<br>")}</div>' if note else ""
        md(f"""<div class="pk-acc-name">📍 {esc(name)}</div>
<div class="pk-acc-addr">{esc(address)}</div>{note_html}""")
        if address:
            st.iframe(f"https://maps.google.com/maps?q={q}&z=16&output=embed", height=240)
        md(f'<div class="pk-insta-row"><a class="pk-map-btn" href="https://www.google.com/maps/search/?api=1&query={q}" '
           f'target="_blank" rel="noopener">🗺 Googleマップで開く</a></div>')


CONTACT_MAX = 1000  # お問い合わせの最大文字数


def my_inquiries(data: dict, me: dict) -> list[dict]:
    return sorted((q for q in data["inquiries"] if q["member_id"] == me["id"]), key=lambda q: q["created_at"], reverse=True)


def inquiry_html(q: dict) -> str:
    try:
        when = f"{datetime.fromisoformat(q['created_at']):%m/%d %H:%M}"
    except ValueError:
        when = ""
    reply = (f"<div class='pk-reply'>💬 <b>主催者より</b> <span style='color:#888'>{esc(q.get('replied_at', ''))}</span><br>"
             f"{esc(q['reply']).replace(chr(10), '<br>')}</div>" if q.get("reply")
             else "<div class='pk-reply wait'>⏳ お返事をお待ちください</div>")
    return (f"<div class='pk-q'><span style='color:#888'>{when} あなた</span><br>"
            f"{esc(q['body']).replace(chr(10), '<br>')}</div>{reply}")


def render_inquiry_alert(data: dict, me: dict | None) -> None:
    """未対応のお問い合わせがあるとき、管理者にだけトップに知らせる（対応済みにすると消える）。"""
    is_admin = bool(me and me["id"] in admin_member_ids(data)) or st.session_state.get("is_admin")
    if not is_admin:
        return
    todo = sorted((q for q in data["inquiries"] if not q["done"]), key=lambda q: q["created_at"], reverse=True)
    if not todo:
        return
    with st.container(key="inq_alert"):
        md(f'<div class="pk-howto-title">📮 未対応のお問い合わせが {len(todo)} 件あります</div>')
        st.caption("管理者にだけ表示しています。返信するか「対応済み」にすると消えます。"
                   "返信は、下の管理者メニュー「📮 問い合わせ」からできます。")
        for q in todo:
            try:
                when = f"{datetime.fromisoformat(q['created_at']):%m/%d %H:%M}"
            except ValueError:
                when = ""
            body = q["body"] if len(q["body"]) <= 80 else q["body"][:80] + "…"
            md(f"<div class='pk-q'><b>{esc(q['name'])}</b> <span style='color:#888'>{when}</span><br>"
               f"{esc(body).replace(chr(10), '<br>')}</div>")
            if st.button("✅ 対応済みにする", key=f"inq_alert_done_{q['id']}", width="stretch"):
                _update("inquiries", q["id"], {"done": "1"})
                st.rerun()


def render_replies(data: dict, me: dict | None) -> None:
    """主催者からの返信が届いていたら、アプリを開いたときにいちばん上に出す（本人は開くだけでOK）。"""
    if not me:
        return
    new = [q for q in my_inquiries(data, me) if q.get("reply") and not q.get("seen")]
    if not new:
        return
    with st.container(key="replies"):
        md(f'<div class="pk-howto-title">📬 主催者から返信が届いています（{len(new)}件）</div>')
        for q in new:
            md(inquiry_html(q))
        if st.button("読みました 👍", key="replies_seen", width="stretch"):
            for q in new:
                _update("inquiries", q["id"], {"seen": "1"})
            st.rerun()


def render_contact(data: dict, me: dict | None) -> None:
    """主催者へのお問い合わせ欄（LINE オープンチャットのすぐ下）。
    タイトルと入力欄はいつも見せて、説明やこれまでのやりとりは「詳しく」で開く。
    書いて送るだけ。主催者のメールアドレスなどは相手に表示されない。"""
    with st.container(key="contact"):
        md('<div class="pk-contact-title" id="sec-contact">📮 主催者へのお問い合わせ</div>'
           '<div class="pk-contact-sub">質問・ご意見など、ここに書いて送るだけで主催者に届きます。</div>')
        if done := st.session_state.pop("contact_done", None):
            st.success(done)
        with st.form("contact_form", clear_on_submit=True, border=False):
            name = me["name"] if me else st.text_input(
                "お名前（ニックネーム・空欄でもOK）", max_chars=20, label_visibility="collapsed",
                placeholder="お名前（ニックネーム・空欄でもOK）")
            body = st.text_area("お問い合わせ内容", max_chars=CONTACT_MAX, height=68, label_visibility="collapsed",
                                placeholder="質問・ご意見など、なんでも気軽にどうぞ")
            sent = st.form_submit_button("📨 送る", type="primary", width="stretch")
        if sent:
            text = body.strip()
            last = st.session_state.get("contact_last", 0.0)
            if not text:
                st.warning("お問い合わせ内容を入力してください。")
            elif time.time() - last < 30:
                st.warning("少し時間をおいてから、もう一度送ってください。")
            else:
                who = (name or "").strip() or "（名前なし）"
                stamp = now()
                _append("inquiries", {"id": new_id(), "created_at": stamp.isoformat(timespec="seconds"),
                                      "member_id": me["id"] if me else "", "name": who, "body": text, "done": ""})
                threading.Thread(target=_send_mail, daemon=True, args=(
                    f"【やめピック】お問い合わせ：{who} さん",
                    f"アプリのお問い合わせ欄から届きました。\n\nお名前：{who}"
                    f"{'（アプリ登録メンバー）' if me else '（ログインしていない方）'}\n"
                    f"日時：{stamp:%Y/%m/%d %H:%M}\n\n{text}\n")).start()
                st.session_state["contact_last"] = time.time()
                st.session_state["contact_done"] = "送りました！ありがとうございます 🙏"
                st.rerun()
        mine = my_inquiries(data, me) if me else []
        with st.expander("詳しく" + (f"（これまでのやりとり {len(mine)} 件）" if mine else ""), key="contact_more"):
            st.caption("質問・ご意見・「今日少し遅れます」など、なんでも気軽にどうぞ。"
                       "メールアドレスなどは不要で、書いて送るだけで主催者に届きます。"
                       + (f"{me['name']} さんとして送られ、返事はこのアプリに届きます（次にアプリを開いたとき、いちばん上に出ます）。"
                          if me else "ログインしてから送ると、返事がこのアプリに届きます。"))
            if mine:
                md("**📬 これまでのお問い合わせと返信**")
                for q in mine:
                    md(inquiry_html(q))


def render_gallery(data: dict) -> None:
    items = [g for g in data["gallery"] if gallery_status(g) == "on"]
    if not items:
        return
    md('<div class="pk-h" id="sec-gallery">GALLERY</div>')

    def item(g: dict) -> None:
        d = date.fromisoformat(g["date"]) if g["date"] else None
        with st.container(key=f"gal_{g['id']}"):
            head = f'<span class="pk-gal-date">{d.month}/{d.day}</span>' if d else ""
            if head or g["caption"]:
                md(f'<div class="pk-gal-cap">{head}{esc(g["caption"])}</div>')
            render_media(g["url"])

    for g in items[:3]:
        item(g)
    if len(items) > 3:
        with st.expander(f"過去の写真・動画（{len(items) - 3}件）"):
            for g in items[3:]:
                item(g)


RULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "rules")
RULE_TABS = ["①コート", "②サーブ", "③2バウンド", "④キッチン", "⑤点数", "⑥反則"]


def render_rules() -> None:
    """ピックルボール公式ルールのかんたんガイド（画像6枚をタブで切りかえ）。画像は flyer/rules/build_rules.py で作る。"""
    paths = [os.path.join(RULES_DIR, f"rule_{i}.png") for i in range(1, len(RULE_TABS) + 1)]
    if not all(os.path.exists(x) for x in paths):
        return
    md('<div class="pk-h" id="sec-rules">RULES</div>')
    md('<div class="pk-rules-lead">📘 ピックルボールの公式ルールを、図でかんたんにまとめました。タブを押して切りかえてください。</div>')
    for tab, path in zip(st.tabs(RULE_TABS), paths):
        with tab:
            st.image(path, width="stretch")
    render_score_button()


SCORE_URL = "https://fukuokasinwa-tech.github.io/pickleball-app/score/"


def render_score_button() -> None:
    """試合中に点数とサーブの順番をスマホで数える「得点カウンター」へのボタン（だれでも見られる）。"""
    # 毎回ちがう印（?v=）を付けて、スマホに残っている古い画面ではなく必ず最新のページを開く
    url = f"{SCORE_URL}?v={int(datetime.now().timestamp()) // 60}"
    md(f'<a class="pk-score-btn" id="sec-score" href="{url}" target="_blank" rel="noopener">'
       '📱 試合の点数をスマホで数える'
       '<small>試合中に「今なん点？」「次はだれがサーブ？」が、押すだけでわかる得点表です。ネットがなくても使えます</small></a>')


def pill(data: dict, m: dict, ev: dict, me: dict | None, lv: int = 0) -> str:
    # lv：管理者が見ているときだけ渡す（レベルの印は一般の方には出さない）
    lv_html = f'<span class="lv lv{lv}">{LEVEL_NAMES[lv]}</span>' if lv else ""
    if is_first_time(data, m["id"], ev):
        src = m["source"] + (f"（{m['referrer']}）" if m["referrer"] else "")
        src_html = f'<span class="src">{esc(src)}</span>' if src else ""
        return f'<span class="pk-pill first">{esc(m["name"])}<span class="hatsu">初</span>{lv_html}{src_html}</span>'
    mine = me and (m["id"] == me["id"] or m["family_of"] == me["id"])
    return f'<span class="pk-pill{" me" if mine else ""}">{esc(m["name"])}{lv_html}</span>'


def render_event(data: dict, ev: dict, me: dict | None, past: bool = False, slot: int = 0) -> None:
    """練習会のカード。slot（1, 2, …）を渡すと、同じ日のまとめカードの中の「第○部」として、日付の欄を小さくして出す。"""
    d = date.fromisoformat(ev["date"])
    members = {m["id"]: m for m in data["members"]}
    going = [members[a["member_id"]] for a in event_rows(data, ev["id"], "attending") if a["member_id"] in members]
    n_first = sum(is_first_time(data, m["id"], ev) for m in going)
    cap = ev["capacity"]
    full = bool(cap) and len(going) >= cap

    tag = f'<span class="ev-tag">⚡ {esc(ev["tag"])}</span>' if ev.get("tag") else ""
    if is_gachi_event(ev):
        tag += '<span class="ev-gachi">💪 ガチ枠限定</span>'
    k_icon, k_name, k_desc, k_cls = kind_of(ev)
    # 種類の名前がタイトルに入っているときは、名前は出さずに説明だけ（タイトルと重なるため）
    k_head = "" if k_name and k_name in ev.get("title", "") else f"<b>{k_icon} {k_name}</b>"
    kind_html = (f'<div class="ev-kind {k_cls}">{k_head}<span>{k_desc}</span></div>' if k_name else "")
    # ひとことが種類の説明と同じなら、ひとことは出さない（同じ文が2回出るため）
    same_desc = bool(k_desc) and bool(ev.get("description", "").strip()) and ev.get("description", "").strip() in k_desc
    watchers = [members[a["member_id"]] for a in event_rows(data, ev["id"], "watch") if a["member_id"] in members]
    # 時間と場所は別の行に。定員は下の「○ / ○人 参加」でわかるので出さない（スクロールを短く）
    info = [f'🕘 <span class="ev-time">{esc(ev["time"])}</span>' if ev.get("time") else "",
            f'📍 {esc(ev["place"])}' if ev.get("place") else "",
            f'💰 参加費 {esc(ev["fee"])}' if ev.get("fee") else "",
            f'<div class="ev-desc">💬 {esc(ev["description"])}</div>' if ev.get("description") and not same_desc else ""]

    my = status_of(data, ev["id"], me["id"]) if me else None
    off = cancel_of(ev)  # お休みなら理由（None なら開催）
    if past:
        chip = '<span class="ev-chip no">終了</span>'
    elif off is not None:
        chip = '<span class="ev-chip off">🚫 お休み</span>'
    elif me and my == "attending":
        chip = '<span class="ev-chip yes">✓ 参加予定</span>'
    elif me and my == "absent":
        chip = '<span class="ev-chip no">不参加</span>'
    elif me and my == "watch":
        chip = '<span class="ev-chip yes">👀 見学予定（無料）</span>'
    elif full:
        chip = '<span class="ev-chip full">満員</span>'
    elif me:
        chip = '<span class="ev-chip ask">👇 出欠を教えてね</span>'
    else:
        chip = ""
    first_txt = f'<span class="ev-first">🔰 初参加 {n_first}人</span>' if n_first else ""

    admin = is_admin_view(data, me)
    lvs = member_levels(data) if admin else {}
    lv_of = lambda m: skill_of(data, m, lvs)  # まだ決めていない人：はじめての人は初級、それ以外は中級
    lv_tap = admin and not past and bool(going)  # 管理者：名前をタップしてレベルを変える
    roster = "".join(pill(data, m, ev, me) for m in going)  # 管理者も一般の方と同じ見え方
    def wpill(m: dict) -> str:  # 見学の方は、参加者と同じ大きさのボタン風で、色と「見学」の印で分ける
        mine = me and (m["id"] == me["id"] or m["family_of"] == me["id"])
        return f'<span class="pk-pill watch{" me" if mine else ""}"><span class="mi">👀 見学</span>{esc(m["name"])}</span>'
    watch_html = ""
    # 見学の方も、参加者のすぐ後ろに同じ流れで並べる（行を分けない。色と「👀 見学」の印で分ける）
    pills = roster + "".join(wpill(m) for m in watchers)
    roster_html = (f'<div class="pk-roster">{pills}</div>' if pills
                   else '<div class="ev-empty">まだ参加者はいません。一番乗りをどうぞ！🏓</div>')
    if watchers:
        first_txt += f'<span class="ev-first ev-wcnt">👀 見学 {len(watchers)}人</span>'
    notes = ""  # 「赤いお名前＝初参加」の説明書きは出さない（名前の色と「初」で分かるため）

    cancel_html = ""
    if off is not None and not past:
        cancel_html = ('<div class="ev-cancel"><b>🚫 今回はお休みです</b>'
                       + (f'<span>{esc(off)}</span>' if off else "")
                       + '<small>急なお知らせでごめんなさい🙇 次回の練習会でお待ちしています🏓</small></div>')
    with st.container(key=f"evcard_{ev['id']}" + ("_gachi" if is_gachi_event(ev) else "")
                      + ("_yasumi" if off is not None and not past else "")):
        md(f"""<div class="ev-top"{"" if past else f' id="ev-{esc(ev["id"])}"'}>
  {f'<div class="ev-date ev-slot"><div class="m">第</div><div class="d">{slot}</div><div class="w">部</div></div>' if slot else
     f'<div class="ev-date"><div class="m">{d.month}月</div><div class="d">{d.day}</div><div class="w">{WEEKDAYS[d.weekday()]}</div></div>'}
  <div class="ev-info"><div class="ev-title">{esc(ev['title'])}{tag}</div>{"".join(f"<div>{x}</div>" for x in info if x)}</div>
</div>{kind_html}{cancel_html}
<div class="ev-body">
  <div class="ev-count"><span><span class="n">{len(going)}</span><span class="of"> / {cap}人 参加</span></span>{chip}{first_txt}</div>
  {roster_html}
  {notes}{watch_html}
</div>""")
        if not past and off is not None:  # お休み：参加ボタンは出さない。管理者だけ「開催に戻す」
            if admin:
                render_cancel_admin(ev, off)
        elif not past:
            # 自分はいつもの大きなボタン。家族・知り合いは、たたんだ枠の中に1人1行で小さく並べる（スクロールを短く）
            g_ids = gachi_ids(data) if is_gachi_event(ev) else None
            if g_ids is None or me is None or me["id"] in g_ids or is_admin_view(data, me):
                render_buttons(data, ev, me, show_name=False, full=full)
            else:  # 家族だけがガチ枠のとき：本人の参加ボタンは出さない
                md('<div class="ev-gachi-note">💪 この練習会は、ガチ枠の方だけが参加できます。</div>')
            if lv_tap:  # 管理者だけ：「見学は無料」の案内の下に、目立つ黄色のボタン
                with st.container(key=f"taisenbtn_{ev['id']}"):  # 目立つ黄色のボタン
                    st.link_button("⚡ この参加者で対戦表をつくる",
                                   taisen_import_url(f"{d.month}/{d.day} {ev['title']}", [(m["name"], lv_of(m), m.get("gender", "")) for m in going], ev["id"]),
                                   width="stretch")
            if me and (fam := [f for f in family_of(data, me["id"]) if g_ids is None or f["id"] in g_ids]):
                render_family_compact(data, ev, fam, full)
            if admin:
                render_cancel_admin(ev, None)
        md('<div class="ev-spacer"></div>')


CANCEL_REASONS = ["主催者の急用のため", "体調不良のため", "体育館が使えなくなったため", "天候不良のため"]


def render_cancel_admin(ev: dict, off: str | None) -> None:
    """管理者だけ：練習会を「お休み」にする・開催に戻す。参加を押した人の名前はそのまま残る（連絡するときに使える）。"""
    if off is not None:
        if st.button("↩️ 開催に戻す（お休みを取り消す）", key=f"uncancel_{ev['id']}", width="stretch"):
            _update("events", ev["id"], {"cancel": ""})
            st.session_state["flash"] = "開催に戻しました。参加ボタンがまた押せるようになりました。"
            st.rerun()
        return
    with st.expander("🚫 この練習会をお休みにする（管理者だけ）", key=f"cancelx_{ev['id']}"):
        st.caption("お休みにすると、カードに「今回はお休みです」と出て、参加ボタンが押せなくなります。"
                   "カレンダーにも「お休み」と出ます。参加を押した人の名前は残るので、連絡のときに使えます。"
                   "アプリは開いた人にしか見えないので、グループLINEでもお知らせしてください。")
        reason = st.selectbox("理由（選ぶ・入力もOK・空欄でもOK）", CANCEL_REASONS, index=None,
                              accept_new_options=True, key=f"cancel_reason_{ev['id']}",
                              placeholder="例：主催者の急用のため")
        if st.button("🚫 お休みにする", key=f"cancel_{ev['id']}", type="primary", width="stretch"):
            _update("events", ev["id"], {"cancel": (reason or "").strip() or "-"})
            st.session_state["flash"] = "お休みにしました。グループLINEでもお知らせしてください。"
            st.rerun()


def render_family_compact(data: dict, ev: dict, fam: list[dict], full: bool) -> None:
    """家族・知り合いの出欠：1人1行（名前＋「参加」「見学」の小さなボタン）。ふだんはたたんで、人数だけ見せる。"""
    stat = {f["id"]: status_of(data, ev["id"], f["id"]) for f in fam}
    n_go = sum(v == "attending" for v in stat.values())
    n_w = sum(v == "watch" for v in stat.values())
    summary = f"参加 {n_go}人" + (f"・見学 {n_w}人" if n_w else "")
    with st.expander(f"👨‍👩‍👧 家族・知り合いの出欠（{len(fam)}人中 {summary}）", key=f"famx_{ev['id']}"):
        for f in fam:
            s = stat[f["id"]]
            row = st.container(horizontal=True, gap="small", wrap=False, vertical_alignment="center",
                               key=f"famrow_{ev['id']}_{f['id']}")
            row.markdown(f"<div class='fam-name'>{esc(f['name'])}</div>", unsafe_allow_html=True)
            go = row.button("✅ 参加" if s == "attending" else "参加", key=f"fgo_{ev['id']}_{f['id']}",
                            type="primary" if s == "attending" else "secondary",
                            disabled=full and s != "attending")
            watch = False if (is_gachi_event(ev) and s != "watch") else row.button(  # ガチ練は見学なし
                "👀 見学" if s == "watch" else "見学", key=f"fwatch_{ev['id']}_{f['id']}",
                type="primary" if s == "watch" else "secondary")
            if go:
                res = set_status(ev["id"], f["id"], "absent" if s == "attending" else "attending")
                st.session_state["flash_warn" if res == "full" else "flash"] = (
                    "タッチの差で満員になりました…🙏" if res == "full" else
                    f"{f['name']} さんを{'不参加にしました' if s == 'attending' else 'の参加を登録しました！🏓'}")
                st.rerun()
            if watch:
                set_status(ev["id"], f["id"], None if s == "watch" else "watch")
                st.session_state["flash"] = f"{f['name']} さんの見学を{'取り消しました' if s == 'watch' else '登録しました！👀'}"
                st.rerun()


def render_buttons(data: dict, ev: dict, person: dict | None, show_name: bool, full: bool) -> None:
    pid = person["id"] if person else "guest"
    s = status_of(data, ev["id"], pid) if person else None
    if show_name:
        md(f'<div class="ev-who">👤 {esc(person["name"])}</div>')
    # 「参加する」と「見学する」。押すたびに切り替わる（もう一度押すと取り消し）
    with st.container(key=f"evbtn_{ev['id']}_{pid}", horizontal=True, gap="small", wrap=False):
        if s == "attending":
            go = st.button("✅ 参加予定", key=f"go_on_{ev['id']}_{pid}", width="content")
        else:
            go = st.button("満員です" if full else "🏓 参加する", key=f"go_{ev['id']}_{pid}",
                           type="primary", width="content", disabled=full)
        # ガチ練（ガチ枠だけの練習会）は見学なし。すでに見学で登録してある人だけ、取り消せるようにボタンを残す
        no_watch = is_gachi_event(ev) and s != "watch"
        watch = False if no_watch else st.button(
            "👀 見学予定" if s == "watch" else "👀 見学（無料）", key=f"watch_{ev['id']}_{pid}",
            width="content", help="試合や練習を見に行くだけ。見学は無料です（定員にも入りません）")
    if s == "attending":
        md('<div class="ev-hint">もう一度押すと不参加になります</div>')
    elif s == "watch":
        md('<div class="ev-hint">見学で登録中です。もう一度押すと取り消せます</div>')
    t = esc(ev.get("time") or "")
    when = f"{t}の間" if t else "練習の時間内"
    # 見学の案内：吹き出し風のかわいいカード（ガチ練は見学なしなので出さない）
    if not is_gachi_event(ev):
        md(f'''<div style="padding-bottom:12px"><div class="ev-watch-note">
  <div class="wn-badge">👀 見学は<b>無料</b></div>
  <div class="wn-one">🕒 <b>{when}</b>なら<b>出入り自由</b>！</div>
</div></div>''')
    if not (go or watch):
        return
    if person is None:
        st.session_state["flash_warn"] = "まずは上の「お名前と好きな数字を登録」からログインしてください 🙏"
        st.rerun()
    if watch:
        set_status(ev["id"], pid, None if s == "watch" else "watch")
        st.session_state["flash"] = (f"{person['name']} さんの見学を取り消しました。" if s == "watch"
                                     else f"{person['name']} さんの見学（無料）を登録しました！👀")
        st.rerun()
    res = set_status(ev["id"], pid, "absent" if s == "attending" else "attending")
    if res == "full":
        st.session_state["flash_warn"] = "タッチの差で満員になりました…🙏"
    elif s == "attending":
        st.session_state["flash"] = f"{person['name']} さんを不参加にしました。"
    else:
        st.session_state["flash"] = f"{person['name']} さんの参加を登録しました！🏓"
    st.rerun()


# 練習会の種類（案1〜3）。(アイコン, 名前, ひとこと説明, 色のクラス)
EVENT_KINDS = {
    "": ("", "", "", ""),
    "enjoy": ("🌱", "ゆるピックDAY", "初めての方・ひとり参加・親子参加・運動不足の方、わいわい楽しみたい方にぴったりの練習会です😊🏓", "enjoy"),
    "gachi": ("💪", "ステップアップDAY", "もっと上手くなりたい方・試合をしたい方にぴったりの練習会です💪🔥 未経験の方の参加も👌", "gachi"),
    "split_time": ("⏱", "エンジョイ＋試合練習", "前半はみんなでエンジョイ、後半は希望者で試合練習", "mix"),
    "split_court": ("🎾", "コート分け", "初心者コートと試合コートに分かれて練習", "mix"),
    "joint_practice": ("🤝", "合同練習", "ほかのクラブ・チームといっしょに練習", "joint"),
    "joint_match": ("🏆", "合同試合", "ほかのクラブ・チームと試合", "joint"),
    "joint_both": ("🤝", "合同練習・合同試合", "ほかのクラブ・チームと、練習と試合の両方", "joint"),
}


def kind_of(ev: dict) -> tuple[str, str, str, str]:
    k = EVENT_KINDS.get(ev.get("kind") or "", EVENT_KINDS[""])
    if is_gachi_event(ev):  # ガチ練は見学なしなので、説明から「見学…OK」を消す
        k = (k[0], k[1], re.sub(r"[。、]?\s*見学[^。]*$", "", k[2]), k[3])
    return k


def is_done(ev: dict) -> bool:
    """練習会が終わったか。前の日以前は終了。今日の分は、終わりの時刻（例「18:00〜20:00」の20:00）を過ぎたら終了。"""
    t = today()
    if ev["date"] != t:
        return ev["date"] < t
    m = re.search(r"\d{1,2}:\d{2}\D+(\d{1,2}):(\d{2})", ev.get("time") or "")
    if not m:
        return False
    return now().strftime("%H:%M") >= f"{int(m[1]):02d}:{m[2]}"


def cancel_of(ev: dict) -> str | None:
    """お休みにした練習会なら理由（理由なしは ""）、開催なら None。"""
    c = (ev.get("cancel") or "").strip()
    return None if not c else ("" if c == "-" else c)


def cal_label(e: dict) -> str:
    """カレンダーのマスに出す短い名前。"""
    if cancel_of(e) is not None:
        return "お休み"
    if is_gachi_event(e):
        return "ガチ練"
    k = e.get("kind") or ""
    if k == "enjoy":
        return "ゆる"
    if k == "gachi":
        return "ステップ"
    if k.startswith("joint"):
        return "合同"
    if k == "split_time":
        return "前後半"
    if k == "split_court":
        return "コート分"
    t = re.sub(r"^(ピックルボール|YAME ?PICK)[・ ]*", "", e.get("title", ""), flags=re.I)
    return "練習会" if "練習" in t or "体験" in t or not t else t[:4]


def start_time(text: str) -> str:
    """「09:00〜11:00」→「9:00」。読み取れなければ空。"""
    m = re.match(r"\s*(\d{1,2}):(\d{2})", text or "")
    return f"{int(m[1])}:{m[2]}" if m else ""


def default_calendar_month(data: dict) -> str:
    """最初に表示する月（YYYY-MM）。今月の練習会が全部終わったら（最後の日は終わりの時刻を過ぎたら）次の月にする。

    今月に練習会がまだ1件も登録されていないときは、今月のまま（これから登録されるかもしれないため）。
    """
    this_month = today()[:7]
    month_events = [e for e in data["events"] if e["date"][:7] == this_month]
    # 今月の最後の練習会が終わったら（当日も終わりの時刻を過ぎたら）次の月を出す
    if not month_events or not all(is_done(e) for e in month_events):
        return this_month
    y, m = map(int, this_month.split("-"))
    return f"{y + (m == 12)}-{m % 12 + 1:02d}"


def render_calendar(data: dict, me: dict | None = None) -> None:
    """練習会を月ごとのカレンダーと一覧で見せる。"""
    md('<div class="pk-h" id="sec-calendar">CALENDAR</div>')
    ym = st.session_state.get("cal_ym") or default_calendar_month(data)
    y, m = map(int, ym.split("-"))
    with st.container(key="cal_nav", horizontal=True, vertical_alignment="center"):
        if st.button("◀ 前の月", key="cal_prev"):
            st.session_state["cal_ym"] = f"{y - (m == 1)}-{(m - 2) % 12 + 1:02d}"
            st.rerun()
        md(f'<div class="cal-title">{y}年 {m}月</div>')
        if st.button("次の月 ▶", key="cal_next"):
            st.session_state["cal_ym"] = f"{y + (m == 12)}-{m % 12 + 1:02d}"
            st.rerun()

    month_events = [e for e in data["events"] if e["date"].startswith(f"{y}-{m:02d}")]
    by_day: dict[str, list[dict]] = {}
    for e in month_events:
        by_day.setdefault(e["date"], []).append(e)
    t = today()
    head = "".join(f'<div class="cal-wd {c}">{w}</div>'
                   for w, c in zip("日月火水木金土", ["sun", "", "", "", "", "", "sat"]))
    cells = []
    for week in calendar.Calendar(firstweekday=6).monthdatescalendar(y, m):  # 日曜はじまり
        for d in week:
            iso = d.isoformat()
            cls = ["cal-day"]
            if d.month != m:
                cls.append("out")
            if iso == t:
                cls.append("today")
            if by_day.get(iso):
                cls.append("has")
            wd = {6: "sun", 5: "sat"}.get(d.weekday(), "")
            day_evs = sorted(by_day.get(iso, []), key=lambda e: split_time(e.get("time", ""))[0])
            # マスがせまいので、長いタイトルは出さず「時間」と「短い名前（ゆる・ステップ・合同など）」の2行で見せる
            evs = "".join(
                (f'<a class="pk-jump" href="#ev-{esc(e["id"])}">' if not is_done(e) else "") +  # 押すとその練習会の参加のところへ
                f'<div class="cal-ev{" past" if iso < t else ""}{" off" if cancel_of(e) is not None else ""} k-{kind_of(e)[3] or "none"}{" gachi" if is_gachi_event(e) else ""}">'
                f'<span class="cal-t">{esc(start_time(e["time"]).lstrip("0"))}</span><span class="cal-n{" long" if len(cal_label(e)) > 3 else ""}">{esc(cal_label(e))}</span></div>'
                + ("</a>" if not is_done(e) else "")
                for e in day_evs)
            cells.append(f'<div class="{" ".join(cls)}"><div class="cal-num {wd}">{d.day}</div>{evs}</div>')
    md(f'<div class="cal-grid">{head}{"".join(cells)}</div>')
    # 色の見かた
    md('<div class="cal-legend"><span class="k-enjoy">ゆる＝ゆるピックDAY</span><span class="k-gachi">ステップ＝ステップアップDAY</span>'
       '<span class="k-joint">合同＝合同練習・試合</span><span class="k-none">練習会</span></div>')

    # カレンダーの下の練習会の一覧は出さない（くわしい内容は下の「SCHEDULE」のカードで見られる）


def render_events(data: dict, me: dict | None) -> None:
    upcoming = [e for e in data["events"] if not is_done(e)]
    past = [e for e in data["events"] if is_done(e)]
    md('<div class="pk-h" id="sec-schedule">SCHEDULE</div>')
    if not upcoming:
        md('<div class="ev-empty">次の練習会はまだ決まっていません。お楽しみに！</div>')
    by_day: dict[str, list[dict]] = {}
    for ev in upcoming:
        by_day.setdefault(ev["date"], []).append(ev)
    for day, evs in by_day.items():
        if len(evs) == 1:
            render_event(data, evs[0], me)
            continue
        # 同じ日に2つ以上：1枚にまとめて、日付は上に1回だけ。時間の早い順に「第1部・第2部…」
        evs = sorted(evs, key=lambda e: split_time(e.get("time", ""))[0])
        d = date.fromisoformat(day)
        with st.container(key=f"daygrp_{day}"):
            md(f'''<div class="dg-head"><div class="dg-date">{d.month}/{d.day}<span>（{WEEKDAYS[d.weekday()][0]}）</span></div>
<div class="dg-note"><b>この日は第1部・第2部の{len(evs)}部制</b>です。<br>どちらか好きな方だけでも、続けて両方参加もOK！</div></div>''')
            for i, ev in enumerate(evs, 1):
                render_event(data, ev, me, slot=i)
    # 終了した練習会は管理者だけに見せる（👑 管理者としてログイン中、または管理者メニューにログイン中）
    is_admin = (me is not None and me["id"] in admin_member_ids(data)) or st.session_state.get("is_admin")
    if past and is_admin:
        with st.expander(f"🔒 終了した練習会（{len(past)}件・管理者のみ表示）", key="past_events"):
            for ev in reversed(past[-10:]):
                render_event(data, ev, me, past=True)


# ---------------------------------------------------------------------------
# 練習会の感想（スタンプ＋ひとこと）
# ---------------------------------------------------------------------------

FEEDBACK_STAMPS = [("fun", "😆", "楽しい"), ("sweat", "💪", "いい汗"), ("up", "🏓", "上達"), ("again", "🙋", "また参加したい")]
FEEDBACK_MAX = 100      # ひとことの最大文字数
FEEDBACK_RECENT = 2     # 感想カードを出す、終わった練習会の数（新しい順）


def render_feedback(data: dict, me: dict | None) -> None:
    """練習会の感想（直近2回・新しい順）。予定表とは別の場所に出す。"""
    done = [e for e in data["events"] if is_done(e)][::-1]  # 新しい順（今日の分は終わりの時刻を過ぎたら入る）
    recent, older = done[:FEEDBACK_RECENT], done[FEEDBACK_RECENT:]
    if not recent:
        return
    md('<div class="pk-h" id="sec-voice">VOICE</div>')
    md('<div class="pk-fb-banner"><div class="pk-fb-banner-t">🎉 みんなの感想 🎉</div>'
       '<div class="pk-fb-banner-s">練習会、どうでしたか？スタンプをポチッ、ひとことでもうれしいです✨</div></div>')
    for e in recent:
        feedback_card(data, e, me)
    if older:
        render_feedback_archive(data, me, older)


def render_feedback_archive(data: dict, me: dict | None, older: list[dict]) -> None:
    """それより前の練習会の感想。最初は見出しと「◀ 前」だけ。押すと1回ずつさかのぼり、「次 ▶」で戻る。
    fb_page = -1 は何も開いていない状態、0 以降は older の何番目を見ているか。"""
    i = max(-1, min(st.session_state.get("fb_page", -1), len(older) - 1))
    with st.container(key="fb_archive"):
        nav = st.container(horizontal=True, gap="small", wrap=False, vertical_alignment="center", key="fb_arc_nav")
        if nav.button("◀ 前", key="fb_prev", disabled=i >= len(older) - 1, help="ひとつ前の練習会の感想を見る"):
            st.session_state["fb_page"] = i + 1
            st.rerun()
        if i < 0:
            nav.markdown("<div class='pk-fb-arc-now'>📚 前の練習会の感想</div>", unsafe_allow_html=True)
            return
        ev = older[i]
        d = date.fromisoformat(ev["date"])
        nav.markdown(f"<div class='pk-fb-arc-now'>{d.month}/{d.day}（{'月火水木金土日'[d.weekday()]}）"
                     f"<span>{i + 1}/{len(older)}</span></div>", unsafe_allow_html=True)
        if nav.button("次 ▶", key="fb_next", help="ひとつ新しい練習会へ（いちばん新しいところで閉じます）"):
            st.session_state["fb_page"] = i - 1
            st.rerun()
        feedback_card(data, ev, me)


def feedback_card(data: dict, ev: dict, me: dict | None) -> None:
    rows = [f for f in data["feedback"] if f["event_id"] == ev["id"]]
    members = {m["id"]: m for m in data["members"]}
    is_admin = bool(me and me["id"] in admin_member_ids(data)) or st.session_state.get("is_admin")
    eid = ev["id"]
    d = date.fromisoformat(ev["date"])
    names = [members[a["member_id"]]["name"] for a in event_rows(data, eid, "attending") if a["member_id"] in members]
    with st.container(key=f"fbcard_{eid}"):
        # 終わった練習会は、時間・場所・人数は出さずに「参加したメンバー」を出す
        chips = "".join(f'<span class="pk-fb-name">{esc(n)}</span>' for n in names) or '<span class="pk-fb-none">記録なし</span>'
        md(f"""<div class="pk-fb-head"><div class="cal-row-date">{d.month}/{d.day}<span>（{"月火水木金土日"[d.weekday()]}）</span></div>
<div><b>{esc(ev["title"])}</b><span class="cal-chip end">終了</span></div></div>
<div class="pk-fb-mem">👥 参加したメンバー（{len(names)}人）</div><div class="pk-fb-names">{chips}</div>""")
        stamps = [f for f in rows if f["kind"] == "stamp"]
        # スタンプは1人でいくつでも押せる（同じスタンプをもう一度押すと取り消し）
        mine = {f["value"]: f for f in stamps if me and f["member_id"] == me["id"]}
        row = st.container(horizontal=True, gap="small", wrap=False, key=f"fbrow_{eid}")  # スマホでも横に並べる
        for code, emoji, label in FEEDBACK_STAMPS:
            col = row
            n = sum(f["value"] == code for f in stamps)
            chosen = code in mine
            if col.button(f"{emoji} {label}{f' {n}' if n else ''}", key=f"fb_st_{eid}_{code}", width="stretch",
                          type="primary" if chosen else "secondary", disabled=me is None):
                if chosen:
                    _delete("feedback", {mine[code]["id"]})
                else:
                    _append("feedback", {"id": new_id(), "event_id": eid, "member_id": me["id"], "kind": "stamp",
                                         "value": code, "created_at": now().isoformat(timespec="seconds")})
                st.rerun()
        if is_admin and stamps:
            # 管理者だけに見せる：どのスタンプを誰が押したか
            nm = lambda mid: esc(members[mid]["name"]) if mid in members else "（退会した方）"
            lines = "".join(
                f'<div class="fb-who-row"><span class="fb-who-st">{emoji} {label}</span>'
                f'<span class="fb-who-n">{"、".join(nm(f["member_id"]) for f in stamps if f["value"] == code) or "—"}</span></div>'
                for code, emoji, label in FEEDBACK_STAMPS)
            with st.expander(f"🔒 誰がどのスタンプを押したか（管理者のみ・{len({f['member_id'] for f in stamps})}人）",
                             key=f"fbwho_{eid}"):
                md(f'<div class="fb-who">{lines}</div>')
        comments = sorted((f for f in rows if f["kind"] == "comment"), key=lambda f: f["created_at"])
        feedback_comments(data, ev, me, comments, members, is_admin)


def feedback_comments(data: dict, ev: dict, me: dict | None, comments: list[dict], members: dict, is_admin: bool) -> None:
    eid = ev["id"]
    for f in comments:
        m = members.get(f["member_id"])
        name = m["name"] if m else "（退会した方）"
        md(f"<div class='pk-fb'><b>{esc(name)}</b>　{esc(f['value'])}</div>")
        if (me and f["member_id"] == me["id"]) or is_admin:
            if st.button("🗑 消す", key=f"fb_del_{f['id']}", help="この感想を消す"):
                _delete("feedback", {f["id"]})
                st.rerun()
    if me is None:
        st.caption("ログインすると、スタンプを押したり、ひとこと感想を書いたりできます。")
        return
    with st.form(f"fb_form_{eid}", clear_on_submit=True, border=False):
        c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
        text = c1.text_input("ひとこと感想", max_chars=FEEDBACK_MAX, label_visibility="collapsed",
                             placeholder="ひとこと感想（例：ディンクが続いた🔥）")
        sent = c2.form_submit_button("送る", width="stretch")
    if sent and text.strip():
        _append("feedback", {"id": new_id(), "event_id": eid, "member_id": me["id"], "kind": "comment",
                             "value": text.strip(), "created_at": now().isoformat(timespec="seconds")})
        st.rerun()


# ---------------------------------------------------------------------------
# 管理者メニュー
# ---------------------------------------------------------------------------

def admin_member_ids(data: dict) -> set[str]:
    """管理者に指定されたメンバーのID。

    管理者メニューで指定した人（settings シートの admin_ids）に加えて、
    Secrets の admin_members に書いた名前の人も管理者として扱う（誰も入れなくなったときの予備）。
    """
    row = find(data["settings"], "admin_ids")
    ids = {i for i in (row["value"] if row else "").split(",") if i}
    try:
        names = st.secrets.get("admin_members", [])
    except FileNotFoundError:
        names = []
    if isinstance(names, str):
        names = names.split(",")
    wanted = {norm(n) for n in names if str(n).strip()}
    ids |= {m["id"] for m in data["members"] if norm(m["name"]) in wanted}
    return {i for i in ids if find(data["members"], i)}  # 削除されたメンバーは除く


def can_see_admin(data: dict, me: dict | None) -> bool:
    admins = admin_member_ids(data)
    # 管理者がまだ1人もいないときは、最初の設定ができるよう全員に表示する
    return not admins or (me is not None and me["id"] in admins)


def set_admin(data: dict, member_id: str, on: bool) -> None:
    row = find(data["settings"], "admin_ids")
    ids = [i for i in (row["value"] if row else "").split(",") if i and i != member_id]
    if on:
        ids.append(member_id)
    save_setting(data, "admin_ids", ",".join(ids))


def render_admin(data: dict, me: dict | None) -> None:
    if not can_see_admin(data, me):
        return
    md('<div class="pk-h">ADMIN</div>')
    # 👑 管理者にした人がログインしているときは、パスワードなしで管理者メニューを使える（メニューは最初は閉じておく）
    # （「管理者ログアウト」を押したあとは、その画面を開いている間は自動では入らない）
    is_admin_member = bool(me and me["id"] in admin_member_ids(data))
    if is_admin_member and not st.session_state.get("auto_admin_done"):
        st.session_state["auto_admin_done"] = True
        st.session_state["is_admin"] = True
    # key を付けて、上の欄が増えたり減ったりしても開いた状態を保つ
    with st.expander("🔧 管理者メニュー", key="admin_menu", on_change="rerun"):
        if not admin_member_ids(data):
            st.info("管理者がまだ決まっていないため、全員に表示されています。"
                    "ログイン後「👥 メンバー」で「👑 管理者にする」を押すと、管理者の人にだけ表示されるようになります。")
        if not st.session_state.get("is_admin"):
            pw = st.text_input("管理者パスワード", type="password", key="admin_pw")
            if st.button("ログイン", key="admin_login"):
                if pw == admin_password():
                    st.session_state["is_admin"] = True
                    st.rerun()
                st.error("パスワードが違います。")
            return
        admin_share()
        admin_offline_links()
        t1, t14, t12, t13, t10, t11, t2, t8, t9, t6, t7, t3, t4, t5 = st.tabs(
            ["📅 練習会", inquiry_tab_label(data), "🎾 対戦表", "💴 売上表", "🖼 投稿画像", "📄 チラシ", "📣 お知らせ", "📸 ギャラリー", "📍 場所", "📖 使い方",
             "🎯 テーマ", "✅ 出欠", "👥 メンバー", "📊 CSV"])
        with t1:
            admin_events(data)
        with t2:
            admin_news(data)
        with t8:
            admin_gallery(data)
        with t9:
            admin_access(data)
        with t10:
            admin_post_images(data)
        with t11:
            admin_flyers()
        with t12:
            admin_matches(data)
        with t13:
            admin_sales(data)
        with t14:
            admin_inquiries(data)
        with t6:
            admin_howto(data)
        with t7:
            admin_theme(data)
        with t3:
            admin_attendance(data)
        with t4:
            admin_members(data)
        with t5:
            admin_csv(data)
        if st.button("管理者ログアウト", key="admin_logout"):
            st.session_state["is_admin"] = False
            st.rerun()


def inquiry_tab_label(data: dict) -> str:
    n = sum(not q["done"] for q in data["inquiries"])
    return f"📮 問い合わせ（{n}）" if n else "📮 問い合わせ"


def admin_inquiries(data: dict) -> None:
    st.caption("アプリの「📮 主催者へのお問い合わせ」から届いた声です（新しい順）。メールの設定がしてあれば、届いたときにメールでも知らせます。")
    items = sorted(data["inquiries"], key=lambda q: q["created_at"], reverse=True)
    if not items:
        st.info("まだお問い合わせはありません。")
        return
    for q in items:
        with st.container(border=True):
            try:
                when = f"{datetime.fromisoformat(q['created_at']):%Y/%m/%d %H:%M}"
            except ValueError:
                when = q["created_at"]
            md(f"{'✅' if q['done'] else '🆕'} **{esc(q['name'])}**　<span style='color:#888'>{when}</span>")
            md(esc(q["body"]).replace("\n", "<br>"))
            if q.get("reply"):
                seen = "（本人が読みました）" if q.get("seen") else "（まだ読まれていません）"
                md(f"<div class='pk-reply'>💬 <b>返信</b> <span style='color:#888'>{esc(q.get('replied_at', ''))} {seen}</span>"
                   f"<br>{esc(q['reply']).replace(chr(10), '<br>')}</div>")
            if q["member_id"]:
                with st.form(f"inq_reply_{q['id']}", clear_on_submit=True, border=False):
                    text = st.text_area("返信を書く" if not q.get("reply") else "返信を書き直す", height=80,
                                        key=f"inq_reply_txt_{q['id']}", max_chars=CONTACT_MAX,
                                        placeholder="ここに書いて「返信する」を押すと、本人がアプリを開いたときに表示されます")
                    if st.form_submit_button("💬 返信する", type="primary"):
                        if text.strip():
                            _update("inquiries", q["id"], {"reply": text.strip(), "replied_at": f"{now():%Y/%m/%d %H:%M}",
                                                           "seen": "", "done": "1"})
                            st.session_state["flash"] = f"{q['name']} さんに返信しました。"
                            st.rerun()
                        st.warning("返信を入力してください。")
            else:
                st.caption("ログインしていない方からのお問い合わせのため、アプリでは返信できません（練習会や LINE でお返事ください）。")
            c1, c2 = st.columns([3, 1])
            if c1.button("未対応に戻す" if q["done"] else "✅ 対応済みにする", key=f"inq_done_{q['id']}", width="stretch"):
                _update("inquiries", q["id"], {"done": "" if q["done"] else "1"})
                st.rerun()
            if c2.button("🗑", key=f"inq_del_{q['id']}", width="stretch"):
                _delete("inquiries", {q["id"]})
                st.rerun()


def delete_event(event_id: str) -> None:
    _delete("attendance", {event_id}, col="event_id")
    _delete("events", {event_id})


def admin_row(prefix: str, rec_id: str, line: str, edit_form, warning: str, on_delete, done: str) -> None:
    """一覧の1行。「✏️ 編集」でその場に編集フォームを開き、「🗑 削除」は確認してから削除する。

    開いている行は session_state[f"{prefix}_open"] = (rec_id, "edit" | "delete") で覚える。
    """
    open_key = f"{prefix}_open"
    rid, mode = st.session_state.get(open_key) or (None, None)
    with st.container(border=True):
        c1, c2, c3 = st.columns([3.2, 1.3, 1.3], vertical_alignment="center")
        c1.write(line)
        if rid != rec_id:
            if c2.button("✏️ 編集", key=f"{prefix}_edit_{rec_id}", width="stretch"):
                st.session_state[open_key] = (rec_id, "edit")
                st.rerun()
            if c3.button("🗑 削除", key=f"{prefix}_del_{rec_id}", width="stretch"):
                st.session_state[open_key] = (rec_id, "delete")
                st.rerun()
            return
        if mode == "edit":
            edit_form()
            return
        st.warning(warning)
        y, no = st.columns(2)
        if y.button("削除する", key=f"{prefix}_del_ok_{rec_id}", type="primary", width="stretch"):
            on_delete()
            st.session_state.pop(open_key, None)
            st.session_state["flash"] = done
            st.rerun()
        if no.button("やめる", key=f"{prefix}_del_ng_{rec_id}", width="stretch"):
            st.session_state.pop(open_key, None)
            st.rerun()


def close_row(prefix: str) -> None:
    st.session_state.pop(f"{prefix}_open", None)


def split_time(text: str) -> tuple[str, str]:
    """「09:00〜11:00」→ ("09:00", "11:00")。読み取れなければ 9時〜11時。"""
    m = re.search(r"(\d{1,2}):(\d{2})\D+(\d{1,2}):(\d{2})", text or "")
    if not m:
        return "09:00", "11:00"
    return f"{int(m[1]):02d}:{m[2]}", f"{int(m[3]):02d}:{m[4]}"


def event_history(data: dict) -> dict[str, list[str]]:
    """今までの練習会で入れたことがある文字（タイトル・タグ・場所・参加費・ひとこと）。新しく作った順、同じものは1つ。"""
    order = {i: n for n, i in enumerate(data.get("events_created", []))}
    evs = sorted(data["events"], key=lambda e: (order.get(e["id"], -1), e["date"]), reverse=True)
    out = {}
    for f in ("title", "tag", "place", "fee", "description"):
        seen = []
        for e in evs:
            v = str(e.get(f, "") or "").strip()
            if v and v not in seen:
                seen.append(v)
        out[f] = seen[:30]
    return out


def pick_or_type(label: str, value: str, options: list[str], blank: bool = True, help: str | None = None) -> str:
    """今までのものから選ぶ。リストにないものは、その場で入力（入力した文字がそのまま使われる）。"""
    value = str(value or "").strip()
    opts = ([""] if blank else []) + [value] * bool(value) + [o for o in options if o != value]
    return st.selectbox(label, opts, index=opts.index(value) if value in opts else 0, accept_new_options=True,
                        format_func=lambda o: o if o else "（なし）",
                        help=help or "▼ から今までのものを選べます。ここに直接入力もできます（入力して Enter）。") or ""


def kind_from_title(title: str) -> str:
    """タイトルに入っている言葉から、練習会の種類を決める（長い名前を先に見る）。なければ指定なし。"""
    for k, v in sorted(EVENT_KINDS.items(), key=lambda kv: -len(kv[1][1])):
        if v[1] and v[1] in (title or ""):
            return k
    if "エンジョイDAY" in (title or "") or "ゆるピック" in (title or ""):  # 前の名前「エンジョイDAY」もゆるピックDAYとして扱う
        return "enjoy"
    return ""


def event_form(key: str, ev: dict | None, base: dict, hist: dict | None = None) -> None:
    """練習会の入力フォーム。ev があればその練習会を更新、なければ新規作成。"""
    hist = hist or {}
    with st.form(key):
        d = st.date_input("日付", value=date.fromisoformat(ev["date"]) if ev else now().date())
        # 練習会の種類は選ばせず、タイトルから決める（「ゆるピックDAY」「ステップアップDAY」などの言葉が入っていればその種類）
        presets = [k[1] for k in EVENT_KINDS.values() if k[1]]
        title = pick_or_type("タイトル（選ぶ・入力もOK）", base.get("title", "ゆるピックDAY"),
                             hist.get("title", []) + [t for t in presets if t not in hist.get("title", [])], blank=False,
                             help="▼ から選べます（今までのタイトル＋「ゆるピックDAY」「ステップアップDAY」など）。直接入力もできます。"
                                  "タイトルに「ゆるピックDAY」「ステップアップDAY」などの言葉が入っていると、カードにその説明が出ます。")
        tag = pick_or_type("タグ（任意・例: 経験者メイン）", base.get("tag", ""), hist.get("tag", []))
        start0, end0 = split_time(base.get("time", ""))
        # 30分おき以外の時刻が登録済みでも、そのまま選べるように加える
        slots = sorted(set(TIME_SLOTS) | {start0, end0})
        c1, c2 = st.columns(2)
        start = c1.selectbox("開始", slots, index=slots.index(start0))
        end = c2.selectbox("終了", slots, index=slots.index(end0))
        place = pick_or_type("場所", base.get("place", ""), hist.get("place", []))
        c3, c4 = st.columns(2)
        cap = c3.number_input("定員", min_value=1, max_value=300, value=int(base.get("capacity") or 20))
        with c4:
            fee_presets = ["初参加/1000円、2回目以降750円/人（3時間の練習）"]  # ▼ にいつも出す参加費
            fee = pick_or_type("参加費", base.get("fee", ""), hist.get("fee", []) + [x for x in fee_presets if x not in hist.get("fee", [])])
        kind_descs = {v[2] for v in EVENT_KINDS.values() if v[2]}  # 種類の説明はカードに自動で出るので、▼には出さない
        in_kind = lambda x: bool(x) and any(x in kd for kd in kind_descs)  # 種類の説明（前の文も含む）と同じもの
        desc = pick_or_type("ひとこと（絵文字OK）", "" if in_kind(base.get("description", "")) else base.get("description", ""),
                            [x for x in hist.get("description", []) if not in_kind(x)])
        gachi = st.checkbox("💪 ガチ枠の人だけに表示する（ガチ練・ガチ試合）", value=is_gachi_event(ev or {}),
                            help="管理者メニューの「👥 メンバー」で「ガチ枠」に入れた人と、管理者にだけ表示されます。"
                                 "ほかの人の予定やカレンダーには出ません。")
        b1, b2 = st.columns(2)
        save = b1.form_submit_button("保存" if ev else "作成する", type="primary", width="stretch")
        cancel = b2.form_submit_button("閉じる", width="stretch") if ev else False
    if cancel:
        close_row("adm_ev")
        st.rerun()
    if save:
        if end <= start:
            st.warning("終了時刻は開始時刻より後にしてください。")
            return
        kind = kind_from_title(title)
        values = {"date": d.isoformat(), "title": title.strip() or "練習会", "tag": tag.strip(), "time": f"{start}〜{end}",
                  "place": place, "capacity": int(cap), "fee": fee, "description": desc, "kind": kind,
                  "gachi": "1" if gachi else ""}
        if ev:
            _update("events", ev["id"], values)
            close_row("adm_ev")
            st.session_state["flash"] = "練習会を更新しました。"
        else:
            _append("events", values | {"id": new_id()})
            st.session_state["flash"] = "練習会を作成しました。"
        st.rerun()


def news_form(key: str, n: dict | None) -> None:
    """お知らせの入力フォーム。n があればそのお知らせを更新、なければ新規作成。"""
    n0 = n or {}
    with st.form(key):
        d = st.date_input("日付", value=date.fromisoformat(n0["date"]) if n0.get("date") else now().date())
        cats = list(NEWS_CATEGORIES)
        cat = st.selectbox("種類", cats, index=cats.index(n0["category"]) if n0.get("category") in cats else 0)
        title = st.text_input("タイトル（絵文字OK）", value=n0.get("title", ""))
        body = st.text_area("本文", value=n0.get("body", ""), height=160)
        b1, b2 = st.columns(2)
        save = b1.form_submit_button("保存" if n else "作成する", type="primary", width="stretch")
        cancel = b2.form_submit_button("閉じる", width="stretch") if n else False
    if cancel:
        close_row("adm_news")
        st.rerun()
    if save:
        if not title.strip():
            st.warning("タイトルを入力してください。")
            return
        values = {"date": d.isoformat(), "category": cat, "title": title.strip(), "body": body}
        if n:
            _update("news", n["id"], values)
            close_row("adm_news")
            st.session_state["flash"] = "お知らせを更新しました。"
        else:
            _append("news", values | {"id": new_id()})
            st.session_state["flash"] = "お知らせを作成しました。"
        st.rerun()


def share_url() -> str:
    """みんなに配るURL。?me=（自動ログイン用）などは付けない。"""
    if url := secret("app_url"):  # 独自ドメインなどで変えたいときは Secrets に app_url を書く
        return url.rstrip("/")
    url = (getattr(st.context, "url", "") or "").split("?")[0].split("#")[0]
    url = re.sub(r"/~/\+.*$", "", url)  # Streamlit Cloud の内部パスを取り除く
    return url.rstrip("/")


def admin_share() -> None:
    url = share_url()
    with st.container(border=True):
        md("**🔗 共有用のURL**")
        if not url:
            st.caption("URLを取得できませんでした。ブラウザのアドレス欄の「?」より前をコピーしてください。")
            return
        st.code(url, language=None)
        st.caption("枠の右上の📋でコピーできます（スマホは枠をタップすると📋が出ます）。Instagram・LINE にはこのURLを貼ってください"
                   "（ブラウザのアドレス欄の「?me=…」付きURLを貼ると、開いた人があなたとしてログインしてしまいます）。")
        with st.expander("📣 告知文のひな形（LINE・Instagram用）"):
            md("**LINE オープンチャット用**（トーク・ノート・アナウンスに）")
            st.code(f"🏓 YAME PICK 参加確認ページ\n"
                    f"練習会の日程と出欠はこちらから👇\n{url}\n\n"
                    f"お名前を登録して「🏓 参加する」を押すだけ！\n"
                    f"※最初に英語のボタン（Yes, get this app back up!）が出たら押してください",
                    language=None, wrap_lines=True)
            md("**Instagram 投稿・ストーリーズ用**（URLはプロフィールのリンク欄へ）")
            st.code("🏓 練習会の日程・出欠はプロフィールのリンクから！\n"
                    "お名前を登録して「参加する」を押すだけ✨\n"
                    "初心者・未経験の方も大歓迎🙌 パドル無料貸出🆓\n"
                    "#ピックルボール #pickleball #ピックルボール好きと繋がりたい #ピックルボール初心者 #pickleballjapan",
                    language=None, wrap_lines=True)


OFFLINE_PAGES = [
    ("⚡ かんたん対戦表（オフライン）", "https://fukuokasinwa-tech.github.io/pickleball-app/taisen/"),
    ("🏓 練習メニュー（オフライン）", "https://fukuokasinwa-tech.github.io/pickleball-app/renshu/"),
    ("🔢 得点カウンター（オフライン）", SCORE_URL),
]


def secret_section(name: str) -> dict:
    try:
        return dict(st.secrets[name])
    except Exception:
        return {}


def admin_offline_links() -> None:
    """ネットがなくても使える対戦表・練習メニューのページへのリンク。"""
    with st.container(border=True):
        md("**📴 オフラインで使えるページ**")
        cols = st.columns(len(OFFLINE_PAGES))
        for col, (label, url) in zip(cols, OFFLINE_PAGES):
            with col:
                st.link_button(label, url, use_container_width=True)
                st.code(url, language=None, wrap_lines=True)
        st.caption("一度ネットのある所で開いておくと、コートなどネットがない所でも使えます。"
                   "3つのページは上のボタンで行き来できます。")
    # アプリが使っている大元のスプレッドシート（似た名前のコピーとまちがえないように）
    target = str(secret_section("gsheets").get("spreadsheet", ""))
    if target:
        url = target if target.startswith("http") else f"https://docs.google.com/spreadsheets/d/{target}/edit"
        with st.container(border=True):
            md("**📄 このアプリが使っているスプレッドシート**")
            st.link_button("📄 スプレッドシートを開く", url, use_container_width=True)
            st.caption("同じような名前のコピーがあっても、このボタンで開くものが大元です。")


def admin_events(data: dict) -> None:
    events = sorted(data["events"], key=lambda e: e["date"])
    upcoming = [e for e in events if not is_done(e)]
    done = [e for e in events if is_done(e)][::-1]
    # 登録済みの練習会は、たたんだ枠の中で「これから」「終了」のタブに分けてまとめる（開いた状態は key で保つ）
    with st.expander(f"📋 登録済みの練習会（これから {len(upcoming)}件・終了 {len(done)}件）", key="adm_ev_list"):
        if not events:
            st.caption("まだ練習会はありません。")
        t_up, t_done = st.tabs([f"🏓 これから（{len(upcoming)}）", f"✅ 終了（{len(done)}）"])
        with t_up:
            if not upcoming:
                st.caption("これからの練習会はありません。下の「＋ 新しい練習会を作る」で作成してください。")
            for e in upcoming:
                admin_event_row(data, e)
        with t_done:
            if not done:
                st.caption("終了した練習会はありません。")
            for e in done:
                admin_event_row(data, e)
    st.divider()
    md("**＋ 新しい練習会を作る**")
    st.caption("いつもの「練習会・体験会」の内容を初期値にしています（ガチ練の内容は使いません）。")
    latest = base_event(data)
    event_form("adm_ev_form_new", None, latest, event_history(data))


def base_event(data: dict) -> dict:
    """新しい練習会を作るときの初期値：いつもの「練習会・体験会」のうち、いちばん最後に作ったもの。
    ガチ練（ガチ枠だけの練習会）は使わない。見つからなければ、最後に作った練習会。"""
    order = {i: n for n, i in enumerate(data.get("events_created", []))}
    newest = lambda evs: max(evs, key=lambda e: (order.get(e["id"], -1), e["date"])) if evs else None
    normal = [e for e in data["events"] if not is_gachi_event(e)]
    usual = [e for e in normal if "体験" in e["title"] or "練習会" in e["title"]]
    return newest(usual) or newest(normal) or newest(data["events"]) or {}


def admin_event_row(data: dict, e: dict) -> None:
    d = date.fromisoformat(e["date"])
    n = len(event_rows(data, e["id"], "attending"))
    past = "（終了）" if is_done(e) else ""
    admin_row(
        "adm_ev", e["id"],
        f"**{d.month}/{d.day}（{WEEKDAYS[d.weekday()][0]}）** {'💪 ' if is_gachi_event(e) else ''}{e['title']}　参加{n}人{past}",
        lambda e=e: event_form(f"adm_ev_form_{e['id']}", e, e, event_history(data)),
        f"この練習会と、出欠データ（{n}人分）を削除します。元に戻せません。",
        lambda eid=e["id"]: delete_event(eid),
        f"{d.month}/{d.day} {e['title']} を削除しました。")


def admin_news(data: dict) -> None:
    md("**登録済みのお知らせ**")
    if not data["news"]:
        st.caption("まだお知らせはありません。")
    for i, n in enumerate(data["news"]):
        d = date.fromisoformat(n["date"]) if n["date"] else None
        when = f"**{d.month}/{d.day}**　" if d else ""
        shown = "" if i < 3 else "（過去のお知らせ）"
        admin_row(
            "adm_news", n["id"],
            f"{when}[{n['category'] or 'その他'}] {n['title']}{shown}",
            lambda n=n: news_form(f"adm_news_form_{n['id']}", n),
            f"お知らせ「{n['title']}」を削除します。元に戻せません。",
            lambda nid=n["id"]: _delete("news", {nid}),
            f"お知らせ「{n['title']}」を削除しました。")
    st.divider()
    md("**＋ 新しいお知らせを作る**")
    news_form("adm_news_form_new", None)


def period_inputs(g0: dict) -> tuple[date | None, date | None]:
    """掲載期間の入力欄（空欄なら制限なし）。"""
    c1, c2 = st.columns(2)
    start = c1.date_input("掲載開始日（空欄＝すぐ）", value=date.fromisoformat(g0["start"]) if g0.get("start") else None,
                          format="YYYY/MM/DD")
    end = c2.date_input("掲載終了日（空欄＝ずっと）", value=date.fromisoformat(g0["end"]) if g0.get("end") else None,
                        format="YYYY/MM/DD")
    return start, end


def period_values(start: date | None, end: date | None) -> dict | None:
    if start and end and end < start:
        st.warning("掲載終了日は、掲載開始日より後にしてください。")
        return None
    return {"start": start.isoformat() if start else "", "end": end.isoformat() if end else ""}


def gallery_form(key: str, g: dict | None) -> None:
    """写真・動画の入力フォーム。g があれば更新、なければ新規掲載。"""
    g0 = g or {}
    with st.form(key):
        d = st.date_input("日付", value=date.fromisoformat(g0["date"]) if g0.get("date") else now().date())
        if g0.get("url", "").startswith("photo:"):
            url = g0["url"]  # アップロードした写真は差し替えず、日付とひとことだけ変える
            st.caption("📷 アップロードした写真です（写真を変えるときは削除して掲載し直してください）。")
        else:
            url = st.text_input("リンク（Instagram の投稿・リール／YouTube／Googleドライブの写真）", value=g0.get("url", ""),
                                placeholder="https://www.instagram.com/p/xxxxxxxx/")
        caption = st.text_input("ひとこと（任意・絵文字OK）", value=g0.get("caption", ""))
        start, end = period_inputs(g0)
        b1, b2 = st.columns(2)
        save = b1.form_submit_button("保存" if g else "掲載する", type="primary", width="stretch")
        cancel = b2.form_submit_button("閉じる", width="stretch") if g else False
    if cancel:
        close_row("adm_gal")
        st.rerun()
    if save:
        if media_of(url) is None:
            st.warning("Instagram の投稿・リール、YouTube、Googleドライブの写真のリンクを貼ってください。")
            return
        if (period := period_values(start, end)) is None:
            return
        values = {"date": d.isoformat(), "url": url.strip(), "caption": caption.strip()} | period
        if g:
            _update("gallery", g["id"], values)
            close_row("adm_gal")
            st.session_state["flash"] = "写真・動画を更新しました。"
        else:
            _append("gallery", values | {"id": new_id()})
            st.session_state["gal_new_n"] = st.session_state.get("gal_new_n", 0) + 1
            st.session_state["flash"] = "写真・動画を掲載しました。"
        st.rerun()


def admin_gallery(data: dict) -> None:
    st.caption("Instagram の投稿を開き「…」→「リンクをコピー」したURLを貼ると、トップの GALLERY に表示されます。"
               "Instagram のアカウントは「公開」にしておいてください（非公開だと表示されません）。")
    md("**登録済みの写真・動画**")
    if not data["gallery"]:
        st.caption("まだ掲載していません。")
    shown_ids = [g["id"] for g in data["gallery"] if gallery_status(g) == "on"]
    for g in data["gallery"]:
        d = date.fromisoformat(g["date"]) if g["date"] else None
        kind = (media_of(g["url"]) or ("?", ""))[0]
        label = {"instagram_p": "📷 Instagram", "instagram_reel": "🎬 リール", "youtube": "▶️ YouTube",
                 "image": "🖼 写真（リンク）", "photo": "🖼 写真"}.get(kind, "❓")
        when = f"**{d.month}/{d.day}**　" if d else ""
        status = gallery_status(g)
        if status == "before":
            status_text = f"⏳ {short_date(g['start'])}から掲載"
        elif status == "after":
            status_text = f"⚪ {short_date(g['end'])}で終了"
        else:
            status_text = "🟢 掲載中" + (f"（{short_date(g['end'])}まで）" if g.get("end") else "")
            if shown_ids.index(g["id"]) >= 3:
                status_text += "・過去の写真に表示"
        admin_row(
            "adm_gal", g["id"],
            f"{when}{label}　{g['caption'] or g['url']}　{status_text}",
            lambda g=g: gallery_form(f"adm_gal_form_{g['id']}", g),
            "この写真・動画をギャラリーから外します（アップロードした写真はデータも消えます。"
            "Instagram の投稿そのものは消えません）。",
            lambda g=g: delete_gallery_item(g),
            "ギャラリーから外しました。")
    st.divider()
    md("**📷 写真をアップロードして掲載する**")
    upload_photos_form()
    st.divider()
    md("**🔗 リンクで掲載する（Instagram・YouTube など）**")
    # 掲載できたら番号を変えて、空のフォームを出し直す（前の入力が残らないように）
    gallery_form(f"adm_gal_form_new{st.session_state.get('gal_new_n', 0)}", None)


def delete_gallery_item(g: dict) -> None:
    if (media_of(g["url"]) or ("",))[0] == "photo":
        _delete("photos", {g["url"].removeprefix("photo:")})
    _delete("gallery", {g["id"]})


def upload_photos_form() -> None:
    st.caption("スマホのカメラロールから選べます（一度に10枚まで）。自動で小さくしてから保存します。動画は Instagram か YouTube のリンクで掲載してください。")
    with st.form("adm_gal_upload", clear_on_submit=True):
        files = st.file_uploader("写真を選ぶ", type=["jpg", "jpeg", "png", "webp"], accept_multiple_files=True)
        d = st.date_input("日付", value=now().date())
        caption = st.text_input("ひとこと（任意・全部の写真に付きます）")
        start, end = period_inputs({})
        save = st.form_submit_button("アップロードして掲載する", type="primary", width="stretch")
    if not save:
        return
    if not files:
        st.warning("写真を選んでください。")
        return
    if len(files) > 10:
        st.warning("一度に掲載できるのは10枚までです。")
        return
    if (period := period_values(start, end)) is None:
        return
    done, failed = 0, []
    with st.spinner("写真を保存しています…"):
        for f in files:
            try:
                pid = save_photo(compress_photo(f.getvalue()))
            except Exception:  # 壊れた画像・読めない形式など
                failed.append(f.name)
                continue
            _append("gallery", {"id": new_id(), "date": d.isoformat(), "url": f"photo:{pid}", "caption": caption.strip()} | period)
            done += 1
    if failed:
        st.session_state["flash_warn"] = f"読み込めなかった写真があります：{'、'.join(failed)}"
    if done:
        st.session_state["flash"] = f"写真を{done}枚掲載しました。"
    st.rerun()


def admin_howto(data: dict) -> None:
    st.caption("トップの「使い方はかんたん！」の案内文を編集できます。手順は1行に1つ書くと、自動で 1, 2, 3… と番号がつきます。")
    with st.form("adm_howto_form"):
        title = st.text_input("タイトル", value=setting(data, "howto_title"))
        steps = st.text_area("手順（1行に1つ）", value=setting(data, "howto_steps"), height=130)
        note = st.text_area("補足（小さい文字で表示・空欄なら非表示）", value=setting(data, "howto_note"), height=90)
        save = st.form_submit_button("保存", type="primary", width="stretch")
    if save:
        if not title.strip() and not steps.strip():
            st.warning("タイトルか手順を入力してください。")
        else:
            for key, value in (("howto_title", title.strip()), ("howto_steps", steps), ("howto_note", note.strip())):
                save_setting(data, key, value)
            st.session_state["flash"] = "使い方の案内を保存しました。"
            st.rerun()
    md("**現在の表示**")
    with st.container(border=True):
        md(howto_html(title, steps, note))
    if st.session_state.get("hide_howto") or st.query_params.get("guide") == "off":
        st.caption("※ この端末では案内を × で閉じているため、トップには表示されていません。")
    if st.button("初期の文に戻す", key="adm_howto_reset"):
        _delete("settings", set(HOWTO_DEFAULT))
        st.session_state["flash"] = "使い方の案内を初期の文に戻しました。"
        st.rerun()


def post_events(data: dict, ym: str) -> list[dict]:
    """投稿画像用に、その月の練習会と参加人数をまとめる（名前は入れない）。"""
    out = []
    for e in data["events"]:
        if not e["date"].startswith(ym) or is_gachi_event(e):  # ガチ枠の練習会は投稿画像に入れない
            continue
        going = [a["member_id"] for a in event_rows(data, e["id"], "attending")]
        out.append({k: e.get(k, "") for k in ("date", "title", "tag", "time", "place", "fee")}
                   | {"capacity": e["capacity"], "going": len(going),
                      "first": sum(is_first_time(data, mid, e) for mid in going)})
    return out


@st.cache_data(show_spinner=False, max_entries=20)
def post_jpg(kind: str, ym: str, events_json: str, size: str) -> bytes:
    y, m = map(int, ym.split("-"))
    events = json.loads(events_json)
    if kind == "schedule":
        return post_images.schedule_image(y, m, events, size)
    return post_images.status_image(m, events, size)


def save_image_button(img: bytes, file_name: str, label: str, key: str) -> None:
    """画像を「写真」に保存するボタン。スマホでは共有メニュー（画像を保存）を開くので、アプリの画面から離れない。
    共有メニューが使えないパソコンなどでは、ふつうのダウンロードにする（どちらも画面は今のまま）。"""
    b64 = base64.b64encode(img).decode()
    st.html(f"""<button type="button" class="pk-save" id="pk-save-{key}">📲 {esc(label)}</button>
<div class="pk-save-st" id="pk-save-st-{key}"></div>
<script>
(function () {{
  const btn = document.getElementById('pk-save-{key}');
  const st = document.getElementById('pk-save-st-{key}');
  if (!btn || btn.dataset.bound) return;
  btn.dataset.bound = '1';
  btn.addEventListener('click', async () => {{
    const bin = atob('{b64}');
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const file = new File([arr], '{file_name}', {{ type: 'image/jpeg' }});
    try {{
      if (navigator.canShare && navigator.canShare({{ files: [file] }})) {{
        await navigator.share({{ files: [file] }});
        st.textContent = '「画像を保存」を選ぶと写真に保存されます。保存したらこの画面に戻ってきます。';
        return;
      }}
    }} catch (e) {{
      if (e && e.name === 'AbortError') return;   // 共有メニューを閉じただけ
    }}
    const a = document.createElement('a');
    a.href = URL.createObjectURL(file); a.download = '{file_name}';
    document.body.appendChild(a); a.click(); a.remove();
    st.textContent = 'ダウンロードしました。';
  }});
}})();
</script>""", unsafe_allow_javascript=True)


def admin_post_images(data: dict) -> None:
    st.caption("練習会の日程から、Instagram に投稿する画像と投稿文を作ります。")
    with st.expander("📱 Instagram への投稿のしかた"):
        md("""1. 「🖼 画像を作る」を押して、「**📲 写真に保存**」→「**画像を保存**」を押す<br>
（画像を**長押し**して「**"写真"に追加**」でも保存できます。どちらもアプリの画面はそのまま）
2. **Instagram アプリ**を開いて、下の「**＋**」→「**投稿**」→ 保存した画像を選ぶ
3. 下の「③ 投稿文」を📋でコピーして、キャプションに貼り付ける

※ 共有メニューから直接 Instagram を選ぶと、フィード投稿で画像が出ないことがあります。いったん「写真」に保存してから投稿してください。""")
    default = default_calendar_month(data)
    months = sorted({e["date"][:7] for e in data["events"]} | {default}, reverse=True)
    c1, c2 = st.columns(2)
    ym = c1.selectbox("月", months, index=months.index(default), key="post_ym",
                      format_func=lambda s: f"{s[:4]}年{int(s[5:])}月")
    size = c2.radio("サイズ", ["feed", "story"], horizontal=True, key="post_size",
                    format_func={"feed": "投稿（縦長 4:5）", "story": "ストーリーズ（9:16）"}.get)
    events = post_events(data, ym)
    if not events:
        st.info("この月の練習会はまだありません。「📅 練習会」で作成してください。")
        return
    want = f"{ym}/{size}"
    if st.button("🖼 画像を作る", type="primary", key="post_make", width="stretch"):
        st.session_state["post_ready"] = want
    if st.session_state.get("post_ready") != want:
        return

    y, m = map(int, ym.split("-"))
    md("**① 月間スケジュール**")
    img = post_jpg("schedule", ym, json.dumps(events, ensure_ascii=False), size)
    st.image(img, width="stretch")
    save_image_button(img, f"yamepick_{ym}_schedule_{size}.jpg", "スケジュール画像を写真に保存", "sch")

    md("**② 参加状況（参加者募集）**")
    upcoming = [e for e in events if e["date"] >= today()]
    if upcoming:
        img2 = post_jpg("status", ym, json.dumps(upcoming, ensure_ascii=False), size)
        st.image(img2, width="stretch")
        save_image_button(img2, f"yamepick_{ym}_status_{size}.jpg", "参加状況の画像を写真に保存", "sts")
        st.caption("「募集中」「満員」は、この画像を作った時点のものです。人数と名前は載せていません。")
    else:
        st.caption("この月の練習会はすべて終わっているので、参加状況の画像は作りません。")

    md("**③ 投稿文**（右上の📋でコピー）")
    st.code(post_images.caption(y, m, events, setting(data, "access_name"), setting(data, "access_address")),
            language=None, wrap_lines=True)


# ---------------------------------------------------------------------------
# 対戦表（ダブルスの組み合わせ）
# ---------------------------------------------------------------------------

def match_key(event_id: str) -> str:
    return f"match_{event_id}"


def load_match(data: dict, event_id: str) -> dict:
    """練習会ごとの対戦表の設定（settings シートに JSON で保存）。"""
    cfg = {"walkins": [], "excluded": [], "fee_normal": 500, "fee_first": 1000, "mode": "rotation",
           "courts": 2, "rounds": 0, "seed": 1, "players": [], "plan": [], "pairs": [], "paid": []}
    if row := find(data["settings"], match_key(event_id)):
        try:
            cfg |= json.loads(row["value"])
        except ValueError:
            pass
    return cfg


def save_match(event_id: str, cfg: dict) -> None:
    key, value = match_key(event_id), json.dumps(cfg, ensure_ascii=False)
    if key in _call(_ws("settings").col_values, 1):
        _update("settings", key, {"value": value})
    else:
        _append("settings", {"id": key, "value": value})


FREE_KEY = "free_names"
FREE_DEFAULT = "のり"


def free_names_text(data: dict) -> str:
    """参加費がかからない人（主催者など）の名前。settings シートに「、」区切りで保存。"""
    row = find(data["settings"], FREE_KEY)
    return row["value"] if row else FREE_DEFAULT


def free_names(data: dict) -> set[str]:
    return {norm(n) for n in re.split(r"[、,，\s]+", free_names_text(data)) if n.strip()}


def fee_of(p: dict, fee_normal: int, fee_first: int) -> int:
    if p.get("free"):
        return 0
    return int(fee_first) if p["first"] else int(fee_normal)


def match_people(data: dict, ev: dict, cfg: dict) -> list[dict]:
    """対戦表に入れる人：「参加する」を押した人（家族を含む）＋ 当日参加の人。"""
    members = {m["id"]: m for m in data["members"]}
    people = []
    for a in event_rows(data, ev["id"], "attending"):
        if m := members.get(a["member_id"]):
            people.append({"id": m["id"], "name": m["name"], "first": is_first_time(data, m["id"], ev), "walkin": False})
    names = {p["name"] for p in people}
    for w in cfg["walkins"]:
        name = w["name"] if w["name"] not in names else f"{w['name']}（当日）"
        people.append({"id": f"w:{w['name']}", "name": name, "first": w.get("first", False), "walkin": True})
        names.add(name)
    free = free_names(data)
    for p in people:
        p["free"] = norm(p["name"].removesuffix("（当日）")) in free
    return people


def match_html(plan: list[dict], pairs: list[list[str]]) -> str:
    def team(t: list[str]) -> str:
        if pairs:  # 固定ペアはペア名（A, B, …）も出す
            idx = next((i for i, pr in enumerate(pairs) if pr == t), None)
            tag = f'<span class="mt-pair">{chr(65 + idx)}</span>' if idx is not None else ""
            three = '<span class="mt-note">（3人で交代）</span>' if len(t) == 3 else ""
            return f'{tag}{"・".join(esc(p) for p in t)}{three}'
        return "・".join(esc(p) for p in t)

    out = []
    for i, rnd in enumerate(plan, 1):
        rows = "".join(f'<div class="mt-court"><span class="mt-cno">コート{c}</span>'
                       f'<span class="mt-team">{team(m["team1"])}</span><span class="mt-vs">vs</span>'
                       f'<span class="mt-team">{team(m["team2"])}</span></div>'
                       for c, m in enumerate(rnd["courts"], 1))
        rest = f'<div class="mt-rest">休み：{"、".join(esc(p) for p in rnd["rest"])}</div>' if rnd["rest"] else ""
        out.append(f'<div class="mt-round"><div class="mt-no">第{i}試合</div>{rows}{rest}</div>')
    return "".join(out)


def admin_matches(data: dict) -> None:
    st.caption("練習会に「参加する」を押した人と当日参加の人で、ダブルスの組み合わせと対戦表を作ります。")
    if not data["events"]:
        st.info("練習会がありません。「📅 練習会」で作成してください。")
        return
    events = sorted(data["events"], key=lambda e: e["date"])
    upcoming = [e for e in events if e["date"] >= today()]
    default = (upcoming[0] if upcoming else events[-1])["id"]
    ids = [e["id"] for e in reversed(events)]
    labels = {e["id"]: f"{short_date(e['date'])}（{WEEKDAYS[date.fromisoformat(e['date']).weekday()][0]}）{e['title']}"
              for e in events}
    eid = st.selectbox("練習会", ids, index=ids.index(default), format_func=labels.get, key="mt_event")
    ev = find(data["events"], eid)
    cfg = load_match(data, eid)
    people = match_people(data, ev, cfg)

    # ---- ① 参加者 ----
    md("**① 参加者**（来なかった人はチェックを外す）")
    if not people:
        st.caption("まだ参加者がいません。下の「当日参加の追加」で追加できます。")
    included = []
    cols = st.columns(2)
    for i, p in enumerate(people):
        label = p["name"] + (" 🔰" if p["first"] else "") + (" （当日）" if p["walkin"] and "（当日）" not in p["name"] else "")
        if cols[i % 2].checkbox(label, value=p["id"] not in cfg["excluded"], key=f"mt_in_{eid}_{p['id']}"):
            included.append(p)
    excluded = [p["id"] for p in people if p not in included]
    md(f"**参加 {len(included)}人**　（登録 {sum(not p['walkin'] for p in included)}人・当日 "
       f"{sum(p['walkin'] for p in included)}人）")

    with st.expander("➕ 当日参加の追加（登録していない人・急に来た人）"):
        with st.form(f"mt_walkin_{eid}", clear_on_submit=True):
            c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
            name = c1.text_input("お名前", max_chars=20)
            first = c2.checkbox("初参加")
            add = st.form_submit_button("追加する", type="primary", width="stretch")
        if add:
            if not name.strip():
                st.warning("お名前を入力してください。")
            elif any(w["name"] == name.strip() for w in cfg["walkins"]):
                st.warning("その名前はもう追加されています。")
            else:
                cfg["walkins"].append({"name": name.strip(), "first": first})
                cfg["excluded"] = excluded
                save_match(eid, cfg)
                st.session_state["flash"] = f"{name.strip()} さんを追加しました。"
                st.rerun()
        for w in cfg["walkins"]:
            c1, c2 = st.columns([4, 1], vertical_alignment="center")
            c1.write(f"👤 {w['name']}" + (" 🔰" if w.get("first") else ""))
            if c2.button("削除", key=f"mt_wdel_{eid}_{w['name']}"):
                cfg["walkins"] = [x for x in cfg["walkins"] if x["name"] != w["name"]]
                save_match(eid, cfg)
                st.rerun()

    # ---- ② 参加費 ----
    md("**② 参加費**")
    c1, c2 = st.columns(2)
    fee_normal = c1.number_input("通常（円）", min_value=0, step=100, value=int(cfg["fee_normal"]), key=f"mt_fee_n_{eid}")
    fee_first = c2.number_input("初参加 🔰（円）", min_value=0, step=100, value=int(cfg["fee_first"]), key=f"mt_fee_f_{eid}")
    total = sum(fee_of(p, fee_normal, fee_first) for p in included)
    paying = [p for p in included if not p["free"]]
    paid = [p for p in paying if p["name"] in cfg["paid"]]
    collected = sum(fee_of(p, fee_normal, fee_first) for p in paid)
    with st.expander(f"💰 合計 {total:,}円（{len(paying)}人）　集金済み {collected:,}円（{len(paid)}人）"):
        for p in included:
            c1, c2 = st.columns([3, 2], vertical_alignment="center")
            if p["free"]:
                c1.write(f"{p['name']}　0円（主催者）")
                continue
            fee = fee_of(p, fee_normal, fee_first)
            c1.write(f"{p['name']}{' 🔰' if p['first'] else ''}　{fee:,}円")
            done = c2.checkbox("集金済み", value=p["name"] in cfg["paid"], key=f"mt_paid_{eid}_{p['id']}")
            if done != (p["name"] in cfg["paid"]):
                cfg["paid"] = sorted(set(cfg["paid"]) ^ {p["name"]})
                cfg |= {"fee_normal": fee_normal, "fee_first": fee_first, "excluded": excluded}
                save_match(eid, cfg)
                st.rerun()

    # 参加者のチェックや参加費を変えたら、その場で保存しておく
    if (fee_normal, fee_first, sorted(excluded)) != (cfg["fee_normal"], cfg["fee_first"], sorted(cfg["excluded"])):
        cfg |= {"fee_normal": fee_normal, "fee_first": fee_first, "excluded": excluded}
        save_match(eid, cfg)

    # ---- ③ 対戦表 ----
    md("**③ 対戦表**（ダブルス）")
    names = [p["name"] for p in included]
    c1, c2, c3 = st.columns([2, 1, 1])
    mode = c1.radio("形式", ["rotation", "fixed"], index=0 if cfg["mode"] == "rotation" else 1, key=f"mt_mode_{eid}",
                    format_func={"rotation": "ローテーション（毎試合ペアが変わる）", "fixed": "固定ペア（ペアで総当たり）"}.get)
    courts = c2.number_input("コート数", min_value=1, max_value=4, value=int(cfg["courts"]), key=f"mt_courts_{eid}")
    rounds = c3.number_input("試合数", min_value=1, max_value=30, key=f"mt_rounds_{eid}",
                             value=int(cfg["rounds"]) or max(1, matchmaker.default_rounds(len(names), courts)))
    if len(names) < 4:
        st.info("ダブルスの試合には4人以上が必要です。")
    b1, b2 = st.columns(2)
    make = b1.button("🎾 対戦表を作る", type="primary", width="stretch", key=f"mt_make_{eid}", disabled=len(names) < 4)
    again = b2.button("🔀 組み直す", width="stretch", key=f"mt_again_{eid}", disabled=len(names) < 4 or not cfg["plan"])
    if make or again:
        seed = cfg["seed"] + 1 if again else cfg["seed"]
        if mode == "rotation":
            pairs, plan = [], matchmaker.rotation(names, rounds, courts, seed)
        else:
            pairs, plan = matchmaker.fixed_pairs(names, rounds, courts, seed)
        cfg |= {"mode": mode, "courts": courts, "rounds": rounds, "seed": seed, "players": names, "plan": plan,
                "pairs": pairs, "excluded": excluded, "fee_normal": fee_normal, "fee_first": fee_first}
        save_match(eid, cfg)
        st.session_state["flash"] = "対戦表を作りました。" if make else "組み直しました。"
        st.rerun()

    if not cfg["plan"]:
        return
    if sorted(cfg["players"]) != sorted(names):
        st.warning("対戦表を作ったあとに参加者が変わりました。「🎾 対戦表を作る」で作り直してください。")
    if cfg["pairs"]:
        md("**ペア**　" + "　".join(f'<span class="mt-pair">{chr(65 + i)}</span>{"・".join(esc(p) for p in pr)}'
                                    + ('<span class="mt-note">（3人で交代）</span>' if len(pr) == 3 else "")
                                    for i, pr in enumerate(cfg["pairs"])))
    md(match_html(cfg["plan"], cfg["pairs"]))
    stats = matchmaker.summary(cfg["players"], cfg["plan"])
    with st.expander("📊 一人ずつの試合数・休み"):
        md("<br>".join(f"{esc(p)}：{s['games']}試合・休み{s['rest']}回" for p, s in stats.items()))
    md("**LINE に貼る文章**（右上の📋でコピー）")
    st.code(matchmaker.plan_text(labels[eid], cfg["plan"], cfg["pairs"]), language=None, wrap_lines=True)


# ---------------------------------------------------------------------------
# 売上表（授産売上金提出表）
# ---------------------------------------------------------------------------

SALES_KEY = "sales_cfg"
SALES_DEST = "ピックルボール練習会・体験会"


def load_sales(data: dict) -> dict:
    """売上表の設定（事業所名・No.・手で直した売上金・備考など）。settings シートに JSON で保存。"""
    cfg = {"office": "2101　Ｌｉｎｋ", "no": "", "amounts": {}, "notes": {}, "dests": {}, "excluded": [], "months": {}}
    if row := find(data["settings"], SALES_KEY):
        try:
            cfg |= json.loads(row["value"])
        except ValueError:
            pass
    return cfg


def auto_sales(data: dict, ev: dict) -> int:
    """売上金の自動計算はやめた（手で入れた金額だけを使う）。"""
    return 0


def _old_auto_sales(data: dict, ev: dict) -> int:
    """（以前の）自動計算：🎾 対戦表の参加者 × 参加費。自動計算をやめる前の金額を残すためだけに使う。"""
    cfg = load_match(data, ev["id"])
    people = [p for p in match_people(data, ev, cfg) if p["id"] not in cfg["excluded"]]
    return sum(fee_of(p, cfg["fee_normal"], cfg["fee_first"]) for p in people)


KANSUJI = {"〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
KANSUJI_UNIT = {"十": 10, "百": 100, "千": 1000}


def _kansuji_value(tok: str) -> int:
    total = section = num = 0
    for ch in tok:
        if ch.isdigit():
            num = num * 10 + int(ch)
        elif ch in KANSUJI:
            num = num * 10 + KANSUJI[ch]
        elif ch in KANSUJI_UNIT:
            section += (num or 1) * KANSUJI_UNIT[ch]
            num = 0
        elif ch == "万":
            total += (section + num or 1) * 10000
            section = num = 0
    return total + section + num


def normalize_numbers(text: str) -> str:
    """音声入力の文を、数字を半角にそろえる（「六千五百円」「6千500円」「６，５００円」→「6500円」）。"""
    text = text.translate(str.maketrans("０１２３４５６７８９，", "0123456789,")).replace(",", "")
    return re.sub(r"[0-9〇零一二三四五六七八九十百千万]+", lambda m: str(_kansuji_value(m.group())), text)


def parse_sales_voice(text: str, events: list[dict]) -> tuple[dict | None, int | None, str | None, str]:
    """「11月7日 6500円 備考 現金」のような文から（練習会, 売上金, 備考, エラー文）を取り出す。"""
    t = normalize_numbers(text)
    note = None
    if m := re.search(r"(備考|メモ)[はを:：、,\s]*(.*)$", t):
        note, t = m.group(2).strip(" 。"), t[:m.start()]
    ev = None
    if m := re.search(r"(?:(\d{1,2})月)?(\d{1,2})日", t):
        month, day = (int(m.group(1)) if m.group(1) else None), int(m.group(2))
        hits = [e for e in events if date.fromisoformat(e["date"]).day == day
                and (month is None or date.fromisoformat(e["date"]).month == month)]
        if not hits:
            return None, None, None, f"「{m.group()}」の練習会が、選んでいる期間にありません。"
        ev, t = hits[-1], t[:m.start()] + " " + t[m.end():]
    elif len(events) == 1:
        ev = events[0]
    else:
        return None, None, None, "日付がわかりませんでした。「11月7日 6500円」のように日付も言ってください。"
    amount = None
    if m := re.search(r"(\d+)\s*円", t) or re.search(r"(\d+)", t):
        amount = int(m.group(1))
    if amount is None and note is None:
        return None, None, None, "金額がわかりませんでした。「6500円」のように言ってください。"
    return ev, amount, note, ""


def voice_box(label: str, key: str, placeholder: str) -> None:
    """🎤ボタン（ブラウザの音声認識）＋ 聞き取った文が入る入力欄。キーボードで打ってもよい。"""
    st.html(f"""<div class="pk-mic-wrap">
<button type="button" class="pk-mic" data-target="{esc(label)}">🎤 話して入力</button>
<span class="pk-mic-st"></span></div>
<style>
.pk-mic {{ background:#FE971A; color:#111; border:3px solid #111; border-radius:999px; padding:8px 20px;
          font-weight:800; font-size:16px; box-shadow:3px 4px 0 #111; cursor:pointer; }}
.pk-mic.on {{ background:#E60012; color:#fff; }}
.pk-mic-st {{ margin-left:10px; font-size:14px; color:#555; }}
</style>
<script>
(function () {{
  function commit(labelText, text) {{
    const el = [...document.querySelectorAll('input')].find(i => i.getAttribute('aria-label') === labelText);
    if (!el) return false;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    el.focus();
    setter.call(el, text);
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }}));
    el.blur();
    return true;
  }}
  window.pkVoiceCommit = commit;
  document.querySelectorAll('.pk-mic').forEach(function (b) {{
    if (b.dataset.bound) return;
    b.dataset.bound = '1';
    const st = b.parentElement.querySelector('.pk-mic-st');
    b.addEventListener('click', function () {{
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {{ st.textContent = 'このブラウザは音声入力に対応していません。キーボードのマイクを使ってください。'; return; }}
      const r = new SR();
      r.lang = 'ja-JP'; r.interimResults = true; r.maxAlternatives = 1;
      b.classList.add('on'); b.textContent = '🎙 聞いています…'; st.textContent = '';
      r.onresult = function (e) {{
        let text = '';
        for (const res of e.results) text += res[0].transcript;
        st.textContent = text;
        if (e.results[e.results.length - 1].isFinal) commit(b.dataset.target, text);
      }};
      r.onerror = function (e) {{
        st.textContent = e.error === 'not-allowed' ? 'マイクの使用を許可してください。' : '聞き取れませんでした。もう一度押してください。';
      }};
      r.onend = function () {{ b.classList.remove('on'); b.textContent = '🎤 話して入力'; }};
      r.start();
    }});
  }});
}})();
</script>""", unsafe_allow_javascript=True)
    st.text_input(label, key=key, placeholder=placeholder, on_change=_take_voice, args=(key,))


def _take_voice(key: str) -> None:
    st.session_state[key + "_cmd"] = st.session_state.get(key, "")
    st.session_state[key] = ""


def apply_sales_voice(data: dict, cfg: dict, events: list[dict], autos: dict) -> None:
    text = st.session_state.pop("sl_voice_cmd", "").strip()
    if not text:
        return
    ev, amount, note, err = parse_sales_voice(text, events)
    if err:
        st.warning(f"🎤「{text}」：{err}")
        return
    eid, done = ev["id"], []
    if amount is not None:
        if amount == autos[eid]:
            cfg["amounts"].pop(eid, None)
        else:
            cfg["amounts"][eid] = amount
        done.append(f"売上金 {amount:,}円")
    if note is not None:
        if note:
            cfg["notes"][eid] = note
        else:
            cfg["notes"].pop(eid, None)
        done.append(f"備考「{note}」")
    cfg["excluded"] = [x for x in cfg["excluded"] if x != eid]
    save_setting(data, SALES_KEY, json.dumps(cfg, ensure_ascii=False))
    for k in [k for k in st.session_state if str(k).startswith("sl_table_")]:
        del st.session_state[k]
    st.session_state["flash"] = f"🎤 {short_date(ev['date'])} の" + "・".join(done) + "を入れました。"
    st.rerun()


def freeze_old_sales(data: dict, cfg: dict) -> None:
    """自動計算をやめる前に終わっていた練習会は、そのときの自動計算の金額を「入力した金額」として一度だけ残す
    （月別・総売上の数字が急に0にならないように）。"""
    if cfg.get("auto_off"):
        return
    for e in data["events"]:
        if e["date"] <= today() and e["id"] not in cfg["amounts"]:
            if a := _old_auto_sales(data, e):
                cfg["amounts"][e["id"]] = a
    cfg["auto_off"] = True
    save_setting(data, SALES_KEY, json.dumps(cfg, ensure_ascii=False))


def event_sales(data: dict, cfg: dict, ev: dict) -> int:
    """その練習会の売上金（入力した金額。入れていなければ0円）。"""
    return int(cfg["amounts"].get(ev["id"], 0))


def fiscal_year(d: date) -> int:
    """年度（4月〜翌年3月）。2027年2月 → 2026年度。"""
    return d.year if d.month >= 4 else d.year - 1


def month_key(y: int, m: int) -> str:
    return f"{y}-{m:02d}"


def render_sales_summary(data: dict, cfg: dict) -> None:
    """年度（4月〜3月）の月別売上と、総売上。
    月ごとの金額は、アプリの記録（終わった練習会の売上金）から自動で出す。
    アプリに記録がない月などは、その月の金額を直接入力できる（入力した月はその金額を使う）。"""
    manual = {k: int(v) for k, v in cfg.get("months", {}).items()}
    past = [e for e in data["events"] if e["date"] <= today() and e["id"] not in cfg["excluded"]]
    app_month: dict[str, list[int]] = {}
    for e in past:
        d = date.fromisoformat(e["date"])
        app_month.setdefault(month_key(d.year, d.month), []).append(event_sales(data, cfg, e))
    month_total = {k: sum(v) for k, v in app_month.items()} | manual
    grand = sum(month_total.values())

    years = sorted({fiscal_year(date(int(k[:4]), int(k[5:]), 1)) for k in month_total}
                   | {fiscal_year(date.fromisoformat(today()))}, reverse=True)
    with st.container(border=True):
        fy = st.selectbox("年度", years, format_func=lambda y: f"{y}年度（{y}年4月〜{y + 1}年3月）", key="sl_fy")
        months = [(fy, m) for m in range(4, 13)] + [(fy + 1, m) for m in range(1, 4)]
        fy_total = sum(month_total.get(month_key(y, m), 0) for y, m in months)
        c1, c2 = st.columns(2)
        c1.metric(f"{fy}年度の売上", f"{fy_total:,}円")
        c2.metric("総売上（これまでの全部）", f"{grand:,}円")
        rows = [{"月": f"{y}年{m}月",
                 "アプリの記録": sum(app_month.get(month_key(y, m), [])),
                 "回数": len(app_month.get(month_key(y, m), [])),
                 "直接入力": manual.get(month_key(y, m))} for y, m in months]
        with st.expander("📊 月別の売上（直接入力もできます）"):
            st.caption("「直接入力」に金額を入れた月は、その金額で集計します（アプリの記録より優先）。"
                       "空欄（薄く「None」と出ているところ）に戻すと、アプリの記録に戻ります。入力したら「💾 月別を保存」を押してください。")
            import pandas as pd  # 空欄を「None」ではなく空白で見せるため、表は pandas で渡す
            frame = pd.DataFrame(rows).astype({"直接入力": "float"})
            edited = st.data_editor(frame, key=f"sl_months_{fy}", hide_index=True, width="stretch", num_rows="fixed",
                                    disabled=["月", "アプリの記録", "回数"],
                                    column_config={
                                        "月": st.column_config.TextColumn("月", width="small"),
                                        "アプリの記録": st.column_config.NumberColumn("アプリの記録", format="%,d"),
                                        "回数": st.column_config.NumberColumn("回数", format="%d回", width="small"),
                                        "直接入力": st.column_config.NumberColumn("直接入力（円）✏️", min_value=0, step=100,
                                                                              format="%,d"),
                                    })
            if st.button("💾 月別を保存", key="sl_months_save", width="stretch"):
                new = dict(cfg.get("months", {}))
                for (y, m), v in zip(months, edited["直接入力"].tolist()):
                    if v is None or v != v:  # 空欄（NaN）
                        new.pop(month_key(y, m), None)
                    else:
                        new[month_key(y, m)] = int(v)
                cfg["months"] = new
                save_setting(data, SALES_KEY, json.dumps(cfg, ensure_ascii=False))
                st.session_state.pop(f"sl_months_{fy}", None)
                st.session_state["flash"] = f"{fy}年度の月別を保存しました。"
                st.rerun()
        st.caption("アプリの記録は、終わった練習会ごとに下の表で入力した売上金の合計です。")


def admin_sales(data: dict) -> None:
    st.caption("練習会ごとの売上金をまとめて、授産売上金提出表（Excel・A4縦）を作ります。"
               "売上金は、表の「売上金」を押して入力してください（自動計算はしません）。")
    cfg = load_sales(data)
    freeze_old_sales(data, cfg)
    render_sales_summary(data, cfg)
    t = date.fromisoformat(today())
    c1, c2 = st.columns(2)
    start = c1.date_input("期間（はじめ）", value=t.replace(day=1), format="YYYY/MM/DD", key="sl_start")
    end = c2.date_input("期間（おわり）", value=t, format="YYYY/MM/DD", key="sl_end")
    c1, c2, c3 = st.columns([1.2, 2, 1])
    submit = c1.date_input("提出日", value=t, format="YYYY/MM/DD", key="sl_submit")
    office = c2.text_input("事業所名", value=cfg["office"], key="sl_office")
    no = c3.text_input("No.", value=str(cfg["no"]), key="sl_no")

    events = sorted((e for e in data["events"] if start.isoformat() <= e["date"] <= end.isoformat()),
                    key=lambda e: (e["date"], start_time(e.get("time", ""))))
    if not events:
        st.info("この期間に練習会はありません。")
        return
    with st.expander("⚙ 参加費がかからない人（主催者など）"):
        free_text = st.text_input("お名前（複数のときは「、」で区切る）", value=free_names_text(data), key="sl_free",
                                  help="ここに入れた人は、対戦表の参加費の計算で0円になります。")
        if free_text.strip() != free_names_text(data):
            save_setting(data, FREE_KEY, free_text.strip())
            for k in [k for k in st.session_state if str(k).startswith("sl_table_")]:
                del st.session_state[k]
            st.session_state["flash"] = "参加費がかからない人を保存しました。"
            st.rerun()
        st.caption("今の設定：" + (free_text.strip() or "（なし）") + "　→ 参加費 0円として計算します。")
    autos = {e["id"]: auto_sales(data, e) for e in events}
    with st.container(border=True):
        md("**🎤 声で入力**　例：「11月7日 6500円」「14日 4000円 備考 現金」")
        voice_box("音声入力の内容", "sl_voice", "ここに聞き取った文が入ります（文字で打ってEnterでもOK）")
        apply_sales_voice(data, cfg, events, autos)
    base = [{"含める": e["id"] not in cfg["excluded"],
             "受領日": date.fromisoformat(e["date"]),
             "売上先": cfg["dests"].get(e["id"], SALES_DEST),
             "売上金": int(cfg["amounts"].get(e["id"], 0)),
             "備考": cfg["notes"].get(e["id"], "")} for e in events]
    editor_key = f"sl_table_{start}_{end}"
    edited = st.data_editor(
        base, key=editor_key, hide_index=True, width="stretch", num_rows="fixed",
        disabled=["受領日"],
        column_config={
            "含める": st.column_config.CheckboxColumn("含める", width="small"),
            "受領日": st.column_config.DateColumn("受領日", format="YYYY-MM-DD"),
            "売上先": st.column_config.TextColumn("売上先", width="medium"),
            "売上金": st.column_config.NumberColumn("売上金（円）✏️", min_value=0, step=100, format="%,d"),
            "備考": st.column_config.TextColumn("備考"),
        })
    rows = [{"date": r["受領日"], "dest": r["売上先"] or "", "amount": int(r["売上金"] or 0), "note": r["備考"] or ""}
            for r in edited if r["含める"]]
    total = sum(r["amount"] for r in rows)
    md(f"**提出金合計　{total:,}円**（{len(rows)}日分）")
    b1, b3 = st.columns(2)
    if b1.button("💾 保存", type="primary", width="stretch", key="sl_save"):
        for e, r in zip(events, edited):
            eid, amount = e["id"], int(r["売上金"] or 0)
            if amount == 0:
                cfg["amounts"].pop(eid, None)
            else:
                cfg["amounts"][eid] = amount
            for field, col, default in (("notes", "備考", ""), ("dests", "売上先", SALES_DEST)):
                value = (r[col] or "").strip()
                if value in ("", default):
                    cfg[field].pop(eid, None)
                else:
                    cfg[field][eid] = value
            if r["含める"]:
                cfg["excluded"] = [x for x in cfg["excluded"] if x != eid]
            elif eid not in cfg["excluded"]:
                cfg["excluded"].append(eid)
        cfg |= {"office": office, "no": no}
        save_setting(data, SALES_KEY, json.dumps(cfg, ensure_ascii=False))
        st.session_state.pop(editor_key, None)
        st.session_state["flash"] = "売上表を保存しました。"
        st.rerun()
    xlsx = sales_report.build_xlsx(submit, office, no, rows)
    b3.download_button("📥 Excelで保存", xlsx, width="stretch", key="sl_xlsx",
                       file_name=f"授産売上金提出表_{submit:%Y%m%d}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", on_click="ignore")
    st.caption("Excel は A4・縦向きで1ページに収まるように設定してあります。開いて「印刷」するだけで使えます。"
               "合計は計算式なので、Excel で金額を直しても自動で変わります。")


@st.cache_data(show_spinner=False, max_entries=10)
def flyer_preview(path: str, mtime: float) -> bytes:
    """チラシの確認用画像を、画面に出しやすい大きさの JPEG にする（mtime はファイルが変わったら作り直すため）。"""
    from PIL import Image
    im = Image.open(path).convert("RGB")
    im.thumbnail((1400, 1400))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def admin_flyers() -> None:
    st.caption("配布用のチラシです。PDF を A4・倍率100%で印刷してください。横向きのものは真ん中で切ると A5 のチラシが2枚、"
               "「A4_nofee」は参加費なしの A4 縦1枚です。コンビニのネットプリントでも印刷できます。")
    pdfs = sorted(f for f in os.listdir(FLYER_DIR) if f.endswith(".pdf")) if os.path.isdir(FLYER_DIR) else []
    if not pdfs:
        st.info("保存されているチラシはありません。")
        return
    for name in pdfs:
        pdf_path = os.path.join(FLYER_DIR, name)
        png_path = pdf_path[:-4] + ".png"
        with st.container(border=True):
            md(f"**📄 {esc(name)}**")
            if os.path.exists(png_path):
                st.image(flyer_preview(png_path, os.path.getmtime(png_path)), width="stretch")
            with open(pdf_path, "rb") as f:
                st.download_button("📥 印刷用PDFを保存", f.read(), file_name=name, mime="application/pdf",
                                   width="stretch", key=f"flyer_pdf_{name}", on_click="ignore")
            if os.path.exists(png_path):
                with open(png_path, "rb") as f:
                    st.download_button("📥 画像（PNG）を保存", f.read(), file_name=os.path.basename(png_path),
                                       mime="image/png", width="stretch", key=f"flyer_png_{name}", on_click="ignore")
    st.caption("文章やデザインを変えたいときは、Claude に依頼してください（flyer/build_flyer.py で作り直します）。")


def admin_access(data: dict) -> None:
    st.caption("トップの「ACCESS」欄に出す練習場所です。住所を入れると地図と「Googleマップで開く」ボタンが表示されます。")
    with st.form("adm_access_form"):
        name = st.text_input("施設名", value=setting(data, "access_name"))
        address = st.text_input("住所", value=setting(data, "access_address"))
        note = st.text_area("補足（任意・駐車場や入口など）", value=setting(data, "access_note"), height=90,
                            placeholder="例: 駐車場は体育館横にあります。体育館シューズをお持ちください。")
        save = st.form_submit_button("保存", type="primary", width="stretch")
    if save:
        for key, value in (("access_name", name.strip()), ("access_address", address.strip()), ("access_note", note.strip())):
            save_setting(data, key, value)
        st.session_state["flash"] = "場所の情報を保存しました。"
        st.rerun()
    st.caption("施設名と住所を両方空にして保存すると、トップには表示されません。")
    if st.button("初期の内容に戻す", key="adm_access_reset"):
        _delete("settings", set(ACCESS_DEFAULT))
        st.session_state["flash"] = "場所の情報を初期の内容に戻しました。"
        st.rerun()


def admin_theme(data: dict) -> None:
    st.caption("「使い方」の下に出る「テーマ」の欄を編集できます。「 」で囲んだ言葉にはオレンジのマーカーがつきます。")
    with st.form("adm_theme_form"):
        title = st.text_input("タイトル", value=setting(data, "theme_title"))
        body = st.text_area("本文（改行はそのまま表示・絵文字OK）", value=setting(data, "theme_body"), height=170)
        save = st.form_submit_button("保存", type="primary", width="stretch")
    if save:
        for key, value in (("theme_title", title.strip()), ("theme_body", body.strip())):
            save_setting(data, key, value)
        st.session_state["flash"] = "テーマを保存しました。"
        st.rerun()
    md("**現在の表示**")
    with st.container(border=True):
        md(theme_html(title, body))
    st.caption("タイトルと本文を両方空にして保存すると、トップには表示されません。")
    if st.button("初期の文に戻す", key="adm_theme_reset"):
        _delete("settings", set(THEME_DEFAULT))
        st.session_state["flash"] = "テーマを初期の文に戻しました。"
        st.rerun()


def admin_attendance(data: dict) -> None:
    if not data["events"]:
        st.info("練習会がありません。")
        return
    labels = {e["id"]: f"{e['date']} {e['title']}" for e in data["events"]}
    upcoming = [e["id"] for e in data["events"] if e["date"] >= today()]
    ids = list(reversed([e["id"] for e in data["events"]]))
    sel = st.selectbox("練習会", ids, format_func=labels.get, key="adm_att_sel",
                       index=ids.index(upcoming[0]) if upcoming else 0)
    members = {m["id"]: m for m in data["members"]}
    for a in [a for a in data["attendance"] if a["event_id"] == sel]:
        m = members.get(a["member_id"])
        if not m:
            continue
        c1, c2, c3 = st.columns([3, 2, 1])
        c1.write(f"{ {'attending': '🟠', 'watch': '👀'}.get(a['status'], '⚪') } {m['name']}"
                 + ("（見学）" if a["status"] == "watch" else ""))
        other = "absent" if a["status"] == "attending" else "attending"
        if c2.button("不参加にする" if other == "absent" else "参加にする", key=f"adm_flip_{a['id']}"):
            if set_status(sel, m["id"], other, by="管理者が変更") == "full":
                st.session_state["flash_warn"] = "定員に達しているため、参加にできませんでした。"
            st.rerun()
        if c3.button("🗑", key=f"adm_attdel_{a['id']}"):
            set_status(sel, m["id"], None, by="管理者が削除")
            st.rerun()
    st.divider()
    st.write("**代理で参加登録**（電話やLINEで連絡をくれた方など）")
    name = st.text_input("お名前", key="adm_proxy_name")
    if st.button("参加で登録", key="adm_proxy_add") and name.strip():
        m = next((m for m in data["members"] if norm(m["name"]) == norm(name)), None)
        mid = m["id"] if m else add_member(name)
        set_status(sel, mid, "attending", by="管理者が代理で登録")
        st.rerun()


def joined_label(created_at: str) -> str:
    """登録した日時（例：2026/11/03（火）登録）。"""
    try:
        d = datetime.fromisoformat(created_at)
    except ValueError:
        return ""
    return f"{d:%Y/%m/%d}（{WEEKDAYS[d.weekday()][0]}）登録"


KYOUKA_LINE_KEY = "kyouka_line_url"
# YAME PICK ステップアップメンバーのグループLINE（管理者メニューで別のリンクを保存すると、そちらを使う）
KYOUKA_LINE_DEFAULT = "https://line.me/ti/g/gWB_5UZ4px"


def kyouka_line_url(data: dict) -> str:
    row = find(data["settings"], KYOUKA_LINE_KEY)
    return ((row["value"] if row else "").strip()) or KYOUKA_LINE_DEFAULT


def is_stepup_event(ev: dict) -> bool:
    """ステップアップDAY（種類で選んだもの、またはタイトルに「ステップアップ」「ガチ」と入っているもの）。"""
    return ev.get("kind") == "gachi" or any(w in (ev.get("title") or "") for w in ("ステップアップ", "ガチ"))


def can_see_kyouka_line(data: dict, me: dict | None) -> bool:
    """YAME PICK ステップアップメンバーのグループLINEを見せる人：ステップアップDAYに「参加する」を押したことがある人（と管理者）。"""
    if st.session_state.get("is_admin") or (me and me["id"] in admin_member_ids(data)):
        return True  # 管理者（👑 管理者、または管理者パスワードで入った人）にはいつも見せる
    if not me:
        return False
    stepup = {e["id"] for e in data["events"] if is_stepup_event(e)}
    return any(a["member_id"] == me["id"] and a["status"] == "attending" and a["event_id"] in stepup
               for a in data["attendance"])


def render_kyouka_line(data: dict, me: dict | None) -> None:
    url = kyouka_line_url(data)
    if not url or not can_see_kyouka_line(data, me):
        return
    md(f'''<div class="pk-kyouka">
  <div class="pk-kyouka-t">💪 YAME PICK ステップアップメンバー</div>
  <div class="pk-kyouka-s">ステップアップDAYに参加した方へのご案内です。<br>上達・試合を目指す仲間のグループLINEで、こんな情報をお届けします。</div>
  <ul class="pk-kyouka-l">
    <li><b>🤝 合同練習・合同試合</b><span>他のクラブとの練習会や交流試合のお知らせ</span></li>
    <li><b>⚡ 急な練習日のお知らせ</b><span>当日決まった練習など、急な日程もいち早く</span></li>
    <li><b>🏆 参加できる大会・試合</b><span>エントリーできる大会や試合のご案内</span></li>
  </ul>
  <a class="pk-kyouka-b" href="{esc(url)}" target="_blank" rel="noopener"><span>LINE</span>グループに参加する</a>
</div>''')


def admin_kyouka_line(data: dict) -> None:
    with st.expander("💪 YAME PICK ステップアップメンバー（グループLINEのリンク）", key="adm_kyouka"):
        st.caption("ステップアップDAYに「参加する」を押したことがある人（と管理者）のトップページに、参加ボタンが出ます。"
                   "LINEのグループ →「≡」→「招待」→「リンクで招待」→「コピー」で出てくるアドレスを貼ってください。")
        cur = kyouka_line_url(data)
        url = st.text_input("招待リンク", value=cur, key="adm_kyouka_url", placeholder="https://line.me/R/ti/g/...")
        c1, c2 = st.columns(2)
        if c1.button("保存", type="primary", key="adm_kyouka_save", width="stretch"):
            url = url.strip()
            if url and not url.startswith("https://line.me/"):
                st.warning("LINEの招待リンク（https://line.me/ で始まるアドレス）を貼ってください。")
            else:
                save_setting(data, KYOUKA_LINE_KEY, url)
                st.session_state["flash"] = "YAME PICK ステップアップメンバーのグループLINEのリンクを保存しました。" if url else "最初のリンクに戻しました。"
                st.rerun()
        if cur != KYOUKA_LINE_DEFAULT and c2.button("最初のリンクに戻す", key="adm_kyouka_del", width="stretch"):
            save_setting(data, KYOUKA_LINE_KEY, "")
            st.session_state["flash"] = "最初のリンクに戻しました。"
            st.rerun()
        n = sum(can_see_kyouka_line(data, m) for m in data["members"] if not m["family_of"])
        st.caption(f"今このボタンが見える人：{n}人")


def admin_gachi(data: dict) -> None:
    ids = gachi_ids(data)
    with st.expander(f"💪 ガチ枠のメンバー（{len(ids)}人）", key="adm_gachi"):
        st.caption("ここで選んだ人にだけ、「💪 ガチ枠の人だけに表示する」にした練習会（ガチ練・ガチ試合）が表示されます。"
                   "選んでいない人には表示されません（管理者にはいつも表示されます）。")
        members = sorted(data["members"], key=lambda m: m["created_at"])
        label = {m["id"]: m["name"] + fam_label(data, m) for m in members}
        with st.form("adm_gachi_form", border=False):
            sel = st.multiselect("ガチ枠に入れる人（名前を選ぶ・入力して探せます）", [m["id"] for m in members],
                                 default=[m["id"] for m in members if m["id"] in ids], format_func=lambda i: label.get(i, i),
                                 placeholder="名前を選んでください")
            ok = st.form_submit_button("保存", type="primary", width="stretch")
        if ok:
            save_setting(data, GACHI_KEY, ",".join(sel))
            st.session_state["flash"] = f"ガチ枠のメンバーを保存しました（{len(sel)}人）。"
            st.rerun()


def admin_levels(data: dict) -> None:
    lvs = member_levels(data)
    members = sorted(data["members"], key=lambda m: m["created_at"])
    cur = {m["id"]: skill_of(data, m, lvs) for m in members}
    n = {v: sum(x == v for x in cur.values()) for v in (1, 2, 3)}
    with st.expander(f"🏷 レベル（初級 {n[1]}・中級 {n[2]}・上級 {n[3]}人）🔒管理者だけ", key="adm_levels"):
        st.caption("ここで決めたレベルは管理者にだけ表示されます（一般の方には見えません）。"
                   "練習会の参加者の名前に「初・中・上」の印がつき、「⚡ この参加者で対戦表をつくる」で対戦表にもそのまま入ります。"
                   "はじめて参加の人（新しく登録した人・まだ参加したことがない人）は、自動で初級になります。")
        label = {m["id"]: m["name"] + fam_label(data, m) for m in members}
        with st.form("adm_levels_form", border=False):
            sel = {}
            for v, icon in ((3, "🟠"), (1, "🟢")):
                sel[v] = st.multiselect(f"{icon} {LEVEL_NAMES[v]}の人", [m["id"] for m in members],
                                        default=[m["id"] for m in members if cur[m["id"]] == v],
                                        format_func=lambda i: label.get(i, i), placeholder="名前を選んでください",
                                        key=f"adm_lv_{v}")
            st.caption("🟡 どちらにも入れなかった人は中級です。")
            ok = st.form_submit_button("保存", type="primary", width="stretch")
        if ok:
            both = set(sel[1]) & set(sel[3])
            if both:
                st.warning("上級と初級の両方に入っている人がいます：" + "、".join(label[i] for i in both))
            else:
                # どちらにも入れなかった人は中級として保存（はじめての人が自動で初級にもどらないように）
                mid = [m["id"] for m in members if m["id"] not in sel[1] and m["id"] not in sel[3]
                       and (m["id"] in lvs or cur[m["id"]] != 2)]
                val = ",".join([f"{i}:3" for i in sel[3]] + [f"{i}:1" for i in sel[1]] + [f"{i}:2" for i in mid])
                save_setting(data, LEVEL_KEY, val)
                st.session_state["flash"] = f"レベルを保存しました（上級 {len(sel[3])}人・初級 {len(sel[1])}人）。"
                st.rerun()


def admin_genders(data: dict) -> None:
    """男性・女性（管理者だけ）。まだ決めていない人だけを並べ、「男性」「女性」を押すとすぐ保存されて一覧から消える。"""
    members = sorted(data["members"], key=lambda m: m["created_at"])
    label = {m["id"]: m["name"] + fam_label(data, m) for m in members}
    unset = [m for m in members if m.get("gender") not in ("m", "w")]
    done = [m for m in members if m.get("gender") in ("m", "w")]
    nm = sum(m.get("gender") == "m" for m in done)
    with st.expander(f"👫 男性・女性（未設定 {len(unset)}人）🔒管理者だけ", key="adm_genders"):
        st.caption("まだ決めていない人だけが並んでいます。「男性」「女性」を押すとすぐ保存され、この一覧から消えます。"
                   "ここで決めた男女は管理者にだけ表示され、対戦表の男女にもそのまま入ります。")
        if not unset:
            st.success("全員の男性・女性が決まっています 🎉")
        for m in unset:
            row = st.container(horizontal=True, gap="small", wrap=False, vertical_alignment="center", key=f"gdrow_{m['id']}")
            row.markdown(f"<div class='fam-name'>{esc(label[m['id']])}</div>", unsafe_allow_html=True)
            for code in ("m", "w"):
                if row.button(GENDER_NAME[code], key=f"gd_{code}_{m['id']}", width="content"):
                    _update("members", m["id"], {"gender": code})
                    st.session_state["flash"] = f"{m['name']} さんを{GENDER_NAME[code]}にしました"
                    st.rerun()
        if done:
            md(f"**設定ずみ：男性 {nm}人・女性 {len(done) - nm}人**")
            with st.form("adm_gd_fix", border=False):
                who = st.selectbox("設定ずみの人を直す", [m["id"] for m in done], index=None, placeholder="名前を選んでください",
                                   format_func=lambda i: f"{label[i]}（{GENDER_NAME[find(data['members'], i)['gender']]}）")
                to = st.radio("直したあと", ["男性", "女性", "未設定にもどす"], horizontal=True, index=None)
                ok = st.form_submit_button("直す", width="stretch")
            if ok and who and to:
                _update("members", who, {"gender": GENDER_CODE.get(to, "")})
                st.session_state["flash"] = f"{find(data['members'], who)['name']} さんを{to.replace('にもどす', '')}にしました"
                st.rerun()


def admin_members(data: dict) -> None:
    admin_gachi(data)
    admin_levels(data)
    admin_genders(data)
    admin_kyouka_line(data)
    st.caption("👑 管理者にした人がログインしているときだけ、画面下に管理者メニューが表示されます"
               "（管理者が1人もいないときは全員に表示）。")
    st.caption("好きな数字を忘れた方は「数字をリセット」してください。次にログインするときに新しい数字を設定できます。")
    st.caption("📅 はアプリに登録した日です（登録が古い順に並んでいます）。")
    admins = admin_member_ids(data)
    members = sorted(data["members"], key=lambda m: m["created_at"])
    for m in members:
        c1, c2, c4, c3 = st.columns([3, 1.6, 1.8, 0.7], vertical_alignment="center")
        fam = fam_label(data, m)
        pin_note = "" if m["family_of"] else ("　🔢数字あり" if m["pin_hash"] else "　（数字未設定）")
        crown = "👑 " if m["id"] in admins else ""
        c1.write(f"{crown}{m['name']}{fam}　参加{play_count(data, m['id'])}回{pin_note}")
        if joined := joined_label(m.get("created_at", "")):
            src = source_label(m)
            c1.caption(f"📅 {joined}" + (f"　🗣 {src}" if src else ""))
        if st.session_state.get("adm_edit_member") == m["id"]:
            with st.form(f"adm_prof_{m['id']}", border=True):
                md(f"**✏️ {esc(m['name'])} さんの紹介者・お名前を直す**")
                nr = st.text_input("紹介してくれた人", value=m.get("referrer", ""), max_chars=20, key=f"adm_ref_{m['id']}")
                nn = st.text_input("お名前（表示名）", value=m["name"], max_chars=20, key=f"adm_name_{m['id']}")
                b1, b2 = st.columns(2)
                ok = b1.form_submit_button("保存", type="primary", width="stretch")
                ng = b2.form_submit_button("やめる", width="stretch")
            if ok:
                err = update_profile(m["id"], nn, nr)
                if err:
                    st.warning(err)
                else:
                    st.session_state.pop("adm_edit_member", None)
                    st.session_state["flash"] = f"{nn.strip()} さんの登録内容を直しました。"
                    st.rerun()
            if ng:
                st.session_state.pop("adm_edit_member", None)
                st.rerun()
        elif c1.button("✏️ 紹介者・名前を直す", key=f"adm_edit_{m['id']}"):
            st.session_state["adm_edit_member"] = m["id"]
            for k in (f"adm_ref_{m['id']}", f"adm_name_{m['id']}"):
                st.session_state.pop(k, None)  # 開くたびに今の登録内容から始める
            st.rerun()
        # アプリの記録では初めてでも、実際は前に参加したことがある人は「参加経験あり」にして 🔰初 マークを消す
        exp = experienced_ids(data)
        if m["id"] in exp:
            if c1.button("🔰 初参加マークを戻す", key=f"adm_exp_{m['id']}", help="初参加として扱うように戻す"):
                save_setting(data, EXPERIENCED_KEY, ",".join(sorted(exp - {m["id"]})))
                st.session_state["flash"] = f"{m['name']} さんを初参加の扱いに戻しました。"
                st.rerun()
        elif c1.button("✔ 参加経験あり（初参加マークを消す）", key=f"adm_exp_{m['id']}",
                       help="前に参加したことがある人の「初」マークを消し、参加費も2回目以降の金額で計算します"):
            save_setting(data, EXPERIENCED_KEY, ",".join(sorted(exp | {m["id"]})))
            st.session_state["flash"] = f"{m['name']} さんの初参加マークを消しました。"
            st.rerun()
        if not m["family_of"]:  # 家族は自分でログインしないので管理者にはできない
            if m["id"] in admins:
                if c4.button("管理者を外す", key=f"adm_role_{m['id']}", width="stretch"):
                    set_admin(data, m["id"], False)
                    st.session_state["flash"] = f"{m['name']} さんを管理者から外しました。"
                    st.rerun()
            elif c4.button("👑 管理者にする", key=f"adm_role_{m['id']}", width="stretch"):
                set_admin(data, m["id"], True)
                st.session_state["flash"] = f"{m['name']} さんを管理者にしました。"
                st.rerun()
        # 数字を忘れた人用：空にすると、次のログイン時に新しい数字を設定できる
        if m["pin_hash"] and c2.button("数字をリセット", key=f"adm_pin_{m['id']}", width="stretch"):
            _update("members", m["id"], {"pin_hash": ""})
            st.session_state["flash"] = f"{m['name']} さんの数字をリセットしました。次のログインで新しい数字を設定できます。"
            st.rerun()
        if c3.button("🗑", key=f"adm_memdel_{m['id']}"):
            st.session_state["confirm_member_del"] = m["id"]
            st.rerun()
        if st.session_state.get("confirm_member_del") == m["id"]:
            fam_n = len(family_of(data, m["id"]))
            extra = f"（家族として登録した {fam_n} 人は残ります）" if fam_n else ""
            st.warning(f"⚠️ **{m['name']}** さんを削除しますか？ 出欠の記録も消えて、元に戻せません。{extra}")
            d1, d2 = st.columns(2)
            if d1.button("削除する", type="primary", key=f"adm_memdel_ok_{m['id']}", width="stretch"):
                _delete("attendance", {m["id"]}, col="member_id")
                _delete("members", {m["id"]})
                st.session_state.pop("confirm_member_del", None)
                st.session_state["flash"] = f"{m['name']} さんを削除しました。"
                st.rerun()
            if d2.button("やめる", key=f"adm_memdel_ng_{m['id']}", width="stretch"):
                st.session_state.pop("confirm_member_del", None)
                st.rerun()


def admin_csv(data: dict) -> None:
    members = {m["id"]: m for m in data["members"]}
    events = {e["id"]: e for e in data["events"]}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["日付", "練習会", "名前", "出欠", "初参加", "きっかけ", "紹介者", "更新日時"])
    for a in sorted(data["attendance"], key=lambda a: (events.get(a["event_id"], {}).get("date", ""), a["updated_at"])):
        e, m = events.get(a["event_id"]), members.get(a["member_id"])
        if e and m:
            w.writerow([e["date"], e["title"], m["name"], {"attending": "参加", "watch": "見学"}.get(a["status"], "不参加"),
                        "○" if a["status"] == "attending" and is_first_time(data, m["id"], e) else "",
                        m["source"], m["referrer"], a["updated_at"]])
    st.download_button("📥 出欠一覧（CSV）", buf.getvalue().encode("utf-8-sig"),
                       file_name="pikkurume_attendance.csv", mime="text/csv", on_click="ignore")


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title="YAME PICK 参加確認", page_icon=os.path.join(LOGO_DIR, "logo.png"), layout="centered")
    md(CSS)
    try:
        data = load_data()
    except (KeyError, FileNotFoundError):
        items = "".join(f"\n- {m}" for m in missing_settings())
        st.error("Google スプレッドシートの設定が見つかりません。Streamlit Cloud の Settings → Secrets に"
                 f"次の項目を追加してください（secrets.toml.example 参照）。{items}")
        st.stop()
    except json.JSONDecodeError:
        st.error("gcp_service_account_json の貼り付け方が正しくありません。JSON ファイルの中身を "
                 "`'''` と `'''` の間に、最初の { から最後の } まで丸ごと貼り付けてください。")
        st.stop()
    except gspread.exceptions.SpreadsheetNotFound:
        st.error("スプレッドシートが見つかりません。URLと、サービスアカウントへの共有（編集者）を確認してください。")
        st.stop()
    except gspread.exceptions.APIError as e:
        show_api_error(e)
        st.stop()

    try:
        render_page(data)
    except gspread.exceptions.APIError as e:
        show_api_error(e)


def show_api_error(e: gspread.exceptions.APIError) -> None:
    if e.response.status_code == 429:
        st.warning("ただいま混み合っています 🙏 1分ほど待ってから、もう一度お試しください。")
    else:
        st.error(f"Google スプレッドシートとの通信でエラーが起きました。少し待ってから再読み込みしてください。（{e}）")


LIVE_REFRESH = 20  # 秒。参加者・スタンプ・感想を自動で最新にする間隔


@st.fragment(run_every=LIVE_REFRESH)
def live_section(me: dict | None) -> None:
    """カレンダー・練習会の予定・感想は、開いたままでも20秒ごとに最新にする（この部分だけ入れ替える）。
    データの読み込みは全員で共有して15秒に1回までなので、開いている人が多くても読み込み回数は増えない。"""
    data = public_view(load_data(), me)
    render_calendar(data, me)
    render_events(data, me)
    render_feedback(data, me)


NOTE_MAX = 60  # 1項目の最大文字数
NOTE_EXAMPLES = ["サーブは手の角度90度", "ボレーは振り抜かずに前に押す", "ショットは前方で打つ", "真ん中を意識して打つ"]


def render_my_page(data: dict, me: dict | None) -> None:
    """トップの「自分ノート」：練習や試合で意識することのメモ。本人にだけ表示。"""
    if not me:
        return
    with st.container(key="mypage"):
        notes = sorted((n for n in data["notes"] if n["member_id"] == me["id"]), key=lambda n: (n["done"] == "1", n["created_at"]))
        open_n = sum(n["done"] != "1" for n in notes)
        # 見出しは固定（文字が変わると開いた状態がリセットされるため）。数は中に出す
        with st.expander(f"✍️ {me['name']} さんの自分ノート（意識すること）", key="my_notes", on_change="rerun"):
            st.caption(f"意識中 {open_n}個・できた {len(notes) - open_n}個。練習や試合で意識したいことをメモしておけます。"
                       "自分にしか見えません。できるようになったらチェックを入れよう ✅")
            if not notes:
                md('<div class="pk-my-empty">まだメモはありません。たとえば…<br>' +
                   "".join(f"・{esc(x)}<br>" for x in NOTE_EXAMPLES[:3]) + "</div>")
            for n in notes:
                done = n["done"] == "1"
                # できた項目は「✓」＋取り消し線。チェックボックスで切り替え、🗑 で消す
                row = st.container(horizontal=True, gap="small", wrap=False, vertical_alignment="center",
                                   key=f"noterow_{'ok' if done else 'go'}_{n['id']}")
                checked = row.checkbox(n["body"], value=done, key=f"note_done_{n['id']}")
                if checked != done:
                    _update("notes", n["id"], {"done": "1" if checked else ""})
                    st.rerun()
                if row.button("🗑", key=f"note_del_{n['id']}", help="このメモを消す"):
                    _delete("notes", {n["id"]})
                    st.rerun()
            with st.form("note_add", clear_on_submit=True, border=False):
                c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
                body = c1.text_input("意識すること", max_chars=NOTE_MAX, label_visibility="collapsed",
                                     placeholder="例：サーブは手の角度90度")
                add = c2.form_submit_button("＋ 追加", width="stretch")
            if add and body.strip():
                _append("notes", {"id": new_id(), "member_id": me["id"], "body": body.strip(), "done": "",
                                  "created_at": now().isoformat(timespec="seconds")})
                st.rerun()


def render_page(data: dict) -> None:
    me = current_member(data)
    if me and not me["pin_hash"] and not me["family_of"]:
        # 数字なしで登録した人（数字機能が無かった頃・管理者のリセット後）は、
        # 登録フォームでお名前と好きな数字を一緒に登録し直してもらう
        sign_out()
        st.session_state["need_pin"] = me["name"]
        me = None
    remember_login(me)
    pull_to_refresh()
    handle_taisen_share(data, me)  # 対戦表のページの「📲 アプリにのせる」から来たとき
    full, data = data, public_view(data, me)  # ガチ枠の練習会は、ガチ枠の人と管理者だけに見せる
    render_hero(data, me)
    render_taisen_top(data, me)  # のせた対戦表（自分ノートの上）
    render_my_page(data, me)
    if any(is_done(e) for e in data["events"]):  # 感想の欄へ飛ぶ目立つボタン
        md('<a class="pk-voice-jump" href="#sec-voice">🎉 参加した感想をぜひ教えてください <span>▼</span></a>')
    if not me:  # 使い方は、はじめて名前を登録する人（ログイン前）にだけ見せる
        render_howto(data)
    md(HERO_INFO_HTML)
    render_nav(data, me)
    if msg := st.session_state.pop("flash", None):
        st.toast(msg, icon="🎉")
    if msg := st.session_state.pop("flash_warn", None):
        st.toast(msg, icon="⚠️")
    if not me:
        render_login()
    render_inquiry_alert(data, me)
    render_replies(data, me)
    render_news(data)
    live_section(me)
    render_access(data)
    render_gallery(data)
    render_rules()
    render_line()
    # ステップアップメンバーのグループLINEの案内は出さない（render_kyouka_line は残してあるので、戻すときはここで呼ぶ）
    render_contact(data, me)
    md(f'<div class="pk-insta-row pk-insta-bottom">{instagram_link("Instagram でもっと見る")}</div>')  # いちばん下
    render_admin(full, me)


if __name__ == "__main__":
    main()
