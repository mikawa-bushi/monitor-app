// 表の描画(table-render.js)の単体テスト。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeDocument, run } from "./fakes.mjs";

// 描いた表。draw を続けて呼ぶと、同じ表に描き直す
function openTable() {
  const context = vm.createContext({ window: {}, document: fakeDocument() });
  run("table-render.js", context);
  const head = new FakeElement("tr");
  const body = new FakeElement("tbody");
  return {
    draw(columns, rows, extra) {
      const data = rows.map((row) => Object.fromEntries(columns.map((c, i) => [c, row[i]])));
      context.window.MonitorTable.render(head, body, { columns, data, ...extra });
    },
    // i 番目の列のそろえ方: [見出し, 1 行目, 2 行目, …]
    align: (i) => [head, ...body.children].map((row) => row.children[i].style.textAlign),
    text: () => body.children.map((row) => row.children.map((cell) => cell.textContent)),
    body,
  };
}

test("数だけの列は、見出しも値も右にそろえる", () => {
  const table = openTable();
  table.draw(["品名", "個数", "重さ"], [["牛乳", 12, 1.5], ["豆腐", 3, 0.35]]);
  assert.deepEqual(table.align(0), ["", "", ""]);
  assert.deepEqual(table.align(1), ["right", "right", "right"]);
  assert.deepEqual(table.align(2), ["right", "right", "right"]);
});

test("先頭の列は行の名前なので、数でも左のまま", () => {
  const table = openTable();
  table.draw(["id", "個数"], [[1, 12], [2, 3]]);
  assert.deepEqual(table.align(0), ["", "", ""]);
  assert.deepEqual(table.align(1), ["right", "right", "right"]);
});

test("空の値は数の列かどうかに数えず、空だけの列は数の列としない", () => {
  const table = openTable();
  table.draw(
    ["行", "a", "b", "c"],
    [["1", null, "", null], ["2", 7, 8, ""], ["3", "", null, null]]
  );
  assert.equal(table.align(1)[0], "right");
  assert.equal(table.align(2)[0], "right");
  assert.equal(table.align(3)[0], "");
});

test("数字でも文字として入っている値は、右にそろえない", () => {
  const table = openTable();
  table.draw(["品名", "品番", "点検"], [["牛乳", "4002", true], ["豆腐", 4003, 1]]);
  assert.equal(table.align(1)[0], "");
  assert.equal(table.align(2)[0], "");
});

test("設定の align があれば、見出しも値もそれに従う", () => {
  const table = openTable();
  const cell_styles = { 個数: { align: "center" }, 品名: { align: "right" } };
  table.draw(["品名", "個数"], [["牛乳", 12]], { cell_styles });
  assert.deepEqual(table.align(0), ["right", "right"]);
  assert.deepEqual(table.align(1), ["center", "center"]);
});

test("同じ列の値が数でなくなったら、見出しのそろえ方も変わる", () => {
  const table = openTable();
  table.draw(["時刻", "測定値"], [["9:00", 12]]);
  assert.deepEqual(table.align(1), ["right", "right"]);
  table.draw(["時刻", "測定値"], [["9:00", 12], ["9:05", "測定不可"]]);
  assert.deepEqual(table.align(1), ["", "", ""]);
});

test("数に桁区切りを足さない(年やロット番号も数だから)", () => {
  const table = openTable();
  table.draw(["年", "ロット"], [[2026, 261225001]]);
  assert.deepEqual(table.text(), [["2026", "261225001"]]);
});

test("行が無ければ、いまは無いことと、出てくるときのことを書く", () => {
  const table = openTable();
  table.draw(["a", "b"], []);
  assert.deepEqual(table.text(), [
    ["いまは表示するデータがありません。データが入ると、ここに自動で出ます。"],
  ]);
  assert.equal(table.body.querySelector("td").colSpan, 2);
});
