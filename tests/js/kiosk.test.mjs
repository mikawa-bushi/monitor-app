// 大型表示(kiosk.js)が、どのビューをどの順に映すかの単体テスト。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, flush, run } from "./fakes.mjs";

// rotateSeconds 秒ごとに切り替え、1 秒ごとに取得する大型表示を開く。wall.alerts を書き換えると、
// 次の取得からその内容が届く(実際の API と同じく、どのビューの応答にも全部のアラートが入る)。
// wall.broken に入れた名前のビューは取得に失敗し、wall.hanging に入れたビューは応答を返さない
// (どちらの番にも、その名前と「データを取得できません」が出る)。"alerts" なら、アラートの取得
async function openWall({
  names = ["a", "b", "c", "d"], alerts = [], display = {}, rotateSeconds = "10",
} = {}) {
  const ids = {};
  for (const id of [
    "kiosk",
    "kiosk-config",
    "kiosk-title",
    "kiosk-stale",
    "kiosk-unshown",
    "kiosk-clock",
    "status-light",
    "thead-row",
    "tbody",
    "kiosk-main",
    "kiosk-table",
    "kiosk-more",
    "kiosk-dots",
    "alert-banner",
    "kiosk-charts",
    "kiosk-table-wrap",
    "kiosk-message",
    "kpi-grid",
    "kiosk-progress-fill",
  ]) {
    ids[id] = new FakeElement("div");
  }
  ids.kiosk.dataset = { rotateSeconds, refreshInterval: "1000" };
  ids["kiosk-config"].textContent = JSON.stringify({
    views: names.map((name) => ({ name, title: name, chart: null })),
    alert_display: { blink: true, hold_kiosk: true, ...display },
  });
  ids["kiosk-stale"].hidden = ids["kiosk-message"].hidden = true;
  const clock = fakeClock();
  const watchers = []; // MutationObserver に渡された関数
  const wall = {
    alerts,
    broken: [],
    status: 500, // 失敗した取得の応答。0 なら、応答が無い
    hanging: [],
    clock,
    title: () => ids["kiosk-title"].textContent,
    bar: () => ids["kiosk-progress-fill"].style.width,
    // 進行バーが満ちるまでの秒数
    barLeft: () => parseFloat(ids["kiosk-progress-fill"].style.transition.split(" ")[1]) / 1000,
    light: () => ids["status-light"].className,
    stale: () => (ids["kiosk-stale"].hidden ? "" : ids["kiosk-stale"].textContent),
    // 表の場所に出ているもの
    shown: () =>
      ["kiosk-charts", "kiosk-table-wrap", "kiosk-message"].filter((id) => !ids[id].hidden).join(),
    pill: () => ids["kiosk-dots"].querySelector(".active").textContent,
    // 数字のカードを取れない(MonitorCore.poll が、クラス stale を付ける)
    ageCards(old) {
      ids["kpi-grid"].classList.toggle("stale", old);
      watchers.forEach((watcher) => watcher());
    },
    unshown: () => (ids["kiosk-unshown"].hidden ? "" : ids["kiosk-unshown"].textContent),
    banner: () => ids["alert-banner"].textContent,
    // アラートの行の、画面の名前
    sources: () =>
      ids["alert-banner"].querySelectorAll(".alert-source").map((el) => el.textContent).join(" "),
    press: (name) => ids["kiosk-dots"].children[names.indexOf(name)].click(),
    area: ids["kiosk-main"],
    // seconds 秒のあいだに映したビュー(同じビューが続く間は 1 つに数える)
    async watch(seconds) {
      const shown = [wall.title()];
      for (let i = 0; i < seconds; i++) {
        await clock.advance(1000);
        if (shown.at(-1) !== wall.title()) shown.push(wall.title());
      }
      return shown.join(" ");
    },
  };
  const context = vm.createContext({
    window: {},
    document: fakeDocument(ids),
    MonitorTable: { render() {} },
    ResizeObserver: class { observe() {} },
    MutationObserver: class {
      constructor(watcher) {
        watchers.push(watcher);
      }
      observe() {}
    },
    fetch: async (url) => {
      const name = url.split("/").pop();
      if (wall.hanging.includes(name)) return new Promise(() => {});
      const ok = !wall.broken.includes(name);
      if (!ok && !wall.status) throw new TypeError("Failed to fetch");
      const body = { title: name, alerts: wall.alerts };
      return {
        ok,
        status: ok ? 200 : wall.status,
        headers: { get: () => null },
        text: async () => JSON.stringify(body),
        json: async () => body,
      };
    },
    performance: { now: clock.now },
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
  });
  for (const script of ["core.js", "alerts-ui.js", "kiosk.js"]) run(script, context);
  await flush();
  return wall;
}

