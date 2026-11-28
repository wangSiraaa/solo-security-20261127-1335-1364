// Minimal DOM shim sufficient to run the real renderer + controller headlessly.
//
// This is NOT a browser: it is a tiny, dependency-free model of the subset of
// the DOM API the renderer uses (createElement, appendChild, replaceChildren,
// setAttribute, dataset, textContent, classList, closest, querySelector by the
// handful of attribute selectors we use, value/checked, focus, event dispatch).
// It lets the integration tests exercise the actual render code paths and
// inspect the resulting attribute tree, standing in for a browser accessibility
// tree when no browser is installed offline.

class ClassList {
  constructor(el) { this.el = el; }
  get _set() {
    return new Set(this.el.className.split(/\s+/).filter(Boolean));
  }
  add(...c) { this.el.className = [...this._set, ...c].join(' '); }
  remove(...c) {
    const s = this._set;
    for (const x of c) s.delete(x);
    this.el.className = [...s].join(' ');
  }
  contains(c) { return this._set.has(c); }
  toggle(c, force) {
    const has = this.contains(c);
    if (force === true) { if (!has) this.add(c); return true; }
    if (force === false) { if (has) this.remove(c); return false; }
    if (has) { this.remove(c); return false; }
    this.add(c); return true;
  }
}

export class TextNode {
  constructor(text) { this.nodeType = 3; this.textContent = text; this.parentNode = null; }
  get text() { return this.textContent; }
}

export class Element {
  constructor(tag) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this.attributes = new Map();
    this.children = [];
    this.parentNode = null;
    this.style = {};
    this._textContent = '';
    this._value = '';
    this.value = '';
    this.checked = false;
    this.selected = false;
    this.disabled = false;
    this._classList = new ClassList(this);
    this._listeners = new Map();
    this.dataset = new Proxy(this.attributes, {
      get: (attrs, key) => {
        const k = 'data-' + camelToKebab(String(key));
        return attrs.get(k);
      },
      set: (attrs, key, val) => {
        attrs.set('data-' + camelToKebab(String(key)), String(val));
        return true;
      },
      has: (attrs, key) => attrs.has('data-' + camelToKebab(String(key))),
      ownKeys: (attrs) =>
        [...attrs.keys()].filter((k) => k.startsWith('data-')).map((k) => kebabToCamel(k.slice(5))),
      getOwnPropertyDescriptor: (attrs, key) => {
        const k = 'data-' + camelToKebab(String(key));
        if (!attrs.has(k)) return undefined;
        return { enumerable: true, configurable: true, value: attrs.get(k) };
      },
    });
  }
  get className() { return this.getAttribute('class') || ''; }
  set className(v) { this.setAttribute('class', v); }
  get classList() { return this._classList; }

  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this.children.map((c) => c.textContent).join('');
  }
  set textContent(v) {
    this.children = [];
    this._textContent = String(v);
  }

  setAttribute(name, value) {
    if (name === 'value') { this.value = String(value); }
    this.attributes.set(name, String(value));
    if (name === 'disabled') this.disabled = true;
    if (name === 'checked') this.checked = true;
    if (name === 'selected') this.selected = true;
  }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  hasAttribute(name) { return this.attributes.has(name); }
  removeAttribute(name) { this.attributes.delete(name); }

  appendChild(child) {
    if (child == null) return child;
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new TextNode(n) : n); }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    this._textContent = '';
    for (const n of nodes) this.appendChild(typeof n === 'string' ? new TextNode(n) : n);
  }

  focus() { this.ownerDocument.activeElement = this; }
  get id() { return this.getAttribute('id') || ''; }

  // CSS-selector: supports [attr], [attr="val"], and descendant chains of those,
  // plus tag names. Sufficient for the selectors used in controller/render.
  matches(selector) {
    if (selector.startsWith('.')) {
      const classes = selector.slice(1).split('.');
      return classes.every((c) => this.className.split(/\s+/).includes(c));
    }
    if (selector.startsWith('[')) {
      const m = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(selector);
      if (!m) return false;
      const [, attr, val] = m;
      if (val === undefined) return this.hasAttribute(attr);
      return this.getAttribute(attr) === val;
    }
    // tag[attr=val] e.g. select[data-field]
    const tm = /^([\w-]+)\[([\w-]+)(?:="([^"]*)")?\]$/.exec(selector);
    if (tm) {
      if (this.tagName !== tm[1].toUpperCase()) return false;
      if (tm[3] === undefined) return this.hasAttribute(tm[2]);
      return this.getAttribute(tm[2]) === tm[3];
    }
    // tag.class or tag.class[attr]
    const tcm = /^([\w-]+)\.(\w+)$/.exec(selector);
    if (tcm) {
      return this.tagName === tcm[1].toUpperCase() && this.className.split(/\s+/).includes(tcm[2]);
    }
    const simple = /^([\w-]+)$/.exec(selector);
    if (simple) return this.tagName === selector.toUpperCase();
    return false;
  }

  closest(selector) {
    let node = this;
    while (node && node.nodeType === 1) {
      if (node.matches(selector)) return node;
      node = node.parentNode;
    }
    return null;
  }

  querySelector(selector) {
    // Supports a single selector or "A B" descendant.
    const parts = selector.trim().split(/\s+/);
    return this._query(parts, null);
  }
  _query(parts, prefix) {
    for (const child of this.children) {
      if (child.nodeType !== 1) continue;
      if (child.matches(parts[0])) {
        if (parts.length === 1) return child;
        const found = child._query(parts.slice(1), child);
        if (found) return found;
      }
      const nested = child._query(parts, prefix);
      if (nested) return nested;
    }
    return null;
  }
  querySelectorAll(selector) {
    const parts = selector.trim().split(/\s+/);
    const out = [];
    const collect = (el) => {
      for (const child of el.children) {
        if (child.nodeType !== 1) continue;
        if (child.matches(parts[0])) {
          if (parts.length === 1) out.push(child);
          else {
            const sub = (e, p) => {
              for (const c of e.children) {
                if (c.nodeType !== 1) continue;
                if (c.matches(p[0])) {
                  if (p.length === 1) out.push(c);
                  else sub(c, p.slice(1));
                }
                sub(c, p);
              }
            };
            sub(child, parts.slice(1));
          }
        }
        collect(child);
      }
    };
    collect(this);
    return out;
  }

  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  dispatchEvent(event) {
    event.target = event.target || this;
    const walk = (node) => {
      if (!node) return false;
      for (const fn of node._listeners.get(event.type) || []) {
        if (fn(event) === false) return true;
      }
      if (event.cancelBubble) return true;
      return walk(node.parentNode);
    };
    return !walk(this);
  }
}

