// 大型表示(kiosk.js)が、どのビューをどの順に映すかの単体テスト。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, flush, run } from "./fakes.mjs";

// rotateSeconds 秒ごとに切り替え、1 秒ごとに取得する大型表示を開く。wall.alerts を書き換えると、
// 次の取得からその内容が届く(実際の API と同じく、どのビューの応答にも全部のアラートが入る)。
// wall.broken に入れた名前のビューは取得に失敗し、wall.hanging に入れたビューは応答を返さない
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
    "kiosk-progress-fill",
  ]) {
    ids[id] = new FakeElement("div");
  }
  ids.kiosk.dataset = { rotateSeconds, refreshInterval: "1000" };
  ids["kiosk-config"].textContent = JSON.stringify({
    views: names.map((name) => ({ name, title: name, chart: null })),
    alert_display: { blink: true, hold_kiosk: true, ...display },
  });
  ids["kiosk-stale"].hidden = true;
  const clock = fakeClock();
  const wall = {
    alerts,
    broken: [],
    hanging: [],
    clock,
    title: () => ids["kiosk-title"].textContent,
    bar: () => ids["kiosk-progress-fill"].style.width,
    // 進行バーが満ちるまでの秒数
    barLeft: () => parseFloat(ids["kiosk-progress-fill"].style.transition.split(" ")[1]) / 1000,
    light: () => ids["status-light"].className,
    stale: () => !ids["kiosk-stale"].hidden,
    unshown: () => (ids["kiosk-unshown"].hidden ? "" : ids["kiosk-unshown"].textContent),
    banner: () => ids["alert-banner"].textContent,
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
    fetch: async (url) => {
      const name = url.split("/").pop();
      if (wall.hanging.includes(name)) return new Promise(() => {});
      const body = { title: name, alerts: wall.alerts };
      return {
        ok: !wall.broken.includes(name),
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
  assert.equal(await wall.watch(75), "a c a c a");
});

test("切り替えの間隔が長くても、1 分で「データを更新できません」と出す", async () => {
  const wall = await openWall({ rotateSeconds: "120" });
  wall.hanging = ["a", "b", "c", "d"];
  await wall.clock.advance(62000);
  assert.ok(wall.stale());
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
  assert.equal(await wall.watch(25), "a c"); // b の番には、前の画面(a)が残る
  wall.alerts = [alert("critical", "b"), alert("critical", "d")];
  await wall.clock.advance(1000);
  assert.equal(wall.title(), "d");
});

test("重大なアラートの画面を取得できない間は、そこに留まらず、いつもどおり切り替える", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  await wall.clock.advance(1000);
  assert.equal(await wall.watch(15), "c");
  wall.broken = ["c"];
  assert.equal(await wall.watch(50), "c d a b d"); // c の番には、前の画面(b)が残る
  wall.broken = [];
  assert.equal(await wall.watch(60), "d a b c"); // 取得できたら、また留まる
});

test("取得できない重大な画面があっても、後から出た重大なアラートの画面を見せる", async () => {
  const wall = await openWall({ alerts: [alert("critical", "c")] });
  await wall.clock.advance(5000);
  wall.broken = ["c"];
  wall.alerts = [alert("critical", "c"), alert("critical", "b")];
  assert.equal(await wall.watch(40), "c b");
  wall.broken = [];
  assert.equal(await wall.watch(20), "b c b c");
});

test("データを取れない間は「データを更新できません」と出し、取れたら消す", async () => {
  const wall = await openWall();
  assert.equal(wall.stale(), false);
  wall.broken = ["a"];
  await wall.clock.advance(1000);
  assert.deepEqual([wall.title(), wall.light(), wall.stale()], ["a", "status-light stale", true]);
  wall.broken = [];
  await wall.clock.advance(3000);
  assert.deepEqual([wall.title(), wall.light(), wall.stale()], ["a", "status-light ok", false]);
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