function alert(level, view) {
  return { view, view_title: view, column: "x", level, message: "m", count: 1 };
}

test("アラートが無ければ、すべてのビューを順に映す", async () => {
  const wall = await openWall();
  assert.equal(await wall.watch(45), "a b c d a");
});

test("重大なアラートが出たら、そのビューへすぐに移って留まる", async () => {
  const wall = await openWall();
  wall.alerts = [alert("warning", "b"), alert("critical", "c")];
  await wall.clock.advance(1000);
  assert.equal(wall.title(), "c");
  assert.equal(await wall.watch(35), "c");
  assert.equal(wall.bar(), "100%");
  assert.equal(wall.light(), "status-light critical");
});

test("重大なアラートのビューが 2 つなら、その 2 つを交互に映す", async () => {
  const wall = await openWall();
  await wall.clock.advance(4000);
  wall.alerts = [alert("critical", "d"), alert("critical", "b")];
  await wall.clock.advance(1000);
  assert.equal(await wall.watch(9), "b"); // 移ってから、ちょうど 1 回分の時間だけ映す
  assert.equal(await wall.watch(30), "b d b d");
});

test("ほかの重大なアラートが出たり消えたりしても、映す順番は進む", async () => {
  const steady = [alert("critical", "b"), alert("critical", "c")];
  const wall = await openWall({ alerts: steady });
  const shown = [];
  for (let i = 0; i < 20; i++) {
    wall.alerts = i % 2 ? steady : [...steady, alert("critical", "d")];
    shown.push(await wall.watch(3));
  }
  assert.match(shown.join(" "), /b.*c.*b.*c.*b/);
});

test("応答の返らないビューは番のうちにあきらめ、ほかのビューを順に映す", async () => {
  const wall = await openWall({ names: ["a", "b", "c"] });
  wall.hanging = ["b"];
  // 60 秒待つと、あきらめたときがいつも b の番になり、c が映ることはない
  assert.equal(await wall.watch(75), "a b c a b c a b");
});

test("切り替えの間隔が長くても、1 分で「データを更新できません」と出す", async () => {
  const wall = await openWall({ rotateSeconds: "120" });
  wall.hanging = ["a", "b", "c", "d"];
  await wall.clock.advance(62000);
  assert.equal(wall.stale(), "データを更新できません");
});

test("映すビューのデータが来ない間も、ほかの画面の重大なアラートを出す", async () => {
  for (const [how, lights] of [["hanging", ["ok", "critical"]], ["broken", ["stale"]]]) {
    const wall = await openWall({ names: ["a"] });
    wall[how] = ["a"];
    await wall.clock.advance(5000);
    wall.alerts = [alert("critical", "x")];
    const seen = new Set();
    for (let i = 0; i < 15; i++) {
      await wall.clock.advance(1000);
      seen.add(wall.light().replace("status-light ", ""));
    }
    assert.match(wall.banner(), /重大/);
    assert.deepEqual([...seen], lights); // データが古い間のランプは、灰色のまま
  }
});

test("重大なアラートのビューが 2 つなら、取得できると分かっている方へ移る", async () => {
  const wall = await openWall({ names: ["a", "b", "c", "d"] });
  wall.broken = ["b"];
  assert.equal(await wall.watch(25), "a b c");
  wall.alerts = [alert("critical", "b"), alert("critical", "d")];
  await wall.clock.advance(1000);
  assert.equal(wall.title(), "d");
});

