/**
 * YAME PICK 練習メニュー ⇔ スプレッドシートの「窓口」
 *
 * 使い方（大元のスプレッドシートで1回だけ）
 *  1. スプレッドシートを開く →「拡張機能」→「Apps Script」
 *  2. 最初から入っている文字を全部消して、このファイルの中身を全部貼り付ける
 *  3. 下の EDIT_PASSWORD を、編集する人だけが知っている合言葉に書きかえる
 *  4. 右上「デプロイ」→「新しいデプロイ」→ 種類「ウェブアプリ」
 *       次のユーザーとして実行：自分 ／ アクセスできるユーザー：全員
 *  5. 「デプロイ」→ 許可を求められたら自分のアカウントで許可
 *  6. 表示された「ウェブアプリのURL」（…/exec で終わる）をコピーして知らせる
 *
 * 読み込みは誰でもでき、書き込みは合言葉を知っている人だけができます。
 * 書き込みのたびに「renshu_log」シートに中身をそのまま残すので、前の内容に戻すこともできます。
 */
const EDIT_PASSWORD = "ここを合言葉に書きかえる";
const SHEET = "renshu";
const LOG_SHEET = "renshu_log";

function sheet_(name, header) {
  const ss = SpreadsheetApp.getActive();
  let sh = ss.getSheetByName(name);
  if (!sh) { sh = ss.insertSheet(name); sh.appendRow(header); }
  return sh;
}

function json_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

// 読み込み：記録している練習メニューを全部返す
function doGet() {
  const sh = sheet_(SHEET, ["id", "value", "updated"]);
  const rows = {};
  sh.getDataRange().getValues().slice(1).forEach(r => { if (r[0]) rows[r[0]] = {value: String(r[1]), updated: Number(r[2]) || 0}; });
  return json_({ok: true, rows: rows});
}

// 書き込み：合言葉が合っているときだけ記録する
function doPost(e) {
  let body;
  try { body = JSON.parse(e.postData.contents); } catch (err) { return json_({ok: false, error: "bad"}); }
  if (body.pass !== EDIT_PASSWORD) return json_({ok: false, error: "pass"});
  if (body.check) return json_({ok: true});
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const sh = sheet_(SHEET, ["id", "value", "updated"]);
    const log = sheet_(LOG_SHEET, ["日時", "id", "value"]);
    const now = Date.now();
    const vals = sh.getDataRange().getValues();
    const idx = {};
    vals.forEach((r, i) => { if (i > 0 && r[0]) idx[r[0]] = i + 1; });
    (body.rows || []).forEach(r => {
      const row = [String(r.id), String(r.value), now];
      if (idx[r.id]) sh.getRange(idx[r.id], 1, 1, 3).setNumberFormat("@").setValues([row]);
      else { sh.appendRow(row); idx[r.id] = sh.getLastRow(); }
      log.appendRow([new Date(), String(r.id), String(r.value)]);
    });
    (body.remove || []).map(id => idx[id]).filter(Boolean).sort((a, b) => b - a).forEach(n => sh.deleteRow(n));
    return json_({ok: true, updated: now});
  } finally {
    lock.releaseLock();
  }
}
