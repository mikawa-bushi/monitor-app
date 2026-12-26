// 数字のカード(kpis.js)の単体テスト。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, flush, run } from "./fakes.mjs";

const KPI = {
  key: "stock",
  title: "在庫",
  value: 5,
  display: "5",
  unit: "",
  target: null,
  target_display: null,
  higher_is_better: true,
  status: "neutral",
  failed: false,
  link_view: null,
};

// 1 秒ごとに load() の返す KPI を取得する画面。layout はダッシュボードの #dashboard-config
// (大型表示には無い)
async function open(load, layout) {
  const grid = new FakeElement("div");
  grid.dataset.refreshInterval = "1000";
  const ids = { "kpi-grid": grid };
  if (layout) ids["dashboard-config"] = { textContent: JSON.stringify(layout) };
  const clock = fakeClock();
  const context = vm.createContext({
    window: {},
    document: fakeDocument(ids),
    fetch: async () => {
      const text = JSON.stringify({ kpis: load() });
      return { ok: true, headers: { get: () => null }, text: async () => text };
    },
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
  });
  for (const script of ["core.js", "kpis.js"]) run(script, context);
  await flush();
  return { grid, clock };
}

// KPI に changes を重ねた 1 件のカード
async function draw(changes) {
  const { grid } = await open(() => [{ ...KPI, ...changes }]);
  return grid.children[0];
}

const lines = (card) => card.children.map((line) => line.textContent);
const icons = (card) => card.querySelectorAll("use").map((use) => use.getAttribute("href"));

test("目標に届いたかを、絵と言葉と目標の値で示す", async () => {
  const met = await draw({ target: 75, target_display: "75.0", unit: "%", status: "good" });
  assert.deepEqual(lines(met), ["在庫", "5%", "達成 目標 75.0%以上"]);
  assert.deepEqual(icons(met), ["#i-check"]);

  const missed = await draw({
    target: 0,
    target_display: "0",
    unit: "品目",
    higher_is_better: false,
    status: "bad",
  });
  assert.deepEqual(lines(missed), ["在庫", "5品目", "未達 目標 0 品目以下"]);
  assert.deepEqual(icons(missed), ["#i-cross"]);
});

test("単位の無い目標は、数字だけで書く", async () => {
  const card = await draw({ target: 1500, target_display: "1,500", status: "good" });
  assert.equal(lines(card)[2], "達成 目標 1,500以上");
});

test("目標が無ければ、達成も未達も書かない", async () => {
  assert.deepEqual(lines(await draw({ unit: "個" })), ["在庫", "5個"]);
});

test("値が無ければ、単位も目標も書かず、データが無いと書く", async () => {
  const card = await draw({ value: null, display: "—", target: 95, unit: "%" });
  assert.deepEqual(lines(card), ["在庫", "—", "データがありません"]);
});

test("SQL が失敗した KPI は、データが無いときと言葉を分ける", async () => {
  const card = await draw({ value: null, display: "—", failed: true });
  assert.deepEqual(lines(card), ["在庫", "—", "データを取得できません"]);
});

test("開く画面があるカードだけ、リンクにして矢印を付ける", async () => {
  const link = await draw({ link_view: "在庫 一覧" });
  assert.equal(link.tagName, "a");
  assert.equal(link.href, "/table/" + encodeURIComponent("在庫 一覧"));
  assert.deepEqual(icons(link), ["#i-right"]);

  const plain = await draw({});
  assert.equal(plain.tagName, "div");
  assert.deepEqual(icons(plain), []);
});

test("ダッシュボードは設定した KPI だけをその順に、大型表示は全部を出す", async () => {
  const all = () => ["a", "b", "c"].map((key) => ({ ...KPI, key, title: key }));
  const titles = ({ grid }) => grid.children.map((card) => lines(card)[0]);
  assert.deepEqual(titles(await open(all, { kpis: ["c", "a"] })), ["c", "a"]);
  assert.deepEqual(titles(await open(all)), ["a", "b", "c"]);
});

test("取得できない間は、前のカードを残して古いことを示し、取れたら戻す", async () => {
  let online = true;
  const { grid, clock } = await open(() => {
    if (!online) throw new Error("offline");
    return [KPI];
  });
  online = false;
  await clock.advance(1000);
  assert.ok(grid.classList.contains("stale"));
  assert.deepEqual(lines(grid.children[0]), ["在庫", "5"]);
  online = true;
  await clock.advance(60_000);
  assert.ok(!grid.classList.contains("stale"));
});
