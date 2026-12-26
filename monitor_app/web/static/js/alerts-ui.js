// アラートの表示。ダッシュボード・表のページ・大型表示・設定ページの試し見で共通に使う。
// window.MonitorAlerts として公開する。core.js(MonitorCore)の後に読み込む。
//
// 使い方:
//   const ui = MonitorAlerts.create(bannerElement, opts);
//   ui.update(payload.alerts);   // いま出ているすべてのアラート。返り値は、見せない設定の件数
//   ui.fit();                    // 画面の大きさなどが変わったときに、行の数を決め直す
//   MonitorAlerts.watch(show, ms, onSilence)
//                                  … アラートだけを ms ごとに取得して show に渡す。サーバーから
//                                    応答が無ければ(プロキシの 502 なども)onSilence を呼ぶ
//   MonitorAlerts.row(alert, opts) … 1 件の行(<li>)だけ
//   MonitorAlerts.chip(level)      … 重大さの絵と言葉だけ
//
// アラート 1 件の形(/api/alerts・ビューの応答・SSE で同じ):
//   { view, view_title, column, level, message, count }
//
// 1 件を 1 行に、重い順に描く: 重大さの絵と言葉 | 文と件数 | もとの画面へのリンク。
// 6 行目からは「ほか N 件を見る」にたたむ(大型表示では、開く人がいないので件数だけを書く)。
//   opts.display         … 重大さごとの見せ方(config.py の alert_display)。"rows" は 1 件ずつ、
//                          "summary" は 1 行にまとめ、開くと 1 件ずつ、"off" は画面にも
//                          ブラウザ通知にも出さない(「確認できない」の行だけは、いつも出す)
//   opts.view            … このページが表示しているビュー。その行にはリンクを付けない
//   opts.links === false … リンクにせず、画面の名前だけを書く(大型表示)
//   opts.isCrowded       … 行が場所を取りすぎていれば true を返す関数。その間、行を減らす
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
  const make = Core.make;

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

  function makeRow(alert, opts) {
    const row = makeLine("li", alert, alert.count + " 件");
    if (opts.links === false) {
      row.append(make("span", "alert-source", alert.view_title));
    } else if (alert.view !== opts.view) {
      const link = make("a", "alert-source", alert.view_title);
      link.href = Core.url("/table/" + encodeURIComponent(alert.view));
      row.append(link);
    }
    return row;
  }

  function makeLine(tag, alert, count) {
    return make(
      tag,
      "alert-item level-" + alert.level,
      chip(alert.level),
      make("span", "alert-text", alert.message + " ", make("span", "alert-count", count))
    );
  }

  function chip(level) {
    return make("span", "alert-level", Core.icon(level), WORDS[level]);
  }

  // 「ほか 重大 2 件、注意 1 件」
  function makeRest(alerts) {
    const counts = LEVELS.flatMap(([level, word]) => {
      const count = alerts.filter((a) => a.level === level).length;
      return count ? [word + " " + count + " 件"] : [];
    });
    return make("p", "alert-more level-" + alerts[0].level, "ほか " + counts.join("、"));
  }

  // 同じ重大さの 2 件以上を 1 行にまとめ、開くと 1 件ずつの行が出るようにする。大型表示では
  // 開かない(画面をふいたときなどに開くと、表の場所が無くなったままになる)
  function makeGroup(alerts, opts) {
    const rest = "ほか " + (alerts.length - 1) + " 件";
    if (opts.links === false) return makeLine("li", alerts[0], rest);
    const line = makeLine("summary", alerts[0], rest);
    line.append(Core.icon("down"));
    const rows = alerts.map((a) => makeRow(a, opts));
    return make(
      "li",
      "",
      make("details", "alert-group level-" + alerts[0].level, line, make("ul", "alert-rows", ...rows))
    );
  }

  // ブラウザ通知(許可済みのときだけ)。
  function notify(alert) {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    new Notification(WORDS[alert.level], { body: alert.message });
  }

  // 「確認できないアラートがあります」。列が空なのは、これだけ。重大なアラートも確かめられて
  // いないかもしれないので、「出さない」設定に従わず、行に出す。ブラウザ通知にはしない
  // (少しの間だけ取れないこともあり、本当の異常の通知が埋もれる)
  function isUnchecked(alert) {
    return alert.column === "";
  }

  function alertKey(alert) {
    return [alert.view, alert.column, alert.level, alert.message].join(":");
  }

  function create(bannerEl, opts) {
    opts = opts || {};
    const display = opts.display || {};
    // null = 初回描画前。ページを開いた時点で既に継続中のアラートはバナー表示のみとし、
    // 表示後に「増えた」アラートだけをブラウザ通知の対象にする。
    let known = null;
    let shown = null; // 描画中の内容
    let lines = []; // 1 行に出すアラートの組。まとめる重大さは全部で 1 組、ほかは 1 件で 1 組

    const drawLine = (line) => (line.length > 1 ? makeGroup(line, opts) : makeRow(line[0], opts));
    const makeRows = (some) => make("ul", "alert-rows", ...some.map(drawLine));

    // 上から count 行を出す
    function draw(count) {
      const rest = lines.slice(count);
      const open = Array.from(bannerEl.querySelectorAll("details[open]"), (d) => d.className);
      bannerEl.replaceChildren();
      if (lines.length) bannerEl.append(makeRows(lines.slice(0, count)));
      if (rest.length && opts.links === false) {
        bannerEl.append(makeRest(rest.flat()));
      } else if (rest.length) {
        const summary = make("summary", "", "ほか " + rest.flat().length + " 件を見る");
        bannerEl.append(make("details", "alert-more", summary, makeRows(rest)));
      }
      // 開いて読んでいる途中に、件数の更新で閉じない
      bannerEl.querySelectorAll("details").forEach((d) => (d.open = open.includes(d.className)));
    }

    function fit() {
      let count = Math.min(lines.length, MAX_ROWS);
      draw(count);
      while (count > 1 && opts.isCrowded && opts.isCrowded()) draw((count -= 1));
    }

    function render(alerts) {
      const content = JSON.stringify(alerts);
      if (content === shown) return;
      shown = content;

      const critical = alerts.some((a) => a.level === "critical");
      bannerEl.className = "alert-banner" + (alerts.length ? "" : " is-empty");
      if (critical) bannerEl.setAttribute("role", "alert");
      else bannerEl.removeAttribute("role");
      bannerEl.setAttribute("aria-live", critical ? "assertive" : "polite");

      bannerEl.hidden = false; // 空のライブリージョンとしても残す(上の説明)
      lines = LEVELS.flatMap(([level]) => {
        const group = alerts.filter((a) => a.level === level);
        return display[level] === "summary" && group.length ? [group] : group.map((a) => [a]);
      });
      fit();
    }
    render([]);

    function update(alerts) {
      const all = alerts || [];
      alerts = bySeverity(all.filter((a) => display[a.level] !== "off" || isUnchecked(a)));
      render(alerts);

      // 新規アラートが増えていれば、一番重いものをブラウザ通知(初回描画は対象外)。
      // 音は鳴らさない(現場の要望によりアラーム音は廃止。表示と通知のみ)。
      const isFresh = (a) => !isUnchecked(a) && known.indexOf(alertKey(a)) === -1;
      const fresh = known && alerts.find(isFresh);
      if (fresh) notify(fresh);
      known = alerts.map(alertKey);
      return all.length - alerts.length;
    }

    return { update: update, fit: fit };
  }

  // アラートは、ビューのデータと一緒に届く。そのビューを取れない間も、応答が返らない間も、ほかの
  // 画面の重大なアラートを出せるように、アラートだけも取得する。データと一緒に届いたアラートは
  // receive で渡す(取得を待つ間に届いていたら、そちらが新しい)
  function watch(show, ms, onSilence) {
    let received = 0;
    function receive(alerts) {
      received += 1;
      show(alerts);
    }
    const poller = Core.poll(async function () {
      const before = received;
      const body = await Core.getJson("/api/alerts").catch(function (error) {
        // 502 などは、サーバーの前に置いたプロキシの応答
        if (onSilence && (!error.status || error.status > 500)) onSilence();
        throw error;
      });
      if (received === before) receive(body.alerts);
    }, ms);
    return { receive: receive, now: poller.now, start: poller.start, stop: poller.stop };
  }

  // 通知許可はロード時に勝手に要求せず、ユーザー操作(明示ボタン)を起点にする(#U4)。
  // ロード直後の許可ダイアログは唐突で拒否されやすく、拒否されると以後通知不可になる。
  // permission が未決定のときだけ小さなボタンを置き、クリックで要求する。
  function requestPermission() {
    if (!("Notification" in window) || Notification.permission !== "default") return;
    if (document.querySelector(".notify-enable-btn")) return; // 二重設置防止
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "notify-enable-btn";
    btn.textContent = "アラートの通知を受け取る";
    btn.addEventListener("click", function () {
      Promise.resolve(Notification.requestPermission()).finally(function () {
        btn.remove();
      });
    });
    document.body.appendChild(btn);
  }

  window.MonitorAlerts = {
    LEVELS: LEVELS,
    chip: chip,
    row: makeRow,
    create: create,
    watch: watch,
    requestPermission: requestPermission,
  };
})();
