// ダッシュボードの並びを編集する画面(/?edit=1)。
//
// 編集中の並び draft は、設定の dashboard と同じ形で、すべてのビューと KPI が入っている。
//   { columns, cards: [{view, hidden, as_table, width}], kpis: [{kpi, hidden}] }
// どちらのリストも、出すものが先、隠すものが後。操作は draft を書き換えて render() を呼び、画面は
// いつも draft から描く。カードはダッシュボードと同じもの(dashboard-cards.js・kpis.js)を、動かす
// 道具と一緒に .edit-item に入れて並べる。
//
// #edit-data の JSON(pages.py の _edit_page()):
//   revision  … 画面を開いたときの設定の版
//   views     … [{name, title, chart, default}]。default は、何も書かなければ出るビュー
//   kpis      … {KPI のキー: 名前}
//   layout    … 今の並び(draft の最初の値)
//   dashboard … 今の設定の dashboard(ほかの人が変えたかを見分ける)
//   first     … config.py に書いてある並び。layout と同じ形

(function () {
  "use strict";

  const Core = window.MonitorCore;
  const make = Core.make;
  const byId = (id) => document.getElementById(id);

  const data = JSON.parse(byId("edit-data").textContent);
  const views = new Map(data.views.map((view) => [view.name, view]));
  const copy = (value) => JSON.parse(JSON.stringify(value));

  let draft = copy(data.layout);
  let revision = data.revision;
  // 開いたときの設定と、自分が保存しようとしたもの(返事が届かず、保存されたか分からないこともある)
  const known = [data.dashboard];
  let numbers = new Map(); // KPI のキー → /api/kpis の 1 件
  let lifted = false; // つかんで動かしている間は true
  let saving = false;
  let problem = null; // 保存できなかった理由と、次に押すもの: { text, action }

  const kpis = {
    list: () => draft.kpis,
    grid: byId("edit-kpis"),
    items: new Map(),
    titleOf: (entry) => data.kpis[entry.kpi],
    hintOf: () => "数字",
    equip: equipKpi,
  };
  const cards = {
    list: () => draft.cards,
    grid: byId("edit-cards"),
    items: new Map(),
    titleOf: (entry) => views.get(entry.view).title,
    hintOf: (entry) => (isTable(entry) ? "表" : "グラフ"),
    equip: equipCard,
  };
  const boards = [kpis, cards];

  const nameOf = (entry) => entry.view || entry.kpi;
  const isTable = (entry) => entry.as_table || !views.get(entry.view).chart;
  const shown = (list) => list.filter((entry) => !entry.hidden);
  const entryOf = (item) => item.board.list().find((entry) => nameOf(entry) === item.name);
  const positionOf = (item) => item.board.list().indexOf(entryOf(item));

  // ---- 部品 -----------------------------------------------------------
  function button(className, onClick, ...children) {
    const el = make("button", className, ...children);
    el.type = "button";
    el.addEventListener("click", onClick);
    return el;
  }

  function tool(icon, label, onClick, ...children) {
    const el = button("edit-tool edit-" + icon, onClick, Core.icon(icon), ...children);
    el.title = label;
    el.setAttribute("aria-label", label);
    return el;
  }

  // 1 つだけを選ぶボタンの並び。choices は [値, 言葉]。選ぶと pick(値) を呼ぶ
  function choice(label, choices, pick) {
    const buttons = choices.map(([value, text]) => [value, button("", () => pick(value), text)]);
    const node = make("div", "edit-choice", ...buttons.map(([, el]) => el));
    node.setAttribute("role", "group");
    node.setAttribute("aria-label", label);
    return {
      node: node,
      show: (selected, offered) =>
        buttons.forEach(([value, el]) => {
          el.setAttribute("aria-pressed", String(value === selected));
          el.hidden = Boolean(offered) && !offered.includes(value);
        }),
    };
  }

  // 押せないボタンも disabled にしない。フォーカスが外れて、続きをキーボードで動かせなくなるため
  function enable(el, on) {
    el.setAttribute("aria-disabled", String(!on));
  }
  function ignoreDisabled(event) {
    if (!lifted && !event.target.closest('[aria-disabled="true"]')) return;
    event.preventDefault();
    event.stopPropagation();
  }

  function announce(text) {
    byId("edit-live").textContent = text;
  }

  // ---- カード 1 枚と、その道具 ----------------------------------------
  function itemOf(board, entry) {
    const name = nameOf(entry);
    if (!board.items.has(name)) board.items.set(name, createItem(board, name, board.titleOf(entry)));
    return board.items.get(name);
  }

  function createItem(board, name, title) {
    const item = { board: board, name: name, title: title };
    item.grip = make("span", "edit-grip", Core.icon("grip"));
    item.grip.title = "つかんで動かす";
    item.grip.addEventListener("pointerdown", (event) => drag(item, event));
    item.grip.addEventListener("contextmenu", (event) => event.preventDefault()); // 指の長押しで出る
    item.left = tool("left", "前へ", () => move(item, positionOf(item) - 1));
    item.right = tool("right", "後ろへ", () => move(item, positionOf(item) + 1));
    item.hide = tool("hide", "隠す", () => hide(item), make("span", "", "隠す"));
    item.body = make("div", "edit-body");
    item.body.inert = true; // カードの中のリンクや凡例は、編集の間は押せない
    item.node = make("div", "card edit-item", make("div", "edit-tools", ...board.equip(item)), item.body);
    item.node.setAttribute("role", "group");
    item.node.setAttribute("aria-label", title);
    item.node.tabIndex = -1; // 加えたときに、ここへフォーカスを移す
    return item;
  }

  // equip* は、item に refresh(entry)(draft のとおりに描き直す)を足し、道具の並びを返す
  function equipKpi(item) {
    item.refresh = () => {
      const kpi = numbers.get(item.name);
      const waiting = () => make("div", "kpi-card", make("div", "kpi-title", item.title));
      item.body.replaceChildren(kpi ? window.MonitorKpis.create(kpi) : waiting());
    };
    return [item.grip, item.left, item.right, item.hide];
  }

  function equipCard(item) {
    const view = views.get(item.name);
    const made = new Map(); // 表か → カード。見せ方を戻したら、前に作ったカードを使う
    const kind = choice("見せ方", [[false, "グラフ"], [true, "表"]], (table) => {
      entryOf(item).as_table = table;
      render();
      feed.now();
    });
    kind.node.hidden = !view.chart;
    const width = choice("幅", [["normal", "標準"], ["wide", "広い"], ["full", "横いっぱい"]], (value) => {
      entryOf(item).width = value;
      render();
    });

    item.card = (entry) => {
      const table = isTable(entry);
      if (!made.has(table)) made.set(table, window.MonitorCards.create({ ...view, table: table }));
      return made.get(table);
    };
    item.refresh = (entry) => {
      const { node } = item.card(entry);
      if (item.body.firstChild !== node) item.body.replaceChildren(node);
      item.node.dataset.width = entry.width;
      kind.show(isTable(entry));
      const offered = draft.columns > 2 ? ["normal", "wide", "full"] : ["normal", "full"];
      width.show(offered.includes(entry.width) ? entry.width : "full", offered);
      width.node.hidden = draft.columns === 1;
    };
    const title = make("span", "edit-title", item.title);
    return [item.grip, title, item.left, item.right, kind.node, width.node, item.hide];
  }

  // ---- 描画 -----------------------------------------------------------
  // parent の中を nodes の並びにする。場所の合っているものには触らない
  function arrange(parent, nodes) {
    for (const child of [...parent.children]) if (!nodes.includes(child)) child.remove();
    nodes.forEach((node, i) => {
      if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null);
    });
  }

  function render() {
    const focused = document.activeElement;
    for (const board of boards) {
      const entries = shown(board.list());
      const nodes = entries.map((entry, i) => {
        const item = itemOf(board, entry);
        enable(item.left, i > 0);
        enable(item.right, i < entries.length - 1);
        item.refresh(entry);
        return item.node;
      });
      arrange(board.grid, nodes);
    }
    cards.grid.style.setProperty("--dash-columns", draft.columns);
    columns.show(draft.columns);
    renderTray();
    renderBar();
    // 置き直した要素からは、フォーカスが外れる
    if (focused.isConnected && focused !== document.activeElement) focused.focus({ preventScroll: true });
  }

  function renderTray() {
    const chips = boards.flatMap((board) =>
      board.list().filter((entry) => entry.hidden).map((entry) =>
        button("edit-chip", () => add(board, entry), Core.icon("plus"), board.titleOf(entry), make("small", "", board.hintOf(entry)))
      )
    );
    byId("edit-tray").replaceChildren(...chips);
    byId("edit-tray-text").textContent = chips.length ? "押すと、ダッシュボードに加わります。" : "すべて出しています。";
  }

  function renderBar() {
    const dirty = isChanged();
    byId("edit-area").inert = saving;
    enable(byId("edit-first"), !saving && !isFirst());
    enable(byId("edit-quit"), !saving);
    enable(byId("edit-save"), !saving && dirty);

    const status = byId("edit-status");
    let content = [dirty ? "保存していない変更があります" : "変更はありません"];
    if (problem) content = [problem.text, ...(problem.action ? [problem.action] : [])];
    if (saving) content = ["保存しています"];
    status.className = "settings-status " + (saving ? "" : problem ? "error" : dirty ? "dirty" : "");
    // 同じ文を書き直すと、読み上げが繰り返される
    const text = content.map((part) => part.textContent || part).join("");
    if (status.textContent !== text) status.replaceChildren(...content);
  }

  // ---- 操作 -----------------------------------------------------------
  function move(item, to) {
    const list = item.board.list();
    list.splice(to, 0, ...list.splice(positionOf(item), 1));
    render();
    item.node.scrollIntoView({ block: "nearest" });
    announce("「" + item.title + "」を " + (to + 1) + " 番目に動かしました");
  }

  function hide(item) {
    const list = item.board.list();
    const at = positionOf(item);
    const [entry] = list.splice(at, 1);
    entry.hidden = true;
    list.push(entry);
    render();
    const rest = shown(list);
    const next = rest[Math.min(at, rest.length - 1)];
    (next ? itemOf(item.board, next).hide : byId("edit-tray").firstChild).focus();
    announce("「" + item.title + "」を隠しました。「出していないカード」から戻せます");
  }

  function add(board, entry) {
    const list = board.list();
    list.splice(list.indexOf(entry), 1);
    entry.hidden = false;
    list.splice(shown(list).length, 0, entry);
    render();
    feed.now();
    const { node, title } = itemOf(board, entry);
    node.focus({ preventScroll: true });
    node.scrollIntoView({ block: "center" });
    announce("「" + title + "」を最後に加えました");
  }

  // つかんだカードを指やマウスに付いて動かし、入る場所を枠で見せる。離したら、そこに置く
  function drag(item, down) {
    if (lifted || down.button !== 0) return;
    const { node, grip } = item;
    const { grid } = item.board;
    const nodes = [...grid.children];
    const others = nodes.filter((other) => other !== node);
    const from = nodes.indexOf(node);
    const box = node.getBoundingClientRect();
    const slot = make("div", "edit-slot");
    slot.dataset.width = node.dataset.width || "normal";
    slot.style.height = box.height + "px";

    lifted = true;
    grid.style.minHeight = grid.offsetHeight + "px"; // 段が減っても、ページを縮めない(画面が跳ねる)
    node.classList.add("lifted");
    for (const side of ["left", "top", "width", "height"]) node.style[side] = box[side] + "px";

    // カードを i 番目に置いたときの、枠の場所(grid の左上から)。先に全部測っておくので、ほかの
    // カードが動いても変わらず、幅の違うカードの間でも、入る場所が行ったり来たりしない
    const put = (i) => grid.insertBefore(slot, others[i] || null);
    const places = nodes.map((_, i) => {
      put(i);
      const place = slot.getBoundingClientRect();
      const base = grid.getBoundingClientRect();
      return [place.left - base.left, place.top - base.top];
    });
    let to = from;
    put(to);

    let { clientX: x, clientY: y } = down;
    function follow() {
      const dx = x - down.clientX;
      const dy = y - down.clientY;
      node.style.translate = dx + "px " + dy + "px";
      const base = grid.getBoundingClientRect();
      const distances = places.map(([left, top]) =>
        Math.round(Math.hypot(box.left + dx - base.left - left, box.top + dy - base.top - top))
      );
      // 同じ場所になる番号が並んだら、後の方にする(前のカードの間に空きを作らない)
      const nearest = Math.min(...distances);
      if (distances[to] !== nearest) put((to = distances.lastIndexOf(nearest)));
    }

    // 画面の上下の端に近づけたら、ページを送る
    const EDGE = 72;
    const top = document.querySelector(".site-header").getBoundingClientRect().bottom + EDGE;
    let request = 0;
    let last = performance.now();
    function frame(now) {
      const bottom = byId("edit-bar").getBoundingClientRect().top - EDGE;
      const over = Math.max(-EDGE, Math.min(0, y - top)) + Math.min(EDGE, Math.max(0, y - bottom));
      const step = Math.round((over * (now - last)) / 60);
      if (step) window.scrollBy({ top: step, behavior: "instant" });
      last = now;
      follow();
      request = requestAnimationFrame(frame);
    }
    request = requestAnimationFrame(frame);

    const listeners = new AbortController();
    function end(drop) {
      listeners.abort();
      cancelAnimationFrame(request);
      if (drop) follow();
      slot.remove();
      node.classList.remove("lifted");
      node.removeAttribute("style");
      grid.style.minHeight = "";
      lifted = false;
      if (!drop) announce("元の場所に戻しました");
      else if (to !== from) move(item, to);
    }
    grip.setPointerCapture(down.pointerId);
    for (const type of ["pointermove", "pointerup", "pointercancel", "lostpointercapture"]) {
      grip.addEventListener(
        type,
        (event) => {
          if (event.pointerId !== down.pointerId) return;
          if (type === "pointermove" || type === "pointerup") ({ clientX: x, clientY: y } = event);
          if (type !== "pointermove") end(type === "pointerup");
        },
        { signal: listeners.signal }
      );
    }
    document.addEventListener("keydown", (event) => event.key === "Escape" && end(false), { signal: listeners.signal });
  }

  // ---- 保存 -----------------------------------------------------------
  // 画面に出るものだけを比べる(隠してあるカードの幅などは、違っても見た目が同じ)
  const look = (layout) => JSON.stringify([layout.columns, shown(layout.kpis), shown(layout.cards)]);
  const isChanged = () => look(draft) !== look(data.layout);
  const isFirst = () => look(draft) === look(data.first);

  // 何も書かなければ出るカードを隠すときだけ、隠すことも書く
  const written = () => ({
    columns: draft.columns,
    cards: draft.cards.filter((entry) => !entry.hidden || views.get(entry.view).default),
    kpis: draft.kpis,
  });

  // config.py の今の値をそのまま送ると、画面で変えた分が残らず、後で config.py を書き換えれば、その
  // 並びになる。設定ページで消したビューやグラフは外す(名前が残っていると保存できない)
  async function writtenFirst() {
    const now = await Core.getJson("/api/settings");
    const first = now.config_py.dashboard;
    const hasChart = (name) => name in now.settings.views && now.settings.views[name].chart;
    return { ...first, views: first.views.filter(hasChart) };
  }

  function fail(text, action) {
    saving = false;
    problem = { text: text, action: action };
    renderBar();
  }

  // 保存できなかった。status は応答の状態コード(応答が無ければ undefined)
  function refuse(status, message) {
    if (status === 401) {
      const login = make("a", "", "ログインする");
      login.href = Core.url("/login?next=" + encodeURIComponent("/?edit=1"));
      login.target = "_blank";
      fail("ログインの期限が切れています。別のタブでログインしてから、もう一度「保存」を押してください。", login);
      return;
    }
    const why = status ? "保存できませんでした(" + message + ")" : "サーバーにつながりません";
    const next = status ? "" : "つながったら、もう一度「保存」を押してください。";
    fail(why + "。変更はこの画面に残っています。" + next);
  }

  // 設定の版が変わっていた。ダッシュボードの設定が known のどれかなら、版だけを合わせて true
  async function catchUp() {
    const now = await Core.getJson("/api/settings");
    const { dashboard } = now.settings;
    if (known.some((mine) => JSON.stringify({ ...dashboard, ...mine }) === JSON.stringify(dashboard))) {
      revision = now.revision;
      return true;
    }
    if (!isChanged()) {
      window.location.reload(); // まだ何も変えていないので、新しい並びから始める
      return false;
    }
    const reload = button(
      "settings-btn",
      () => {
        window.removeEventListener("beforeunload", warn);
        window.location.reload();
      },
      "読み込み直す(今の変更は捨てる)"
    );
    fail("ほかの人が、先にダッシュボードの設定を変えました。今の変更は保存できません。", reload);
    return false;
  }

  async function save() {
    saving = true;
    problem = null;
    renderBar();
    try {
      const dashboard = copy(isFirst() ? await writtenFirst() : written());
      known.push(dashboard);
      const reply = await Core.send("PATCH", "/api/settings", { settings: { dashboard: dashboard }, revision: revision });
      if (reply.status === 200) return leave();
      if (reply.status === 409) return (await catchUp()) && (await save());
      refuse(reply.status, Core.errorMessage(reply.data, reply.status));
    } catch (e) {
      refuse(e.status, e.message);
    }
  }

  function warn(event) {
    if (!isChanged()) return;
    event.preventDefault();
    event.returnValue = "";
  }

  function leave() {
    window.removeEventListener("beforeunload", warn);
    window.location.replace(Core.url("/")); // 「戻る」で、古い並びの編集の画面に戻らない
  }

  // ---- 初期化 ---------------------------------------------------------
  const columns = choice("グラフを横に並べる数", [1, 2, 3, 4].map((n) => [n, String(n)]), (n) => {
    draft.columns = n;
    render();
  });
  byId("edit-columns").replaceWith(columns.node);
  render();

  document.addEventListener("click", ignoreDisabled, true);
  window.addEventListener("beforeunload", warn);
  byId("edit-save").addEventListener("click", save);
  byId("edit-quit").addEventListener("click", () => {
    const question = "保存していない変更があります。保存しないで終わりますか?";
    if (!isChanged() || window.confirm(question)) leave();
  });
  byId("edit-first").addEventListener("click", () => {
    draft = copy(data.first);
    render();
    feed.now();
    announce("最初の配置に戻しました。保存すると、全員の画面に反映されます");
  });

  // 編集の途中では読み直さない。並びが変わったかだけを確かめる(確かめられなければ、保存のときに分かる)
  Core.holdReload(async () => {
    if (saving || !(await catchUp().catch(() => false))) return;
    problem = null; // 前に保存できなかった理由は、もう当てはまらない
    renderBar();
  });
  const feed = window.MonitorCards.feed(cards.grid, parseInt(kpis.grid.dataset.refreshInterval, 10), () =>
    shown(draft.cards).map((entry) => itemOf(cards, entry).card(entry))
  );
  window.MonitorKpis.watch(kpis.grid, (list) => {
    numbers = new Map(list.map((kpi) => [kpi.key, kpi]));
    kpis.items.forEach((item) => item.refresh());
  });
})();
