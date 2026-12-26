// ダッシュボードの、グラフと表のカード(window.MonitorCards)。
//
//   MonitorCards.create(view)
//       ビュー 1 つのカードを作る。戻り値の node を画面に置く。
//       view: { name, title, chart(ChartDef), table(true なら、グラフではなく先頭の行の表) }
//   MonitorCards.feed(grid, interval, current)
//       current() が返すカードのデータを、1 回の要求でまとめて取り続けて描く。取れない間は grid に
//       クラス stale を付ける。戻り値は MonitorCore.poll と同じ。
//
// core.js の後に読み込む。グラフには chart-view.js(と Chart.js)、表には table-render.js が要る。

(function () {
  "use strict";

  const Core = window.MonitorCore;
  const make = Core.make;

  const TABLE_ROWS = 6; // グラフのカードと同じ高さに収まる行数

  // 先頭の行だけの表。データが無いときと取れないときの言葉は、グラフ(chart-view.js)と同じにする
  function createTable(parent, all) {
    const head = make("tr", "");
    const body = make("tbody", "");
    const rows = make("div", "dash-table", make("table", "data", make("thead", "", head), body));
    const message = make("p", "chart-message");
    parent.append(make("div", "chart", rows, message, all));

    function say(text, failed) {
      message.textContent = text;
      message.hidden = !text;
      message.classList.toggle("failed", Boolean(failed));
      rows.hidden = all.hidden = Boolean(text);
    }

    say("読み込み中");
    return {
      update: (payload) => {
        const data = payload.data.slice(0, TABLE_ROWS);
        window.MonitorTable.render(head, body, { ...payload, data });
        say(data.length ? "" : "データがありません");
      },
      fail: () => say("データを取得できません", true),
    };
  }

  function create(view) {
    function link(className, ...children) {
      const a = make("a", className, ...children);
      a.href = Core.url("/table/" + encodeURIComponent(view.name));
      return a;
    }
    const title = make("div", "dash-card-title", link("", view.title, Core.icon("right")));
    const node = make("div", "dash-card card", title);
    let content;
    if (view.table) {
      const all = link("dash-card-all", "すべて見る");
      all.setAttribute("aria-label", "「" + view.title + "」をすべて見る");
      content = createTable(node, all);
    } else {
      content = window.MonitorChart.create(node, view.chart, { compact: true });
    }
    return { name: view.name, table: view.table, node: node, ...content };
  }

  function feed(grid, interval, current) {
    const tracker = Core.tracker();
    let drawn = []; // 最後に取れたときに描いたカード

    async function load() {
      const cards = current();
      if (cards.length === 0) return true;
      const added = cards.filter((card) => !drawn.includes(card));
      if (added.length > 0) tracker.reset(); // 前と同じ応答でも、足したカードには描く
      const names = (list) => list.map((card) => encodeURIComponent(card.name)).join(",");
      const heads = names(cards.filter((card) => card.table));
      const path = "/api/views/batch?names=" + names(cards) + "&head=" + heads;
      let body = null;
      try {
        body = await Core.getJson(path, tracker);
        if (body !== Core.UNCHANGED) {
          cards.forEach((card) => {
            const payload = body.views[card.name]; // 取得できなかったビューは入っていない
            if (payload) card.update(payload);
            else card.fail();
          });
        }
      } catch (e) {
        tracker.reset(); // 描けなかった応答は、次の取得で描き直す
        grid.classList.add("stale"); // 前のデータは残し、古いことを示す(#E9)
        if (!body) added.forEach((card) => card.fail());
        return false;
      }
      drawn = cards;
      grid.classList.remove("stale");
      return true;
    }

    return Core.poll(load, interval);
  }

  window.MonitorCards = { create: create, feed: feed };
})();
