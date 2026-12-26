// *.test.mjs で共有する、ブラウザの代わり(スクリプトの読み込み・仮想タイマー・最小限の DOM)。
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const here = path.dirname(fileURLToPath(import.meta.url));

// monitor_app/web/static/js/<name> を context の中で実行する
export function run(name, context) {
  const file = path.join(here, "..", "..", "monitor_app", "web", "static", "js", name);
  vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: name });
}

// 手動で進める仮想タイマー
export function fakeClock() {
  let now = 0;
  let seq = 0;
  const timers = new Map();
  function add(fn, ms, every) {
    const id = ++seq;
    timers.set(id, { at: now + (ms || 0), fn, every });
    return id;
  }
  const remove = (id) => timers.delete(id);
  return {
    now: () => now,
    setTimeout: (fn, ms) => add(fn, ms, null),
    clearTimeout: remove,
    setInterval: (fn, ms) => add(fn, ms, ms),
    clearInterval: remove,
    pending() {
      return [...timers.values()].map((t) => t.at - now).sort((a, b) => a - b);
    },
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers.entries()]
          .filter(([, t]) => t.at <= end)
          .sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        const [id, timer] = due;
        now = timer.at;
        if (timer.every) timer.at += timer.every;
        else timers.delete(id);
        timer.fn();
        await flush();
      }
      now = end;
      await flush();
    },
  };
}

export async function flush() {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

// 画面の部品。innerHTML は使わせない(データに入った HTML がそのまま動くため)
export class FakeElement {
  constructor(tag) {
    this.tagName = tag;
    this.className = "";
    this.childNodes = [];
    this.attributes = {};
    this.dataset = {};
    this.style = { setProperty: (name, value) => (this.style[name] = String(value)) };
    this.listeners = {};
    const classes = () => this.className.split(" ").filter(Boolean);
    this.classList = {
      contains: (name) => classes().includes(name),
      add: (name) => this.classList.toggle(name, true),
      remove: (name) => this.classList.toggle(name, false),
      toggle: (name, on = !classes().includes(name)) => {
        const others = classes().filter((c) => c !== name);
        this.className = (on ? [...others, name] : others).join(" ");
      },
    };
  }
  get children() {
    return this.childNodes.filter((node) => node instanceof FakeElement);
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node.tagName === "#fragment") this.append(...node.children);
      else this.childNodes.push(node instanceof FakeElement ? node : { textContent: String(node) });
    }
  }
  appendChild(node) {
    this.append(node);
    return node;
  }
  replaceChildren(...nodes) {
    this.childNodes = [];
    this.append(...nodes);
  }
  get textContent() {
    return this.childNodes.map((node) => node.textContent).join("");
  }
  set textContent(text) {
    this.replaceChildren(text);
  }
  set innerHTML(html) {
    throw new Error("innerHTML に書いた: " + html);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  getAttribute(name) {
    return this.attributes[name] ?? null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
  }
  addEventListener(type, listener) {
    this.listeners[type] = listener;
  }
  click() {
    this.listeners.click();
  }
  getBoundingClientRect() {
    return { left: 0, right: 0 }; // 大きさは無い
  }
  scrollTo(left, top) {
    this.scrollLeft = left;
    this.scrollTop = top;
  }
  // 「tag」「.class」「tag[prop]」だけに対応する
  querySelectorAll(selector) {
    const [, tag, cls, prop] = selector.match(/^(\w*)(?:\.([\w-]+))?(?:\[(\w+)\])?$/);
    return this.children.flatMap((child) => {
      const hit =
        (!tag || child.tagName === tag) &&
        (!cls || child.classList.contains(cls)) &&
        (!prop || child[prop]);
      return (hit ? [child] : []).concat(child.querySelectorAll(selector));
    });
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

// ids: getElementById で返す要素({ id: FakeElement })
export function fakeDocument(ids = {}) {
  return {
    body: new FakeElement("body"),
    createElement: (tag) => new FakeElement(tag),
    createElementNS: (ns, tag) => new FakeElement(tag),
    createDocumentFragment: () => new FakeElement("#fragment"),
    getElementById: (id) => ids[id] || null,
    querySelector: () => null,
    addEventListener() {},
  };
}
