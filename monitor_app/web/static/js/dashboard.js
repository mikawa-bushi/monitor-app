// ダッシュボード(トップページ)。
// アラートの行(#alert-banner)を /api/alerts から描き、グラフと表のカード(#dashboard-grid)を並べる。
// 数字のカード(#kpi-grid)は kpis.js が描く。その 3 つの、最終更新の時刻を書く(#status-bar)。
//
// #dashboard-config の JSON: { columns: int, views: [{name, title, chart, table, width}], kpis, alert_display }
//
// 取得は MonitorCore.poll(前回の取得が終わるまで次を始めない。失敗時は間隔を伸ばす)。
// 応答が前回と同じなら描き直さない。
// core.js・alerts-ui.js・dashboard-cards.js の後に読み込む。

(function () {
  "use strict";

  var Core = window.MonitorCore;
  var config = JSON.parse(document.getElementById("dashboard-config").textContent);

  // ---- アラート --------------------------------------------------------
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
      // 出ているアラートは残す(#E9)。「アラートはありません」は、確かめられないので消す。
      // 描けなかった応答も、次の取得で描き直す
      alertTracker.reset();
      if (noAlertsEl) noAlertsEl.hidden = true;
      throw e;
    }
  }

  // ---- 最終更新の時刻 --------------------------------------------------
  // アラート・数字・グラフと表は、別々に取得する。いちばん古いものの時刻を書く(どれかを取れない
  // 間に、時刻だけが進まないように)。class と data-updated は、MonitorCore.poll と、カードには
  // MonitorCards.feed が付ける
  function watchUpdates(areas) {
    function show() {
      var stale = areas.some((area) => area.classList.contains("stale"));
      var oldest = Math.min(...areas.map((area) => Number(area.dataset.updated || 0)));
      var last = "";
      if (oldest > 0) {
        var time = new Date(oldest);
        // 取れない間は日付も書く(時刻だけでは、昨日から止まっていても、今日の時刻に見える)
        var day = stale ? time.toLocaleDateString("ja-JP", { month: "numeric", day: "numeric" }) + " " : "";
        last = "最終更新 " + day + time.toLocaleTimeString("ja-JP", { hour12: false });
      }
      if (!stale) statusBar.textContent = last || "読み込み中";
      else if (last) statusBar.textContent = "データを更新できません(" + last + ")";
      else statusBar.textContent = "データを取得できません";
      statusBar.classList.toggle("stale", stale);
    }
    var observer = new MutationObserver(show);
    areas.forEach((area) => {
      observer.observe(area, { attributeFilter: ["class", "data-updated"] });
    });
    show();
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
    return cards.map((card) => card.node);
  }

  // ---- 初期化 ---------------------------------------------------------
  function init() {
    // 最初に始める(グラフのスクリプトを読めず、カードを作れなくても、アラートは出す)
    Core.poll(loadAlerts, interval, { area: bannerEl });
    // カードが 1 枚も無ければ、要素も無い
    var kpiGrid = document.getElementById("kpi-grid");
    var grid = document.getElementById("dashboard-grid");
    var cards = grid ? showCards(grid) : [];
    watchUpdates([bannerEl, kpiGrid, grid, ...cards].filter(Boolean));
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
