// 大型表示(kiosk.js)が、どのビューをどの順に映すかの単体テスト。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, flush, run } from "./fakes.mjs";

// 10 秒ごとに切り替え、1 秒ごとに取得する大型表示を開く。wall.alerts を書き換えると、
// 次の取得からその内容が届く(実際の API と同じく、どのビューの応答にも全部のアラートが入る)
async function openWall({ names = ["a", "b", "c", "d"], alerts = [] } = {}) {
  const ids = {};
  for (const id of [
    "kiosk",
    "kiosk-config",
    "kiosk-title",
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
    "kiosk-progress-fill",
  ]) {
    ids[id] = new FakeElement("div");
  }
  ids.kiosk.dataset = { rotateSeconds: "10", refreshInterval: "1000" };
  ids["kiosk-config"].textContent = JSON.stringify({
    views: names.map((name) => ({ name, title: name, chart: null })),
  });
  const clock = fakeClock();
  const wall = {
    alerts,
    clock,
    title: () => ids["kiosk-title"].textContent,
    bar: () => ids["kiosk-progress-fill"].style.width,
    light: () => ids["status-light"].className,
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
    fetch: async (url) => ({
      ok: true,
      headers: { get: () => null },
      text: async () => JSON.stringify({ title: url.split("/").pop(), alerts: wall.alerts }),
    }),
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

test("重大なアラートのビューがこの画面に無ければ、いつもどおり切り替える", async () => {
  const wall = await openWall({ alerts: [alert("critical", "ほかのビュー")] });
  assert.equal(await wall.watch(45), "a b c d a");
  assert.equal(wall.light(), "status-light critical");
});

test("重大なアラートが収まったら、いつもの切り替えに戻る", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  assert.equal(await wall.watch(15), "a c");
  wall.alerts = [];
  assert.equal(await wall.watch(35), "c d a b");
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
