// ダッシュボード(トップページ)。
// アラートの行(#alert-banner)と最終更新の時刻(#status-bar)を /api/alerts から描き、グラフと表の
// カード(#dashboard-grid)を並べる。数字のカードは kpis.js が描く。
//
// #dashboard-config の JSON: { columns: int, views: [{name, title, chart, table, width}], kpis, alert_display }
//
// 取得は MonitorCore.poll(前回の取得が終わるまで次を始めない。失敗時は間隔を伸ばす)。
// 応答が前回と同じなら描き直さない(「最終更新」の時刻だけ進める)。
// core.js・alerts-ui.js・dashboard-cards.js の後に読み込む。

(function () {
  "use strict";

  var Core = window.MonitorCore;
  var config = JSON.parse(document.getElementById("dashboard-config").textContent);

  // ---- アラートと最終更新の時刻 --------------------------------------
  var statusBar = document.getElementById("status-bar");
  var interval = parseInt(statusBar.dataset.refreshInterval, 10);

  var noAlertsEl = document.getElementById("no-alerts"); // ルールが 1 つも無ければ、要素も無い
  var bannerEl = document.getElementById("alert-banner");
  var alertUi = window.MonitorAlerts.create(bannerEl, { display: config.alert_display });
  // 「出さない」設定のアラートが出ている間に、そのことだけを書く行
  var unshownEl = document.createElement("p");
  unshownEl.className = "no-alerts";
  unshownEl.hidden = true;
  bannerEl.after(unshownEl);
  var alertTracker = Core.tracker();
  var lastUpdate = ""; // 最後に成功した時刻(失敗中に時刻だけ進まないように)

  function setStatus(text, stale) {
    statusBar.textContent = text;
    statusBar.classList.toggle("stale", stale);
  }

  async function loadAlerts() {
    try {
      var body = await Core.getJson("/api/alerts", alertTracker);
      if (body !== Core.UNCHANGED) {
        var unshown = alertUi.update(body.alerts);
        unshownEl.textContent = "画面に出さない設定のアラートが " + unshown + " 件あります";
        unshownEl.hidden = !unshown;
        if (noAlertsEl) noAlertsEl.hidden = body.alerts.length > 0;
      }
    } catch (e) {
      // 取得・描画の失敗時は、出ているアラートを残しつつ stale を示す(#E9)。「アラートは
      // ありません」は、確かめられないので消す。描けなかった応答も次の取得で描き直す
      alertTracker.reset();
      if (noAlertsEl) noAlertsEl.hidden = true;
      setStatus("データを更新できません" + (lastUpdate && "(" + lastUpdate + ")"), true);
      return false;
    }
    lastUpdate = "最終更新 " + new Date().toLocaleTimeString("ja-JP", { hour12: false });
    setStatus(lastUpdate, false);
    return true;
  }

  // ---- グラフと表のカード --------------------------------------------
  function showCards(grid) {
    var cards = config.views.map(function (view) {
      var card = window.MonitorCards.create(view);
      card.node.dataset.width = view.width;
      grid.appendChild(card.node);
      return card;
    });
    grid.style.setProperty("--dash-columns", config.columns);
    window.MonitorCards.feed(grid, interval, () => cards);
  }

  // ---- 初期化 ---------------------------------------------------------
  function init() {
    Core.poll(loadAlerts, interval);
    var grid = document.getElementById("dashboard-grid"); // カードが 1 枚も無ければ、要素も無い
    if (grid) showCards(grid);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
