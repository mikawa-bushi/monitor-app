// ビューのグラフ(Chart.js のラッパ)。トップページ・表のページ・大型表示で共通に使う。
// window.MonitorChart として公開する。
//
// 使い方:
//   const chart = MonitorChart.create(parent, config, opts);  // parent の中に作って足す
//   chart.update(payload);   // /api/views/<v> の応答で描く。値が無ければ「データがありません」
//   chart.fail();            // グラフの代わりに「データを取得できません」を出す
//
// config(config.py の ChartDef):
//   { type: "line"|"bar", x: string, y: string|string[],
//     x_label: string|null, y_label: string|null,
//     ucl: number|null, lcl: number|null, target: number|null }
// opts.compact === true … 小さなカード用。軸の名前と折れ線の点を省き、目盛りを減らす
// opts.fixed === true   … 大型表示用。凡例を押せなくする(誰かが触って消した線は、戻す人がいない)
//
// 見分ける線が 2 つ以上あれば、上に凡例を出す。押すとその線を消し、もう一度押すと戻す。
//
// 見た目は app.css の「グラフ」で決める。軸の文字と線の太さは .chart の font-size に合わせ、
// 色は CSS 変数(--series-1〜5・--critical など)から読む。

(function () {
  "use strict";

  const SERIES_COLORS = 5; // --series-1〜5。系列がもっと多ければ、最初の色に戻る

  function make(tag, className, parent) {
    const node = document.createElement(tag);
    node.className = className;
    parent.append(node);
    return node;
  }

  function cssColor(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  // 軸の日付と日時("2026-12-19"、"2026-12-19 08:00:00")を、見分けられる範囲で短くする。年は、今年で
  // ないものがあるときだけ書く。時刻があれば時刻だけにし、24 時間より長いか、今日のものが無ければ
  // 日付も書く
  function shorten(labels) {
    const dates = labels.map((label) => /^(\d{4})-(\d\d)-(\d\d)(?:$|[ T](\d\d:\d\d))/.exec(label));
    const known = dates.filter(Boolean);
    const times = known
      .map(([, y, m, d, time]) => Date.parse(y + "-" + m + "-" + d + "T" + (time || "00:00") + "Z"))
      .sort((a, b) => a - b);
    const now = new Date();
    const isToday = ([, y, m, d]) => new Date(y, m - 1, d).toDateString() === now.toDateString();
    const withYear = known.some(([, y]) => Number(y) !== now.getFullYear());
    const withTime = known.some((date) => (date[4] || "00:00") !== "00:00");
    const isLong = times[times.length - 1] - times[0] > 24 * 60 * 60 * 1000;
    const withDate = !withTime || isLong || !known.some(isToday);
    return labels.map((label, i) => {
      if (!dates[i]) return label;
      const [, year, month, day, time] = dates[i];
      const date = (withYear ? year + "/" : "") + month + "/" + day;
      return [withDate && date, withTime && (time || "00:00")].filter(Boolean).join(" ");
    });
  }

  function create(parent, cfg, opts) {
    const compact = Boolean(opts && opts.compact);
    const fixed = Boolean(opts && opts.fixed);
    const isBar = cfg.type === "bar";
    const box = make("div", "chart", parent);
    const legend = make("div", "chart-legend", box);
    const plot = make("div", "chart-plot", box);
    const canvas = make("canvas", "", plot);
    const message = make("p", "chart-message", box);

    // 凡例に並べる線。shown は凡例を押すと変わる
    const series = [].concat(cfg.y).map((column, i) => ({
      column: column,
      mark: cfg.type,
      color: "--series-" + ((i % SERIES_COLORS) + 1),
      shown: true,
    }));
    const limits = [
      ["上限", cfg.ucl, "--critical"],
      ["下限", cfg.lcl, "--critical"],
      ["目標", cfg.target, "--muted"],
    ]
      .filter(([, value]) => value != null)
      .map(([name, value, color]) => ({
        label: name + " " + value.toLocaleString("ja-JP", { maximumFractionDigits: 10 }),
        value: value,
        mark: "limit",
        color: color,
        shown: true,
      }));
    const shownLimits = () => limits.filter((limit) => limit.shown);

    let chart = null; // Chart.js のグラフ。最初のデータが届いたときに作る
    let payload = null; // 描いているデータ
    let ticks = []; // 横軸の文字
    let drawnOn = ""; // 描いた日
    let slanted = false; // 棒の名前を、省かずに斜めにして全部出すか

    // 列の見出し(無ければ列名)
    function heading(column) {
      return (payload.column_labels || {})[column] || column;
    }

    function font() {
      const style = getComputedStyle(box);
      return { family: style.fontFamily, size: parseFloat(style.fontSize) };
    }

    // 日付は間を省いても分かるが、名前は省くとどの棒か分からない。横軸が物の名前の棒グラフは、
    // まず斜めにして全部出してみる。それでも入らなければ straighten が戻す
    function slant() {
      slanted =
        isBar &&
        chart.data.labels.every((label, i) => label == null || (typeof label === "string" && label === ticks[i]));
    }

    // 棒が多くて、斜めにしても省かれる名前があれば、横書きのまま間を省いて図の高さを残す
    function straighten(target, args) {
      if (!slanted || target.scales.x.ticks.length === ticks.length) return;
      slanted = false;
      target.update(args.mode);
    }

    // 棒の幅に入らない長い名前は、図を押しつぶさない長さにする(全部は、棒に触れると出る)。
    // 「(大)」「500ml」のように末尾だけが違う名前もあるので、真ん中を省く
    function cut(name) {
      const room = Math.floor(plot.clientWidth / ticks.length / font().size);
      const most = Math.max(room, 8);
      if (name == null || name.length <= most) return name;
      const tail = Math.floor((most - 1) / 2);
      return name.slice(0, most - 1 - tail) + "…" + name.slice(-tail);
    }

    // text があれば、グラフの代わりにその文を出す
    function say(text, failed) {
      message.textContent = text;
      message.hidden = !text;
      message.classList.toggle("failed", Boolean(failed));
      legend.hidden = plot.hidden = Boolean(text);
    }

    function buildLegend() {
      const lines = series.concat(limits);
      if (lines.length < 2) return;
      lines.forEach((line) => {
        const key = make(fixed ? "span" : "button", "chart-key", legend);
        make("span", "chart-mark " + line.mark, key).style.color = "var(" + line.color + ")";
        key.append(line.label);
        if (fixed) return;
        key.type = "button";
        key.setAttribute("aria-pressed", "true");
        key.addEventListener("click", () => {
          line.shown = !line.shown;
          key.setAttribute("aria-pressed", String(line.shown));
          draw();
        });
      });
    }

    // 上限・下限・目標は、図の端から端まで点線で引く。系列として描くと、最初の棒の真ん中から
    // 最後の棒の真ん中までになり、越えた棒の後ろに隠れ、行が 1 つだと見えない。
    // (Chart.js は作っている途中にも描くので、chart ではなく渡された target を使う)
    function drawLimits(target) {
      const ctx = target.ctx;
      const area = target.chartArea;
      const size = font().size;
      // grow は、点線の 1 つ 1 つを四方に広げる長さ
      function dashes(y, color, grow) {
        ctx.strokeStyle = cssColor(color);
        ctx.lineWidth = size / 7 + 2 * grow;
        ctx.setLineDash([size / 2 + 2 * grow, size / 3 - 2 * grow]);
        ctx.lineDashOffset = grow;
        ctx.beginPath();
        ctx.moveTo(area.left, y);
        ctx.lineTo(area.right, y);
        ctx.stroke();
      }
      ctx.save();
      shownLimits().forEach((limit) => {
        const y = target.scales.y.getPixelForValue(limit.value);
        dashes(y, "--surface", 1); // 縁取り。棒の上でも見える
        dashes(y, limit.color, 0);
      });
      ctx.restore();
    }

    function makeChart() {
      const color = () => cssColor("--chart-tick");
      function title(text) {
        return {
          display: Boolean(text) && !compact,
          text: text,
          color: color,
          font: () => ({ ...font(), weight: "600" }),
        };
      }
      return new Chart(canvas, {
        type: cfg.type,
        options: {
          maintainAspectRatio: false,
          onResize: () => chart && slant(), // この後に Chart.js が描き直す
          animation: false,
          interaction: { mode: "index", intersect: false }, // 線や棒にぴったり合わせなくても値を出す
          elements: {
            bar: { borderRadius: 4 },
            line: { borderWidth: () => font().size / 6 },
          },
          maxBarThickness: () => font().size * 5,
          plugins: {
            legend: { display: false },
            tooltip: { titleFont: font, bodyFont: font, boxPadding: 4 },
          },
          scales: {
            x: {
              title: title(cfg.x_label || heading(cfg.x)),
              grid: { display: false },
              border: { display: false },
              ticks: {
                color: color,
                font: font,
                maxTicksLimit: () => (slanted ? ticks.length : compact && !isBar ? 6 : 12),
                maxRotation: () => (slanted ? 45 : 0),
                autoSkipPadding: () => (slanted ? 0 : 12),
                callback: (i) => (slanted ? cut(ticks[i]) : ticks[i]),
              },
            },
            y: {
              beginAtZero: isBar, // 棒は長さで比べるので、0 から始める
              title: title(cfg.y_label),
              grid: { color: () => cssColor("--chart-grid") },
              border: { display: false },
              ticks: { color: color, font: font, maxTicksLimit: compact ? 5 : 8 },
            },
          },
        },
        plugins: [
          // 棒の手前、折れ線の後ろに引く
          { id: "limits", [isBar ? "afterDatasetsDraw" : "beforeDatasetsDraw"]: drawLimits },
          { id: "names", afterUpdate: straighten },
        ],
      });
    }

    function isOutside(value) {
      return (cfg.ucl != null && value > cfg.ucl) || (cfg.lcl != null && value < cfg.lcl);
    }

    function draw() {
      const radius = font().size / 4;
      const labels = payload.data.map((row) => row[cfg.x]);
      ticks = shorten(labels);
      drawnOn = new Date().toDateString();
      chart.data = {
        labels: labels,
        datasets: series.map((line) => {
          const color = cssColor(line.color);
          const values = payload.data.map((row) => row[line.column]);
          const points = values.map((v) => (isOutside(v) ? cssColor("--critical") : color));
          return {
            label: line.label,
            data: values,
            hidden: !line.shown,
            borderColor: color,
            backgroundColor: color,
            pointBackgroundColor: points,
            pointBorderColor: points,
            // 前後に値の無い点は線にならないので、点を省くカードでも描く
            pointRadius: values.map((v, i) =>
              compact && (values[i - 1] != null || values[i + 1] != null) ? 0 : radius
            ),
          };
        }),
      };
      // 出している上限・下限・目標は、縦軸の範囲に入れる(無ければ Infinity になり、使われない)
      const values = shownLimits().map((limit) => limit.value);
      chart.options.scales.y.suggestedMin = Math.min(...values);
      chart.options.scales.y.suggestedMax = Math.max(...values);
      slant();
      chart.update();
    }

    function update(next) {
      const empty = !next.data.some((row) => series.some((line) => row[line.column] != null));
      say(empty ? "データがありません" : "");
      if (empty) return;
      payload = next;
      if (!chart) {
        series.forEach((line) => {
          line.label = heading(line.column);
        });
        buildLegend();
        chart = makeChart();
      }
      draw();
    }

    function fail() {
      say("データを取得できません", true);
    }

    document.addEventListener("monitor:themechange", () => {
      if (chart) draw();
    });
    // 横軸の文字は、今日かどうかで変わる。日付が変わったら、同じデータでも描き直す
    setInterval(() => {
      if (chart && drawnOn !== new Date().toDateString()) draw();
    }, 60000);
    say("読み込み中");
    return { update: update, fail: fail };
  }

  window.MonitorChart = { create: create };
})();