test("重大なアラートの画面を取得できない間は、そこに留まらず、いつもどおり切り替える", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  await wall.clock.advance(1000);
  assert.equal(await wall.watch(15), "c");
  wall.broken = ["c"];
  assert.equal(await wall.watch(50), "c d a b c d");
  wall.broken = [];
  assert.equal(await wall.watch(60), "d a b c"); // 取得できたら、また留まる
});

test("取得できない重大な画面があっても、後から出た重大なアラートの画面を見せる", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  await wall.clock.advance(5000);
  wall.broken = ["c"];
  wall.alerts = [alert("critical", "c"), alert("critical", "b")];
  assert.equal(await wall.watch(40), "c b c b c");
  wall.broken = [];
  assert.equal(await wall.watch(20), "c b c");
});

test("データを取れない間は「データを更新できません」と出し、取れたら消す", async () => {
  const wall = await openWall();
  const state = () => [wall.title(), wall.light(), wall.shown(), wall.stale()];
  const fresh = ["a", "status-light ok", "kiosk-table-wrap", ""];
  assert.deepEqual(state(), fresh);
  wall.broken = ["a"];
  await wall.clock.advance(1000);
  const text = "データを更新できません";
  assert.deepEqual(state(), ["a", "status-light stale", "kiosk-table-wrap", text]);
  wall.broken = [];
  await wall.clock.advance(3000);
  assert.deepEqual(state(), fresh);
});

test("取得できないビューの番には、その名前と「データを取得できません」を出し、ほかのビューの表を残さない", async () => {
  const wall = await openWall({ names: ["a", "b"] });
  const state = () => [wall.title(), wall.pill(), wall.light(), wall.shown(), wall.stale()];
  wall.broken = ["b"];
  await wall.clock.advance(11000);
  const missing = ["b", "b", "status-light stale", "kiosk-message", ""];
  assert.deepEqual(state(), missing);
  await wall.clock.advance(10000);
  const table = ["a", "a", "status-light ok", "kiosk-table-wrap", ""];
  assert.deepEqual(state(), table);
  wall.hanging = ["b"]; // 応答を待つ間も、a の表は残さない
  await wall.clock.advance(29500);
  assert.deepEqual(state(), missing);
  wall.broken = wall.hanging = [];
  await wall.clock.advance(20000);
  assert.deepEqual(state(), ["b", "b", ...table.slice(2)]);
  wall.broken = ["a", "b"]; // どちらも取得できなくなったら、番ごとにその名前を出す
  assert.equal(await wall.watch(20), "b a b");
  assert.deepEqual(state(), missing);
});

test("サーバーが止まったら、どのビューの番にも「データを更新できません」と出す", async () => {
  for (const status of [0, 502]) { // 502 は、前に置いたプロキシの応答
    const wall = await openWall({ names: ["a", "b"] });
    wall.ageCards(true);
    Object.assign(wall, { broken: ["a", "b", "alerts"], status });
    for (let i = 0; i < 4; i++) {
      await wall.clock.advance(8000);
      assert.equal(wall.stale(), "データを更新できません", `${status}: ${i}`);
    }
  }
});

test("アラートの取得だけが失敗しても、ビューが取れていれば、古いとは書かない", async () => {
  const wall = await openWall({ names: ["a"] });
  Object.assign(wall, { broken: ["alerts"], status: 0 });
  for (let i = 0; i < 40; i++) {
    await wall.clock.advance(1000);
    assert.equal(wall.stale(), "", `${i} 秒`);
  }
});

test("数字のカードだけを取れない間は、そう書く", async () => {
  const wall = await openWall({ names: ["a"] });
  wall.ageCards(true);
  assert.equal(wall.stale(), "数字のカードを更新できません");
  wall.broken = ["a"];
  await wall.clock.advance(1000);
  assert.equal(wall.stale(), "データを更新できません"); // 表も取れない
  wall.broken = [];
  await wall.clock.advance(3000);
  assert.equal(wall.stale(), "数字のカードを更新できません");
  wall.ageCards(false);
  assert.equal(wall.stale(), "");
});

