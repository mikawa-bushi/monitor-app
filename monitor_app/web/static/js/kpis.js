// 数字のカード(KPI)の描画。ダッシュボードと大型表示(/kiosk)で共通に使う。
// /api/kpis を取得して #kpi-grid にカードを並べる。一定間隔で更新する。大型表示は全部を、
// ダッシュボードは #dashboard-config の kpis(キーの配列)にあるものだけを、その順に出す。
//
// KPI 1 件の形:
//   { key, title, value, display, unit, target, higher_is_better, status, failed, link_view }
// target があれば、達成か未達か(status の good / bad)を、色のほかに絵と言葉でも示す。
// link_view があるカードは /table/<link_view> へのリンクとして描画する。
// 取得は MonitorCore.poll(重複しない・失敗時は間隔を伸ばす)。応答が前回と同じなら
// 描き直さない。core.js(MonitorCore)の後に読み込む。

(function () {
  "use strict";

  const Core = window.MonitorCore;
  const make = Core.make;
  const grid = document.getElementById("kpi-grid");
  if (!grid) return;
  const interval = parseInt(grid.dataset.refreshInterval || "5000", 10);

  // status → 絵と言葉
  const STATES = { good: ["check", "達成"], bad: ["cross", "未達"] };

  // 「目標 0 品目以下」「目標 75%以上」。% や ℃ のような記号の単位は、数字に続けて書く
  function targetText(k) {
    const space = /^\p{L}/u.test(k.unit) ? " " : "";
    return "目標 " + k.target + space + k.unit + (k.higher_is_better ? "以上" : "以下");
  }

  function makeCard(k) {
    const title = make("div", "kpi-title", k.title);
    const value = make("div", "kpi-value", k.display);
    const card = make(k.link_view ? "a" : "div", "kpi-card " + k.status, title, value);
    if (k.link_view) {
      card.href = Core.url("/table/" + encodeURIComponent(k.link_view));
      title.append(Core.icon("right"));
    }
    if (k.value === null) {
      card.append(make("div", "kpi-foot", k.failed ? "データを取得できません" : "データがありません"));
      return card;
    }
    if (k.unit) value.append(make("span", "kpi-unit", k.unit));
    if (k.target !== null) {
      const [icon, word] = STATES[k.status];
      const state = make("span", "kpi-state", Core.icon(icon), word);
      card.append(make("div", "kpi-foot", state, " ", targetText(k)));
    }
    return card;
  }

  const layout = document.getElementById("dashboard-config");
  const keys = layout && JSON.parse(layout.textContent).kpis;

  function chosen(kpis) {
    if (!keys) return kpis;
    return keys.flatMap((key) => kpis.filter((k) => k.key === key));
  }

  // fetch 失敗を可視化する(#E9)。前回値は残しつつ「古い」ことを示す。
  let lastOk = null;
  const tracker = Core.tracker();

  function markStale() {
    grid.classList.add("stale");
    const when = lastOk
      ? lastOk.toLocaleTimeString("ja-JP", { hour12: false })
      : "未取得";
    grid.title = "接続エラー — 最終更新 " + when;
  }

  async function load() {
    try {
      const body = await Core.getJson("/api/kpis", tracker);
      if (body !== Core.UNCHANGED) grid.replaceChildren(...chosen(body.kpis).map(makeCard));
    } catch (e) {
      // 取得・描画の失敗時は前回表示を残しつつ stale 表示。描けなかった応答も
      // 「変化なし」扱いにせず、次の取得で描き直す
      tracker.reset();
      markStale();
      return false;
    }
    lastOk = new Date();
    grid.classList.remove("stale");
    grid.removeAttribute("title");
    return true;
  }

  Core.poll(load, interval);
})();
