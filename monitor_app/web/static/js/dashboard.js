// ダッシュボードの描画(U03)。
// #dashboard-config の JSON を読んでミニチャートグリッドを、/api/alerts を読んでアラートの行
// (#alert-banner)と最終更新の時刻(#status-bar)を描画する。core.js(MonitorCore)と
// alerts-ui.js(MonitorAlerts)の後に読み込む。
//
// dashboard_json: { columns: int, views: [{name, title, chart}] }
//
// 取得は MonitorCore.poll(前回の取得が終わるまで次を始めない。失敗時は間隔を伸ばす)。
// 応答が前回と同じなら描き直さない(「最終更新」の時刻だけ進める)。

(function () {
  "use strict";

  var Core = window.MonitorCore;

  // ---- アラートと最終更新の時刻 --------------------------------------
  var statusBar = document.getElementById("status-bar");
  var grid = document.getElementById("dashboard-grid");
  var interval = parseInt(
    (statusBar || grid || {}).dataset.refreshInterval || "5000",
    10
  );

  var noAlertsEl = document.getElementById("no-alerts"); // ルールが 1 つも無ければ、要素も無い
  var alertUi = window.MonitorAlerts.create(document.getElementById("alert-banner"));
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
        alertUi.update(body.alerts);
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

  // ---- ダッシュボードグリッド ----------------------------------------
  var chartsLoaded = false; // グラフのデータを一度でも取得できたか

  function buildGrid(cfg) {
    if (!grid) return;
    if (!cfg || !cfg.views || cfg.views.length === 0) {
      grid.style.display = "none";
      return;
    }

    // CSS Grid の列数設定
    grid.style.setProperty("--dash-columns", String(cfg.columns || 3));

    var charts = {}; // name -> chart
    var names = [];

    cfg.views.forEach(function (view) {
      var card = document.createElement("div");
      card.className = "dash-card card";

      // タイトル(テーブルページへのリンク)
      var titleEl = document.createElement("div");
      titleEl.className = "dash-card-title";
      var link = document.createElement("a");
      link.href = Core.url("/table/" + encodeURIComponent(view.name));
      link.textContent = view.title || view.name;
      link.appendChild(Core.icon("right"));
      titleEl.appendChild(link);

      card.appendChild(titleEl);
      grid.appendChild(card);

      // MonitorChart が利用可能なら作成
      if (window.MonitorChart) {
        charts[view.name] = MonitorChart.create(card, view.chart, { compact: true });
        names.push(view.name);
      }
    });

    if (names.length === 0) return;

    // 全カードを 1 リクエストでまとめて更新(カード毎ポーリングを避ける — #19)
    var batchPath = "/api/views/batch?names=" + names.map(encodeURIComponent).join(",");
    var batchTracker = Core.tracker();
    Core.poll(function () {
      return fetchBatch(batchPath, batchTracker, names, charts);
    }, interval);
  }

  async function fetchBatch(batchPath, batchTracker, names, charts) {
    var body;
    try {
      body = await Core.getJson(batchPath, batchTracker);
    } catch (e) {
      if (grid) grid.classList.add("stale"); // 取得失敗を可視化(#E9)
      if (!chartsLoaded) names.forEach(function (name) { charts[name].fail(); });
      return false;
    }
    chartsLoaded = true;
    if (body === Core.UNCHANGED) {
      if (grid) grid.classList.remove("stale"); // 復帰したら stale 解除(#E9)
      return true; // 前回と同じ: チャートは描き直さない
    }
    var views = body.views || {};
    try {
      names.forEach(function (name) {
        if (views[name]) charts[name].update(views[name]);
        else charts[name].fail(); // このビューだけ取得できなかった(body.failed)
      });
    } catch (e) {
      batchTracker.reset(); // 描けなかった応答は、次の取得で描き直す
      if (grid) grid.classList.add("stale");
      return false;
    }
    if (grid) grid.classList.remove("stale"); // 復帰したら stale 解除(#E9)
    return true;
  }

  // ---- 初期化 ---------------------------------------------------------
  function init() {
    // アラートと最終更新の時刻(初期描画 + 定期更新)
    Core.poll(loadAlerts, interval);

    // ダッシュボードグリッド構築
    var configEl = document.getElementById("dashboard-config");
    if (configEl) {
      try {
        var cfg = JSON.parse(configEl.textContent);
        buildGrid(cfg);
      } catch (e) {
        /* JSON パース失敗: グリッドを出さない */
      }
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