test("同じ重さのアラートは、いま映しているビューのものを先に出す", async () => {
  const wall = await openWall({
    alerts: ["b", "c", "d"].map((view) => alert("critical", view)).concat(alert("warning", "c")),
  });
  await wall.clock.advance(1000);
  const seen = [];
  for (let i = 0; i < 3; i++) {
    seen.push(wall.sources());
    await wall.clock.advance(10000);
  }
  assert.deepEqual(seen, ["b c d c", "c b d c", "d b c c"]);
});

test("進行バーは、次の画面へ替わる時刻に満ちる(途中で動き出したときも)", async () => {
  const wall = await openWall({ alerts: [alert("critical", "a")] });
  await wall.clock.advance(3000);
  assert.equal(wall.bar(), "100%");
  wall.alerts = [alert("critical", "a"), alert("critical", "b")];
  await wall.clock.advance(1000);
  const left = wall.barLeft();
  assert.equal(await wall.watch(left - 1), "a");
  assert.equal(await wall.watch(1), "a b");
  assert.equal(wall.barLeft(), 10);
});

test("重大なアラートのビューがこの画面に無ければ、いつもどおり切り替える", async () => {
  const wall = await openWall({ alerts: [alert("critical", "ほかのビュー")] });
  assert.equal(await wall.watch(45), "a b c d a");
  assert.equal(wall.light(), "status-light critical");
});

test("重大なアラートが収まったら、いつもの切り替えに戻る", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  await wall.clock.advance(1000);
  assert.equal(await wall.watch(15), "c");
  wall.alerts = [];
  assert.equal(await wall.watch(30), "c d a b");
});

test("留まらない設定なら、重大なアラートの間も切り替えを続ける", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")], display: { hold_kiosk: false } });
  assert.equal(await wall.watch(45), "a b c d a");
  assert.equal(wall.light(), "status-light critical");
});

test("出さない重大さのアラートの間も、ランプは「問題なし」の色にせず、わけを書く", async () => {
  const wall = await openWall({ alerts: [alert("warning", "c")], display: { warning: "off" } });
  assert.equal(wall.light(), "status-light warning");
  assert.equal(wall.unshown(), "出さない設定のアラート 1 件");
  wall.alerts = [];
  await wall.clock.advance(1000);
  assert.equal(wall.unshown(), "");
});

test("アラートの間に押したビューは、次の切り替えまで映す", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  await wall.clock.advance(5000);
  assert.equal(wall.title(), "c");
  wall.press("a");
  assert.equal(await wall.watch(9), "c a");
  assert.equal(await wall.watch(20), "a c");
});

test("ビューが 1 つなら切り替えず、進行バーは重大なアラートの間だけ満たす", async () => {
  const wall = await openWall({ names: ["a"] });
  assert.equal(await wall.watch(15), "a");
  assert.equal(wall.bar(), "0");
  wall.alerts = [alert("critical", "a")];
  await wall.clock.advance(1000);
  assert.equal(wall.bar(), "100%");
});

test("表を動かしたままにされても、切り替えの時刻に先頭の行へ戻る(同じビューに留まる間も)", async () => {
  const wall = await openWall({ names: ["a"] });
  wall.area.scrollTop = 300;
  await wall.watch(9);
  assert.equal(wall.area.scrollTop, 300);
  await wall.watch(1);
  assert.equal(wall.area.scrollTop, 0);
});

test("誰かが表を動かしている間は切り替えず、手を止めたら、次の切り替えの時刻に替わる", async () => {
  const wall = await openWall({ names: ["a", "b"] });
  await wall.watch(9);
  wall.area.listeners.scroll();
  assert.equal(wall.barLeft(), 10);
  assert.equal(await wall.watch(9), "a");
  assert.equal(await wall.watch(1), "a b");
});
