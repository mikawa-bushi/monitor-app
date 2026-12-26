// Andon / 大型表示モード(フェーズ1・B、v2.3 で拡充)。
// 複数ビューを一定間隔で自動ローテーションし、チャート・テーブル・全体ステータスを
// 表示する(数字のカードは kpis.js)。critical アラート発生中は該当ビューだけを
// 映し(1 つならそこに留まる)、画面全体を点滅枠で強調する(アンドン動作)。
//
// 依存する DOM(kiosk.html):
//   #kiosk[data-rotate-seconds|data-refresh-interval]
//   #kiosk-config(type="application/json"、{views: [{name, title, chart|null}],
//     alert_display: config.py の AlertDisplay})
//   #kiosk-title #kiosk-stale #kiosk-unshown #kiosk-clock #status-light #alert-banner
//   #kiosk-progress-fill #kiosk-charts #kiosk-table-wrap #kiosk-message
//   #kiosk-main #kiosk-table #thead-row #tbody #kiosk-more #kiosk-dots
//   #kpi-grid(数字のカードがあれば)
// 依存するスクリプト: core.js(MonitorCore)、alerts-ui.js、table-render.js、
//   chart 付きビューがあれば chart-view.js。
//
// データ取得は MonitorCore.poll で行う(前回の取得が終わるまで次を始めない。失敗時は
// 間隔を伸ばす)。応答が前回と同じなら描き直さない。ローテーションやビュー名の
// クリックで取得中にビューが切り替わった場合、古い取得結果は捨てる(別のビューの
// 領域へ描かない)。

