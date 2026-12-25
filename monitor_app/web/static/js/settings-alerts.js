// 設定ページの「アラート」のタブ(window.MonitorSettingsAlerts)。core.js と
// alerts-ui.js の後、settings.js の前に読み込む。
//
// 使い方(settings.js):
//   const editor = MonitorSettingsAlerts.create(panel, ui);
//   editor.render();       … 編集中のアラートと、画面での見せ方を描く
//   editor.openView(name); … その画面のアラートを開く。無ければ 1 つ足して開く
//
// ui は settings.js が渡す:
//   h・nextId・field・textInput・numberInput・selectInput・checkInput・checklist
//               … どのタブでも使う DOM の部品
//   changed()   … 未保存の変更があることを伝える
//   model()     … 編集中の内容。alerts の 1 件は config.py の AlertRule と同じ形
//   columns(v)  … 画面 v の結果の列名。SQL が動かないなどで分からなければ undefined
//   channels()  … 知らせる先 [{ name, ready }]
//
// アラート 1 件が 1 枚のカード。開いている間は、内容を変えるたびに
// POST /api/settings/alert-preview へ聞き、いまのデータでの結果と画面での出方を見せる。

(function () {
  "use strict";

  const Core = window.MonitorCore;
  const Alerts = window.MonitorAlerts;

  // 値の後に続けて読む言葉(「3 より小さい 行があるとき」)
  const OPS = [
    [">", "より大きい"],
    [">=", "以上の"],
    ["<", "より小さい"],
    ["<=", "以下の"],
    ["==", "と等しい"],
    ["!=", "と等しくない"],
  ];
  // セルの色分けの条件と、同じ意味の比べ方
  const THRESHOLD_OPS = [
    ["less_than", "<"],
    ["greater_than", ">"],
    ["equal_to", "=="],
  ];
  const CHANNEL_LABELS = {
    console: "サーバーのログ",
    webhook: "Slack・Teams など(Webhook)",
    email: "メール",
  };
  const DISPLAYS = [
    ["rows", "1 件ずつ並べる"],
    ["summary", "1 行にまとめる"],
    ["off", "出さない"],
  ];
  const PAUSE_MS = 400; // 入力がこれだけ止まったら、いまのデータで確かめる

  function create(panel, ui) {
    const h = ui.h;
    const opened = new WeakSet(); // カードを開いているアラート
    let redraws = []; // 各カードの結果を描き直す関数(見せ方を変えたとき)

    // -------------------------------------------------------------------------
    // 言葉
    // -------------------------------------------------------------------------
    function viewOf(name) {
      return ui.model().views.find((v) => v.name.trim() === name);
    }

    function viewTitle(name) {
      const view = viewOf(name);
      return view ? view.title || name : name + "(この画面はありません)";
    }

    function columnTitle(viewName, column) {
      const view = viewOf(viewName);
      const label = view && view.labels.find((l) => l.column.trim() === column);
      const missing = isMissing(viewName, column) ? "(この列はありません)" : "";
      return ((label && label.text) || column) + missing;
    }

    function isMissing(viewName, column) {
      const known = ui.columns(viewName);
      return !!known && known.indexOf(column) === -1;
    }

    // 「賞味期限が近いロット の 残日数 が 3 より小さい」
    function condition(rule) {
      if (!rule.column || rule.value === null) return "条件がまだ決まっていません";
      const words = OPS.find((op) => op[0] === rule.op)[1].replace(/の$/, "");
      const column = columnTitle(rule.view, rule.column);
      return viewTitle(rule.view) + " の " + column + " が " + rule.value + " " + words;
    }

    // いまのデータに当てはめた結果(alert-preview の応答)の説明。words は段落の中身、
    // row は画面に出る行も見せるか
    function explain(rule, found) {
      if (found.problem) return { words: [found.problem] };
      // 応答は保存してある設定でのもの。編集中に消した画面や列は、ここで分かる
      if (!viewOf(rule.view)) return { words: ["この画面がないため、このアラートは出ません"] };
      if (isMissing(rule.view, rule.column)) return { words: ["この列がないため、このアラートは出ません"] };

      const now = h("span", { className: "rule__range" });
      if (found.min !== null) {
        // 割り切れない値は、表のセルと同じく小数 2 桁まで
        const range = new Set([found.min, found.max].map((n) => Number(n.toFixed(2))));
        now.textContent = "(" + columnTitle(rule.view, rule.column) + "は今 " + Array.from(range).join("〜") + ")";
      }
      if (rule.value === null) return { words: ["値を入れると、当てはまる行を数えます", now] };
      if (!found.rows) return { words: ["いまはデータが 1 行もないため、当てはまる行はありません"] };
      if (!found.matches) return { words: ["いまのデータでは、当てはまる行はありません", now] };

      const matches = h("b", { text: found.matches + " 行" });
      const start = ["いまのデータでは " + found.rows + " 行のうち ", matches];
      if (ui.model().alert_display[rule.level] === "off") {
        const off = "。この重大さは、下の「画面での見せ方」で「出さない」にしてあります";
        return { words: start.concat("が当てはまります", now, off) };
      }
      if (!rule.enabled) {
        return { words: start.concat("が当てはまります", now, "。動かすと、次のように出ます"), row: true };
      }
      return { words: start.concat("が当てはまり、次のように出ます", now), row: true };
    }

    // -------------------------------------------------------------------------
    // アラート 1 件
    // -------------------------------------------------------------------------
    // その画面のセルの色分けかグラフの管理線があれば、それを最初の条件にする
    function firstCondition(viewName) {
      const view = viewOf(viewName) || { styles: [] };
      for (const style of view.styles) {
        const column = style.column.trim();
        const hit = THRESHOLD_OPS.find((pair) => style[pair[0]].value !== null);
        if (hit && !isMissing(viewName, column)) return { column: column, op: hit[1], value: style[hit[0]].value };
      }
      const chart = view.chart || {};
      const column = String(chart.y || "").split(",")[0].trim();
      if (column && chart.ucl) return { column: column, op: ">", value: chart.ucl };
      return { column: column || (ui.columns(viewName) || []).slice(-1)[0] || "" };
    }

    function addRule(viewName) {
      const rule = { op: ">", value: null, level: "warning", message: "", notify: [], enabled: true };
      Object.assign(rule, { view: viewName }, firstCondition(viewName));
      ui.model().alerts.push(rule);
      opened.add(rule);
      ui.changed();
      render();
      cardOf(rule).querySelector(".sentence select").focus();
    }

    function cardOf(rule) {
      return panel.querySelectorAll(".rule")[ui.model().alerts.indexOf(rule)];
    }

    function named(name, control) {
      control.setAttribute("aria-label", name);
      return control;
    }

    // [画面] の [列] が [値] [より小さい] 行があるとき、[重大] として知らせる
    function sentence(rule) {
      const column = h("span", {});
      const comparison = h("span", {});

      function fill() {
        const known = ui.columns(rule.view);
        const control = known
          ? ui.selectInput(rule, "column", options(known, rule.column, (c) => columnTitle(rule.view, c)))
          : ui.textInput(rule, "column", { placeholder: "列の名前" });
        column.replaceChildren(named("列", control), "が");
        comparison.replaceChildren(
          named("値", ui.numberInput(rule, "value")),
          named("比べ方", ui.selectInput(rule, "op", OPS))
        );
      }

      const names = ui.model().views.map((v) => v.name.trim()).filter(Boolean);
      const view = ui.selectInput(rule, "view", options(names, rule.view, viewTitle), {
        onChange: function () {
          const known = ui.columns(rule.view) || [];
          if (known.indexOf(rule.column) === -1) Object.assign(rule, firstCondition(rule.view));
          fill();
        },
      });
      fill();
      return h("div", { className: "sentence", role: "group", "aria-label": "知らせる条件" }, [
        h("span", {}, [named("画面", view), "の"]),
        column,
        comparison,
        "行があるとき、",
        h("span", {}, [named("重大さ", ui.selectInput(rule, "level", Alerts.LEVELS)), "として知らせる"]),
      ]);
    }

    // 選択肢。current が values に無くても、選んだままにする
    function options(values, current, title) {
      const all = values.indexOf(current) === -1 ? values.concat(current) : values;
      return all.map((value) => [value, title(value)]);
    }

    function channelList(rule) {
      const channels = ui.channels();
      return h("div", { className: "form-row" }, [
        h("span", { className: "settings-label", text: "画面のほかに知らせる先" }),
        ui.checklist(
          rule.notify,
          channels.map(function (channel) {
            const badge = h("span", { className: "settings-badge", text: "未設定" });
            return [channel.name, [CHANNEL_LABELS[channel.name], channel.ready ? null : badge]];
          })
        ),
        channels.every((channel) => channel.ready)
          ? null
          : h("p", {
              className: "form-hint",
              text: "「未設定」の知らせ先には、サーバーの .env に送り先を書くまで届きません",
            }),
      ]);
    }

    function card(rule) {
      const box = h("div", {});
      const body = h("div", { id: ui.nextId("rule"), className: "rule__body" });
      const head = h("button", {
        type: "button",
        className: "rule__head",
        "aria-controls": body.id,
        onclick: function () {
          setOpen(!opened.has(rule));
        },
      });
      const power = h("input", { type: "checkbox", role: "switch", className: "switch" });
      const message = ui.textInput(rule, "message");
      const text = h("p", { className: "form-hint", role: "status", text: "確かめています…" });
      const rows = h("ul", { className: "alert-rows" });
      const preview = h("div", { className: "rule__preview" }, [text, rows]);
      let seen = JSON.stringify(rule); // 最後に確かめた内容
      let answer = null; // 最後に届いた返事
      let turn = 0;
      let timer = 0;
      redraws.push(drawAnswer);

      function drawHead() {
        const words = condition(rule);
        const title = rule.message || words;
        const notes = [rule.enabled ? "" : "止めています", rule.message ? words : ""];
        box.className = "card rule level-" + rule.level + (rule.enabled ? "" : " is-off");
        named("アラート「" + title + "」", power);
        head.setAttribute("aria-expanded", String(opened.has(rule)));
        head.replaceChildren(
          Alerts.chip(rule.level),
          h("span", { className: "rule__text" }, [
            h("span", { className: "rule__title", text: title }),
            h("span", { className: "rule__condition", text: notes.filter(Boolean).join(" ・ ") }),
          ]),
          h("span", { className: "rule__action" }, [
            opened.has(rule) ? "閉じる" : "変える",
            Core.icon("down"),
          ])
        );
        body.hidden = !opened.has(rule);
      }

      function drawAnswer() {
        if (!answer) return;
        rows.replaceChildren();
        if (!answer.ok) {
          text.textContent =
            answer.status === 404
              ? "この画面はまだ保存していないため、いまのデータでは確かめられません"
              : "確かめられませんでした: " + Core.errorMessage(answer.data, answer.status);
          return;
        }
        const found = answer.data;
        const told = explain(rule, found);
        text.replaceChildren(...told.words);
        if (told.row) {
          const row = Alerts.row(found.alert, {});
          row.querySelector("a").target = "_blank"; // 編集の途中の、この画面から離れない
          rows.append(row);
        }
        // 文章が空なら、サーバーが条件から作った文章を薄く見せておく
        message.placeholder = rule.message || rule.value === null ? "" : found.alert.message;
      }

      function ask(wait) {
        clearTimeout(timer);
        turn += 1; // これより前に聞いた返事は、届いても古い
        const mine = turn;
        preview.setAttribute("aria-busy", "true");
        timer = setTimeout(async function () {
          // 値がまだ無くても、列の今の範囲は分かる
          const asked = Object.assign({}, rule, { value: rule.value === null ? 0 : rule.value });
          const got = await Core.send("POST", "/api/settings/alert-preview", asked).catch(() => ({
            data: { detail: { message: "サーバーにつながりません" } },
          }));
          if (mine !== turn) return;
          answer = got;
          preview.removeAttribute("aria-busy");
          drawAnswer();
        }, wait);
      }

      // 部品が rule を書き換えた後に、同じイベントがここへ上がってくる
      function edited() {
        const now = JSON.stringify(rule);
        if (now === seen) return;
        seen = now;
        drawHead();
        ask(PAUSE_MS);
      }

      function setOpen(on) {
        if (on) {
          opened.add(rule);
          if (!body.firstChild) fillBody();
          ask(0);
        } else {
          opened.delete(rule);
        }
        drawHead();
      }

      function fillBody() {
        body.append(
          sentence(rule),
          ui.field("画面と通知に出す文章", message, "空のままなら、条件から作った文章が出ます"),
          channelList(rule),
          preview,
          h("div", { className: "settings-item__footer" }, [
            h("button", {
              type: "button",
              className: "settings-btn settings-btn--quiet settings-btn--danger",
              text: "このアラートを削除",
              onclick: function () {
                const alerts = ui.model().alerts;
                const i = alerts.indexOf(rule);
                alerts.splice(i, 1);
                ui.changed();
                render();
                // 消したカードの次(無ければ前)へ。1 枚も無ければ「アラートを追加」へ
                const heads = panel.querySelectorAll(".rules-head button, .rule__head");
                heads[Math.min(i + 1, heads.length - 1)].focus({ preventScroll: true });
              },
            }),
          ])
        );
        body.addEventListener("input", edited);
        body.addEventListener("change", edited);
      }

      power.checked = rule.enabled;
      power.addEventListener("change", function () {
        rule.enabled = power.checked;
        ui.changed();
        drawHead();
        drawAnswer();
      });
      box.append(power, head, body);
      setOpen(opened.has(rule));
      return box;
    }

    // -------------------------------------------------------------------------
    // 画面での見せ方
    // -------------------------------------------------------------------------
    function displayRow(level, word) {
      const display = ui.model().alert_display;
      const group = ui.nextId("display");
      // 重大なアラートは隠せない(要らなければ、そのアラートを止める)
      const choices = DISPLAYS.filter((choice) => level !== "critical" || choice[0] !== "off");
      const segments = choices.map(function (choice) {
        const input = h("input", { type: "radio", name: group, value: choice[0] });
        input.checked = display[level] === choice[0];
        input.addEventListener("change", function () {
          display[level] = choice[0];
          ui.changed();
          redraws.forEach((redraw) => redraw());
        });
        return h("label", {}, [input, h("span", { text: choice[1] })]);
      });
      return h("div", { className: "display-row level-" + level }, [
        Alerts.chip(level),
        h("div", { className: "segments", role: "radiogroup", "aria-label": word + "の見せ方" }, segments),
      ]);
    }

    function displayCard() {
      const display = ui.model().alert_display;
      return h("div", { className: "card settings-card" }, [
        h("h3", { text: "画面での見せ方" }),
        h("p", { className: "form-hint", text: "ダッシュボード・表・大型表示で共通です。" }),
        ...Alerts.LEVELS.map((pair) => displayRow(pair[0], pair[1])),
        h("div", { className: "settings-channels" }, [
          ui.checkInput(display, "blink", "重大のとき、大型表示の枠を点滅させる"),
          ui.checkInput(display, "hold_kiosk", "重大のとき、大型表示をその画面で止める"),
        ]),
      ]);
    }

    // -------------------------------------------------------------------------
    function render() {
      const model = ui.model();
      const names = model.views.map((v) => v.name.trim()).filter(Boolean);
      // 見張る値の決まっている画面があれば、それから始める
      const first = names.find((name) => "value" in firstCondition(name)) || names[0];
      const none = "アラートはまだありません。「アラートを追加」を押すと、「在庫数 が 10 より小さい」のような条件で知らせられます。";
      redraws = [];
      panel.replaceChildren(
        h("div", { className: "rules-head" }, [
          h("p", {
            className: "form-hint",
            text: "データが条件に当てはまると、画面に出します。メールなどには、当てはまったときと、おさまったときに 1 回ずつ送ります。",
          }),
          h(
            "button",
            { type: "button", className: "settings-btn", disabled: !first, onclick: () => addRule(first) },
            [Core.icon("plus"), "アラートを追加"]
          ),
        ]),
        ...(model.alerts.length ? model.alerts.map(card) : [h("p", { className: "card empty", text: none })]),
        displayCard()
      );
    }

    function openView(name) {
      if (!viewOf(name)) return;
      const rules = ui.model().alerts.filter((rule) => rule.view === name);
      if (!rules.length) return addRule(name);
      rules.forEach((rule) => opened.add(rule));
      render();
      cardOf(rules[0]).scrollIntoView({ block: "nearest" });
    }

    return { render: render, openView: openView };
  }

  window.MonitorSettingsAlerts = { create: create };
})();
