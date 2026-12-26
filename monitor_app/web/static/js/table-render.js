// テーブル描画の共通部品(#20)。app.js と kiosk.js が共有する。
//
//   MonitorTable.render(theadRow, tbody, payload)
//       見出しの行(<tr>)と <tbody> を、payload の内容で描き直す。
//
// payload(/api/views/<v> の応答)のうち使うもの:
//   columns: string[], column_labels: { <col>: string },
//   data: object[], cell_styles: { <col>: {greater_than|less_than|equal_to:{value,class},
//                                          width, font_size, align, bold} }
//
// セル整形: number かつ非整数のみ ja-JP ロケールで整形。整数・文字列・null は不変。
// セルスタイル: 条件クラス(greater/less/equal の先勝ち)+ width/font_size/align/bold。
// align の無い列は、空のセルを除いてすべて数なら右にそろえる(見出しも)。先頭の列は行の名前
// (id・品番・年など)なので、数でも左のまま。

(function () {
  "use strict";

  var EMPTY_TEXT = "いまは表示するデータがありません。データが入ると、ここに自動で出ます。";

  function formatCell(value) {
    if (typeof value === "number" && !Number.isInteger(value)) {
      return value.toLocaleString("ja-JP", { maximumFractionDigits: 2 });
    }
    return value === null || value === undefined ? "" : String(value);
  }

  function cellClass(value, rules) {
    if (!rules) return "";
    var num = parseFloat(value);
    if (rules.greater_than && num > rules.greater_than.value) return rules.greater_than.class;
    if (rules.less_than && num < rules.less_than.value) return rules.less_than.class;
    if (rules.equal_to && num === rules.equal_to.value) return rules.equal_to.class;
    return "";
  }

  function applyCellStyles(td, value, rules) {
    if (!rules) return;
    var cls = cellClass(value, rules);
    if (cls) td.className = cls;
    if (rules.width) td.style.width = rules.width;
    if (rules.font_size) td.style.fontSize = rules.font_size;
    if (rules.bold) td.style.fontWeight = "bold";
  }

  function allNumbers(rows, col) {
    var values = rows.map((row) => row[col]).filter((v) => v != null && v !== "");
    return values.length > 0 && values.every((v) => typeof v === "number");
  }

  function render(theadRow, tbody, payload) {
    var cols = payload.columns;
    var rows = payload.data;
    var labels = payload.column_labels || {};
    var styles = payload.cell_styles || {};
    var aligns = cols.map(function (col, i) {
      if (styles[col] && styles[col].align) return styles[col].align;
      return i > 0 && allNumbers(rows, col) ? "right" : "";
    });

    theadRow.replaceChildren();
    cols.forEach(function (col, i) {
      var th = document.createElement("th");
      th.textContent = labels[col] || col; // labels に表示名(単位込み)があれば優先
      th.style.textAlign = aligns[i];
      theadRow.appendChild(th);
    });

    var frag = document.createDocumentFragment();
    if (rows.length === 0) {
      var tr = document.createElement("tr");
      var td = document.createElement("td");
      td.className = "empty";
      td.colSpan = cols.length || 1;
      td.textContent = EMPTY_TEXT;
      tr.appendChild(td);
      frag.appendChild(tr);
    }
    rows.forEach(function (row) {
      var rowTr = document.createElement("tr");
      cols.forEach(function (col, i) {
        var cell = document.createElement("td");
        var value = row[col];
        cell.textContent = formatCell(value);
        cell.style.textAlign = aligns[i];
        applyCellStyles(cell, value, styles[col]);
        rowTr.appendChild(cell);
      });
      frag.appendChild(rowTr);
    });
    tbody.replaceChildren(frag);
  }

  window.MonitorTable = { render: render };
})();