(function () {
  "use strict";

  const Core = window.MonitorCore;
  const root = document.getElementById("kiosk");
  const config = JSON.parse(document.getElementById("kiosk-config").textContent);
  const views = config.views;
  const display = config.alert_display;
  const allViews = views.map(function (v, i) { return i; });
  const rotateMs = parseInt(root.dataset.rotateSeconds || "15", 10) * 1000;
  const refreshMs = parseInt(root.dataset.refreshInterval || "2000", 10);

  const titleEl = document.getElementById("kiosk-title");
  const clockEl = document.getElementById("kiosk-clock");
  const staleEl = document.getElementById("kiosk-stale");
  const unshownEl = document.getElementById("kiosk-unshown");
  const lightEl = document.getElementById("status-light");
  const mainEl = document.getElementById("kiosk-main");
  const tableEl = document.getElementById("kiosk-table");
  const theadRow = document.getElementById("thead-row");
  const tbody = document.getElementById("tbody");
  const moreEl = document.getElementById("kiosk-more");
  const dotsEl = document.getElementById("kiosk-dots");
  const bannerEl = document.getElementById("alert-banner");
  const chartsEl = document.getElementById("kiosk-charts");
  const tableWrapEl = document.getElementById("kiosk-table-wrap");
  const messageEl = document.getElementById("kiosk-message");
  const kpiGrid = document.getElementById("kpi-grid");
  const progressEl = document.getElementById("kiosk-progress-fill");

  // 表なら、見出しと 1 行と「ほか N 行」が入る高さは残す
  function isCrowded() {
    const least = Math.max(110, 0.17 * Math.min(window.innerWidth, window.innerHeight));
    return mainEl.clientHeight < least;
  }

  const alertUi = window.MonitorAlerts.create(bannerEl, { links: false, display: display, isCrowded: isCrowded });
  let alertFeed = null; // アラートの受け取り口(MonitorAlerts.watch)
  let alerts = null; // 最後に受け取ったアラート
  let unshown = 0; // そのうち、出さない設定のものの件数
  let silent = false; // サーバーから応答が無い(アラートも古い)
  let hiddenCards = 0; // 場所が足りないので隠した、数字のカードの枚数
  document.body.classList.toggle("alert-steady", !display.blink); // 点滅させず、点いたままにする

  let current = 0;
  let drawn = null; // データを描いてあるビューの番号(current の取得が終わるまでは、前のビュー)
  let critical = []; // critical アラートが出ているビューの番号
  const failing = new Set(); // 最後の取得か描画に失敗したビューの番号
  const starts = views.map(function () { return 0; }); // ビューごとの、何件目のアラートから出すか
  let ring = allViews; // 順に映すビューの番号(follow が決める)
  let rotateTimer = null;
  let turnEnds = 0; // 次に切り替える時刻
  let refresher = null; // 現在ビューの定期取得(MonitorCore.poll)
  const viewTracker = Core.tracker(); // 表示中のビューの応答が変わったか

  // --- チャート(ビューごとに先に作り、表示だけ切り替える) ----------------
  const charts = views.map(function (v, i) {
    if (!v.chart || !window.MonitorChart) return null;
    const card = document.createElement("div");
    card.className = "kiosk-chart-card";
    card.id = "kiosk-chart-card-" + i;
    chartsEl.appendChild(card);
    return window.MonitorChart.create(card, v.chart, { fixed: true });
  });

  // --- ローテーションのビュー名ピル(クリックでそのビューへジャンプ) -------
  views.forEach(function (v, i) {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "view-pill";
    pill.textContent = v.title;
    pill.addEventListener("click", function () {
      show(i);
      restartRotation();
    });
    dotsEl.appendChild(pill);
  });
  function markDot() {
    Array.prototype.forEach.call(dotsEl.children, function (d, i) {
      const active = i === current;
      d.classList.toggle("active", active);
      if (active) d.setAttribute("aria-current", "true");
      else d.removeAttribute("aria-current");
    });
  }

  function setLight(alerts) {
    const level = ["critical", "warning"].find(function (l) {
      return alerts.some(function (a) { return a.level === l; });
    }) || "ok";
    lightEl.className = "status-light " + (failing.has(current) ? "stale" : level);
    // アンドン動作: critical 中は画面全体を点滅枠で強調
    document.body.classList.toggle("alert-critical", level === "critical");
  }

  // チャートビューかテーブルビューかで表示領域を切り替える
  function showArea(index) {
    const isChart = !!charts[index];
    chartsEl.hidden = !isChart;
    tableWrapEl.hidden = isChart;
    messageEl.hidden = true;
    Array.prototype.forEach.call(chartsEl.children, function (card) {
      card.classList.toggle("active", card.id === "kiosk-chart-card-" + index);
    });
  }

  // 左から count 列だけを出す
  function showColumns(count) {
    [theadRow, ...tbody.children].forEach(function (row) {
      Array.from(row.children).forEach(function (cell, i) { cell.hidden = i >= count; });
    });
  }

  // 画面に入りきらない行と列の数を、表の下に書く(壁の画面には、スクロールできる人がいない)。
  // 途中で切れる列は隠し(切れた数字は、別の数に見える)、途中で切れる行は、書いた帯で覆う
  function fitTable() {
    const columns = theadRow.children.length;
    showColumns(columns);
    const left = tableEl.getBoundingClientRect().left;
    const wide = Array.from(theadRow.children).filter(function (th) {
      return th.getBoundingClientRect().right - left > mainEl.clientWidth + 1; // 1 は、端数の丸めの分
    }).length;
    if (wide) showColumns(Math.max(columns - wide, 1));

    const room = mainEl.clientHeight;
    // 「データがありません」の文は、行に数えない
    const rows = tbody.querySelector(".empty") ? [] : Array.from(tbody.children);
    moreEl.hidden = !wide && (!rows.length || tableEl.offsetHeight <= room);
    moreEl.textContent = "ほか"; // 1 行分の高さを測るため
    moreEl.style.height = "";
    const edge = room - moreEl.offsetHeight;
    const shown = rows.filter(function (row) { return row.offsetTop + row.offsetHeight <= edge; });
    const parts = [];
    if (shown.length < rows.length) {
      parts.push(rows.length - shown.length + " 行(全 " + rows.length + " 行)");
      const last = shown[shown.length - 1] || theadRow;
      moreEl.style.height = room - last.offsetTop - last.offsetHeight + "px";
    }
    if (wide) parts.push(wide + " 列(全 " + columns + " 列)");
    moreEl.textContent = "ほか " + parts.join("、");
  }

  // 映しているビューの取得か描画に失敗した(#E9)。そのビューの前の内容は残し、ほかのビューの
  // 内容は残さない
  function showFailure() {
    lightEl.className = "status-light stale";
    if (drawn !== current) {
      drawn = null;
      titleEl.textContent = views[current].title;
      chartsEl.hidden = true;
      tableWrapEl.hidden = true;
      messageEl.hidden = false;
      markDot();
      drawAlerts();
    }
    showStale();
  }

  // 画面に残っている内容が古ければ、時計の下に書く
  function showStale() {
    // 今のビューが取れていれば、アラートも新しい(ビューと一緒に届く)
    const view = failing.has(drawn) || (silent && failing.has(current));
    const kpis = !!kpiGrid && kpiGrid.classList.contains("stale"); // MonitorCore.poll が付ける
    staleEl.textContent = view ? "データを更新できません" : "数字のカードを更新できません";
    staleEl.hidden = !view && !kpis;
  }

  async function loadCurrent() {
    // 取得の間にローテーション/クリックで current が変わり得るため、対象を先に確定する
    const index = current;
    const view = views[index];
    if (!view) return true;
    try {
      // 応答の返らないビューは、番のうちにあきらめる(待ち続けると、次のビューの番が来ない)
      const turn = ring.length > 1 ? 0.9 * rotateMs : Infinity;
      const payload = await Core.getJson("/api/views/" + encodeURIComponent(view.name), viewTracker, {
        timeout: Math.min(turn, Core.REQUEST_TIMEOUT_MS),
      });
      if (index !== current) {
        // 取得中に別のビューへ切り替わった: この結果は描かない(新しいビューの取得が続く)
        viewTracker.reset();
      } else if (payload !== Core.UNCHANGED) {
        renderView(index, view, payload);
      }
      return true;
    } catch (e) {
      viewTracker.reset(); // 描けなかった応答は「変化なし」扱いにせず、次の取得で描き直す
      failing.add(index);
      if (index === current) {
        showFailure();
        follow();
        alertFeed.now(); // アラートはビューと一緒に届かない。サーバーが止まったのかも、これで分かる
      }
      return false;
    }
  }

  function renderView(index, view, payload) {
    titleEl.textContent = payload.title || view.name;
    showArea(index);
    if (charts[index]) {
      charts[index].update(payload);
    } else {
      MonitorTable.render(theadRow, tbody, payload);
    }
    failing.delete(index);
    drawn = index;
    showStale();
    markDot();
    alertFeed.receive(payload.alerts || []);
    fitTable();
  }

  // 同じ重さなら、いま映すビューのアラートを先に出す(映すわけが分かる)
  function drawAlerts() {
    if (!alerts) return;
    const start = starts[current];
    const isHere = function (a) { return a.view === views[current].name; };
    const isElsewhere = function (a) { return !isHere(a); };
    const ordered = window.MonitorAlerts.LEVELS.flatMap(function ([level]) {
      const same = alerts.filter(function (a) { return a.level === level; });
      return [same.filter(isHere), same.filter(isElsewhere)].flatMap(function (some) {
        return some.map(function (_, i) { return some[(start + i) % some.length]; });
      });
    });
    unshown = alertUi.update(ordered);
    showNote();
  }

  // 場所か設定のために出していないものを、時計の下に書く。「出さない」設定のアラートでもランプの
  // 色は変わるので、そのわけが分かるように
  function showNote() {
    const parts = [];
    if (unshown) parts.push("出さない設定のアラート " + unshown + " 件");
    if (hiddenCards) parts.push("数字のカード ほか " + hiddenCards + " 枚");
    unshownEl.textContent = parts.join("、");
    unshownEl.hidden = !parts.length;
  }

  // 画面に入るように、アラートの行を減らす。1 行にしても足りなければ、数字のカードを下の段から隠す
  // (いちばん重いアラートと、出せない件数は、いつも見えるように)
  function fitPage() {
    root.classList.remove("is-tight");
    alertUi.fit();
    const cards = kpiGrid ? Array.from(kpiGrid.children) : [];
    const columns = cards.filter(function (card) { return card.offsetTop === cards[0].offsetTop; }).length;
    let rows = Math.ceil(cards.length / columns);
    while (rows > 1 && isCrowded()) {
      rows -= 1;
      root.style.setProperty("--kpi-rows", rows);
      root.classList.add("is-tight");
      alertUi.fit();
    }
    hiddenCards = cards.length ? Math.max(cards.length - rows * columns, 0) : 0;
    showNote();
  }

  function showAlerts(received) {
    alerts = received;
    silent = false;
    drawAlerts();
    showStale();
    setLight(alerts);
    critical = allViews.filter(function (i) {
      return alerts.some(function (a) {
        return a.level === "critical" && a.view === views[i].name;
      });
    });
    follow();
  }

  // 表示するビューを切り替え、すぐに取得する(実行中の取得があれば終わった直後)
  function show(index) {
    // 入りきらない行があったビューの次の番は、1 件先のアラートから出す(どの文も、いつかは読める)
    starts[current] = bannerEl.querySelector(".alert-more") ? starts[current] + 1 : 0;
    current = index;
    mainEl.scrollTo(0, 0); // 誰かが動かしたままにしても、先頭の行から映す
    viewTracker.reset(); // 切り替え後の最初の応答は必ず描く
    if (failing.has(index)) showFailure(); // 応答を待つ間も、前のビューの内容を残さない
    if (refresher) refresher.now();
  }

  // --- ローテーションと進行バー ----------------------------------------------
  // 次に映すビュー。いまのビューが ring に無ければ(名前を押して映している間)、先頭
  function nextView() {
    return ring[(ring.indexOf(current) + 1) % ring.length];
  }

  // 順に映すビューを決める。critical アラートのビューがあればそれだけ(留まらない設定なら、
  // いつもどおり)、無ければすべて。アラートはどのビューの応答にも全部入っているが、取得できない
  // ビューに留まると 1 件も届かなくなる。critical のビューがどれも取得できない間は、すべての
  // ビューを順に映す
  function follow() {
    const reachable = critical.some(function (i) { return !failing.has(i); });
    const next = display.hold_kiosk && reachable ? critical : allViews;
    const changed = next.join() !== ring.join();
    ring = next;
    // 移らないときは時計を戻さない(ほかのアラートが出入りするたびに番が延びないように)
    if (changed && !ring.includes(current)) {
      show(ring.find(function (i) { return !failing.has(i); }) ?? ring[0]);
      restartRotation();
    } else {
      updateProgress();
    }
  }

  // いまの番の残り時間で満ちるバー
  function updateProgress() {
    if (!progressEl) return;
    progressEl.style.transition = "none";
    if (nextView() === current) {
      // 切り替えずに留まる間はバーを止める(critical 中は CSS が赤色にする)
      progressEl.style.width = critical.length ? "100%" : "0";
      return;
    }
    const left = Math.max(turnEnds - performance.now(), 0);
    progressEl.style.width = 100 - (100 * left) / rotateMs + "%";
    // 一度レイアウトを確定させてから transition を有効化(リスタートのため)
    void progressEl.offsetWidth;
    progressEl.style.transition = "width " + left + "ms linear";
    progressEl.style.width = "100%";
  }

  function rotate() {
    turnEnds = performance.now() + rotateMs;
    show(nextView());
  }

  function restartRotation() {
    clearInterval(rotateTimer);
    rotateTimer = setInterval(rotate, rotateMs);
    turnEnds = performance.now() + rotateMs;
    updateProgress();
  }

  function tickClock() {
    const now = new Date();
    clockEl.textContent = now.toLocaleTimeString("ja-JP", { hour12: false });
  }

  if (views.length === 0) {
    titleEl.textContent = "表示する画面がありません";
    return;
  }

  tickClock();
  setInterval(tickClock, 1000);
  // 数字のカードが後から出たときなど。アラートの行を減らすと mainEl の高さも変わるので、次の描画に回す
  new ResizeObserver(function () {
    fitTable();
    requestAnimationFrame(fitPage);
  }).observe(mainEl);
  if (kpiGrid) new MutationObserver(showStale).observe(kpiGrid, { attributeFilter: ["class"] });
  alertFeed = window.MonitorAlerts.watch(showAlerts, Math.max(refreshMs, 15000), function () {
    silent = true;
    showStale();
  });
  refresher = Core.poll(loadCurrent, refreshMs); // 現在ビューのデータ更新
  restartRotation(); // ビュー切替
  // 誰かが表を動かしている間は、切り替えたり先頭へ戻したりしない
  mainEl.addEventListener("scroll", restartRotation);
})();
