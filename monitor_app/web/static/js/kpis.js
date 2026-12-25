// 数字のカード(KPI。window.MonitorKpis)。
//
//   MonitorKpis.create(kpi)
//       カードを 1 枚作る。
//   MonitorKpis.watch(grid, draw)
//       /api/kpis を grid の data-refresh-interval ごとに取得し、変わったときに draw(kpis) を
//       呼ぶ。取れない間は、前のカードを残し、grid にクラス stale が付く(MonitorCore.poll)。
//
// #kpi-grid のあるページでは、そこにカードを並べる。大型表示(/kiosk)は全部を、ダッシュボードは
// #dashboard-config の kpis(キーの配列)にあるものだけを、その順に出す。
//
// KPI 1 件の形:
//   { key, title, value, display, unit, target, target_display, higher_is_better, status, failed,
//     link_view }
// target があれば、達成か未達か(status の good / bad)を、色のほかに絵と言葉でも示す。
// link_view があるカードは /table/<link_view> へのリンクとして描画する。
// 取得は MonitorCore.poll(重複しない・失敗時は間隔を伸ばす)。応答が前回と同じなら
// 描き直さない。core.js(MonitorCore)の後に読み込む。

(function () {
  "use strict";

  const Core = window.MonitorCore;
  const make = Core.make;

  // status → 絵と言葉
  const STATES = { good: ["check", "達成"], bad: ["cross", "未達"] };

  // 「目標 0 品目以下」「目標 75%以上」。% や ℃ のような記号の単位は、数字に続けて書く
  function targetText(k) {
    const space = /^\p{L}/u.test(k.unit) ? " " : "";
    return "目標 " + k.target_display + space + k.unit + (k.higher_is_better ? "以上" : "以下");
  }

  // 文字列のおおよその幅(em)。数字がいちばん幅を取る書体に合わせてある
  function width(text) {
    const em = (c) => (/\d/.test(c) ? 0.7 : /[.,]/.test(c) ? 0.4 : 1);
    return [...text].reduce((sum, c) => sum + em(c), 0);
  }

  function create(k) {
    const title = make("div", "kpi-title", k.title);
    const number = make("span", "kpi-number", k.display);
    number.style.setProperty("--width", width(k.display));
    number.style.setProperty("--unit-width", width(k.unit));
    const value = make("div", "kpi-value", number);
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

  function watch(grid, draw) {
    const tracker = Core.tracker();

    async function load() {
      try {
        const body = await Core.getJson("/api/kpis", tracker);
        if (body !== Core.UNCHANGED) draw(body.kpis);
      } catch (e) {
        tracker.reset(); // 描けなかった応答も、次の取得で描き直す
        throw e;
      }
    }

    Core.poll(load, parseInt(grid.dataset.refreshInterval || "5000", 10), { area: grid });
  }

  window.MonitorKpis = { create: create, watch: watch };

  const grid = document.getElementById("kpi-grid");
  if (!grid) return;
  const layout = document.getElementById("dashboard-config");
  const keys = layout && JSON.parse(layout.textContent).kpis;

  function chosen(kpis) {
    if (!keys) return kpis;
    return keys.flatMap((key) => kpis.filter((k) => k.key === key));
  }

  watch(grid, (kpis) => grid.replaceChildren(...chosen(kpis).map(create)));
})();
