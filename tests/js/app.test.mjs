// 表のページ(app.js)が、データの届き方を画面にどう書くかの単体テスト。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, flush, run } from "./fakes.mjs";

const VIEW = { title: "在庫", columns: ["id"], data: [{ id: 1 }], alerts: [] };

// 表のページを開く。サーバーから届くものは page.arrive(イベントの名前, 本文) で起こす。page.cut() は、
// つながってから何も届かずに切れたとき。page.online = false の間は、ポーリングの取得も失敗し、
// page.silent = true の間は、応答が返らない
async function open() {
  const ids = {};
  for (const id of [
    "app-data",
    "view-title",
    "thead-row",
    "tbody",
    "table-message",
    "status",
    "status-text",
    "alert-banner",
  ]) {
    ids[id] = new FakeElement("div");
  }
  ids["app-data"].dataset = {
    viewName: "stock",
    refreshInterval: "2000",
    refreshMode: "sse",
    alertDisplay: "{}",
  };
  ids.tbody.closest = () => null;
  ids["table-message"].textContent = "読み込み中";

  const clock = fakeClock();
  const sources = [];
  class EventSource {
    static CLOSED = 2;
    readyState = 0;
    listeners = {};
    constructor(url) {
      this.url = url;
      sources.push(this);
    }
    addEventListener(type, listener) {
      this.listeners[type] = listener;
    }
    close() {
      this.readyState = EventSource.CLOSED;
    }
  }
  const page = {
    clock,
    online: true,
    silent: false,
    status: () => [ids.status.className, ids["status-text"].textContent],
    message: () => (ids["table-message"].hidden ? "" : ids["table-message"].textContent),
    rows: () => ids.tbody.children.map((row) => row.textContent),
    streaming: () => sources.at(-1).readyState !== EventSource.CLOSED,
    streams: () => sources.length,
    arrive(type, data) {
      const source = sources.at(-1);
      if (type === "message") source.onmessage({ data: JSON.stringify(data) });
      else source.listeners[type]({ data });
    },
    cut() {
      sources.at(-1).onopen?.();
      sources.at(-1).onerror();
    },
  };
  const context = vm.createContext({
    window: { EventSource, addEventListener() {} },
    document: fakeDocument(ids),
    EventSource,
    fetch: async (url) => {
      if (page.silent) return new Promise(() => {});
      const body = url.endsWith("/api/alerts") ? { alerts: [] } : VIEW;
      const text = JSON.stringify(body);
      return {
        ok: page.online,
        status: page.online ? 200 : 500,
        headers: { get: () => null },
        text: async () => text,
        json: async () => body,
      };
    },
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
  });
  for (const script of ["core.js", "alerts-ui.js", "table-render.js"]) run(script, context);
  context.MonitorTable = context.window.MonitorTable;
  run("app.js", context);
  await flush();
  return page;
}

test("データが届くまでは「読み込み中」、届いたら表と「自動更新中」", async () => {
  const page = await open();
  assert.equal(page.message(), "読み込み中");
  page.arrive("message", VIEW);
  assert.deepEqual([page.message(), page.rows()], ["", ["1"]]);
  assert.deepEqual(page.status(), ["status live", "自動更新中"]);
});

test("サーバーがデータを取れなければそう書き、取れるようになったら戻す", async () => {
  const page = await open();
  page.arrive("failed", "QUERY_EXECUTION_ERROR");
  assert.equal(page.message(), "データを取得できません");
  assert.deepEqual(page.status(), ["status error", "データを取得できません"]);

  page.arrive("message", VIEW);
  assert.deepEqual([page.message(), page.rows()], ["", ["1"]]);

  page.arrive("failed", "QUERY_EXECUTION_ERROR");
  assert.deepEqual([page.message(), page.rows()], ["", ["1"]]); // 前のデータは残す
  assert.deepEqual(page.status(), ["status error", "データを更新できません"]);
  page.arrive("message", VIEW);
  assert.deepEqual(page.status(), ["status live", "自動更新中"]);
});

test("接続が切れたらそう書き、何も届かないまま続くなら別の方法で取得する", async () => {
  const page = await open();
  for (const type of ["message", "failed", "message"]) {
    page.arrive(type, VIEW); // 何かが届けば、数え直す
    for (let i = 0; i < 5; i++) page.cut();
    assert.deepEqual(page.status(), ["status error", "つなぎ直しています"]);
    assert.ok(page.streaming());
  }

  page.online = false;
  page.cut();
  await flush();
  assert.ok(!page.streaming());
  assert.deepEqual(page.status(), ["status error", "データを更新できません"]);
  page.online = true;
  await page.clock.advance(30_000);
  assert.deepEqual(page.status(), ["status live", "自動更新中"]);
});

test("つながったまま何も届かず、サーバーの応答も無ければ、そう書いてつなぎ直す", async () => {
  const page = await open();
  page.arrive("message", VIEW);
  page.online = false; // HTTP のエラーなら、サーバーは動いている(ログインの期限切れなど)
  await page.clock.advance(60_000);
  assert.deepEqual([page.status(), page.streams()], [["status live", "自動更新中"], 1]);

  page.silent = true; // 電源断・通信の切断
  await page.clock.advance(100_000);
  assert.deepEqual(page.status(), ["status error", "データを更新できません"]);
  assert.ok(page.streams() > 1);
  page.arrive("message", VIEW);
  assert.deepEqual(page.status(), ["status live", "自動更新中"]);
});
