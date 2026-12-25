// アラートの表示。ダッシュボード・表のページ・大型表示で共通に使う。
// window.MonitorAlerts として公開する。core.js(MonitorCore)の後に読み込む。
//
// 使い方:
//   const ui = MonitorAlerts.create(bannerElement, opts);
//   ui.update(payload.alerts);   // いま出ているすべてのアラート
//
// アラート 1 件の形(/api/alerts・ビューの応答・SSE で同じ):
//   { view, view_title, column, level, message, count }
//
// 1 件を 1 行に、重い順に描く: 重大さの絵と言葉 | 文と件数 | もとの画面へのリンク。
// 6 行目からは「ほか N 件を見る」にたたむ。
//   opts.view            … このページが表示しているビュー。その行にはリンクを付けない
//   opts.links === false … リンクにせず、画面の名前だけを書く(大型表示)
//
// バナーはライブリージョン(テンプレートで aria-live="polite")。critical を含む間は
// role="alert"(割り込みで読み上げ)にする。内容が前回と同じなら DOM を触らない
// (更新のたびに同じアラートが読み上げ直されないように)。
// ライブリージョンは中身が変わる前からアクセシビリティツリーに居る必要がある
// (display:none から表示に変わった領域の中身は polite では読み上げられない)。
// そのためアラートが無い間も hidden にはせず、is-empty で見えなく・場所を取らなくする。

(function () {
  "use strict";

  const Core = window.MonitorCore;

  // 重大さと、画面に出す言葉(設定ページの選択肢も同じ)。重い順
  const LEVELS = [
    ["critical", "重大"],
    ["warning", "注意"],
    ["info", "お知らせ"],
  ];
  const WORDS = Object.fromEntries(LEVELS);
  const MAX_ROWS = 5;

  function bySeverity(alerts) {
    return LEVELS.flatMap((level) => alerts.filter((a) => a.level === level[0]));
  }

  // children の文字列は、HTML ではなく文字として入る
  function make(tag, className, ...children) {
    const node = document.createElement(tag);
    node.className = className;
    node.append(...children);
    return node;
  }

  function makeRow(alert, opts) {
    const row = make(
      "li",
      "alert-item level-" + alert.level,
      make("span", "alert-level", Core.icon(alert.level), WORDS[alert.level]),
      make("span", "alert-text", alert.message + " ", make("span", "alert-count", alert.count + " 件"))
    );
    if (opts.links === false) {
      row.append(make("span", "alert-source", alert.view_title));
    } else if (alert.view !== opts.view) {
      const link = make("a", "alert-source", alert.view_title);
      link.href = Core.url("/table/" + encodeURIComponent(alert.view));
      row.append(link);
    }
    return row;
  }

  // ブラウザ通知(許可済みのときだけ)。
  function notify(alert) {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    new Notification("異常検知", { body: alert.message });
  }

  function alertKey(alert) {
    return alert.view + ":" + alert.column + ":" + alert.message;
  }

  function create(bannerEl, opts) {
    opts = opts || {};
    // null = 初回描画前。ページを開いた時点で既に継続中のアラートはバナー表示のみとし、
    // 表示後に「増えた」アラートだけをブラウザ通知の対象にする。
    let known = null;
    let shown = null; // 描画中の内容

    function render(alerts) {
      const content = JSON.stringify(alerts);
      if (content === shown) return;
      shown = content;

      const critical = alerts.some((a) => a.level === "critical");
      bannerEl.className = "alert-banner" + (alerts.length ? "" : " is-empty");
      if (critical) bannerEl.setAttribute("role", "alert");
      else bannerEl.removeAttribute("role");
      bannerEl.setAttribute("aria-live", critical ? "assertive" : "polite");

      const rows = alerts.map((a) => makeRow(a, opts));
      const folded = rows.splice(MAX_ROWS);
      const wasOpen = bannerEl.querySelector("details[open]") !== null;
      bannerEl.replaceChildren();
      if (rows.length) bannerEl.append(make("ul", "alert-rows", ...rows));
      if (folded.length) {
        const summary = document.createElement("summary");
        summary.textContent = "ほか " + folded.length + " 件を見る";
        const more = make("details", "alert-more", summary, make("ul", "alert-rows", ...folded));
        more.open = wasOpen; // 開いて読んでいる途中に、件数の更新で閉じない
        bannerEl.append(more);
      }
      bannerEl.hidden = false; // 空のライブリージョンとしても残す(上の説明)
    }
    render([]);

    function update(alerts) {
      alerts = bySeverity(alerts || []);
      render(alerts);

      // 新規アラートが増えていれば、一番重いものをブラウザ通知(初回描画は対象外)。
      // 音は鳴らさない(現場の要望によりアラーム音は廃止。表示と通知のみ)。
      const fresh = known && alerts.find((a) => known.indexOf(alertKey(a)) === -1);
      if (fresh) notify(fresh);
      known = alerts.map(alertKey);
    }

    return { update: update };
  }

  // 通知許可はロード時に勝手に要求せず、ユーザー操作(明示ボタン)を起点にする(#U4)。
  // ロード直後の許可ダイアログは唐突で拒否されやすく、拒否されると以後通知不可になる。
  // permission が未決定のときだけ小さな「通知を有効化」ボタンを置き、クリックで要求する。
  function requestPermission() {
    if (!("Notification" in window) || Notification.permission !== "default") return;
    if (document.querySelector(".notify-enable-btn")) return; // 二重設置防止
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "notify-enable-btn";
    btn.textContent = "通知を有効化";
    btn.addEventListener("click", function () {
      Promise.resolve(Notification.requestPermission()).finally(function () {
        btn.remove();
      });
    });
    document.body.appendChild(btn);
  }

  window.MonitorAlerts = { LEVELS: LEVELS, create: create, requestPermission: requestPermission };
})();