function camelToKebab(s) { return s.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase()); }
function kebabToCamel(s) { return s.replace(/-([a-z])/g, (_, c) => c.toUpperCase()); }

export class Document {
  constructor() {
    this.documentElement = new Element('html');
    this.body = new Element('body');
    this.documentElement.appendChild(this.body);
    this.activeElement = this.body;
  }
  createElement(tag) { return new Element(tag); }
  createTextNode(text) { return new TextNode(text); }
  getElementById(id) { return this._find(this.documentElement, (e) => e.id === id); }
  querySelector(sel) { return this.documentElement.querySelector(sel); }
  querySelectorAll(sel) { return this.documentElement.querySelectorAll(sel); }
  _find(el, pred) {
    for (const c of el.children) {
      if (c.nodeType !== 1) continue;
      if (pred(c)) return c;
      const hit = this._find(c, pred);
      if (hit) return hit;
    }
    return null;
  }
}

// Install the shim as a global-ish `document` for modules that reference it.
export function installDom() {
  const doc = new Document();
  const window = {
    document: doc,
    localStorage: makeMemoryStorage(),
  };
  return { doc, window };
}

export function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    _map: map,
  };
}

// Elevate node + descendants' inline layout only if a test needs it.
export function dump(el, depth = 0) {
  const pad = '  '.repeat(depth);
  if (el.nodeType === 3) return `${pad}"${el.textContent}"`;
  const attrs = [...el.attributes.entries()]
    .map(([k, v]) => (v === '' ? k : `${k}="${v}"`))
    .join(' ');
  const line = `${pad}<${el.tagName.toLowerCase()}${attrs ? ' ' + attrs : ''}>`;
  const kids = el.children.map((c) => dump(c, depth + 1)).join('\n');
  return kids ? `${line}\n${kids}` : line;
}
