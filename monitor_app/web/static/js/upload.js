// CSV のアップロード(管理の機能)。upload.html のフォームを POST /api/upload/{table}
// (multipart/form-data)で送り、取り込みの結果を表示する。
//
// 依存する DOM(upload.html):
//   #upload-form                  … フォーム本体(file・mode・force)
//   #u-table option               … 取り込み先のテーブル。data-columns は列、data-key は主キー、
//                                   data-numbered は主キーの番号を自動で付けるか("true")
//   #u-columns / #u-same          … 選んだテーブルの列と、主キーが同じ行の扱いの表示先
//   #u-force-row / #u-force       … 入れ替えを断ったときに出す「それでも入れ替える」
//   #upload-result                … 結果の表示先
// 送信先の URL は MonitorCore.url で組む(サブパス配信対応。core.js が先に読み込まれる)。

(function () {
  "use strict";

  const form = document.getElementById("upload-form");
  if (!form) return;
  const Core = window.MonitorCore;
  const tableEl = document.getElementById("u-table");
  const columnsEl = document.getElementById("u-columns");
  const sameEl = document.getElementById("u-same");
  const fileEl = document.getElementById("u-file");
  const forceRow = document.getElementById("u-force-row");
  const forceEl = document.getElementById("u-force");
  const resultEl = document.getElementById("upload-result");
  const submitBtn = form.querySelector('[type="submit"]');
  const BY_ROW = / \d+行目: /; // 行ごとの警告(「items.csv 3行目: …」)
  const KINDS = { int: "整数", float: "数", bool: "true か false", date: "日付", datetime: "日時" };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function showTable() {
    const table = tableEl.selectedOptions[0].dataset;
    const auto = table.numbered === "true" ? "(" + table.key + " は、無ければ番号が自動で付きます)" : "";
    columnsEl.textContent = "取り込める列: " + table.columns + auto;
    sameEl.textContent = table.key + " が同じ行がもうあるときは、いまの行のままにします(上書きしません)";
  }

  function mode() {
    const checked = form.querySelector('input[name="mode"]:checked');
    return checked ? checked.value : "append";
  }

  function resetForce() {
    forceRow.hidden = true;
    forceEl.checked = false;
  }

  function list(lines) {
    const ul = el("ul", "upload-result__list");
    ul.append(...lines.map((line) => el("li", "", line)));
    return ul;
  }

  // lines は取り込んだ人が読むこと、record はサーバーを動かす人が読むこと(たたんでおく)
  function show(kind, title, lines, record) {
    resultEl.hidden = false;
    resultEl.className = "upload-result " + kind;
    resultEl.replaceChildren(el("p", "upload-result__title", title));
    if (lines && lines.length) resultEl.append(list(lines));
    if (record) {
      const details = el("details", "upload-result__record");
      details.append(el("summary", "", "くわしい記録(サーバーを動かす人向け)"), list(record));
      resultEl.append(details);
    }
  }

  function showLoginNeeded() {
    show("error", "ログインが必要です。管理者から受け取ったキーでログインしてください");
    const link = el("a", "", "ログインする");
    link.href = Core.url("/login?next=/upload");
    resultEl.appendChild(link);
  }

  function summarize(result, table) {
    const lines = [];
    if (result.duplicates) {
      lines.push(table.key + " が同じ行がもうあるため、足さなかった行: " + result.duplicates);
    }
    if (result.skipped) lines.push("空か、読めない値があるため、入れなかった行: " + result.skipped);
    const missing = result.missing.filter((column) => column !== table.key || table.numbered !== "true");
    if (missing.length) lines.push("CSV に無かった列: " + missing.join("、"));
    if (result.unknown.length) {
      lines.push("取り込み先に無いため、入れなかった列: " + result.unknown.join("、"));
    }
    const renamed = Object.keys(result.renamed);
    if (renamed.length) {
      lines.push("読み替えた列の名前: " + renamed.map((k) => k + " → " + result.renamed[k]).join("、"));
    }
    const rows = result.warnings.filter((w) => BY_ROW.test(w));
    return lines.concat(
      rows.map((w) => w.replace(/ を (\w+) に変換できません/, (_, kind) => " は" + KINDS[kind] + "として読めません"))
    );
  }

  // 上の行に言い直したことも、サーバーのログと同じ文のまま残す
  function record(result) {
    const rest = result.warnings.filter((w) => !BY_ROW.test(w));
    return ["文字コード: " + (result.encoding || "分かりません")].concat(rest);
  }

  tableEl.addEventListener("change", function () {
    showTable();
    resetForce();
  });
  fileEl.addEventListener("change", resetForce);
  form.querySelectorAll('input[name="mode"]').forEach(function (radio) {
    radio.addEventListener("change", resetForce);
  });
  showTable();

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    const name = tableEl.value;
    const table = tableEl.selectedOptions[0].dataset;
    const file = fileEl.files && fileEl.files[0];
    if (!file) {
      show("error", "CSV ファイルを選んでください");
      fileEl.focus();
      return;
    }
    if (
      mode() === "replace" &&
      !window.confirm("「" + name + "」のいまの行をすべて消して、CSV の行に入れ替えます。よろしいですか?")
    ) {
      return;
    }
    const data = new FormData();
    data.append("file", file);
    data.append("mode", mode());
    data.append("force", forceEl.checked ? "true" : "false");
    submitBtn.disabled = true;
    show("pending", "取り込んでいます…");
    try {
      const res = await fetch(Core.url("/api/upload/" + encodeURIComponent(name)), {
        method: "POST",
        body: data,
      });
      const body = await res.json().catch(function () {
        return {};
      });
      if (res.status === 401) {
        showLoginNeeded();
        return;
      }
      if (!res.ok) {
        show("error", "取り込めませんでした: " + Core.errorMessage(body, res.status));
        return;
      }
      const lines = summarize(body, table);
      if (body.refused) {
        forceRow.hidden = false;
        lines.push(
          "このまま入れ替えるときは、上の「CSV に無い列は空にして、入れ替える」を選んで、もう一度「取り込む」を押します"
        );
        show("error", "まだ入れ替えていません(いまの行はそのままです)", lines, record(body));
        return;
      }
      const replacing = body.mode === "replace";
      if (!body.inserted && (replacing || !body.duplicates)) {
        lines.push("CSV に、入れられる行がありませんでした");
        show("error", replacing ? "入れ替えていません(いまの行はそのままです)" : "1 行も足していません", lines, record(body));
        return;
      }
      resetForce();
      const to = "「" + body.table + "」";
      const rows = body.inserted + " 行";
      const done = replacing ? to + "を、CSV の " + rows + "に入れ替えました" : to + "に " + rows + "足しました";
      show("ok", done + "(" + body.file + ")", lines, record(body));
      form.reset();
      tableEl.value = name;
      showTable();
    } catch (e) {
      show("error", "サーバーにつながりません");
    } finally {
      submitBtn.disabled = false;
    }
  });
})();
