/*!
 * jolt-ha-card — MIT License, Copyright (c) 2026 Mieszko Syty (see LICENSE).
 * Bundles lit (BSD-3-Clause):
Copyright (c) 2017 Google LLC. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
 */
/**
 * @license
 * Copyright 2019 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const Oe = globalThis, at = Oe.ShadowRoot && (Oe.ShadyCSS === void 0 || Oe.ShadyCSS.nativeShadow) && "adoptedStyleSheets" in Document.prototype && "replace" in CSSStyleSheet.prototype, ct = Symbol(), mt = /* @__PURE__ */ new WeakMap();
let Bt = class {
  constructor(e, t, n) {
    if (this._$cssResult$ = !0, n !== ct) throw Error("CSSResult is not constructable. Use `unsafeCSS` or `css` instead.");
    this.cssText = e, this.t = t;
  }
  get styleSheet() {
    let e = this.o;
    const t = this.t;
    if (at && e === void 0) {
      const n = t !== void 0 && t.length === 1;
      n && (e = mt.get(t)), e === void 0 && ((this.o = e = new CSSStyleSheet()).replaceSync(this.cssText), n && mt.set(t, e));
    }
    return e;
  }
  toString() {
    return this.cssText;
  }
};
const mn = (i) => new Bt(typeof i == "string" ? i : i + "", void 0, ct), Dt = (i, ...e) => {
  const t = i.length === 1 ? i[0] : e.reduce((n, o, s) => n + ((r) => {
    if (r._$cssResult$ === !0) return r.cssText;
    if (typeof r == "number") return r;
    throw Error("Value passed to 'css' function must be a 'css' function result: " + r + ". Use 'unsafeCSS' to pass non-literal values, but take care to ensure page security.");
  })(o) + i[s + 1], i[0]);
  return new Bt(t, i, ct);
}, An = (i, e) => {
  if (at) i.adoptedStyleSheets = e.map((t) => t instanceof CSSStyleSheet ? t : t.styleSheet);
  else for (const t of e) {
    const n = document.createElement("style"), o = Oe.litNonce;
    o !== void 0 && n.setAttribute("nonce", o), n.textContent = t.cssText, i.appendChild(n);
  }
}, At = at ? (i) => i : (i) => i instanceof CSSStyleSheet ? ((e) => {
  let t = "";
  for (const n of e.cssRules) t += n.cssText;
  return mn(t);
})(i) : i;
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const { is: yn, defineProperty: vn, getOwnPropertyDescriptor: bn, getOwnPropertyNames: wn, getOwnPropertySymbols: kn, getPrototypeOf: _n } = Object, Ne = globalThis, yt = Ne.trustedTypes, Cn = yt ? yt.emptyScript : "", xn = Ne.reactiveElementPolyfillSupport, ve = (i, e) => i, We = { toAttribute(i, e) {
  switch (e) {
    case Boolean:
      i = i ? Cn : null;
      break;
    case Object:
    case Array:
      i = i == null ? i : JSON.stringify(i);
  }
  return i;
}, fromAttribute(i, e) {
  let t = i;
  switch (e) {
    case Boolean:
      t = i !== null;
      break;
    case Number:
      t = i === null ? null : Number(i);
      break;
    case Object:
    case Array:
      try {
        t = JSON.parse(i);
      } catch {
        t = null;
      }
  }
  return t;
} }, $t = (i, e) => !yn(i, e), vt = { attribute: !0, type: String, converter: We, reflect: !1, useDefault: !1, hasChanged: $t };
Symbol.metadata ??= Symbol("metadata"), Ne.litPropertyMetadata ??= /* @__PURE__ */ new WeakMap();
let le = class extends HTMLElement {
  static addInitializer(e) {
    this._$Ei(), (this.l ??= []).push(e);
  }
  static get observedAttributes() {
    return this.finalize(), this._$Eh && [...this._$Eh.keys()];
  }
  static createProperty(e, t = vt) {
    if (t.state && (t.attribute = !1), this._$Ei(), this.prototype.hasOwnProperty(e) && ((t = Object.create(t)).wrapped = !0), this.elementProperties.set(e, t), !t.noAccessor) {
      const n = Symbol(), o = this.getPropertyDescriptor(e, n, t);
      o !== void 0 && vn(this.prototype, e, o);
    }
  }
  static getPropertyDescriptor(e, t, n) {
    const { get: o, set: s } = bn(this.prototype, e) ?? { get() {
      return this[t];
    }, set(r) {
      this[t] = r;
    } };
    return { get: o, set(r) {
      const c = o?.call(this);
      s?.call(this, r), this.requestUpdate(e, c, n);
    }, configurable: !0, enumerable: !0 };
  }
  static getPropertyOptions(e) {
    return this.elementProperties.get(e) ?? vt;
  }
  static _$Ei() {
    if (this.hasOwnProperty(ve("elementProperties"))) return;
    const e = _n(this);
    e.finalize(), e.l !== void 0 && (this.l = [...e.l]), this.elementProperties = new Map(e.elementProperties);
  }
  static finalize() {
    if (this.hasOwnProperty(ve("finalized"))) return;
    if (this.finalized = !0, this._$Ei(), this.hasOwnProperty(ve("properties"))) {
      const t = this.properties, n = [...wn(t), ...kn(t)];
      for (const o of n) this.createProperty(o, t[o]);
    }
    const e = this[Symbol.metadata];
    if (e !== null) {
      const t = litPropertyMetadata.get(e);
      if (t !== void 0) for (const [n, o] of t) this.elementProperties.set(n, o);
    }
    this._$Eh = /* @__PURE__ */ new Map();
    for (const [t, n] of this.elementProperties) {
      const o = this._$Eu(t, n);
      o !== void 0 && this._$Eh.set(o, t);
    }
    this.elementStyles = this.finalizeStyles(this.styles);
  }
  static finalizeStyles(e) {
    const t = [];
    if (Array.isArray(e)) {
      const n = new Set(e.flat(1 / 0).reverse());
      for (const o of n) t.unshift(At(o));
    } else e !== void 0 && t.push(At(e));
    return t;
  }
  static _$Eu(e, t) {
    const n = t.attribute;
    return n === !1 ? void 0 : typeof n == "string" ? n : typeof e == "string" ? e.toLowerCase() : void 0;
  }
  constructor() {
    super(), this._$Ep = void 0, this.isUpdatePending = !1, this.hasUpdated = !1, this._$Em = null, this._$Ev();
  }
  _$Ev() {
    this._$ES = new Promise((e) => this.enableUpdating = e), this._$AL = /* @__PURE__ */ new Map(), this._$E_(), this.requestUpdate(), this.constructor.l?.forEach((e) => e(this));
  }
  addController(e) {
    (this._$EO ??= /* @__PURE__ */ new Set()).add(e), this.renderRoot !== void 0 && this.isConnected && e.hostConnected?.();
  }
  removeController(e) {
    this._$EO?.delete(e);
  }
  _$E_() {
    const e = /* @__PURE__ */ new Map(), t = this.constructor.elementProperties;
    for (const n of t.keys()) this.hasOwnProperty(n) && (e.set(n, this[n]), delete this[n]);
    e.size > 0 && (this._$Ep = e);
  }
  createRenderRoot() {
    const e = this.shadowRoot ?? this.attachShadow(this.constructor.shadowRootOptions);
    return An(e, this.constructor.elementStyles), e;
  }
  connectedCallback() {
    this.renderRoot ??= this.createRenderRoot(), this.enableUpdating(!0), this._$EO?.forEach((e) => e.hostConnected?.());
  }
  enableUpdating(e) {
  }
  disconnectedCallback() {
    this._$EO?.forEach((e) => e.hostDisconnected?.());
  }
  attributeChangedCallback(e, t, n) {
    this._$AK(e, n);
  }
  _$ET(e, t) {
    const n = this.constructor.elementProperties.get(e), o = this.constructor._$Eu(e, n);
    if (o !== void 0 && n.reflect === !0) {
      const s = (n.converter?.toAttribute !== void 0 ? n.converter : We).toAttribute(t, n.type);
      this._$Em = e, s == null ? this.removeAttribute(o) : this.setAttribute(o, s), this._$Em = null;
    }
  }
  _$AK(e, t) {
    const n = this.constructor, o = n._$Eh.get(e);
    if (o !== void 0 && this._$Em !== o) {
      const s = n.getPropertyOptions(o), r = typeof s.converter == "function" ? { fromAttribute: s.converter } : s.converter?.fromAttribute !== void 0 ? s.converter : We;
      this._$Em = o;
      const c = r.fromAttribute(t, s.type);
      this[o] = c ?? this._$Ej?.get(o) ?? c, this._$Em = null;
    }
  }
  requestUpdate(e, t, n, o = !1, s) {
    if (e !== void 0) {
      const r = this.constructor;
      if (o === !1 && (s = this[e]), n ??= r.getPropertyOptions(e), !((n.hasChanged ?? $t)(s, t) || n.useDefault && n.reflect && s === this._$Ej?.get(e) && !this.hasAttribute(r._$Eu(e, n)))) return;
      this.C(e, t, n);
    }
    this.isUpdatePending === !1 && (this._$ES = this._$EP());
  }
  C(e, t, { useDefault: n, reflect: o, wrapped: s }, r) {
    n && !(this._$Ej ??= /* @__PURE__ */ new Map()).has(e) && (this._$Ej.set(e, r ?? t ?? this[e]), s !== !0 || r !== void 0) || (this._$AL.has(e) || (this.hasUpdated || n || (t = void 0), this._$AL.set(e, t)), o === !0 && this._$Em !== e && (this._$Eq ??= /* @__PURE__ */ new Set()).add(e));
  }
  async _$EP() {
    this.isUpdatePending = !0;
    try {
      await this._$ES;
    } catch (t) {
      Promise.reject(t);
    }
    const e = this.scheduleUpdate();
    return e != null && await e, !this.isUpdatePending;
  }
  scheduleUpdate() {
    return this.performUpdate();
  }
  performUpdate() {
    if (!this.isUpdatePending) return;
    if (!this.hasUpdated) {
      if (this.renderRoot ??= this.createRenderRoot(), this._$Ep) {
        for (const [o, s] of this._$Ep) this[o] = s;
        this._$Ep = void 0;
      }
      const n = this.constructor.elementProperties;
      if (n.size > 0) for (const [o, s] of n) {
        const { wrapped: r } = s, c = this[o];
        r !== !0 || this._$AL.has(o) || c === void 0 || this.C(o, void 0, s, c);
      }
    }
    let e = !1;
    const t = this._$AL;
    try {
      e = this.shouldUpdate(t), e ? (this.willUpdate(t), this._$EO?.forEach((n) => n.hostUpdate?.()), this.update(t)) : this._$EM();
    } catch (n) {
      throw e = !1, this._$EM(), n;
    }
    e && this._$AE(t);
  }
  willUpdate(e) {
  }
  _$AE(e) {
    this._$EO?.forEach((t) => t.hostUpdated?.()), this.hasUpdated || (this.hasUpdated = !0, this.firstUpdated(e)), this.updated(e);
  }
  _$EM() {
    this._$AL = /* @__PURE__ */ new Map(), this.isUpdatePending = !1;
  }
  get updateComplete() {
    return this.getUpdateComplete();
  }
  getUpdateComplete() {
    return this._$ES;
  }
  shouldUpdate(e) {
    return !0;
  }
  update(e) {
    this._$Eq &&= this._$Eq.forEach((t) => this._$ET(t, this[t])), this._$EM();
  }
  updated(e) {
  }
  firstUpdated(e) {
  }
};
le.elementStyles = [], le.shadowRootOptions = { mode: "open" }, le[ve("elementProperties")] = /* @__PURE__ */ new Map(), le[ve("finalized")] = /* @__PURE__ */ new Map(), xn?.({ ReactiveElement: le }), (Ne.reactiveElementVersions ??= []).push("2.1.2");
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const lt = globalThis, bt = (i) => i, He = lt.trustedTypes, wt = He ? He.createPolicy("lit-html", { createHTML: (i) => i }) : void 0, Mt = "$lit$", Y = `lit$${Math.random().toFixed(9).slice(2)}$`, It = "?" + Y, Tn = `<${It}>`, re = document, we = () => re.createComment(""), ke = (i) => i === null || typeof i != "object" && typeof i != "function", ut = Array.isArray, Sn = (i) => ut(i) || typeof i?.[Symbol.iterator] == "function", Ye = `[ 	
\f\r]`, ge = /<(?:(!--|\/[^a-zA-Z])|(\/?[a-zA-Z][^>\s]*)|(\/?$))/g, kt = /-->/g, _t = />/g, te = RegExp(`>|${Ye}(?:([^\\s"'>=/]+)(${Ye}*=${Ye}*(?:[^ 	
\f\r"'\`<>=]|("|')|))|$)`, "g"), Ct = /'/g, xt = /"/g, Ut = /^(?:script|style|textarea|title)$/i, Pn = (i) => (e, ...t) => ({ _$litType$: i, strings: e, values: t }), u = Pn(1), se = Symbol.for("lit-noChange"), A = Symbol.for("lit-nothing"), Tt = /* @__PURE__ */ new WeakMap(), ne = re.createTreeWalker(re, 129);
function Lt(i, e) {
  if (!ut(i) || !i.hasOwnProperty("raw")) throw Error("invalid template strings array");
  return wt !== void 0 ? wt.createHTML(e) : e;
}
const On = (i, e) => {
  const t = i.length - 1, n = [];
  let o, s = e === 2 ? "<svg>" : e === 3 ? "<math>" : "", r = ge;
  for (let c = 0; c < t; c++) {
    const a = i[c];
    let l, p, d = -1, y = 0;
    for (; y < a.length && (r.lastIndex = y, p = r.exec(a), p !== null); ) y = r.lastIndex, r === ge ? p[1] === "!--" ? r = kt : p[1] !== void 0 ? r = _t : p[2] !== void 0 ? (Ut.test(p[2]) && (o = RegExp("</" + p[2], "g")), r = te) : p[3] !== void 0 && (r = te) : r === te ? p[0] === ">" ? (r = o ?? ge, d = -1) : p[1] === void 0 ? d = -2 : (d = r.lastIndex - p[2].length, l = p[1], r = p[3] === void 0 ? te : p[3] === '"' ? xt : Ct) : r === xt || r === Ct ? r = te : r === kt || r === _t ? r = ge : (r = te, o = void 0);
    const b = r === te && i[c + 1].startsWith("/>") ? " " : "";
    s += r === ge ? a + Tn : d >= 0 ? (n.push(l), a.slice(0, d) + Mt + a.slice(d) + Y + b) : a + Y + (d === -2 ? c : b);
  }
  return [Lt(i, s + (i[t] || "<?>") + (e === 2 ? "</svg>" : e === 3 ? "</math>" : "")), n];
};
class _e {
  constructor({ strings: e, _$litType$: t }, n) {
    let o;
    this.parts = [];
    let s = 0, r = 0;
    const c = e.length - 1, a = this.parts, [l, p] = On(e, t);
    if (this.el = _e.createElement(l, n), ne.currentNode = this.el.content, t === 2 || t === 3) {
      const d = this.el.content.firstChild;
      d.replaceWith(...d.childNodes);
    }
    for (; (o = ne.nextNode()) !== null && a.length < c; ) {
      if (o.nodeType === 1) {
        if (o.hasAttributes()) for (const d of o.getAttributeNames()) if (d.endsWith(Mt)) {
          const y = p[r++], b = o.getAttribute(d).split(Y), w = /([.?@])?(.*)/.exec(y);
          a.push({ type: 1, index: s, name: w[2], strings: b, ctor: w[1] === "." ? En : w[1] === "?" ? Hn : w[1] === "@" ? Bn : ze }), o.removeAttribute(d);
        } else d.startsWith(Y) && (a.push({ type: 6, index: s }), o.removeAttribute(d));
        if (Ut.test(o.tagName)) {
          const d = o.textContent.split(Y), y = d.length - 1;
          if (y > 0) {
            o.textContent = He ? He.emptyScript : "";
            for (let b = 0; b < y; b++) o.append(d[b], we()), ne.nextNode(), a.push({ type: 2, index: ++s });
            o.append(d[y], we());
          }
        }
      } else if (o.nodeType === 8) if (o.data === It) a.push({ type: 2, index: s });
      else {
        let d = -1;
        for (; (d = o.data.indexOf(Y, d + 1)) !== -1; ) a.push({ type: 7, index: s }), d += Y.length - 1;
      }
      s++;
    }
  }
  static createElement(e, t) {
    const n = re.createElement("template");
    return n.innerHTML = e, n;
  }
}
function he(i, e, t = i, n) {
  if (e === se) return e;
  let o = n !== void 0 ? t._$Co?.[n] : t._$Cl;
  const s = ke(e) ? void 0 : e._$litDirective$;
  return o?.constructor !== s && (o?._$AO?.(!1), s === void 0 ? o = void 0 : (o = new s(i), o._$AT(i, t, n)), n !== void 0 ? (t._$Co ??= [])[n] = o : t._$Cl = o), o !== void 0 && (e = he(i, o._$AS(i, e.values), o, n)), e;
}
class jn {
  constructor(e, t) {
    this._$AV = [], this._$AN = void 0, this._$AD = e, this._$AM = t;
  }
  get parentNode() {
    return this._$AM.parentNode;
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  u(e) {
    const { el: { content: t }, parts: n } = this._$AD, o = (e?.creationScope ?? re).importNode(t, !0);
    ne.currentNode = o;
    let s = ne.nextNode(), r = 0, c = 0, a = n[0];
    for (; a !== void 0; ) {
      if (r === a.index) {
        let l;
        a.type === 2 ? l = new Te(s, s.nextSibling, this, e) : a.type === 1 ? l = new a.ctor(s, a.name, a.strings, this, e) : a.type === 6 && (l = new Dn(s, this, e)), this._$AV.push(l), a = n[++c];
      }
      r !== a?.index && (s = ne.nextNode(), r++);
    }
    return ne.currentNode = re, o;
  }
  p(e) {
    let t = 0;
    for (const n of this._$AV) n !== void 0 && (n.strings !== void 0 ? (n._$AI(e, n, t), t += n.strings.length - 2) : n._$AI(e[t])), t++;
  }
}
class Te {
  get _$AU() {
    return this._$AM?._$AU ?? this._$Cv;
  }
  constructor(e, t, n, o) {
    this.type = 2, this._$AH = A, this._$AN = void 0, this._$AA = e, this._$AB = t, this._$AM = n, this.options = o, this._$Cv = o?.isConnected ?? !0;
  }
  get parentNode() {
    let e = this._$AA.parentNode;
    const t = this._$AM;
    return t !== void 0 && e?.nodeType === 11 && (e = t.parentNode), e;
  }
  get startNode() {
    return this._$AA;
  }
  get endNode() {
    return this._$AB;
  }
  _$AI(e, t = this) {
    e = he(this, e, t), ke(e) ? e === A || e == null || e === "" ? (this._$AH !== A && this._$AR(), this._$AH = A) : e !== this._$AH && e !== se && this._(e) : e._$litType$ !== void 0 ? this.$(e) : e.nodeType !== void 0 ? this.T(e) : Sn(e) ? this.k(e) : this._(e);
  }
  O(e) {
    return this._$AA.parentNode.insertBefore(e, this._$AB);
  }
  T(e) {
    this._$AH !== e && (this._$AR(), this._$AH = this.O(e));
  }
  _(e) {
    this._$AH !== A && ke(this._$AH) ? this._$AA.nextSibling.data = e : this.T(re.createTextNode(e)), this._$AH = e;
  }
  $(e) {
    const { values: t, _$litType$: n } = e, o = typeof n == "number" ? this._$AC(e) : (n.el === void 0 && (n.el = _e.createElement(Lt(n.h, n.h[0]), this.options)), n);
    if (this._$AH?._$AD === o) this._$AH.p(t);
    else {
      const s = new jn(o, this), r = s.u(this.options);
      s.p(t), this.T(r), this._$AH = s;
    }
  }
  _$AC(e) {
    let t = Tt.get(e.strings);
    return t === void 0 && Tt.set(e.strings, t = new _e(e)), t;
  }
  k(e) {
    ut(this._$AH) || (this._$AH = [], this._$AR());
    const t = this._$AH;
    let n, o = 0;
    for (const s of e) o === t.length ? t.push(n = new Te(this.O(we()), this.O(we()), this, this.options)) : n = t[o], n._$AI(s), o++;
    o < t.length && (this._$AR(n && n._$AB.nextSibling, o), t.length = o);
  }
  _$AR(e = this._$AA.nextSibling, t) {
    for (this._$AP?.(!1, !0, t); e !== this._$AB; ) {
      const n = bt(e).nextSibling;
      bt(e).remove(), e = n;
    }
  }
  setConnected(e) {
    this._$AM === void 0 && (this._$Cv = e, this._$AP?.(e));
  }
}
class ze {
  get tagName() {
    return this.element.tagName;
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  constructor(e, t, n, o, s) {
    this.type = 1, this._$AH = A, this._$AN = void 0, this.element = e, this.name = t, this._$AM = o, this.options = s, n.length > 2 || n[0] !== "" || n[1] !== "" ? (this._$AH = Array(n.length - 1).fill(new String()), this.strings = n) : this._$AH = A;
  }
  _$AI(e, t = this, n, o) {
    const s = this.strings;
    let r = !1;
    if (s === void 0) e = he(this, e, t, 0), r = !ke(e) || e !== this._$AH && e !== se, r && (this._$AH = e);
    else {
      const c = e;
      let a, l;
      for (e = s[0], a = 0; a < s.length - 1; a++) l = he(this, c[n + a], t, a), l === se && (l = this._$AH[a]), r ||= !ke(l) || l !== this._$AH[a], l === A ? e = A : e !== A && (e += (l ?? "") + s[a + 1]), this._$AH[a] = l;
    }
    r && !o && this.j(e);
  }
  j(e) {
    e === A ? this.element.removeAttribute(this.name) : this.element.setAttribute(this.name, e ?? "");
  }
}
class En extends ze {
  constructor() {
    super(...arguments), this.type = 3;
  }
  j(e) {
    this.element[this.name] = e === A ? void 0 : e;
  }
}
class Hn extends ze {
  constructor() {
    super(...arguments), this.type = 4;
  }
  j(e) {
    this.element.toggleAttribute(this.name, !!e && e !== A);
  }
}
class Bn extends ze {
  constructor(e, t, n, o, s) {
    super(e, t, n, o, s), this.type = 5;
  }
  _$AI(e, t = this) {
    if ((e = he(this, e, t, 0) ?? A) === se) return;
    const n = this._$AH, o = e === A && n !== A || e.capture !== n.capture || e.once !== n.once || e.passive !== n.passive, s = e !== A && (n === A || o);
    o && this.element.removeEventListener(this.name, this, n), s && this.element.addEventListener(this.name, this, e), this._$AH = e;
  }
  handleEvent(e) {
    typeof this._$AH == "function" ? this._$AH.call(this.options?.host ?? this.element, e) : this._$AH.handleEvent(e);
  }
}
class Dn {
  constructor(e, t, n) {
    this.element = e, this.type = 6, this._$AN = void 0, this._$AM = t, this.options = n;
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  _$AI(e) {
    he(this, e);
  }
}
const $n = lt.litHtmlPolyfillSupport;
$n?.(_e, Te), (lt.litHtmlVersions ??= []).push("3.3.3");
const Mn = (i, e, t) => {
  const n = t?.renderBefore ?? e;
  let o = n._$litPart$;
  if (o === void 0) {
    const s = t?.renderBefore ?? null;
    n._$litPart$ = o = new Te(e.insertBefore(we(), s), s, void 0, t ?? {});
  }
  return o._$AI(i), o;
};
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const dt = globalThis;
let de = class extends le {
  constructor() {
    super(...arguments), this.renderOptions = { host: this }, this._$Do = void 0;
  }
  createRenderRoot() {
    const e = super.createRenderRoot();
    return this.renderOptions.renderBefore ??= e.firstChild, e;
  }
  update(e) {
    const t = this.render();
    this.hasUpdated || (this.renderOptions.isConnected = this.isConnected), super.update(e), this._$Do = Mn(t, this.renderRoot, this.renderOptions);
  }
  connectedCallback() {
    super.connectedCallback(), this._$Do?.setConnected(!0);
  }
  disconnectedCallback() {
    super.disconnectedCallback(), this._$Do?.setConnected(!1);
  }
  render() {
    return se;
  }
};
de._$litElement$ = !0, de.finalized = !0, dt.litElementHydrateSupport?.({ LitElement: de });
const In = dt.litElementPolyfillSupport;
In?.({ LitElement: de });
(dt.litElementVersions ??= []).push("4.2.2");
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
const Un = { CHILD: 2 }, Ln = (i) => (...e) => ({ _$litDirective$: i, values: e });
class Fn {
  constructor(e) {
  }
  get _$AU() {
    return this._$AM._$AU;
  }
  _$AT(e, t, n) {
    this._$Ct = e, this._$AM = t, this._$Ci = n;
  }
  _$AS(e, t) {
    return this.update(e, t);
  }
  update(e, t) {
    return this.render(...t);
  }
}
/**
 * @license
 * Copyright 2017 Google LLC
 * SPDX-License-Identifier: BSD-3-Clause
 */
class et extends Fn {
  constructor(e) {
    if (super(e), this.it = A, e.type !== Un.CHILD) throw Error(this.constructor.directiveName + "() can only be used in child bindings");
  }
  render(e) {
    if (e === A || e == null) return this._t = void 0, this.it = e;
    if (e === se) return e;
    if (typeof e != "string") throw Error(this.constructor.directiveName + "() called with a non-string value");
    if (e === this.it) return this._t;
    this.it = e;
    const t = [e];
    return t.raw = t, this._t = { _$litType$: this.constructor.resultType, strings: t, values: [] };
  }
}
et.directiveName = "unsafeHTML", et.resultType = 1;
const ae = Ln(et), Ft = "jolt-device-card", Rt = "jolt-device-card-editor", je = "custom:jolt-device-card", Qt = "jolt-cluster-card", Nt = "jolt-cluster-card-editor", Ee = "custom:jolt-cluster-card", Be = [
  "cpu",
  "gpu",
  "memory",
  "power",
  "fan",
  "gpu_temp",
  "cpu_temp",
  "prefill",
  "decode"
], Rn = "chip", Ce = [
  "temperature",
  "clocks",
  // The watt-ish half of the former clocks&power panel — `clocks` keeps
  // the clock semantics; old explicit section lists keep
  // working, power simply stays hidden until added (no migration).
  "power",
  // Engine load + codec blocks (media silicon) — exists only where the
  // entry serves the `engines` section / health codec; old explicit
  // `sections` lists keep working, engines stays hidden until added.
  "engines",
  "fan",
  "inference",
  // Device-level token economics (frontend-only — every entity exists)
  "costs",
  "network",
  "diagnostics"
], tt = [
  "members",
  "power",
  "clocks",
  "temperature",
  "fan",
  "inference",
  "diagnostics"
], St = "cluster-", Ve = 36, Qn = {
  cpu: "cpu_utilization",
  gpu: "gpu_utilization",
  memoryUsed: "memory_used",
  /** Hero-grade number: the members' whole-board draw. */
  powerTotal: "total_power",
  /** GPU-rail sum — jetson-only (spark serves no rails). */
  power: "gpu_power",
  powerCpu: "cpu_power",
  /** Cluster member temperature aggregates. */
  gpuTemperature: "gpu_temperature",
  cpuTemperature: "cpu_temperature",
  maxTemperature: "max_temperature",
  /** Cluster fan aggregates (median RPM / duty %). */
  fanRpm: "fan_rpm",
  fanPercent: "fan_percent",
  membersOnline: "members_online",
  interconnect: "interconnect",
  /** Fabric-speed aggregate (agent >= link detail). */
  interconnectSpeed: "interconnect_speed",
  /** Per-member fabric rate, GiB/s -- the Diagnostics panel (data-gated). */
  membersDataRate: "members_data_rate",
  degraded: "degraded"
}, Nn = 60, zn = 240, be = 100, Gn = 0.35, ue = [
  "temperature",
  "clocks",
  "power",
  "engines",
  "fan",
  "inference",
  "costs"
], De = [
  "cpu",
  "gpu",
  "memory",
  "power",
  "fan",
  "gpu_temp",
  "cpu_temp",
  "prefill",
  "decode"
], pt = [
  "gpu",
  "cpu",
  "memory",
  "power",
  "fan"
], zt = {
  // sensors (sensor.py)
  cpu: "cpu_utilization",
  cpuGovernor: "cpu_governor",
  gpu: "gpu_utilization",
  gpuFrequency: "gpu_frequency",
  memoryUsed: "memory_used",
  powerTotal: "power_total",
  powerRailFamily: "power_",
  temperatureFamily: "temperature_",
  temperatureTj: "temperature_tj",
  /** Per-device temperature role suffixes (Spark/jtop zone names). */
  temperatureGpu: "temperature_gpu",
  temperatureGpuFallback: "temperature_tgpu",
  temperatureCpu: "temperature_cpu",
  temperatureCpuFallback: "temperature_tsoc",
  uptime: "uptime",
  fanSpeedFamily: "fan_speed",
  // inference: per-server tps family `llm_<kind>_<port>_tokens_per_second`
  // + the device-level rollups
  llmFamily: "llm_",
  energy: "energy",
  joulesPerToken: "joules_per_token",
  tokenCostLocal: "token_cost_local",
  // Legacy cost-entity name — the resolver prefers `token_cost_local`
  // and falls back to this suffix.
  tokenCostOwnedLegacy: "token_cost_owned",
  tokenCostCloud: "token_cost_cloud",
  tokenSavingsRate: "token_savings_rate",
  tokenSavingsTotal: "token_savings_total",
  tokenSpendTotal: "token_spend_total",
  // board diagnostics (sensor.py `board_<field>` — the jtop board section)
  boardHostname: "board_hostname",
  boardIp: "board_ip",
  boardSystem: "board_system",
  boardJetpack: "board_jetpack",
  boardL4t: "board_l4t",
  // fan control (fan.py): `fan` or `fan_<controller>`
  fanFamily: "fan_",
  fanSingle: "fan",
  // health (sensor.py/binary_sensor.py `health` section — hwmon probes):
  // oc_<counter>_events, codec_<block>_utilization, throttle flag
  ocCounterFamily: "oc_",
  ocCounterTail: "_events",
  codecFamily: "codec_",
  codecTail: "_utilization",
  throttleActive: "throttle_active",
  // engines (sensor.py `engines` section): engine_<name>_load
  engineFamily: "engine_",
  engineTail: "_load",
  // select (select.py)
  powerMode: "power_mode",
  gpuClock: "gpu_clock",
  // switch (switch.py)
  jetsonClocksSwitch: "jetson_clocks_switch",
  // buttons (button.py)
  dropCache: "drop_cache",
  restart: "restart",
  shutdown: "shutdown",
  suspend: "suspend",
  // binary sensors (binary_sensor.py)
  agentConnected: "agent_connected"
}, Gt = "jolt", Kn = 48;
function B(i, e) {
  const t = i[e];
  return typeof t == "number" && Number.isFinite(t) ? t : null;
}
function M(i) {
  if (typeof i == "number")
    return Number.isFinite(i) ? i : null;
  if (typeof i != "string") return null;
  const e = i.trim();
  if (e === "") return null;
  const t = Number(e);
  return Number.isFinite(t) ? t : null;
}
function U(i, e = Kn) {
  return i.length > e ? `${i.slice(0, e - 1)}…` : i;
}
const Jn = /(?:[-_.](?:derisked|abliterated))+$/i;
function Kt(i, e) {
  if (typeof e == "string") {
    const o = e.trim();
    if (o !== "") return o;
  }
  const t = i.trim();
  if (t === "") return "";
  const n = Jn.exec(t);
  return n !== null && n.index > 0 ? t.slice(0, n.index).trimEnd() : t;
}
function L(i) {
  return i === null ? "—" : `${Math.round(i)}%`;
}
function Jt(i, e) {
  if (i === null && e === null) return "—";
  const t = (n) => n === null ? "—" : `${n.toFixed(1)}G`;
  return `${t(i)}/${t(e)}`;
}
function V(i) {
  return i === null ? "—" : `${Math.round(i)} W`;
}
function R(i) {
  return i === null ? "—" : `${Math.round(i)} °C`;
}
function Pt(i) {
  return i >= 1e6 ? `${(i / 1e6).toFixed(1)}M` : i >= 1e5 ? `${Math.round(i / 1e3)}K` : i >= 1e3 ? `${(i / 1e3).toFixed(1)}K` : `${Math.round(i)}`;
}
const Xn = {
  // symbol-before amount
  USD: { symbol: "$" },
  EUR: { symbol: "€" },
  GBP: { symbol: "£" },
  JPY: { symbol: "¥" },
  CNY: { symbol: "¥" },
  INR: { symbol: "₹" },
  CHF: { symbol: "CHF" },
  AUD: { symbol: "A$" },
  CAD: { symbol: "C$" },
  BRL: { symbol: "R$" },
  // symbol-after amount
  PLN: { symbol: "zł", suffix: !0 },
  SEK: { symbol: "kr", suffix: !0 },
  DKK: { symbol: "kr", suffix: !0 },
  NOK: { symbol: "kr", suffix: !0 },
  HUF: { symbol: "Ft", suffix: !0 },
  CZK: { symbol: "Kč", suffix: !0 },
  RUB: { symbol: "₽", suffix: !0 },
  TRY: { symbol: "₺", suffix: !0 },
  KRW: { symbol: "₩" },
  ILS: { symbol: "₪" }
};
function z(i, e) {
  const t = e === void 0 ? void 0 : Xn[e.toUpperCase()];
  return t === void 0 ? e ? `${i} ${e}` : i : t.suffix ? `${i} ${t.symbol}` : `${t.symbol}${i}`;
}
function F(i, e) {
  return i.toFixed(e);
}
function qn(i) {
  return Number.isFinite(i) ? String(Number(i.toPrecision(4))) : "—";
}
function Yn(i, e) {
  if (i === "") return "";
  const t = e.toUpperCase(), n = i.toUpperCase();
  return n === t ? "" : n.startsWith(`${t}/`) ? i.slice(t.length) : null;
}
function Vn(i, e, t) {
  const n = qn(i), o = e?.trim() ?? "", s = t?.trim();
  if (s !== void 0 && s !== "") {
    const r = Yn(o, s);
    if (r !== null)
      return Number.isFinite(i) ? `${z(n, s)}${r}` : "—";
  }
  return o === "" ? n : `${n} ${o}`;
}
function Zn(i) {
  const e = new Date(i * 1e3);
  return Number.isNaN(e.getTime()) ? "—" : e.toLocaleString(void 0, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  });
}
function Wn(i) {
  if (i === null || !Number.isFinite(i)) return null;
  const e = Math.max(0, Math.floor(i)), t = Math.floor(e / 86400), n = Math.floor(e % 86400 / 3600), o = Math.floor(e % 3600 / 60), s = e % 60;
  return t > 0 ? `${t}d${n > 0 ? ` ${n}h` : ""}` : n > 0 ? `${n}h${o > 0 ? ` ${o}m` : ""}` : o > 0 ? `${o}m${s > 0 ? ` ${s}s` : ""}` : `${s}s`;
}
function Ze(i) {
  return i.find((e) => M(e.state) !== null);
}
function ei(i, e) {
  switch (i) {
    case "temperature":
      return e.temperatureTj?.entity_id ?? e.temperatures[0]?.entity_id;
    case "clocks":
      return e.power?.entity_id;
    // power_total role
    case "power":
      return e.power?.entity_id;
    // power_total role
    case "engines":
      return Ze(e.engines)?.entity_id ?? Ze(e.codecUtilization)?.entity_id;
    case "fan":
      return e.fanSpeed?.entity_id;
    // fan_speed role
    case "inference":
      return Ze(
        e.inferenceServers.map((t) => t.state)
      )?.entity_id;
    case "costs":
      return e.tokenSavingsTotal?.entity_id;
  }
}
function ti(i, e, t, n, o = () => {
}) {
  if (e === !1 || e === void 0)
    return { entityId: null, source: "off" };
  if (typeof e == "string" && e !== "") {
    if (n(e))
      return { entityId: e, source: "override" };
    o(
      `jolt-card: charts.${i} override "${e}" is not an entity of this device — using the default`
    );
  }
  const s = ei(i, t);
  return s ? { entityId: s, source: "default" } : { entityId: null, source: "off" };
}
const $e = /* @__PURE__ */ new WeakSet();
function ni(i) {
  for (let e = 1; e < i.length; e++)
    if (i[e].t < i[e - 1].t) return !1;
  return !0;
}
function ii(i, e) {
  let t = 0, n = Number.POSITIVE_INFINITY;
  for (let o = 0; o < i.length; o++) {
    const s = Math.abs(i[o].t - e);
    s < n && (n = s, t = o);
  }
  return { index: t, point: i[t] };
}
function oi(i, e) {
  if (i.length === 0) return null;
  const t = Number.isFinite(e) ? Math.min(1, Math.max(0, e)) : 0;
  if (i.length === 1) return { index: 0, point: i[0] };
  const n = i[0].t, o = i[i.length - 1].t, s = n + t * (o - n);
  if (!$e.has(i)) {
    if (!ni(i)) return ii(i, s);
    $e.add(i);
  }
  let r = 0, c = i.length - 1;
  for (; r < c; ) {
    const w = r + c >>> 1;
    i[w].t < s ? r = w + 1 : c = w;
  }
  const a = r;
  if (a === 0) return { index: 0, point: i[0] };
  const l = a - 1, p = Math.abs(i[a].t - s);
  let y = Math.abs(i[l].t - s) <= p ? l : a;
  const b = i[y].t;
  for (; y > 0 && i[y - 1].t === b; ) y--;
  return { index: y, point: i[y] };
}
function ri(i) {
  let e, t;
  if (Array.isArray(i))
    [e, t] = i;
  else if (typeof i == "object" && i !== null) {
    const s = i;
    e = s.state, t = s.last_updated ?? s.last_changed;
  } else
    return null;
  const n = M(e), o = Date.parse(typeof t == "string" ? t : "");
  return n === null || Number.isNaN(o) ? null : { t: Math.floor(o / 1e3), v: n };
}
function si(i) {
  const e = Array.isArray(i) ? i[0] : void 0;
  if (!Array.isArray(e)) return [];
  const t = e.map(ri).filter((n) => n !== null);
  return t.sort((n, o) => n.t - o.t), $e.add(t), t;
}
function ai(i, e = /* @__PURE__ */ new Date()) {
  return new Date(e.getTime() - i * 3600 * 1e3).toISOString();
}
function ci(i, e = 24, t = /* @__PURE__ */ new Date()) {
  return `history/period/${ai(e, t)}?filter_entity_id=${encodeURIComponent(
    i
  )}&minimal_response&no_attributes`;
}
const li = [1, 6, 24, 72, 168], ie = 24, Ge = {
  low: 60,
  balanced: 150,
  high: 300,
  full: Number.POSITIVE_INFINITY
}, ui = Object.keys(
  Ge
), Me = "balanced";
function nt(i) {
  return typeof i == "string" && i in Ge ? i : Me;
}
function di(i, e) {
  if (i.length <= e) return [...i];
  const t = Math.max(1, Math.floor((e - 2) / 2)), n = i[0].t, o = i[i.length - 1].t, s = Math.max(1, o - n), r = new Array(t), c = new Array(t);
  for (const d of i) {
    const y = Math.min(
      t - 1,
      Math.floor((d.t - n) / s * t)
    ), b = r[y];
    (b === void 0 || d.v < b.v) && (r[y] = d);
    const w = c[y];
    (w === void 0 || d.v > w.v) && (c[y] = d);
  }
  const a = [];
  for (let d = 0; d < t; d++) {
    const y = r[d], b = c[d];
    y !== void 0 && (a.push(y), b !== void 0 && b !== y && a.push(b));
  }
  const l = i[0], p = i[i.length - 1];
  return a.includes(l) || a.push(l), a.includes(p) || a.push(p), a.sort((d, y) => d.t - y.t), $e.add(a), a;
}
function it(i) {
  if (i == null || i === !1) return null;
  if (i === !0) return { enabled: !0, hours: ie };
  if (typeof i == "string")
    return i === "" ? { enabled: !0, hours: ie } : { enabled: !0, entity: i, hours: ie };
  if (typeof i == "object") {
    if (i.enabled === !1) return null;
    const e = typeof i.hours == "number" && Number.isFinite(i.hours) && i.hours > 0 ? i.hours : ie;
    return {
      enabled: !0,
      entity: typeof i.entity == "string" && i.entity !== "" ? i.entity : void 0,
      hours: e
    };
  }
  return null;
}
async function pi(i, e, t = ie) {
  if (i.callApi === void 0) return null;
  try {
    return si(await i.callApi("GET", ci(e, t)));
  } catch {
    return null;
  }
}
function hi(i, e, t) {
  if (!(e > 0)) return null;
  const n = 4, o = Math.max(0, t), s = i / 100 * e - o / 2, r = Math.max(0, e - o - n), c = Math.min(n, r);
  return Math.max(c, Math.min(r, s));
}
class fi {
  constructor(e, t, n) {
    this.points = e, this.coords = t, this.formatValue = n, this.boundRoot = null, this.refs = null;
  }
  refsFor(e) {
    return this.refs !== null && this.boundRoot === e ? this.refs : (this.boundRoot = e, this.refs = {
      crosshair: e.querySelector(".chart-crosshair"),
      marker: e.querySelector(".chart-marker"),
      tooltip: e.querySelector(".chart-tooltip"),
      timeEl: e.querySelector(".chart-tip-time"),
      valueEl: e.querySelector(".chart-tip-value"),
      live: e.parentElement?.querySelector(".chart-live") ?? null
    }, this.refs);
  }
  clear(e) {
    const t = this.refsFor(e);
    t.crosshair?.setAttribute("hidden", ""), t.marker?.setAttribute("hidden", ""), t.tooltip !== null && (t.tooltip.setAttribute("hidden", ""), t.tooltip.style.visibility = ""), t.live !== null && (t.live.textContent = ""), delete e.dataset.chartCursor;
  }
  showIndex(e, t) {
    const n = this.points[t], o = this.coords[t];
    if (n === void 0 || o === void 0) return;
    const s = this.refsFor(e), r = Zn(n.t), c = this.formatValue(n.v);
    if (s.crosshair !== null && (s.crosshair.setAttribute("x1", o.x.toFixed(2)), s.crosshair.setAttribute("x2", o.x.toFixed(2)), s.crosshair.removeAttribute("hidden")), s.marker !== null && (s.marker.style.left = `clamp(6px, ${o.x}%, calc(100% - 6px))`, s.marker.style.top = `${o.y / 40 * 100}%`, s.marker.removeAttribute("hidden")), s.tooltip !== null) {
      s.timeEl !== null && (s.timeEl.textContent = r), s.valueEl !== null && (s.valueEl.textContent = c), s.tooltip.dataset.chartTime = String(n.t), s.tooltip.dataset.chartValue = String(n.v), s.tooltip.style.visibility = "hidden", s.tooltip.removeAttribute("hidden");
      const a = e.getBoundingClientRect(), l = s.tooltip.offsetWidth || 0;
      if (a.width > 0) {
        const p = hi(o.x, a.width, l);
        s.tooltip.style.left = p === null ? `${o.x}%` : `${p}px`;
      } else
        s.tooltip.style.left = `${o.x}%`;
      s.tooltip.style.visibility = "";
    }
    s.live !== null && (s.live.textContent = `${r} — ${c}`), e.dataset.chartCursor = String(t);
  }
  showFromPointer(e, t) {
    const n = e.getBoundingClientRect();
    if (n.width <= 0) return;
    const o = (t - n.left) / n.width, s = oi(this.points, o);
    s !== null && this.showIndex(e, s.index);
  }
  handleKeyDown(e, t) {
    const n = this.points.length - 1, o = e.dataset.chartCursor, s = o === void 0 ? null : Number(o);
    let r = null;
    switch (t.key) {
      case "ArrowRight":
        r = s === null ? 0 : Math.min(n, s + 1);
        break;
      case "ArrowLeft":
        r = s === null ? n : Math.max(0, s - 1);
        break;
      case "Home":
        r = 0;
        break;
      case "End":
        r = n;
        break;
      case "Escape":
        t.preventDefault(), this.clear(e);
        return;
    }
    r !== null && (t.preventDefault(), this.showIndex(e, Math.max(0, Math.min(n, r))));
  }
}
function oe(i, e) {
  return Array.isArray(e.sections) ? e.sections.includes(i) : e.panels?.[i] !== !1;
}
function Ie(i) {
  const e = i.stats;
  if (e === "none" || e === "bars" || e === "circles" || e === "chips")
    return e;
  if (i.variant === void 0 && i.compact === void 0)
    return "circles";
  const t = yi(i);
  return t === "detailed" ? "bars" : t === "compact" ? "none" : "chips";
}
function ht(i) {
  return i === "chips" ? "chip" : i === "none" ? "compact" : "detailed";
}
function Xt(i, e, t) {
  const n = pt;
  let o;
  if (Array.isArray(i)) {
    const r = /* @__PURE__ */ new Set();
    o = [];
    for (const c of i)
      r.has(c) || !e.includes(c) || (r.add(c), o.push(c));
  } else {
    const r = i, c = n.filter(
      (l) => e.includes(l) && r?.[l] !== !1
    ), a = e.filter(
      (l) => !n.includes(l) && r?.[l] === !0
    );
    o = [...c, ...a];
  }
  const s = new Set(t);
  return o.filter((r) => s.has(r));
}
function gi(i, e) {
  try {
    const t = window.localStorage.getItem(`jolt-card:${i ?? ""}:${e}`);
    return t === "open" ? !0 : t === "closed" ? !1 : null;
  } catch {
    return null;
  }
}
function mi(i, e, t) {
  try {
    window.localStorage.setItem(
      `jolt-card:${i ?? ""}:${e}`,
      t ? "open" : "closed"
    );
  } catch {
  }
}
function Ai(i, e) {
  const t = `${e.toLowerCase()} `, n = i.toLowerCase();
  return n.startsWith(t) && n.length > t.length ? i.slice(t.length) : i;
}
function X(i) {
  return i.header === "center" ? "center" : "left";
}
function yi(i) {
  return i.variant === "compact" || i.variant === "chip" || i.variant === "detailed" ? i.variant : i.variant === "tile" ? "compact" : i.variant === "feature" ? "detailed" : i.variant === void 0 && i.compact === !0 ? "compact" : Rn;
}
const vi = Dt`
  :host {
    --jolt-accent: var(--primary-color, oklch(0.58 0.13 250));
    --jolt-warn: var(--warning-color, #f5a623);
    --jolt-alert: var(--error-color, #db4437);
    --jolt-ok: var(--success-color, #2f9e6e);
    --jolt-bg: var(--ha-card-background, var(--card-background-color, #fff));
    --jolt-fg: var(--primary-text-color, #1a1a1a);
    --jolt-fg2: var(--secondary-text-color, #6b7280);
    --jolt-border: var(--divider-color, rgb(0 0 0 / 8%));
    --jolt-radius: var(--ha-card-border-radius, 18px);
    display: block;
    font-family: var(
      --paper-font-body1_-_font-family,
      -apple-system,
      "Helvetica Neue",
      Helvetica,
      Arial,
      sans-serif
    );
    color: var(--jolt-fg);
    -webkit-font-smoothing: antialiased;
  }
  .card {
    position: relative;
    display: block;
    background: var(--jolt-bg);
    border-radius: var(--jolt-radius);
    border: 1px solid var(--jolt-border);
    box-shadow: var(
      --ha-card-box-shadow,
      0 1px 2px rgb(0 0 0 / 3%),
      0 4px 16px -8px rgb(0 0 0 / 6%)
    );
    overflow: hidden;
    box-sizing: border-box;
  }
  /* The kebab menu is absolutely positioned inside the header and can
   * extend below a short card. Lift the clip only while the menu is open
   * so its items stay visible (and above neighbouring cards). */
  .card.menu-open {
    overflow: visible;
    z-index: 2;
  }

  /* Per-variant horizontal rhythm (reference: 14 / 18 / 22). */
  .compact {
    --pad-x: 14px;
  }
  .chip {
    --pad-x: 18px;
  }
  .detailed {
    --pad-x: 22px;
  }

  /* ── Atoms ─────────────────────────────────────────────────────── */
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 999px;
    background: var(--jolt-fg2);
    display: inline-block;
    flex-shrink: 0;
    transition: background 220ms;
  }
  .dot.live {
    background: var(--jolt-accent);
  }
  .dot.alert {
    background: var(--jolt-alert);
  }
  .dot.idle {
    background: var(--jolt-fg2);
    opacity: 0.55;
  }


  .icon-box {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    width: 44px;
    height: 44px;
    border-radius: 12px;
    background: color-mix(in oklab, var(--jolt-fg) 8%, var(--jolt-bg));
    color: var(--jolt-fg2);
    transition: background 220ms, color 220ms;
  }
  .icon-box.lg {
    width: 52px;
    height: 52px;
    border-radius: 14px;
  }
  .card.is-on .icon-box {
    background: var(--jolt-accent);
    color: #fff;
  }
  /* Own board line-art as the box glyph: label text hidden, stroke
     weight raised for the small size (css beats the svg attribute). */
    .icon-box svg {
    width: 30px;
    height: auto;
    stroke-width: 2.4;
  }
  .icon-box svg text {
    display: none;
  }
  /* Raster device renders: contained, inset, rounded with the box —
     no background of their own (transparent PNGs theme for free). */
  .icon-box img {
    display: block;
    width: calc(100% - 10px);
    height: calc(100% - 10px);
    object-fit: contain;
  }

  /* Plate-less hero (image_plate false): no tile in either state,
     the media fills the box — the render reads ~30% larger. Beats
     the is-on accent with the compound selector. */
  .icon-box.bare,
  .card.is-on .icon-box.bare {
    background: transparent;
  }
  .icon-box.bare img {
    width: 100%;
    height: 100%;
  }
  /* Stack layers keep the ASPECT height: the bare height:100% rule
   * would stretch each layer element to the (N-dependent) box height and
   * object-center its content, drifting the tower upward by
   * (boxH - imgH)/2 per render -- the stacked hero must stay pinned to
   * the bottom offsets the stackBox math emits. */
  .icon-box.stack img {
    height: auto;
  }

  /* ── Cluster stack (hero) ──────────────────────────────────────── */
  .stack {
    position: relative;
  }
  .stack img {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    width: 100%;
    aspect-ratio: 256 / 219;
    object-fit: contain;
    filter: drop-shadow(0 1px 2px rgb(0 0 0 / 22%));
  }

  /* Device-page activations in the hero: real buttons with the hero's
     geometry kept intact. :where(...) keeps the reset below the .name
     typography in specificity so the name's font size/weight/ellipsis
     still win. */
  :where(button.name) {
    display: block;
    width: 100%;
    max-width: 100%;
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    margin: 0;
    text-align: inherit;
    cursor: pointer;
  }
  button.name:hover,
  button.name:focus-visible {
    color: var(--jolt-accent);
  }
  .hero-media-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    margin: 0;
    border-radius: 12px;
    cursor: pointer;
  }

  /* ── Hero ──────────────────────────────────────────────────────── */
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .head .meta {
    flex: 1;
    min-width: 0;
  }
  .name {
    font-size: 15px;
    font-weight: 600;
    letter-spacing: -0.01em;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 6px;
    margin-top: 0;
    font-size: 12.5px;
    color: var(--jolt-fg2);
  }
  .status .sep {
    opacity: 0.6;
  }
  .status-activate {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    /* Enlarge the hit area vertically without changing row height. */
    padding: 6px 0;
    margin: -6px 0;
    cursor: pointer;
  }
  .status-activate:hover {
    color: var(--jolt-accent);
  }
  .status-activate:focus-visible {
    color: var(--jolt-accent);
  }
  /* Visually-hidden live region: status announcements stay separate from
     the focusable activation controls beside them. */
  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }
  .mono {
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-variant-numeric: tabular-nums;
  }

  .compact .head {
    padding: 14px 14px 12px;
  }
  .compact .name {
    font-size: 14px;
  }
  .chip .head {
    padding: 18px;
    gap: 14px;
  }
  .detailed .head {
    padding: 12px 22px 12px;
    align-items: flex-start;
  }

  /* ── Center hero (header=center) ────────────────────────────────
   * Stacked column, everything centered; the kebab stays absolute
   * top-right and the left layout is untouched. */
  .head {
    position: relative;
  }
  .center.head,
  .center .head {
    flex-direction: column;
    text-align: center;
    align-items: center;
    gap: 8px;
    padding-top: 8px;
  }
  .center .name {
    max-width: 100%;
  }
  .center .status {
    justify-content: center;
  }
  .center .menu-btn {
    position: absolute;
    top: 8px;
    right: 8px;
  }
  /* Center hero box 144px (192 −25%) — the img keeps its 10px inset
   * (134 visible); the 256px asset stays the source (1.78× headroom at
   * this box) */
  .center .icon-box {
    width: 144px;
    height: 144px;
    border-radius: 20px;
  }
  .center .hero-media img,
  .center .icon-box svg {
    width: 144px;
    height: 144px;
  }
  /* ── Inference ─────────────────────────────────────────────────── */
  .inf-row {
    display: grid;
    grid-template-columns: 1fr auto;
    row-gap: 2px;
  }
  .inf-row .rlabel {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .inf-row .panel-icon {
    display: inline-flex;
    width: 16px;
    height: 16px;
    color: var(--jolt-fg2);
  }
  .inf-row .panel-icon svg {
    width: 100%;
    height: 100%;
  }
  .inf-row .sub {
    grid-column: 1 / -1;
    font-size: 11.5px;
    color: var(--jolt-fg2);
  }
  .inf-row .sub .muted,
  .muted-text {
    color: var(--jolt-fg2);
  }
  .inf-row .dot.muted {
    background: color-mix(in oklab, var(--jolt-fg) 25%, transparent);
  }
  .inf-footer {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    /* Fill the container — no dead right-side gap at any width */
    justify-content: space-between;
    gap: 4px 14px;
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid color-mix(in oklab, var(--jolt-fg) 10%, transparent);
    font-size: 11.5px;
    color: var(--jolt-fg2);
  }
  .inf-footer .cval.none {
    opacity: 0.55;
  }
  .inf-footer .chip {
    display: inline-flex;
    align-items: baseline;
    gap: 4px;
    white-space: nowrap;
  }
  .inf-footer button.chip {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    cursor: pointer;
  }
  .inf-footer button.chip:hover .cval {
    color: var(--jolt-accent);
  }
  .inf-footer .cicon {
    display: inline-flex;
    width: 12px;
    height: 12px;
    align-self: center;
    opacity: 0.75;
  }
  .inf-footer .cicon svg {
    width: 100%;
    height: 100%;
  }
  .inf-footer .cval {
    color: var(--jolt-fg);
  }
  .inf-row .priced {
    opacity: 0.7;
  }

  /* Per-model savings ledger — muted mini-table, row-grids */
  .model-ledger {
    margin-top: 8px;
    padding-top: 6px;
    border-top: 1px dashed color-mix(in oklab, var(--jolt-fg) 12%, transparent);
    font-size: 11px;
    color: var(--jolt-fg2);
  }
  .model-ledger .ledger-head,
  .model-ledger .ledger-row {
    display: grid;
    grid-template-columns: 1fr auto auto;
    gap: 2px 12px;
    align-items: baseline;
  }
  .model-ledger .ledger-num {
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  .model-ledger .ledger-more {
    opacity: 0.7;
  }
  button.ledger-row {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    width: 100%;
    text-align: left;
    cursor: pointer;
  }
  button.ledger-row:hover > span:first-child {
    color: var(--jolt-accent);
  }
  /* Non-interactive data readouts stay selectable text; activation controls
     opt out of selection so clicks never fight a text selection. */
  div.row .rlabel,
  div.row .rval,
  div.row .sub,
  .inf-footer span.chip .clabel,
  .inf-footer span.chip .cval,
  span.panel-summary {
    user-select: text;
  }
  .panel summary .panel-label,
  .menu button,
  button.row,
  button.row .rlabel,
  button.row .rval,
  button.row .sub,
  button.rlabel,
  button.ledger-row,
  .stat-cell,
  .oc-seg,
  .status-activate,
  button.panel-summary-activate,
  button.section-chart,
  .menu-btn,
  .banner button,
  .inf-footer button.chip,
  .inf-footer button.chip .clabel,
  .inf-footer button.chip .cval {
    user-select: none;
  }

  /* Center chips render ONE row, not the 2×2 grid */
  .center .mini-stats {
    justify-items: center;
    grid-auto-flow: column;
    grid-template-columns: none;
    grid-auto-columns: max-content;
  }
  .detailed .head .meta {
    align-self: center;
  }

  /* ── Chip mini-stats ───────────────────────────────────────────── */
  .mini-stats {
    display: grid;
    grid-template-columns: repeat(2, max-content);
    column-gap: 14px;
    row-gap: 6px;
    justify-content: end;
    flex-shrink: 0;
  }
  .mini-stat {
    text-align: right;
    min-width: 0;
  }
  .mini-stat .mlabel {
    display: block;
    font-size: 10px;
    color: var(--jolt-fg2);
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }
  .mini-stat .mval {
    display: block;
    font-size: 14px;
    font-weight: 600;
    margin-top: 1px;
  }

  /* ── Feature metric bars ───────────────────────────────────────── */
  .metrics {
    padding: 6px var(--pad-x) 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .metric-head {
    display: flex;
    justify-content: space-between;
    margin-bottom: 5px;
    align-items: baseline;
  }
  .metric-head .mlabel {
    font-size: 11px;
    color: var(--jolt-fg2);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    font-weight: 500;
  }
  .metric-head .mval {
    font-size: 12px;
  }
  .metric-bar {
    display: block;
    height: 5px;
    border-radius: 4px;
    background: color-mix(in oklab, var(--jolt-fg) 6%, var(--jolt-bg));
    overflow: hidden;
  }
  .metric-bar .fill {
    display: block;
    height: 100%;
    border-radius: 4px;
    background: var(--jolt-accent);
    transition: width 600ms cubic-bezier(0.4, 0, 0.2, 1);
  }
  .card.is-offline .metrics {
    opacity: 0.35;
  }


  /* ── Collapsible data panels ───────────────────────────────────── */
  .panel {
    border-top: 1px solid var(--jolt-border);
  }
  .panel summary {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 11px var(--pad-x);
    cursor: pointer;
    list-style: none;
    user-select: none;
  }
  .panel summary::-webkit-details-marker {
    display: none;
  }
  .panel summary:hover {
    background: color-mix(in oklab, var(--jolt-fg) 4%, var(--jolt-bg));
  }
  .panel .chevron {
    width: 14px;
    height: 14px;
    color: var(--jolt-fg2);
    flex-shrink: 0;
    transition: transform 200ms;
  }
  .panel[open] .chevron {
    transform: rotate(90deg);
  }
  .panel-label {
    font-size: 11px;
    font-weight: 500;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--jolt-fg2);
  }
  .panel-icon {
    display: inline-flex;
    color: var(--jolt-fg2);
    flex-shrink: 0;
  }
  .panel-icon svg {
    width: 14px;
    height: 14px;
  }
  .panel-summary {
    margin-left: auto;
    font-size: 11px;
    color: var(--jolt-fg2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  button.panel-summary-activate {
    border: none;
    background: none;
    font-family: inherit;
    /* Enlarge the hit area vertically without changing summary height. */
    padding: 6px 0;
    margin: -6px 0;
    margin-left: auto;
    cursor: pointer;
    user-select: none;
  }
  button.panel-summary-activate:hover,
  button.panel-summary-activate:focus-visible {
    color: var(--jolt-accent);
  }
  .panel-body {
    padding: 2px var(--pad-x) 14px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
    .row {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 26px;
    width: 100%;
  }
  .row .rlabel {
    font-size: 12.5px;
    flex: 1;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    text-align: left;
  }
  .row .rval {
    font-size: 12px;
    color: var(--jolt-fg2);
    white-space: nowrap;
  }
  /* Two-line row variant (cluster Members): the label cell stacks the
     name over a muted sub-line; the rlabel flex:1 is horizontal-noop in
     the column direction. text-align:left — the row centering otherwise
     centers the sub under its label (the broken-members-layout CR). */
  .row .rcol {
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: flex-start;
    text-align: left;
    flex: 1;
    min-width: 0;
  }
  .rcol .sub {
    font-size: 11px;
    color: var(--jolt-fg2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  button.row {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
    padding: 0;
    text-align: left;
  }
  button.row:hover .rlabel {
    color: var(--jolt-accent);
  }
  button.rlabel {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 4px 0;
    margin: -4px 0;
    cursor: pointer;
  }
  button.rlabel:hover,
  button.rlabel:focus-visible {
    color: var(--jolt-accent);
  }
  .stat-cell {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    cursor: pointer;
  }
  .stat-cell:hover .mlabel,
  .stat-cell:hover .circle-label {
    color: var(--jolt-accent);
  }
  .oc-seg {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 4px 0;
    margin: -4px 0;
    cursor: pointer;
  }
  .oc-seg:hover {
    color: var(--jolt-accent);
  }

  /* ── Inline section controls ───────────────────────────────────── */
  .inline-select {
    height: 30px;
    border-radius: 8px;
    border: 1px solid var(--jolt-border);
    background: var(--jolt-bg);
    color: var(--jolt-fg);
    font: inherit;
    font-size: 12px;
    padding: 0 6px;
    max-width: 150px;
    margin-left: auto;
  }
  .row .toggle {
    appearance: none;
    width: 34px;
    height: 20px;
    margin: 0;
    margin-left: auto;
    border-radius: 999px;
    background: color-mix(in oklab, var(--jolt-fg) 18%, var(--jolt-bg));
    position: relative;
    cursor: pointer;
    transition: background 160ms;
    flex-shrink: 0;
  }
  .row .toggle::after {
    content: "";
    position: absolute;
    top: 3px;
    left: 3px;
    width: 14px;
    height: 14px;
    border-radius: 999px;
    background: var(--jolt-bg);
    box-shadow: 0 1px 2px rgb(0 0 0 / 25%);
    transition: transform 160ms cubic-bezier(0.2, 0.7, 0.2, 1);
  }
  .row .toggle:checked {
    background: var(--jolt-accent);
  }
  .row .toggle:checked::after {
    transform: translateX(14px);
  }
  .row .toggle:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  /* ── Circle hero (reference idiom) ─────────────────────────────── */
  .circles {
    display: flex;
    align-items: flex-start;
    justify-content: space-around;
    gap: 8px;
    padding: 0 var(--pad-x) 12px;
    flex-wrap: nowrap; /* single row, always */
  }
  .circle-stat {
    display: flex;
    flex-direction: column;
    align-items: center;
    min-width: 0;
  }
  .circle-ring {
    display: block;
    position: relative;
    width: 64px;
    height: 64px;
  }
  .circle-ring svg {
    width: 100%;
    height: 100%;
    transform: rotate(-90deg); /* 12 o'clock start, reference idiom */
  }
  .ring-track,
  .ring-value {
    fill: none;
    stroke-width: 6;
  }
  .ring-track {
    stroke: color-mix(in oklab, var(--jolt-fg) 12%, transparent);
  }
  .ring-value {
    stroke: var(--jolt-accent);
    stroke-linecap: round;
  }
  .ring-value-text {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    font-size: 12.5px;
    font-weight: 600;
  }
  .circle-label {
    margin-top: 4px;
    font-size: 10px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--jolt-fg2);
  }
  .card.is-offline .circles {
    opacity: 0.35;
  }

  /* ── Section sparkline ─────────────────────────────────────────── */
  button.panel-summary-activate,
  button.section-chart,
  .status-activate,
  button.row,
  button.rlabel,
  button.ledger-row,
  .stat-cell,
  .oc-seg {
    -webkit-tap-highlight-color: transparent;
  }
  .section-chart-shell {
    position: relative; /* hover crosshair/marker/tooltip layer */
    margin: 0 calc(var(--pad-x) * -1) 8px; /* edge-to-edge, no padding */
    height: 56px;
  }
  .section-chart {
    position: relative;
    margin: 0;
    height: 100%;
  }
  button.section-chart {
    display: block;
    width: 100%;
    border: none;
    background: none;
    color: inherit;
    padding: 0;
    font: inherit;
    cursor: pointer;
    user-select: none;
  }
  .section-chart svg {
    display: block;
    width: 100%;
    height: 100%;
  }
  button.section-chart:hover .chart-line {
    stroke: var(--jolt-accent);
  }
  .chart-line {
    fill: none;
    stroke: var(--jolt-accent);
    stroke-width: 1.5;
  }
  .chart-empty {
    display: grid;
    place-items: center;
    height: 100%;
    font-size: 11px;
    color: var(--jolt-fg2);
  }
  .chart-crosshair {
    stroke: var(--jolt-accent);
    stroke-width: 1;
    stroke-dasharray: 2 2;
    opacity: 0.6;
  }
  .chart-crosshair[hidden],
  .chart-marker[hidden],
  .chart-tooltip[hidden] {
    display: none;
  }
  .chart-marker {
    position: absolute;
    width: 8px;
    height: 8px;
    border-radius: 999px;
    background: var(--jolt-accent);
    border: 1.5px solid var(--jolt-bg);
    transform: translate(-50%, -50%);
    pointer-events: none;
  }
  .chart-tooltip {
    position: absolute;
    top: 2px;
    display: flex;
    align-items: baseline;
    gap: 6px;
    padding: 2px 6px;
    border-radius: 6px;
    border: 1px solid var(--jolt-border);
    background: var(--jolt-bg);
    color: var(--jolt-fg);
    font-size: 10.5px;
    line-height: 1.4;
    white-space: nowrap;
    pointer-events: none;
    z-index: 1;
  }
  .chart-tooltip .chart-tip-time {
    color: var(--jolt-fg2);
  }

  /* ── Menu / banner / placeholder ───────────────────────── */
  .menu-btn {
    border: none;
    background: none;
    color: var(--jolt-fg2);
    cursor: pointer;
    /* Square, generous hit area — the kebab is the card's only menu. */
    width: 34px;
    height: 34px;
    padding: 0;
    display: grid;
    place-items: center;
    border-radius: 8px;
    font-size: 1.25em;
    line-height: 1;
    flex-shrink: 0;
    align-self: center;
  }
  .menu-btn:hover {
    background: color-mix(in oklab, var(--jolt-fg) 6%, var(--jolt-bg));
  }
  .menu {
    position: absolute;
    right: 12px;
    top: 44px;
    z-index: 2;
    display: flex;
    flex-direction: column;
    min-width: 160px;
    padding: 6px 0;
    border-radius: 12px;
    background: var(--jolt-bg);
    border: 1px solid var(--jolt-border);
    box-shadow:
      0 4px 16px -8px rgb(0 0 0 / 25%),
      0 2px 6px rgb(0 0 0 / 8%);
  }
  .menu button {
    border: none;
    background: none;
    color: inherit;
    text-align: left;
    padding: 8px 14px;
    cursor: pointer;
    font: inherit;
    font-size: 13px;
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .menu button svg {
    width: 15px;
    height: 15px;
    flex-shrink: 0;
    color: var(--jolt-fg2);
  }
  .menu button:hover {
    background: color-mix(in oklab, var(--jolt-fg) 6%, var(--jolt-bg));
  }
  .menu hr {
    border: none;
    border-top: 1px solid var(--jolt-border);
    margin: 4px 8px;
  }
  .banner {
    margin: 0 var(--pad-x) 10px;
    border-radius: 12px;
    background: color-mix(in oklab, var(--jolt-alert) 10%, var(--jolt-bg));
    border: 1px solid color-mix(in oklab, var(--jolt-alert) 35%, var(--jolt-border));
  }
  .banner button {
    display: flex;
    width: 100%;
    align-items: center;
    gap: 8px;
    border: none;
    background: none;
    color: var(--jolt-alert);
    font: inherit;
    font-size: 12.5px;
    font-weight: 500;
    text-align: left;
    padding: 8px 12px;
    cursor: pointer;
  }
  .banner button:disabled {
    cursor: default;
    opacity: 0.85;
  }
  .placeholder {
    padding: 18px var(--pad-x, 18px);
    color: var(--jolt-fg2);
    font-size: 13px;
  }

  :focus-visible {
    outline: 2px solid var(--jolt-accent);
    outline-offset: 2px;
  }

  @media (prefers-reduced-motion: no-preference) {
    /* Animated fill is a nicety — static render is the baseline. */
    .ring-value {
      transition: stroke-dasharray 600ms cubic-bezier(0.4, 0, 0.2, 1);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .row .toggle,
    .icon-box,
    .panel .chevron,
    .metric-bar .fill,
    .dot {
      transition: none;
    }
  }
`, S = {
  restart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v5h-5"/></svg>',
  cache: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6c0 1.7 3.6 3 8 3s8-1.3 8-3-3.6-3-8-3-8 1.3-8 3Z"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/><path d="M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/></svg>',
  chevron: '<svg class="chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
  devices: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="13" height="10" rx="1.5"/><path d="M8 18h3"/><path d="M9.5 14v4"/><rect x="15" y="9" width="6" height="11" rx="1.5"/></svg>',
  power: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v8"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>',
  powerSleep: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"/></svg>',
  thermometer: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4a2 2 0 0 0-4 0v10.1a4 4 0 1 0 4 0Z"/></svg>',
  clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  fan: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="1.6"/><path d="M12 10.4C12 7.2 13.8 4.8 16 5.6s.4 4-4 4.8Z"/><path d="M13.4 13.2c2.8 1.6 3.6 4.4 1.6 5.8s-3.6-1.6-1.6-5.8Z"/><path d="M10.6 13.2c-2.8 1.6-5.2.8-5.6-1.6S8.2 9.6 10.6 13.2Z"/></svg>',
  globe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a13.5 13.5 0 0 1 3.5 9 13.5 13.5 0 0 1-3.5 9 13.5 13.5 0 0 1-3.5-9A13.5 13.5 0 0 1 12 3Z"/></svg>',
  activity: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>',
  bolt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 5.5 13.5H11L10.5 22l8-11.5H12L13 2Z"/></svg>',
  chip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="7" width="10" height="10" rx="1.5"/><path d="M10 10h4v4h-4z"/><path d="M12 4v3M12 17v3M4 12h3M17 12h3M8.5 4.5v2.5M15.5 4.5v2.5M8.5 17v2.5M15.5 17v2.5M4.5 8.5H7M4.5 15.5H7M17 8.5h2.5M17 15.5h2.5" stroke-width="1.5"/></svg>',
  receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h12v16l-2 1-2-1-2 1-2-1-2 1-2-1z"/><path d="M9 7.5h6"/><path d="M9 11.5h6"/></svg>',
  // Inference servers: one mark per kind (mdi vocabulary, own strokes)
  ollama: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="7" width="14" height="11" rx="3"/><path d="M9 12h.01M15 12h.01"/><path d="M12 7V4M8 4.5 9.5 7M16 4.5 14.5 7"/></svg>',
  vllm: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4.5 13.5H11L10 22l8.5-11.5H12L13 2Z"/></svg>',
  litellm: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h13l-3-3M20 17H7l3 3"/></svg>',
  tensorfold: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9Z"/><path d="m4 7.5 8 4.5 8-4.5"/><path d="M12 12v9"/></svg>',
  server: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="13" width="16" height="7" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/></svg>',
  coins: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="6.5" rx="7" ry="3"/><path d="M5 6.5v11c0 1.66 3.1 3 7 3s7-1.34 7-3v-11"/><path d="M5 12c0 1.66 3.1 3 7 3s7-1.34 7-3"/></svg>',
  cloud: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.5 19a4.5 4.5 0 0 0 .42-8.98 7 7 0 0 0-13.6 1.9A4 4 0 0 0 6 19Z"/></svg>',
  savings: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="16.5" rx="7" ry="3"/><path d="M5 16.5v1.5c0 1.66 3.1 3 7 3s7-1.34 7-3v-1.5"/><path d="M12 11V4.5"/><path d="m9.5 7 2.5-2.5L14.5 7"/></svg>'
};
function qt(i) {
  const e = i.toLowerCase();
  return e === "ollama" ? S.ollama : e === "vllm" ? S.vllm : e === "litellm" ? S.litellm : e === "tensorfold" ? S.tensorfold : S.server;
}
function Yt(i) {
  const e = M(i.state.state), t = i.state.attributes?.completion_tps, o = (typeof t == "number" && Number.isFinite(t) && t > 0 ? t : null) ?? e, s = o !== null, r = i.reachability?.state, c = r === "on" ? "live" : r === "off" ? "muted" : s ? "live" : "muted", a = i.reachability?.attributes?.auth_required === !0, l = i.state.attributes?.models, p = l !== null && typeof l == "object", d = p ? Object.entries(
    l
  ) : [], y = M(i.modelsCount?.state) ?? (p ? Object.keys(l).length : null);
  let b = null, w = null, C = !1;
  if (s) {
    const k = d.filter(([, m]) => typeof m.tok_s == "number").sort((m, h) => h[1].tok_s - m[1].tok_s);
    b = k.length > 0 ? `${Kt(k[0][0], k[0][1].display_name)} · ${o.toFixed(1)} tok/s` : `${o.toFixed(1)} tok/s`, (y ?? 0) > 1 && (w = `${y} models`);
  } else
    y !== null ? w = `${y} model${y === 1 ? "" : "s"}` : a ? w = "auth required" : w = "no data", C = d.some(([, k]) => k.usd_per_mtok !== void 0);
  return { dot: c, live: s, valueText: b, subText: w, priced: C };
}
function ot(i, e, t, n) {
  return i === void 0 || i === "" ? t : u`<button
    type="button"
    class="hero-media-btn"
    data-device-page=${i}
    title="Open device page"
    aria-label=${`Open device page for ${e} (device image)`}
    @click=${() => n(i)}
  >${t}</button>`;
}
function Ue(i, e, t, n, o = !1) {
  return i === void 0 || i === "" ? u`<div class="name" ?data-hero-name=${o}>${t}</div>` : u`<button
    type="button"
    class="name name-btn"
    data-device-page=${i}
    ?data-hero-name=${o}
    title="Open device page"
    aria-label=${`Open device page for ${e}`}
    @click=${() => n(i)}
  >${t}</button>`;
}
function rt(i, e = !1, t = !1) {
  const n = e ? "icon-box lg" : "icon-box";
  return u`<span class=${t ? `${n} bare` : n} aria-hidden="true">
    ${ae(i)}
  </span>`;
}
function bi(i, e = !1, t = !1) {
  const n = e ? "icon-box lg" : "icon-box";
  return u`<span class=${t ? `${n} bare` : n} aria-hidden="true">
    <img src=${i} alt="" decoding="async" />
  </span>`;
}
const wi = 4, ki = 0.16, Ot = 3;
function jt(i, e, t = !0, n = !1, o = !1) {
  const s = Math.max(1, Math.min(e, wi)), r = o ? 144 : t ? 52 : 44, c = r * (219 / 256), a = r * ki, l = o ? Ot * (r / 52) : Ot, p = c + (s - 1) * a, d = Math.max(r, Math.round(p + 2 * l)), y = (d - p) / 2, b = [];
  for (let w = 0; w < s; w++) {
    const k = `bottom:${Math.round(y + w * a)}px;z-index:${w + 1};`;
    b.push(u`<img src=${i} alt="" decoding="async" style=${k} />`);
  }
  return u`<span
    class=${n ? t ? "icon-box lg stack bare" : "icon-box stack bare" : t ? "icon-box lg stack" : "icon-box stack"}
    data-stack=${s}
    style=${d > r ? `min-height:${d}px;` : ""}
    aria-hidden="true"
  >
    ${b}
  </span>`;
}
function _i(i, e, t, n, o, s) {
  const r = u`<span class="mlabel">${e}</span
    ><span class="mval mono">${t}</span>`;
  return s === void 0 ? u`<div class="mini-stat" data-stat=${i} title=${n}>
      ${r}
    </div>` : u`<button
    type="button"
    class="mini-stat stat-cell"
    data-stat=${i}
    data-entity-id=${o ?? A}
    title=${n}
    @click=${s}
  >
    ${r}
  </button>`;
}
function Ci(i, e, t, n, o, s, r) {
  const c = n === null ? 0 : Math.round(Math.min(1, Math.max(0, n)) * 100), a = u`<span class="metric-head">
      <span class="mlabel">${e}</span>
      <span class="mval mono">${t}</span>
    </span>
    <span class="metric-bar">
      <span class="fill" style="width: ${c}%"></span>
    </span>`;
  return r === void 0 ? u`<div class="metric" data-stat=${i} title=${o}>
      ${a}
    </div>` : u`<button
    type="button"
    class="metric stat-cell"
    data-stat=${i}
    data-entity-id=${s ?? A}
    title=${o}
    @click=${r}
  >
    ${a}
  </button>`;
}
function $(i, e, t, n, o, s, r, c, a) {
  const l = a === void 0 ? u`<span class="panel-summary">${n}</span>` : u`<button
          type="button"
          class="panel-summary panel-summary-activate"
          data-entity-id=${a.entityId}
          title=${a.title ?? A}
          aria-label=${a.ariaLabel ?? `Open ${t} details: ${n}`}
          @click=${(p) => {
    p.preventDefault(), p.stopPropagation(), a.onClick();
  }}
        >${n}</button>`;
  return u`<details
    class="panel"
    data-panel=${i}
    ?open=${r === !0 ? !0 : void 0}
    @toggle=${c ? (p) => {
    c(p.target.open);
  } : A}
  >
    <summary>
      ${ae(S.chevron)}
      <span class="panel-icon">${ae(e)}</span>
      <span class="panel-label">${t}</span>
      ${l}
    </summary>
    <div class="panel-body">
      ${s ?? A}
      ${o}
    </div>
  </details>`;
}
function xi(i, e, t, n, o, s, r) {
  const a = 2 * Math.PI * 26, l = n === null ? 0 : Math.min(1, Math.max(0, n)), p = `${(a * l).toFixed(2)} ${a.toFixed(2)}`, d = u`<span class="circle-ring">
      <svg viewBox="0 0 64 64" role="img" aria-label="${e} ${t}">
        <circle class="ring-track" cx="32" cy="32" r="${26}"></circle>
        <circle
          class="ring-value"
          cx="32"
          cy="32"
          r="${26}"
          stroke-dasharray=${p}
        ></circle>
      </svg>
      <span class="ring-value-text mono">${t}</span>
    </span>
    <span class="circle-label">${e}</span>`;
  return r === void 0 ? u`<div class="circle-stat" data-stat=${i} title=${o}>
      ${d}
    </div>` : u`<button
    type="button"
    class="circle-stat stat-cell"
    data-stat=${i}
    data-entity-id=${s ?? A}
    title=${o}
    aria-label="${e} ${t}"
    @click=${r}
  >
    ${d}
  </button>`;
}
function Ti(i) {
  return u`<div class="circles" role="group" aria-label="Hero statistics">
    ${i}
  </div>`;
}
function Vt(i, e) {
  const t = i.map(
    ({ key: n, label: o, value: s, fraction: r, title: c, entityId: a, onClick: l }) => {
      switch (e) {
        case "chips":
          return _i(n, o, s, c, a, l);
        case "bars":
          return Ci(n, o, s, r, c, a, l);
        default:
          return xi(
            n,
            o,
            s,
            r,
            c,
            a,
            l
          );
      }
    }
  );
  if (t.length === 0) return A;
  switch (e) {
    case "chips":
      return u`<div class="mini-stats">${t}</div>`;
    case "bars":
      return u`<div class="metrics">${t}</div>`;
    default:
      return Ti(t);
  }
}
function Si(i, e, t, n = Ge[Me], o, s) {
  const r = (x, _) => {
    const I = _?.pointermove === void 0 ? A : _.pointermove, G = _?.pointerdown === void 0 ? A : _.pointerdown, N = _?.pointerleave === void 0 ? A : _.pointerleave, K = _?.pointercancel === void 0 ? A : _.pointercancel, Z = _?.keydown === void 0 ? A : _.keydown, J = _?.blur === void 0 ? A : _.blur;
    return o === void 0 ? u`<div class="section-chart-shell">
        <div
          class="section-chart"
          data-section-chart=${i}
          @pointermove=${I}
          @pointerdown=${G}
          @pointerleave=${N}
          @pointercancel=${K}
        >
          ${x}
        </div>
        <span class="chart-live sr-only" role="status" aria-live="polite"></span>
      </div>` : u`<div class="section-chart-shell">
      <button
        type="button"
        class="section-chart section-chart-activate"
        data-section-chart=${i}
        data-entity-id=${o.entityId}
        title=${o.title ?? A}
        aria-label=${o.ariaLabel ?? `Open ${i} chart details`}
        @click=${o.onClick}
        @pointermove=${I}
        @pointerdown=${G}
        @pointerleave=${N}
        @pointercancel=${K}
        @keydown=${Z}
        @blur=${J}
      >
        ${x}
      </button>
      <span class="chart-live sr-only" role="status" aria-live="polite"></span>
    </div>`;
  };
  if (e.length < 2)
    return r(u`<div class="chart-empty">no history</div>`);
  const c = di(e, n), a = c.map((x) => x.v), l = Math.min(...a), d = Math.max(...a) - l || 1, y = c[0].t, b = c[c.length - 1].t, w = Math.max(1, b - y), C = c.map((x) => {
    const _ = (x.t - y) / w * 100, I = 36 - (x.v - l) / d * 32;
    return { x: _, y: I };
  }), m = `M${C.map(
    ({ x, y: _ }) => `${x.toFixed(2)} ${_.toFixed(2)}`
  ).join(" L")}`, h = `${m} L100 40 L0 40 Z`, v = (x) => Vn(x, s?.unit, s?.currency), g = new fi(c, C, v), E = {
    pointermove: (x) => {
      const _ = x.currentTarget;
      _ !== null && g.showFromPointer(_, x.clientX);
    },
    pointerdown: (x) => {
      const _ = x.currentTarget;
      _ !== null && g.showFromPointer(_, x.clientX);
    },
    pointerleave: (x) => {
      const _ = x.currentTarget;
      _ !== null && g.clear(_);
    },
    pointercancel: (x) => {
      const _ = x.currentTarget;
      _ !== null && g.clear(_);
    },
    keydown: (x) => {
      const _ = x.currentTarget;
      _ !== null && g.handleKeyDown(_, x);
    },
    blur: (x) => {
      const _ = x.currentTarget;
      _ !== null && g.clear(_);
    }
  };
  return r(
    u`<svg
        viewBox="0 0 100 40"
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <defs>
          <linearGradient id=${t} x1="0" y1="0" x2="0" y2="1">
            <stop
              offset="0%"
              stop-color="var(--jolt-accent)"
              stop-opacity="0.28"
            ></stop>
            <stop
              offset="100%"
              stop-color="var(--jolt-accent)"
              stop-opacity="0.02"
            ></stop>
          </linearGradient>
        </defs>
        <path class="chart-area" d=${h} fill=${`url(#${t})`}></path>
        <path
          class="chart-line"
          d=${m}
          vector-effect="non-scaling-stroke"
        ></path>
        <line
          class="chart-crosshair"
          x1="0"
          y1="0"
          x2="0"
          y2="40"
          vector-effect="non-scaling-stroke"
          hidden
        ></line>
      </svg>
      <span class="chart-marker" hidden aria-hidden="true"></span>
      <span class="chart-tooltip" hidden aria-hidden="true">
        <span class="chart-tip-time"></span>
        <span class="chart-tip-value mono"></span>
      </span>`,
    E
  );
}
function H(i, e, t, n, o, s, r) {
  const c = u``, a = o ?? A, l = s === void 0 ? A : s;
  return t === void 0 ? u`<div class="row" title=${a} data-entity-id=${l}>
      ${c}<span class="rlabel">${i}</span
      ><span class="rval mono">${e}</span>
    </div>` : u`<button
    type="button"
    class="row"
    title=${a}
    data-entity-id=${l}
    aria-label=${r ?? A}
    @click=${t}
  >
    ${c}<span class="rlabel">${i}</span
    ><span class="rval mono">${e}</span>
  </button>`;
}
const ft = "jolt-menu";
function Pi(i) {
  return Array.from(
    i.querySelectorAll(`#${ft} button`)
  );
}
function Oi(i, e) {
  const t = i.key;
  if (t !== "ArrowDown" && t !== "ArrowUp" && t !== "Escape") return;
  const n = i.currentTarget;
  if (t === "Escape") {
    e();
    const c = n.getRootNode();
    c instanceof ShadowRoot && c.querySelector(".menu-btn")?.focus();
    return;
  }
  const o = Array.from(n.querySelectorAll("button")), s = o.indexOf(i.target);
  if (s === -1 || o.length < 2) return;
  i.preventDefault(), (t === "ArrowDown" ? o[(s + 1) % o.length] : o[(s - 1 + o.length) % o.length])?.focus();
}
function ji(i, e, t) {
  if (!t) return;
  if (i.key === "Escape") {
    e();
    return;
  }
  if (i.key !== "ArrowDown" && i.key !== "ArrowUp") return;
  const n = i.currentTarget.getRootNode(), o = n instanceof ShadowRoot ? Pi(n) : [], s = i.key === "ArrowDown" ? o[0] : o[o.length - 1];
  s !== void 0 && (i.preventDefault(), s.focus());
}
function st(i, e) {
  return u`<button
    type="button"
    class="menu-btn"
    aria-label="Card menu"
    aria-haspopup="menu"
    aria-expanded=${e === !0 ? "true" : "false"}
    aria-controls=${ft}
    @click=${i}
    @keydown=${(t) => ji(t, i, e === !0)}
  >
    ⋮
  </button>`;
}
function Zt(i, e) {
  const t = u`<hr aria-hidden="true" />`, n = [];
  for (const o of i)
    if (o.length !== 0) {
      n.length > 0 && n.push(t);
      for (const s of o)
        n.push(u`<button
        type="button"
        role="menuitem"
        @click=${() => {
          s.action(), e();
        }}
      >
        ${ae(s.icon)}${s.label}
      </button>`);
    }
  return u`<div
    class="menu"
    role="menu"
    id=${ft}
    @keydown=${(o) => Oi(o, e)}
  >
    ${n}
  </div>`;
}
const Ei = Dt`
  :host {
    display: block;
  }
  /* The identity row (image picker) sits above the ha-form — ha-form rows
   * carry their own spacing; give the row the same rhythm. */
  ha-generic-picker.field-row {
    display: block;
    margin-bottom: 16px;
  }
`;
function Wt(i) {
  return i === "default" ? "Default" : i;
}
const T = {
  cpu: "CPU utilization across all cores",
  gpu: "GPU utilization as reported by the driver",
  memory: "Memory share of the capacity the module reports",
  power: "Instant total device power draw",
  temp: "Zone temperature from the onboard thermal sensors",
  gpuTemp: "GPU temperature from the onboard thermal sensor",
  cpuTemp: "CPU temperature from the onboard thermal sensor",
  socTemp: "CPU/SoC temperature from the board thermal zone (no dedicated CPU sensor)",
  prefill: "Summed prefill tokens/s across every engine and model",
  decode: "Summed decode tokens/s across every engine and model",
  jetson: "The jetson_clocks locked-frequency performance switch",
  gpuClock: "GPU clock preset; default = the power mode's own maximum",
  rail: "Power draw on this voltage rail",
  powerMode: "The power envelope the device is running in",
  fanPercent: "Fan duty cycle",
  fanRpm: "Tachometer revolutions per minute",
  fanPreset: "The fan's configured speed profile",
  hostname: "The board's network hostname",
  ip: "Primary LAN address",
  connect: "Cluster membership over the ConnectX-7 link",
  system: "The operating system the device runs",
  jetpack: "The JetPack / CUDA release the board runs",
  l4t: "The Linux-for-Tegra board-support package version",
  throttle: "Thermal-throttle flag — on while a zone sits at its trip point",
  ocEvents: "Over-current events per counter (cumulative since driver load)",
  engine: "Hardware block load; frequency detail rides the entity attributes",
  codec: "Hardware codec block utilization (NVML)"
};
function Q(i) {
  return i === void 0 ? [] : Array.isArray(i) ? [...i] : Object.values(i);
}
async function Hi(i) {
  if (i.callWS === void 0) return null;
  try {
    return await i.callWS({
      type: "config/entity_registry/list"
    });
  } catch {
    return null;
  }
}
const Bi = Object.values(zt);
function Di(i) {
  const e = /^llm_(.+)_(\d+)_tokens_per_second$/.exec(i);
  return e ? { kind: e[1], port: Number(e[2]) } : null;
}
function $i(i) {
  const e = /^llm_(.+)_(\d+)_(prefill|decode)_tokens_(per_second|total)$/.exec(
    i
  );
  return e === null ? null : {
    kind: e[1],
    port: Number(e[2]),
    phase: e[3],
    metric: e[4] === "per_second" ? "tps" : "total"
  };
}
function pe(i, e) {
  let t = 0, n = !1;
  for (const o of i) {
    const s = e === "prefill" ? o.prefillTps : o.decodeTps;
    let r;
    if (s !== void 0)
      r = M(s.state);
    else {
      const c = o.state.state;
      if (c === "unavailable" || c === "unknown")
        continue;
      r = M(
        o.state.attributes[e === "prefill" ? "prompt_tps" : "completion_tps"]
      );
    }
    r === null || r < 0 || (t += r, n = !0);
  }
  return n && Number.isFinite(t) ? t : null;
}
function Mi(i) {
  const e = /^llm_(.+?)_(\d+)$/.exec(i);
  if (e) return { kind: e[1], port: Number(e[2]) };
  const t = /^llm_(.+)$/.exec(i);
  return t ? { kind: t[1] } : null;
}
function Ii(i) {
  const e = /^llm_(.+?)_(\d+)_models$/.exec(i);
  if (e) return { kind: e[1], port: Number(e[2]) };
  const t = /^llm_(.+)_models$/.exec(i);
  return t ? { kind: t[1] } : null;
}
function Ui(i) {
  if (i === void 0) return null;
  for (let e = i.indexOf("-"); e >= 0; e = i.indexOf("-", e + 1)) {
    const t = i.slice(e + 1);
    if (Bi.some((n) => t.startsWith(n))) return t;
  }
  return null;
}
function xe(i, e, t) {
  return Q(t ?? i.entities).filter((n) => n.device_id === e).sort((n, o) => n.entity_id.localeCompare(o.entity_id));
}
function Li(i, e) {
  if (i === void 0 || e === void 0) return;
  const t = i.entities;
  return Array.isArray(t) ? t.find((n) => n.entity_id === e)?.device_id ?? void 0 : t?.[e]?.device_id ?? void 0;
}
function Fi(i, e, t, n) {
  const o = /^(w|kw|mw)$/i, s = /^(hz|khz|mhz|ghz|thz)$/i, r = /^(v|mv|kv)$/i, c = /(?:^|_)(?:engine_[a-z0-9_]+_load|codec_[a-z0-9_]+_utilization)$/i, a = /(?:^|_)llm_.+_tokens_per_second$/i;
  return (Q(i.entities).length > 0 ? xe(i, e) : n !== void 0 ? xe(i, e, n) : []).filter((p) => {
    const d = p.entity_id.split(".")[0], b = i.states[p.entity_id]?.attributes ?? {}, w = typeof b.device_class == "string" ? b.device_class : "", C = typeof b.unit_of_measurement == "string" ? b.unit_of_measurement : "";
    switch (t) {
      case "temperature":
        return d === "sensor" && (w === "temperature" || C === "°C" || C === "°F");
      case "clocks":
        return d === "sensor" && (w === "power" || w === "voltage" || w === "frequency" || o.test(C) || s.test(C) || r.test(C));
      case "power":
        return d === "sensor" && (w === "power" || o.test(C));
      case "engines":
        return d === "sensor" && C === "%" && c.test(p.entity_id);
      case "fan":
        return d === "fan" || d === "sensor" && (C === "RPM" || C === "%");
      case "inference":
        return d === "sensor" && C === "tok/s" && a.test(p.entity_id);
      case "costs":
        return d === "sensor" && /_(token_savings_total|token_spend_total)$/.test(p.entity_id);
    }
  }).map((p) => p.entity_id).sort((p, d) => p.localeCompare(d));
}
function Ri(i) {
  const e = /* @__PURE__ */ new Set();
  for (const n of Q(i.entities))
    n.platform === "jolt" && n.device_id && e.add(n.device_id);
  const t = /jetson|dgx|orin|nano|\bnx\b|agx|thor|spark|nvidia/i;
  return Q(i.devices).filter(
    (n) => e.has(n.id) || t.test(n.name ?? "") || t.test(n.model ?? "")
  );
}
function en(i, e) {
  const t = /* @__PURE__ */ new Set();
  for (const n of Q(e ?? i.entities))
    n.platform === Gt && n.device_id && t.add(n.device_id);
  return Q(i.devices).filter((n) => t.has(n.id));
}
function tn(i, e, t) {
  const o = Q(i.devices).find((k) => k.id === e), s = xe(i, e, t);
  if (o === void 0 && s.length === 0) return null;
  const r = {
    deviceId: e,
    device: o,
    title: o?.name_by_user || o?.name || e,
    online: null,
    powerRails: [],
    temperatures: [],
    temperatureScaleC: null,
    fans: [],
    inferenceServers: [],
    ocCounters: [],
    codecUtilization: [],
    engines: []
  }, c = /* @__PURE__ */ new Map(), a = /* @__PURE__ */ new Map(), l = /* @__PURE__ */ new Map(), p = /* @__PURE__ */ new Map();
  let d, y, b;
  const w = (k) => k.port === void 0 ? k.kind : `${k.kind}:${k.port}`;
  for (const k of s) {
    const m = i.states[k.entity_id];
    if (m === void 0) continue;
    const h = Ui(k.unique_id);
    if (h === null) continue;
    const v = k.entity_id.split(".")[0], g = zt;
    if (v === "sensor") {
      if (h === g.cpu && !r.cpu) r.cpu = m;
      else if (h === g.cpuGovernor && !r.cpuGovernor)
        r.cpuGovernor = m;
      else if (h === g.gpu && !r.gpu) r.gpu = m;
      else if (h === g.gpuFrequency && !r.gpuFrequency)
        r.gpuFrequency = m;
      else if (h === g.memoryUsed && !r.memory)
        r.memory = m;
      else if (h === g.powerTotal && !r.power)
        r.power = m;
      else if (h.startsWith(g.powerRailFamily) && h !== g.powerTotal)
        r.powerRails.push(m);
      else if (h.startsWith(g.temperatureFamily))
        r.temperatures.push(m), h === g.temperatureTj && (r.temperatureTj = m), h === g.temperatureGpu && !r.gpuTemperature ? r.gpuTemperature = m : h === g.temperatureGpuFallback && !d && (d = m), h === g.temperatureCpu && !r.cpuTemperature ? r.cpuTemperature = m : h === g.temperatureCpuFallback && !y && (y = m);
      else if (h.startsWith(g.fanSpeedFamily) && !r.fanSpeed)
        r.fanSpeed = m;
      else if (h === g.uptime && !r.uptime) r.uptime = m;
      else if (h === g.boardHostname && !r.hostname)
        r.hostname = m;
      else if (h === g.boardIp && !r.ip) r.ip = m;
      else if (h === g.boardSystem && !r.system)
        r.system = m;
      else if (h === g.boardJetpack && !r.jetpack)
        r.jetpack = m;
      else if (h === g.boardL4t && !r.l4t) r.l4t = m;
      else if (h.startsWith(g.ocCounterFamily) && h.endsWith(g.ocCounterTail))
        r.ocCounters.push(m);
      else if (h.startsWith(g.engineFamily) && h.endsWith(g.engineTail))
        r.engines.push(m);
      else if (h.startsWith(g.codecFamily) && h.endsWith(g.codecTail))
        r.codecUtilization.push(m);
      else if (h === g.energy && !r.energy)
        r.energy = m;
      else if (h === g.joulesPerToken && !r.joulesPerToken)
        r.joulesPerToken = m;
      else if (h === g.tokenCostLocal && !r.tokenCostLocal)
        r.tokenCostLocal = m;
      else if (h === g.tokenCostOwnedLegacy && !r.tokenCostLocal && b === void 0)
        b = m;
      else if (h === g.tokenCostCloud && !r.tokenCostCloud)
        r.tokenCostCloud = m;
      else if (h === g.tokenSavingsRate && !r.tokenSavingsRate)
        r.tokenSavingsRate = m;
      else if (h === g.tokenSavingsTotal && !r.tokenSavingsTotal)
        r.tokenSavingsTotal = m;
      else if (h === g.tokenSpendTotal && !r.tokenSpendTotal)
        r.tokenSpendTotal = m;
      else if (h.startsWith(g.llmFamily)) {
        const E = Di(h);
        if (E !== null)
          r.inferenceServers.push({ ...E, state: m });
        else {
          const x = $i(h);
          if (x !== null) {
            if (x.metric === "tps") {
              const _ = w(x), I = x.phase === "prefill" ? l : p;
              I.has(_) || I.set(_, m);
            }
          } else {
            const _ = Ii(h);
            _ !== null && a.set(w(_), m);
          }
        }
      }
    } else if (v === "switch")
      h === g.jetsonClocksSwitch && !r.jetsonClocksSwitch && (r.jetsonClocksSwitch = m);
    else if (v === "binary_sensor") {
      if (h === g.agentConnected && !r.agentConnected)
        r.agentConnected = m;
      else if (h === g.throttleActive && !r.throttleActive)
        r.throttleActive = m;
      else if (h.startsWith(g.llmFamily)) {
        const E = Mi(h);
        E !== null && c.set(w(E), m);
      }
    } else v === "fan" ? (h === g.fanSingle || h.startsWith(g.fanFamily)) && (r.fans.push(m), r.fan || (r.fan = m)) : v === "select" ? h === g.powerMode && !r.powerMode ? r.powerMode = m : h === g.gpuClock && !r.gpuClockSelect && (r.gpuClockSelect = m) : v === "button" && (h === g.dropCache && !r.dropCache ? r.dropCache = m : h === g.restart && !r.restart ? r.restart = m : h === g.shutdown && !r.shutdown ? r.shutdown = m : h === g.suspend && !r.suspend && (r.suspend = m));
  }
  r.agentConnected !== void 0 && (r.online = r.agentConnected.state === "on" ? !0 : r.agentConnected.state === "off" ? !1 : null), r.tokenCostLocal ??= b, !r.gpuTemperature && d !== void 0 && (r.gpuTemperature = d), !r.cpuTemperature && y !== void 0 ? (r.cpuTemperature = y, r.cpuTemperatureSource = "soc") : r.cpuTemperature !== void 0 && (r.cpuTemperatureSource = "cpu");
  let C = null;
  for (const k of r.temperatures)
    for (const m of ["max_temp_c", "crit_temp_c"]) {
      const h = M(k.attributes[m]);
      h !== null && h > 0 && (C === null || h > C) && (C = h);
    }
  r.temperatureScaleC = C;
  for (const k of r.inferenceServers) {
    const m = `${k.kind}:${k.port}`;
    k.reachability = c.get(m) ?? c.get(k.kind), k.modelsCount = a.get(m) ?? a.get(k.kind), k.prefillTps = l.get(m), k.decodeTps = p.get(m);
  }
  return r.inferenceServers.sort(
    (k, m) => k.kind.localeCompare(m.kind) || k.port - m.port
  ), r;
}
function nn(i) {
  if (i === void 0 || !i.startsWith(St))
    return null;
  const e = i.slice(St.length);
  return e.length <= Ve + 1 || e[Ve] !== "-" ? null : e.slice(Ve + 1);
}
function Ke(i, e) {
  const t = /* @__PURE__ */ new Set();
  for (const n of Q(e ?? i.entities))
    n.platform === Gt && n.device_id !== void 0 && n.device_id !== null && nn(n.unique_id) !== null && t.add(n.device_id);
  if (e === void 0) {
    const n = new Set(
      en(i).map((o) => o.id)
    );
    for (const o of Q(i.devices)) {
      const s = o.via_device_id;
      s != null && s !== o.id && n.has(o.id) && n.has(s) && t.add(s);
    }
  }
  return Q(i.devices).filter(
    (n) => t.has(n.id)
  );
}
function Qi(i, e, t) {
  const n = Q(i.devices), o = n.find((c) => c.id === e), s = xe(i, e, t);
  if (o === void 0 && s.length === 0) return null;
  const r = {
    clusterDeviceId: e,
    device: o,
    title: o?.name_by_user || o?.name || e,
    members: []
  };
  for (const c of s) {
    const a = i.states[c.entity_id];
    if (a === void 0) continue;
    const l = nn(c.unique_id);
    if (l === null) continue;
    const p = c.entity_id.split(".")[0], d = Qn;
    p === "sensor" ? l === d.cpu && !r.cpu ? r.cpu = a : l === d.gpu && !r.gpu ? r.gpu = a : l === d.memoryUsed && !r.memory ? r.memory = a : l === d.powerTotal && !r.power ? r.power = a : l === d.power && !r.gpuPower ? r.gpuPower = a : l === d.powerCpu && !r.cpuPower ? r.cpuPower = a : l === d.gpuTemperature && !r.gpuTemperature ? r.gpuTemperature = a : l === d.cpuTemperature && !r.cpuTemperature ? r.cpuTemperature = a : l === d.maxTemperature && !r.maxTemperature ? r.maxTemperature = a : l === d.fanRpm && !r.fanRpm ? r.fanRpm = a : l === d.fanPercent && !r.fanPercent ? r.fanPercent = a : l === d.interconnectSpeed && !r.interconnectSpeed ? r.interconnectSpeed = a : l === d.membersDataRate && !r.membersDataRate ? r.membersDataRate = a : l === d.membersOnline && !r.membersOnline ? r.membersOnline = a : l === d.interconnect && !r.interconnect && (r.interconnect = a) : p === "button" ? l === "restart" && !r.restart ? r.restart = a : l === "shutdown" && !r.shutdown ? r.shutdown = a : l === "suspend" && !r.suspend && (r.suspend = a) : p === "binary_sensor" && l === d.degraded && !r.degraded && (r.degraded = a);
  }
  return r.members = n.filter((c) => c.via_device_id === e).map((c) => {
    const a = tn(i, c.id, t), l = a?.agentConnected?.entity_id ?? xe(i, c.id, t)[0]?.entity_id;
    return {
      deviceId: c.id,
      title: a?.title ?? (c.name_by_user || c.name || c.id),
      online: a?.online ?? null,
      moreInfoEntity: l,
      power: a?.power,
      gpuClock: a?.gpuClockSelect,
      hostname: a?.hostname?.state,
      dropCache: a?.dropCache,
      inferenceServers: a?.inferenceServers ?? []
    };
  }).sort((c, a) => c.title.localeCompare(a.title)), r;
}
const Ni = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAMAAABrrFhUAAAACXBIWXMAAAAAAAAAAQCEeRdzAAADAFBMVEUAAAAAAAABAQEBAQEBAQECAgICAgIHBwcQDw4bFxUjIB8yMDMzLS03LxA5ODk6Ojo7Ozs8PDw+Oko/Pz5CQkJISEhJSUlKR1NKSkpMTEtRUFFXVldbW1tcXFxfW2hfXl5fX19gXl9iYGBkVIpmYmRnY2JnZWVsa2tzc3N7e3uCgoKMi4yVlJSenZ2mpaWrqaqtqqutq6ywr6+xsbGzs7O3tra6ubrAvr/DwcHGxMXHxcbLyMnOzM3S0tLg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eEA/wCCeZdOAAABAHRSTlP///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8AU/cHJQAAEABJREFUeJztnQmP2kqzho+udHUyS5ghmAl4OTAOeF/wbmOY//+vcqvbC7bptg3YEOmm9ek7UYIS99P9Vr3VXR7++f3/fPzz6Ad49PgL4NEP8OjxF8CjH+DR4y+ARz/Ao8dfAI9+gEePvwAe/O/z/IMf4LEAWFmS5OVDH+GRAGaSvNlsN7I0e+BDPBCAKG832ZDFxz3FwwBwsrQphyRzj3qOBwFYVKefIVg85kkeAmCKxN8csvT2iGd5BABBkrbnAADB6gEPc38A5sFWhI1EIiDJ7N0f594A1DSNktiUVzQEzJ0f6M4AokMUxft4H+qbT4mIQN7c94nuCmB3jKMo1XVAkLrqp0hEIMl3dcd3BGAc9lEcR6m6kK0kSvbWHxEK7gZA2adxEsRxvFc4jlVhK+wjQ1qRNgFyx3cLBfcCEB5A+KqK9oDMCdwG7YV4H2jimqiD7d1CwX0AWEj8xnqhpVEcaZq6VhLYC0kS7x16KLiPO74HAP0A8w5klmd1BMB2bV0HAIlmgioSU6aGgnsUyuMDUGJIfdHeYnmeNRAAz/McF20AiVX9fZRCKCCmRBQKpqM/3ugA/EOcoNhvcjy/sfYZADcEAJHMsZyRRHEKoYCsgzsUyiMDMA8gdCNIotRgt6qB510C0ESBVfY4GtoKWMOHhIJRAWhpGu8tmcMAZN1yIzRvtwBg6QqngijAFyF3TA0F8zGfcUwA4HtjX+VYCfZ9YpkwcQQgLAF4rqUZSBS6D6AiujuWRnzI8QC4kPriRF7ynASzjQOY9wlAvhV824UAEfK8DhVS6mtrWigQRnvMsQAYhwRPUuJ4Did9IgC8FZJgDbskd8fUKnEsdzwOACh64wRt81DkPmWjAODHOYCaFpJAWfFL7JH2sSET3TFsgpEK5VEAIN8bKJD0YXElzcTz9l3P9Sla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", zi = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAQAAAADKCAMAAAB9qG4yAAAACXBIWXMAAAAAAAAAAQCEeRdzAAADAFBMVEUAAAAAAAABAQEBAQECAgIEBAQKCQkXFRQjIiErKCYwLi0xMTE0MzM3Nzc5OTk9PT1CQkJGRkZHR0dISEhISEhJSUlKSktKTSVLS0tMSkpMS0lOTk5PRmRRUVNSUlJUVFRWU1JWVFRWVztXV1dYWFhaWlpbW1tcXFxeWWxeXl5gX15mYmJnZmZsbGtvb292dnWFhISTkpKfn5+lpaWoqKiysbHAvr7DwMHDwcHHxcbOzMzZ2dnb29vd3d3k5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OQA/wC7EWmdAAABAHRSTlP///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8AU/cHJQAAEABJREFUeJztnQt3osjWhnt9azreuBSyNJyhNZMxxpY7CHhJJ///X/HtAlTAAqoQ1Kxz9prpWZOOl/2w91v7pcrkR/RfHj/u/QbuHf8D0MmzOp08ayfRBQB7fzi4HTxvJ9EBgPCwDcPD3mr/mbuI1gH4h1243cG/h6Dtp+4kWgbgHvaQ/nYL/4b7g9fuk3cSrQKA5g/D7SkAweOrYZsAAkgfAOz2OHZQAyAF2xafv5NoD8AGmh/kf78LwwAi3OL/2T68FLQFwDns94d94NrGUkXyfCJNZrrlbEKohceWgnYAmFu48r49V15UkRdfrTUSJH0tcuKL6UJZ7B9YCloBEID2u++C8G4tkTgzjamA1tYKiaqpi9zEDg6HsI2X6SRaAOBBr3sLTlhaGuLHhjkTxIWlS7ykWy8i1IAsYgT+9S/USVwNwIEK9w2ehws/4ZFmLUVBNU2FF1fWWuSnhqmKojp3t486HV8LAGbewIY6z194QZhbhsQj3VrEPKTRwgNQditvud24DoB/OGxdZXS88Mbxwitw4QUx7gk5RrPUkQHf/IBL4jUAXNz8S058s3TESwa+8C/nCw89IZ96wlDhTyc8HDatvfOWojkAG6/7psAnFx5Un3DhF2c0c0vjJ+7u4aSgMQBo/tBB3Niw5vjCJ81/ceFzaNCbugIp2D2UUW4IAPp556ojlGRnni78JHfhL9AonGgFjyUFjQDg5t+sOWFxzm5uGuPzhZ8eL3wRzZslIywFjzMdNwBg76D5LZFT4+zeYe49ZaelFx6m4TI0IlIX7gNNx+wA8NzrSBxk93rO7i298NAT76KgENHAkAhoYJ1AnLbZP8p0zApgg5t/zuHlHsVzXi6744WvQbNeo4eRAjYADjS/r/N4uc9kNzlnp6QXvgbNVBTnDyIFLACw6cVzb2a5T7JblF34Ixq1iGZhLbnZQ0gBA4C4+cej05yX9T5Ctidq0eAHC2ip6P79pYAaQGx6X7nCnJf3PhoBDV+CBnpC5tD9jTIlgKPpnZea3uIITINmbaExloJ7Tsd0AIqm9zzgZ70PO5oxTAWr+xplGgABNr3TUX7AJ5neUjR5d5BxzGAkRd6855JYD6BoeucVppcGzcWD9WUsBXcyynUAjqZ3lnF2Zkl2tWhKHLMMf97NKNcAoDO9pd6HEs3KmnNvdzLKlQCOpleD7AR608uMRpcE6X16HymoAEBheuP7ASQ0GjsaiZvcYzouBZCYXqFgeskDfg2adzo0uimqIAU3no7LANCZXqU9NPBgSZRU/dZGmQzgetNbi+aViGYtCPZtpYAEgGB6ZxXOrl00xot0Uym4BGDtKExvOuB3gUYS0OqGRvkCQHDY7t0S01vm7CjRUDeUwhnBraSgAMAD7dvbXKJOJc6Ozvvkt4nZ0AiKqvr77U2Mcg4ANH8Y7q3RvMK+VJne5rawiGYlIB8uxQ2m4yyAEB9yOjhCrX25ARpFUcI9Pm/ZtVE+AwjwCcft3hfX6+bOrj00K84+hPi8ZcdScASQnnAMD5Yg1U2xNHuhjdCgDBoBoWCP39GuWylIAOATjskBz1AVWDf8ukHzbvAOvKnkyGmHUhADwMebd/HhTuiA2bXOriU0Cm8f4mOnu06PXgMA5zMMd0n+GMByxhdm9OOG39Wmlw2NYB3Sc7ddHr0GAO4XyF9KYB9ILPaFsBfaFpqZIdhHAF0evY4BfHwc4EViBPul2HDDr3abeEa3g35G4+3PJ693XR29TgD8+fzAiwBeBVyh6YYfwzZx9Q56/GAkvGx320xgKdiaXQGASNbB3e4N26Cq7G6CRkC4APIE8JLYuhScAXx+YCkAFUALjeDslhTZtYaGR694Dcjl35EUnAHECPCnHHzETfEp18sZXSPalw7QvBrI3m8JgZu0XSnIAoD/gBSE++BVWSOh3L6IpA2/GjR5W1i9g66YuuTst9tiAZykoM3pOAsgDvyxh50jCqU7vcx7oaxodFN99w8l+W/bno4vAEAf4LEDn3GekGb0q01vzX2Wd2sxc/fpR69KEbQ3HV8ASJbE/d5bIHPFZF+uRJM+WJva58m8FEF7RvkCwFEK9ntXGY2v3wstQ2MQ0EwMQzFiW16d/zaZjluRAgIA3Ad/4CIcQlt9QWLpXmiNs2PfQdfN2Zt3qKz+9qWADCCRAngBnX9t4OwaVc2b9aY61c3fhRSUAUil4OCtBUG9xtlRbxNTNX+xD66XgjIApyVx60zecrawmemt9j5jaH7dp63+HIJrjXIlgHg0PASWIFLYl+ZokGbOX2uWvlIC107HlQBOUmAookg+G820F0reQV9YS8XZHZqkf0LQfDquAXCcClxVMhdNzkbXVo1q6lMruSPdNLAU7Joa5RoARyk4hI40ShJteS/UVLVNg+YvFkFjo0wDIJ2OLXWOPwza5l7o2nqZN2z+CwQNpYAGQIIAXmDJr6yLDb/mO+gv1kpxWJe+CgSNjDIdgNN0vODFGfU2cTUaBcrBpJt7KRE0Msp0ALJSsFqITN6nZAcdm17quZeSQBMpYACQLImBwSOCO2DcC6UwvQ0RsE7HDABO07E2FcWr9kLn1pp97qVEwDodMwA4ScHOkadpWTOejWY1vc0QMBllvDX29eeDFsHJKCNu1nAvlMn0NiLAZJQBgOQdvv5QEzhJwWwmJruFTGejl6ymtyECaikAAEg33D9f1EVwmo7ngm4prN6ngelthIBaCjAAc9VDmy96BH+SJXHnzHjx5RamtxkCOqMcA9CGvd4y/Ppk6gOQgsCWtDntDjqY3llT09uIAO6D+k9hJAAG/X6vbx9YiiA1yho3ttKDXZXbxNj0qleY3sYI6qTgBGDQ743czwZSsByLqM77tGF6GxKA8Z0OQIxg7LNLQeigmany3Zte9vS3+53nbKqlIAMAEPR62o5RCmKjLPKv543Uwl4o1sV5O6aXLX24+r7j7vbVRjkHAKI3sD9YpQC0Zj1TRETYJn4RxYXZoullSH+3DxwXxtYao1wEAH3Auwx9cDLKc2GBfzpCfgRGovL+plrdzb2l+W/3oesEadlVGeUigBiBGkAfsE4Fnilxoq5J4tSAVRAt8GFHHgA4we2bH+9tOt656yqM8iUALAV9Y886HcNrBq79jsAoznmOl99AEmaGs9neJX0fV392h710SSQBiKXAYZCCZEnEP05xF/iuY+NwXC/AP0nvxsUP5R43f7DfFUSnZDouATAY9ics03F6uCTc7oFCGnsQoLD0nENH6SfN7xPXHKJRJgIYDEcjbjDQ2KbjP8mcE57ilpmn6Reb/+LvL4wyUQNGcXCDoc1qlI/nLe8RcfpBsfkvvycvBYRVYHQMbtQX2Y3yvRDAgg8y7ODmr/y2ghRczAHDUSa4YV9lnY7vgwA3/7as+QvfmjPKBQC59JM+GBis0/Hp6PXNIq7+jePtKqo//90no5z3AsX0MQFuMHJYjfJtpeA899KuOZkd5awbJKSfSgFiN8q3Q3Cae1lGjtOO8vl+wEX156Rgzjod32r+O5pedrcZ7j7sM4CK9FMpMPcPKAVp87t0zZ99HPwTBFYMYGJqfE3+uA8GHMt0fBMpyJtelsfh34DgeymASDN1haNA0Jc8pum4aykomF6WR0L6m83mCCASDHMtjeoRDAdLdqPclRTUzb2V6QebTRZAFMmm+SYO6xEMhhbzdNyJFJBNL83jIP/A3xQBRNGrZcxopKAvMBvlLqTgZHqbNP9mQwAAUmDpE5o+aGKU20VQaXqrH3msfhKASDTMFaLpg8Ga3Si3R6B5829z6V8CiKK/TXMh1hK4q1FupflLAUTRm2WoVFJwJ6NMaXqJ6Yf59MkAoki3NJlKCu5glBlMb/GRheqvABAhw3ynkwL9tkaZzfQWHnqZfimAKFJN81WoJ3Bbo8xueo+Pu2z+OgBRtAQpoJqOxVsZZdz8zKY3eeRl89cDiKWAajpOjDJ1ETQ0ys1NL7H5aQBEkmkuqaZjbJTZlkRWKWja/Luy5qcCEEVz0/iHQgpGfd7r0ihfaXrL868FEEUri84ov1oBkxSwTMeN7nglj6xOnwYApVHmNH3lbBmlgC6fdO5tufnpAdAZZW5tGJrmtm+U25x7mwKgMcoAQDeMlbFp2yi3YnqvBpAY5SopwAB03dDf7eCT/oZRnRS0ZXpbAFBnlBMAgEBbOWz3jsuNcnumtw0AUfSfKqN8BAB9sNbZpYBQBB03fwMAlUb5BCDuA9O/2ii3anrbAlBhlDMAEikIG2wjZc/ztGp62wNQapRzAKAPtPUVUnCee9mbv2ruvQwvsJl/zQ7ZKOcBYAQrHabjJlLQgektDX8za/CLlkhGuQgg7gPLb2SU2ze9ZfW/sWfDRr9q69IoXwJoLAUdmF7y1fedBVK4Zr9s7cIokwDojaZjWPpaN72k9AP33XaR2hBAFM3yRpkIIJYCg8kof3yFTiPTy9j8gWdo/udGbA6gYJRLACRSwGCUP76C4HPHeM+Mufn9jf3mHrzFNRUQxUb5JAWlAJLpmNooAwD/64NpR7lJ8y/tMHjpCd51ALJGuQIAkxTgCvj6oN5RblD90PyavgmMfv/X7ysrAMeraczxdFwFgEUKEgCUO8qscy+OYGO9u4E97PG/f/9qAcDRKHNaFQB6o5wAoL1nxl79sPJLniv2hr9+/xrZ/lUieAwwyms0qqyAoxTUT8dHAHHU3TtmTj9w1o6tOLj6f3Fz/6sdAIlRrqkAndIo5wBU3Dtu1vy67R3ciQ3VLyD38Plx3TKYjYVZm79OZZRzAEq3kRo1v2cbntP33LH96xdvhR8HZ371KpAJ3aQgUD8d5wAkfUBC0GDps7VX+z9P/+e7sj188/Z7T+mJbQIAo0xVBDVG+RIA6Z5Zg7l3ba8GvV7vL9+VHCfYbdb9vvi7VQDYKNMhWOluqVG+BFCQgoZzr+Ha+NPRPagAcRP61qDHgxC2DCCK3mn7wCwzyiQAeSloMvcuHUfCHwbs9X74LvIcPl4GeTdoTQRPca0UkACcpaCh6RU9ezAcHgFITg8vg7xxOJhtVwCERJICo4gFT8cOaUksBfCZGgTW9F0dSWNPH3JxB2AAY5uDIVD1P1wJyU3vB1TFPxdSYLyiy6+Rp+NSAOlOGmP1e5aMphPJMwbDGMDTjwAq4Ncv0Tl4M1GejrsAEEXrwgU3VCIWklGuAABSEHqM1T9DY0WWJU9PAPzVc75gEBpZoa+JEvxNRwCwUc6lOsNf1C7kgWCUKwD8+fgM2ap/iZCqInmSAuj19P3XlyO5XmAhKAy5OwDYKGf3CdT4ayJRCvLTcQ0A+grwXQNafG3ZhjyOAfR7f8PSs7fHqudIaDKV5RjAqCMAsVEuAMCmoU4KWgIAS98USQvLfH427SloAIw97uHj4KriWJkhOUkfmkPlOwOQqfkTAJJpyBvlVgDEzY9mpvnv8/PzQHtB3npg41/g9x43vhRXP77+Y2UadQjgVPMZAPJXOSwAAATOSURBVGVScJyOWwAAzb9CkqxbOP3n4bOpSPEWs28iScGpp+lD/WMF6BIAPnptFAEQTEPGKF8PwPcMSVKkpYnT5551QxnLbhAGtoSOVz5Jf6KKyRvqEkAUvQGCPACSacDT8QYb5WsBxM0/mYyncf7P/5ovaAyrQOCo58aP05dV6fh2ugWAp+MigChaXvYBlgLog6sAQPO/iLIEC5/2b5z+UpImE3nirJGUTR+qfzo4vZmuAUTI/Ofyi5emITHKVwCA5tcQWuCLreICMHUZ4fSBh5SvfkXhM2+lcwCghoSvkaQAjPJn6DcE4HumhBTk/P4lSzPj2TDiqpcmaCxPyM1/OwDkmBGkYGk7Qdk9s0oA0PyqqI6lKUz647Fq4+afTpCs2aYyzuSfbf407gYgilZEKSi7Z1YBAJp/DoOP8xv9jQHIygI3vwRrwb/P/9qwDmSqf1h8F3cEQJCCUqNcAQA3vzCf4eqfTGwMACp/OoZRSH8eDnqLF+k4+UxV4fI93BVANKY1yuUAwPSKiuMvEVx8WU4ATCZIMcxnDnugVQoAmh+R3sJ9AVAb5TIAUP2yaLucoYt2CkCCCpDWUP1DsEBDTUvnXnVMfgP3BnB5/6BkR5kEAKr/VdDdt6cfKQBJ/y2NJ+MXSJ/nBv3BP+aLlDb/qOTl7w+AyiiTAPgw94pzx+r9OAGQRVGajFXr+Zkf9vt/m+8Srn9y86fxAABojDIBACx9SLId/q+fTwDAwADiwQ/mAP2ZH/RFIxmFYOkjNn8aDwGg3ihfAIDmV0TDUXtPT08/n36Yhvj+GyULHgAY9IcaHoUmuPnlyld+EABlRvn8wcQcAHzHS3hzDLzd8/QTA9ARrv4UwBtufoQnoKPpLY+HAUCUgsyOchYAbn7FtoUevtV7BKAcR17QAGOdNH9x7iXE4wCoNMpZALHptZz5IN7uSQAYOpqc5731NG3+4txLiEcCAEb5Yl/laJQ/jgCSudfRuePNfsj/5w/bQJmRX0qqP2N6y+OxAEQrwpHTdEc5BhCbXmmi2BzHDeLtLqiAHz3DyRl+quZP48EAvBGPnMY7yhhAbHrB3U9tkUsKoPf046fqGCjr+eiaP40HA3DZA0cp8L92m42toFjqprbAHbe7OAff8MulT9X8aXwLADECBx9vHieZAoBRDOBn33LwNl/+jtel6S2PbwIAT8fL870tADDEEtDXnJVYuOE3Vfn61znHdwGAd5nHp0ynNo+tLm7+QvWXmN7y+EYAFtLkDEAY9JFtySh/w08uM73l8Y0AvGYBDAXTniE5r/3lprc8vieAiWPYy+Ld/irTWx4PBoA0BxAAjGHyk4pLH2Pzp/E9AUykQvPXmd7yeDAAFUftsgDymx30cy8hHgxAuqNcC6Cw9NHOvYR4NADJjjIDAKa5lxCPB4B0c6gcAKXpLY9HBEA+ek0CcE3zp/GQAIhHry8BXNf8aTwoAMJ6UARwbfOn8bAALrZOCwDYTG95PDCAghTkALCa3vJ4ZADxD/MiAWA3veXx2ACypyhOAJqY3vJ4dADno9dHAI1Mb3k8PIDT0esEQEPTWx7fAEB6igIDaGx6y+NbAIinYwAgNza95fFNAOCt09fJ1XMvIb4LAJiO39tt/jS+D4CO4r8ewP8D5dKDYkgEIRwAAAAASUVORK5CYII=", Gi = "data:image/png;base64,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", Ki = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAQAAAAC0CAMAAABMgAKDAAAACXBIWXMAAAAAAAAAAQCEeRdzAAADAFBMVEUAAAAAAAABAQEHBwcQEBAWFhUgIB8hJR8iIigiJB0jIx8kJiEnKS0sLCwxHF8zTFE0My88PT1GOHRGSEhHKoJHR0FHYGZKSkpMeGJOTk1UUk5XV1dYWFhbW1tbaGZfXlliUoZjY2NlZWVnZ2lra2trhU1sbGxwb3B3mlV5eXl+fn2AgICHr1+H0wWMi4yPj4+Tk5Oc3VehoaGjvIunp6aoqKixsbG7u7u/v7/AwMDHx8fHx8fHx8fS1dDo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6egA/wC7rb7nAAABAHRSTlP///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8AU/cHJQAAEABJREFUeJztnQlzo8iytjtsg0dC2GCGS7MNZrFpRLfE6JPQEiH//3/lL7OqgCoWWbIleSLuzTjjOO1erPcht0qq4Mf7/3L78d0f4Lvt/wB8z48Nre/5uV37FgBuEsaR/h0/uWvfAMBKohAs8a//o3vs+gDCJKQWJc7Vf3jXrg3Ar+SjxbFx5R/ftesCcKj3N5aEV/35PXZNAGYchx1LvCt+gh67IoAw6conqcC+3mfo2tUAeP3ySSr4zpJ4JQBWO/hbcRBc52P02FUA6FFP8LcQfFdJvAaAYNj7+VTwPSXx8gCcY+QTJ/iWknhpAEZf6RtE8A3d8YUBDJS+4Ti4ekm8KIC6741iZtHBYhBid2xe8hN17YIA7BiVJ0kc+p5jW2C27fqgEb91IA6umwouBkCPkzgJPUObSHe3tzc/0G5ubm/vpLGm20F0AELiXupD9dilAIRp5OrKXSUclFd2g7+6kzU7GMyPUXK9gdFlAPipp0konhPeMUm1wqEG8Xrd8SUA2Ikl3xwUf4eGDDQvHkBwrZJ4AQCRIR1Sf8fb7Z3qDCC40sDo7ABCG+R/rJyZBP9p/kAuuEpJPDMAL1QG5PdCkNDuJGOoPbhCSTwrADO1b1vy7+hXSZbH47EsSaJ2ZndqMNQgXTwVnBNAmGo/Wtcb/pNV3fYgpCO8zL5r6dAYCPLRZHe4JF62Oz4fAC+J1R+CepAv604IjV9zfaE1jANLk0QEsiQ7g43RZUviuQDYSRSpN5x4lK/Y/YU+jn1dZgjkygZ94LIDo/MAwJFPrN/c8WnuVraHl8JREuiceLSxf2ChdLnu+CwAcOQT260Ur4WHJwGJM+YJjGXt0ErxYgOjMwBgIx9ZBKB/OAmIA7WRjzXCOkTMv1A5+DIANvJJzFP1w1UNJ0w7NfXAn3StCxWDrwKoRj6RLPR36lGDsNitxSuKMhnbQ3/Lt63/JoBm5OOI7c2hhMYT0GUFtYN6sLHe+7eigE5TzqS4ZV8BYDc1LtH5wn6nHTkJjTymHU2d9MVAFDqW9Z8EoPNFLtaEzsY4ehSsUf0qtR7HcW3rvwlAnPfGqgBguK1rX19dUTlz2wD8Sv5/DYDbSvI8AFk+BcBkGEAUOJb1nwTQvdUZa3xfKx2s6IJpvH4hBLD0CeZdZEnwGQA9LV6sC33t0UnQr6RrxPjf82xRv2WHl+iFTgfg97U4kSM29seWQVPVmHY0rgz6bfmWpWpOeP4p2akAOrt8Kptwbf34SBeIPE49mMP+7br0CQ6gyoruh+deEpwGYPhWZ2zUPT3p680jCESBIF/TK/luVz4CGI1k1QiC86aCkwAcvNU5kYW29uNWIAp0QX7lAD3ezwDc349Gmh2edVvVCQCUg/pjW2biaWsz1j9YDkcur17XNZNS6fH+BsD9vXyvu+EZS+IJAO6kg5qgr5/UbS02tnBFh1NhFBiNdmrBQPCLAAABpoKzDcxPAUCGPAc06eMJ39eqE90Je/98FPmWzmtHw8LRKX0iAGUkIwRIBVboa98AQLq7U9s9IG/6WG2ZZnhsHlxrj8LAMfSWel33oqHgrwyS4L2ujQiC0dlK4kkACALtwJ4nsbGFGgf/6SbZFUAt8B3L7KqH6x8PBn9lD39pluOYKvECiAPvLIcOTgNweyvd3UrG4K63yObVi0mOmtb2fGJG2F/6hBB4eHBc23ZsXWFxYJ6jJJ4G4ObHLTrBeDAVxL7ekt7PQTDTjT7w/soDTNBvOxaLA1k7Q3d8KoAfFIHa2xCjD4S21iXQLxy1m7puh+ER8gHAw8NEt4CAbZtqlQq+XBJPB/DjBsefwyUxDm39GO0gHuSbtv+x99cAHh5U3UICLA7uv94dfwIAIAAnuJWtoTiIGIJh7UQ8XHzDDkLvOPkMAIkDHJFa2j1LBUbofyEVfArAD1oPJoObQCOQBQlvWDtV78J62DaO1G8/MJvoiMC2Da4kfv7G0acB3EkHS2KEZd0YkK6bhuVAg/Bx6eP0Gw+1qQAPEeg0FXypO/48AHSC20PdMfY8vmtbhskzMAyL9AX4u0cGP8q39AfeNN2g361SgemHn4uDz4fALa0HB7tj1gUGvu95rut5vh8wMuHhvretX5RP6wGYYVVxQLrjawPAZIgl8cBhEB6E0BJ/1PcOeX9lBvnr4E6Wrn6pO/4KgBvWFBxeJfbyOLDq+8j70XSb4jOIQRyMPl0Sv+QBP1hfdCsPd8e98k8I/q731/IrAIbRlMSTu+MvA/gBywPwAmVwWNi1E7zf6vF+aAYtwQPATDIsUD4xMPpMJ9gBQFeJQ91x6/KfUPos67Eb/KQXbgMwLP1eUSQZisKJJfFkABj4mPpEAMemglOCH+Q//s//tLzf4fVzAHRVkaRAv7tXThwYnQoA9EuK2gFwi/XgQHdc2Qmlj8j/KQDQbSa/DQDky5JZvr1l95Jyf9LA6MR5AHj/WJ1MOgBIMvxoYHRS8KP+n2BC8Nf6xRDQlJGkFm9oOx/jYHx8d3yiB9zKKk79OgDI5nC683eoOz4x+PHygzVJwODl8x6ga6okp/s3ZgtdGinHD4xOAyBNiP4+DyCLxLvBgdEppa9PPgS/03EAC/sgTZ3IzraSv9+/7XNVUhQcGB3THZ8IQFIOAMA4GBoYneL9lfwm/p9sV9RfNwKaqsrm8q2xPdgmlCEO5KNK4kn3BTDdyyKAGwHADSsIrYHRURMvXj+R/9QEv+s6PQBgtQnytdlbS/9uv19YmApwYPRRd3zKrTG2BpQFDyCaBQDtknh66WsFP5PfAmCj94+VZP/WBrDfgeWaxEri4e74pHuDOt3tLo0ZAGyJxnIHgFASvxr8T65X6edTAM5DIPjt8q1X/3azKxOFlETDP7iz4gQAhvv090OzFxA9AIqC2gFwe8MPjD7l/Y18x3fdDgCUj96vF29vQwDW683CgVQgj5yXfw6UxKMB6CAf7a8GwA0pCl0AbJGI3fGp3t8Oft9zewDgLEgdq9n+kP4SLNcl+deff/8Ew93xsQCYfLAHFge3dwqpiX0AWF90Oz564tcb/D5e/h4AJnj/ONi25bcBrFblKtX+/Pvvv6Y+WBKPA2C7f3NGEUhj2hP0A6DDc/lo/+8pfW7geYIDMABY+lR92ZXf6N+uKYDlslz8BgCarA0NjI4BoAeC/joOpPEBAJAfpeMBdLwf5bs9ABz0flWV8h797QgA/cvlavX//pikJPYPjI4A4AfuP08tAg8UgazwAG4+C4D3fuPl5af5YAW+R0yMACZf1me74xyAIFikmiTfj7A77pbEDwE44Ijuzz///N1GQONArqvATbUyPhWAGPy/fr28BAEZo7YA2I5DvH+splvQ2cmAvQ5ACJTLWL8HBH0Dow8AGIHver77899/fz93EFQ1n3kAFAXldACPLe83f6J6vwcAvfyTsVeSTqeLoJ0Cl0sOQabLo76B0UEAOqRh+BAEwL9/frXjoC6JZDWIRWF8MoBu6bN9vwHAFwG876yOzWJX2VZEMOQAFMEqDzR51B0YHQLgBfQqEAB/oJz+7I8D9AC6Tj4VQLf0WeQuQg8A6v3adLvfNQTWu+MArMpyOZ9ltkJSgTAwGgZg0zTcAAD77Q0gkGhJPA1AT+nzK/kCANdF79cmagTev230o9TdkP4VLx9wFMV8lprgAyNhYDQEgAR/be5vCuBPTxw8VCukUwF0S58H8oOgA8Cl3q/Yix0nH/QTrWsWCIMOUNKEsCgAQR5qJBU0A6N+AJrPy8fPgQ0ltZcOgb/qpoADcPMBgOryc5UfvD8IOgA818AtF4o+2+42WwHAZkPqHSDYs4VwpwaC/IrHYoFOMHVVVhKtYQBO7f212cFvBuDP72CgJI7VGsANbYoGAfQHf9ADwAPv17SJlq53G9DfBwAQQD7sdQD4HXSS1Xy1BB+gCFIDSqKssJLYA8AK/LZ8zAPuS43gl92PQGYAbkhRkAYB1MHfXP4w6gXgO2SrxcRf7jbrtn7USgFA17/eEgCCA6zWux3+mblul0sSBohghqlAGcmGF/YB0Pvk40fx9L9+VgT+vPSXxLoRwqIwCKAb/Gx3PQ+AUifbSSd6gde64wANALjgkOk2rRS4xl9udgsXeofVCrEggUWRxdAUKDIUeb0LwAv65fumMrqXlJc6DrqtYdUV3EJHyOZmfQBq7/+7Dn521zgIBQA+3U460dPkbY/6ByOACQY32HHLoB06xG6dTGRVdQEA+f5qMYufn54dWVEffV9tA+gJfirfJtsTlbGk/arjoL1CqkriLZsd9wKovZ/9FfT+angmAPCp96tautlvMcet14L+neAAK5LkFuD0G5oBQH41GcNjWQCA/PGySJ+fwMx7/dFzdVkEYAx5v0N3IeDtR1k2aSr43RcHtCQ2s/MWALvpe9mf//uJP2DP63dN3EGveiva+ECda9cAAcCSAFiwor/astmoifUZSigAwL+ymhL5fz8/PjoeFBcBgO4PBj80ULUp8vgniP9NrNMa0lQg9wKwrZb8vyH4E+7xYk0KCND7Qb5R7FjjR5xgdygCiAPgV4gEUhL2a1+S5PGYAsAFREHkPz08/c+jZ+M2Xh6AO+T9Bt2c2xC4l9SXisCv/taQ9EUiAJCva480+KvL/xwnUVs/Aggc3GGm6nzfu6UIBhwAASzh/6EXLEpU/7bP5Ft8dImCADwAsF/Qy//wFHsOWVZzAOx++Z5v197PO4GsvTACv1+sfgRjVQBgG08PGgKoL//fT1EiPl+OEQjA+3FTcVS2In6zbwh0IgCu+6ZYLBmAt7dCxQ08CEAlACCUnunlj19dnW1nrgAMlj5Xv+/Ir1LBL0TwC2ygJMocAJBP0Dxy8sNX+ny9FoCQer/mtPte9Pjtfi/8miuC6+0qHM+WBZQ5ALA28SY+nmSDCCAAlpsFkf+cBkZ1WLECMFT6PJMP/pbJys9fFMCvX93WkJVECsC2Ooie/NeE6RcAhIGNu+k0E/renpxPav226wDw7U0GSRMAgJVv5Q3Zw8EBKBerGXyK5zQiwS8A0Hv1QxVuBX/LCe4hDioCL72tYbUWMDqp8jmh+gUAID90cU+hpqflbrDrga8boQiuSviDhT55etZnuOIpVm8LtpVTpjkQAcys/PkpTiC7kGMMFMCYAujzfyh94wPyWRzoL4xATxw8UA9g3i9c/jhNwDoegN6P+oO+vrfO+Sva/DcAIC5K76+n52cEMGcAbsmzDFgK0DQAIOv/vPrsoJL6kQdA8B/wfi4OIBVQ/b9eOnEAqUDu8/4wfa30xxFfBYn363aB+W7zQdeDHQ/5BqaFVNVA/vPThACYMw+gACYEgFvOofRb1TZ2pl+lawE9/LD0HUAAqQDnmGjdOJh05EMUpq8cgMoDIur9YDkKO9j3065nReW/7cH7Uf6zroxni9mcA1ClAAyBwnWaXfz0RIvyXgGoJpB16TtWPnbHsvazIvCzq7ct/xXk9wCIfLqx2nTsrEyz9hYAABAASURBVFiU24/6flrvN7v9W2kT73/WJ8pERgDzGQC44QBA0IeLZWZyhxiqy98AaBCA93cr/0EEmAoYgZcA2sxh+RD8RL8AIKQHDIh823HMaTEvlh9FAAFQ7N52yUQn3q+C/Em4hLXufLYkAOoUMLGLcmYLJ1hq+RyAeg6tHhP8rTi4NxmAl59Zng74AQQ/yO94AHp/dfkdAgDCuCh3wvCvb+GzLPYLVSXerymTsewU5QoAzAQAE1nPy8Jvn+GR37sAAnIzxrfHBy72SBlCoDhUf55P82mvE0Dwo7U9IEbvx0MEJh1+EwCAYLHuRMCaiwBofRbF3qferyiwup9BI1wDuGURMBnH5epVb8mfcCtAHgDd1d7T+1byJUUaQgDd8U8AkKbTPMvyrIPgOc16AERxgt6PZ4equx8MQDGfL7d9KYA4AE76Vov5PgEABga/lpVr6AcFAJgBJG2VG7is5P1fmAAIAIgTPOrqqMcLFEVS0jJTpftBBPrPlyQM0+k0m05TAcFTzOSnYgQkkWMK8hsANA72fTUA+97ST1ezffxEgl8Jyy32B7OiyGezfIEA6BM9/NzTNF3Q35oAtQCEgMB+1JROEwSpzsUVZRnIsjKE4N6M4d8Ks2kGCOKm7X/Oav28ByQx9X7Mfc0d4BpAHQetCCjXu81U+ytBADiJlu3FDmfDC1eeLSsAknQ7Bl9M6cGl5gyb0h4B4logagDggQ7ffUQEojhJL8gn2e5wyNBPQIE8jKtZLyIIqjiovZ8CqNqABL0fj9Bwl78FoJjPFptWBOBqYGFOnp4QQChDkpvvdtA4lKk60WbrRU4B3N6F601us3NblXy1LZ8C0MnHDmoCoe88snMYtbSMeCJ+ku021wZSwUgl4wzP9ZMMDeNAlN+EAHg/3ejutEwAMIeI3u7qCED5+zLA0veULGf76E7NdvvteruZ6bL+/ARNVJEjgB/mal/Y9bE1Kr93+zCdBzihAADPOD/qfBzI6/2WAViv6QasHgQjldVT1/FTgiCOM1E/A/CaeP3yHSfj9QOA2XxFZt0IAOTvMlr6CIDQ3ZAx0cKWdbIWKMrNfLrYg3OUAXdejRxi7JPfTIR8hqDa2hfQVFADWOJAarOhwbjekg1YAwCwmXAdJ6AI+gC8voY20W935JtKKlx/tHxekmH3Zr/fk1UfapUBwI5MPvfrRKHNsFq46mw9W+DyQDi1CPon/fqbkZgOnl8DQASYCtR7hkAutwtAQOXjvZb1TO/GAQfAdWwn7AeQpuj9Vo/8wNHu5VS4/ARAnhfwE7Hvdaq+dyLHyxz173czjX7TUMdFIMlusdrPhBOLWAYG5AtTYTsKGwDk5GOdChT4WFK4fdszArgghazTLokEANNPtnTEHQCgP/HwuJthOUHQAgBLUKUCIOiHfF7Csidt+t7xeLpAAPuFKVffVOTClzXdzoPWmdVDZweE+wIuIGgAxHj4syqJkgphP92/7ep6BHXHH4slsQHAMrrlvooA4PIHuHWOyA9EBOTRCBUAUT/0FeV+rk2avtcqSgDwtgnkqhlWZDVe/aM9ek77sO6Q93cBvL+HUVADiKBTC6qSqIywE9SLPeTckq3KyvXcFFJBCwDZ0uuLVQC8H4dEDuonABiCgC1BGYBaP5WfZa/rhVz1vaS/Xy0X+b5QJtVScDx2i7J8tT2rJb+n9B0A8F4/5hs9AHo1mgpYSVRkySnf9jUBaL6mUBIFAFwE0F19dtAgSFycEFq2Uw2AmRMEDm5iumcA5kXr8kMcJeviqVr1qSnpewGArzHvH8smrgVy3zZF+R+enOneHWZHwiPiAgRB0xVAPzx+hUVo05aXy6iZHdUAnBoAjgTtiOkPyHk3Tj5BAL9spq8EgKifZFIC4Am8Xx77qw2yRw/AtcATer+WwTdmoUXXVY19JL9/fwA59FLpxzeicCURb4vM9m+k9V6RhUlZaNWnHym4u9NtAYCE5yQgP3SG5HPzJwqgrR9Cp1zoOgl+1vc6r8sc1gIYEvIkXq3L4tU22OH0I71/EMC7HiUkBigAQEBSASuJeD4LSuJ6RfUDAaPOAyPFxP29jX7iAdDvmF7skl+L8kkEaDLXdiMATn6lPw3LhaTCqg9q/xorkCYlCEBD73cWm/Uicw3D5AGYx50bG9gjZMN1bwC8vsYkDsZVKpD99du+XJIbMquV2SRCPMXttSKAdHz0yRct+UhAnL5CjFUA6vAnGQQAwOo+3e5xYDrXZeMJAYR4m7/YbsuZbxlm83wCkH/sCdrBXWJ+GnME0tcISmLVHePSOIOSWOJgclmaQiUYaeSAjy0AMMjzX9yOfgh+ft2JN91e5233J+mjLO58WI7CamzpyBpphQHAnTbd7NaLBL3faPQfLf/gPsHoFaOAegDU7yR0uVQwkjQoiXgzfpWp4tpZVnTHtbkMQGKAVT7x8ovTV/xHZ7tVj/4k8cuyIPfF1inteykAf73frTK2rGoeUHHCY7YObZQ0kteoAkAQBEJJvFvswQGwJeZdmMaBSV2g0W9ancvv6KOW99+/bqG33S5yIfzTV1g7+7gY4fvevwDADlYH65lXOVn1bJKTzo8f3ivspLhuJwCwiUtpKqADI0Uq9puFK3RCkCBJdzwaqQae8eYBtB2gdeMRewy2GWJXFtOpoD+O/SVueFhZrO/VFDle5YBrEdbnRymA0+R/vFs8RATUAWgn1wyMRto8U/jlALiw6TMgo3vN4jJAxwNste39esFu/eKye5lnnH4oyegB22isslsgsGjIoRUuU7s5QIyX3zCOKX2nAHh/T1KWBFg3H9YDI1mSuQUhdgg53qVkA6ORApm/dgBdAIClj3cc+KvZjrvzvd6siyyt9eONk+U+V/9q+l67KHMnd/kD5DhdOv1BKkccmLAg+mkEsH42YK2hIqyEpFG83m83u22u1nGg0w/YBlD1vVXwy3JY7lsj4PVqhj8T3J/cOvGgD2hWfbAWKJeZY7f0f+Y5MkedGfKztHEBkgpscWCEcm2IYDIz2pXRiA6MAIFp0eDkAHSD3+A3Q1Q7AaC1z5LqBS0AgKwFyKpPS6H7mEdckUX9xueeqHXkqbE44wlkaeQKAyNQYRL55PJtdgtbqlNBBcA7UPraW8CrCWiRVmtTCoAEf7iAkpg67WdIfPIJk8cemzPSlPeBLA35gRGUBGvPHIDe3K0HRpAKsBFkADwofXzwQ0f1uub3grTugSxyDoAFwS/bxXq9mHqtRyhYn36a2PEnR52MQ4DrM7E7tnBj1rYaGpabMlWaVGAwAB3vl93Vbrvt3AVs7oEti4wBWMgq3gBbb8pZ2HqEgvWFR6yecnY4zHgAWRY3AyP4aPsMu+N6alg2PQIiwJdM9pW+3XYtAuA2QNOtvfOkAiCr2Zr0veIjFKyTS99nAby/v2Y8ABoHLBXIrnWnwypxu65DeD0365KoGWZ71wHVs9kOBgDZ4p9PUxYCEpYK6Htbj1Cwv/Z42ROfLW6x5jyrRt5QEll3DFplyV3TwSmbGZUZu4cCf0Ju3XaXnRLv6BwIgNWimKV6GoSwMvVXuBZYz/zWIxTsrz5V9OSny/sEQVbbK5ZE0hXQdj6tB0ZkZrYM7wfuJY5nq3KzbTuAEADzzByNMl11oBXGYf8issXnyNhff67sJ94vkEx5AJAKPHGVON/vtzUBuHBW+9ozD5iXeKIBAdQ9MK8fvN9VIHYyqCe6Hyz3ZcbJJ49Q+KL3fxbA+zs4AQdgmnGpgPQ1KzY4JTOjVZnr7dvtGDPyYocDZljg74vVvhUA5bKYRdpopGkAQIZ08VgUeHRUeITCWR4z/7l3jLhTHsF0mgZNScQnWuE9FCKfeHJZtACM8OC9XOI5p916V3pk1CMkgMU81Udw+SkARXt89OxmzoaX3znTiwY++5aZKBcRvLYGRlMyMCIesCrnYvofkb2aikUef7FPFZkO+5oAWBZTCxom1K+bma48Prq+4/AA7LM9X/7z7xlKc07/NM9iPg6wxOPgdLnEQChE/WTHiqqO5df921KX8XyFKqvrygFWxSzAvTioH5rozH5sHiPC1DtnerL6lwC829mUJ5BnodO9hwKSVuVsJOg32B17VdJc3MZHDt3qZOtnuS4Xs0Rj8vExrGnuu16zfYLIP+drNr70rrGA3bVAAIggpSVxXKWCbI8VcRnzQ8ORatOnrJJ79tQZ8I0UGt37Cq2vKTWX/x/4N5unyLBHKJxLO7Evvm2OxQEDkE9fuR1GsG5FAMLNMyj/hudQBCZ93qw2wXdSKNqCnGnKnbHEsp9uBlBgnNYjFM7o/cS+/L7BLG/0433sqEkFI3W1KwxxJ8VINWzHdSxDt/CJu/ggPIwCAFAUy8UsUCW50u9keewKT1GBv3n2ly19/Y2Tbp6zJMAQhPW9RFlx2ntpYF1kWljQLQM5aJPxGMNAVbTZfDbVwfuZfjPJUzzG0+gH+Rd4Kf053jka5bgzMK+NpALypNdRZxcJlEBdNywQb5q2q4H8nLxsZaLi/sr68ptBntFjDA0A9yLvIj/PW2ezGQ9glidsYNSzClBJ8oM40DXTUifjxXY5NRBAkqTZmOl3smno0lMMFQD3/N5P7EzvHbZwj3BDYJZFTnM7VQSg0gSHhxd0Vfbf3ta7Ofw/RQ/SqUb0Q+lLXE94iIjrX+ils+d787Q/ayEI7NZmQ2oKffuGTs/uYD+83Rc67npS7Dx34Hf+weCv9+8T/f7lXr99xnePpyICkgq6m27xICNBgF8nk9l+t90nUAsn+ATEGLhNs8AVHyHhX+yty+9nfvv8dJbzTgCO3N10K48ZAhW+wv+cYj2zDfgGPY2Y5RF4v/AEha+8PuFjOyuAdyefNfrBpnx3zACQo2ygXBnja1bB5W2oBvDr+9EYVn225/FPUAD5Fyh9vJ0XwPt7zHZ25GybR8Z1x8ToSR5wgjF+JQQM8nqiEVn04sHpWr/rBZf0fmLnBoAlkQcwn6XiplupOtFKvtAzXfT1TPqjw45tMAKuf1nvJ3Z+AO/vJA5mlc3z2OFSgVwRkOEr92IyFeTTe0eVfj+4VOnj7RIAoCTOOAKzeRbazT2UCgF+ad7LpupetV+dAbjA6zX77CIAoCTOZzwBmgqqVSJBIEt3klQBmGh2IDxBwb/IC1b77EIAIA7msxmP4FUcGEnkCfUTJt/yxUdIhJ98Y8on7GIA3p0Zj2BekFSg3tcDozsGYKKanvgMjQOPQD2/XQ4AlMSCd4GimAZ8SaQeAMHvNMfHqfyLlz7eLgkASmKNYD6fF4si8yxuYHR3N2HB3wAA77/oJ+rYZQG8v8+KBgA+3iKlJXEENobLb/hhxOsPz/5e4Y/s0gDe/XlRAwACy3lsQypQFEXFvjcUHqERRtcpfbxdHACUxGLeAFisVrPAenzUHx8f3SgVHqMTXav08XYFAFAS8VQ7A4APOM1jz8GzhVMeQHy90sfbVQC8v0Mc1ABW5OQz/GqWNQDXRXmaAAAAm0lEQVSi5Iqlj7crAXiP8DB0BQAfcrko5nnjAcl3eD+xawGAkrjgAax4AMmVSx9v1wMAcbDsAxDGybVLH2/XBPAeLFYCAMgBYfx6/dLH21UBQBzQh1/WAOLXb/R+YlcG8P5ekBOXDECWfEvp4+3qAN7fl7gNYgkAZvn3ej+xbwDwnizWmxKfbvoNP7tj3wHgP2X/B+C7P8B32/8HXBKM8bKKxwkAAAAASUVORK5CYII=", Le = {
  agxThor: zi,
  agxOrin: Ni,
  orinNano: Ki,
  dgxSpark: Gi
};
function Ji(i) {
  return (i ?? "").toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "_");
}
const Xi = [
  ["agxThor", /thor/],
  ["dgxSpark", /dgx|spark/],
  ["agxOrin", /agx_orin|agx.*orin/],
  ["orinNano", /orin_nano|nano/]
];
function on(...i) {
  const e = Ji(i.filter(Boolean).join(" "));
  if (e === "") return null;
  for (const [t, n] of Xi)
    if (n.test(e)) return Le[t];
  return null;
}
const Pe = 32, Et = 5, qi = 4;
function rn(i) {
  const e = (s, r) => u`<img
      slot="start"
      src=${i.image}
      alt=""
      decoding="async"
      style=${`position:absolute;left:0;bottom:${s}px;width:${Pe}px;z-index:${r};`}
    />`;
  if (i.image === void 0) return A;
  const t = Math.max(1, Math.min(i.units ?? 1, qi));
  if (t === 1)
    return u`<img
      slot="start"
      src=${i.image}
      alt=""
      decoding="async"
      style=${`width:${Pe}px;height:auto;`}
    />`;
  const o = Math.round(Pe * (219 / 256)) + (t - 1) * Et;
  return u`<span
    slot="start"
    style=${`position:relative;display:block;width:${Pe}px;height:${o}px;flex:none;align-self:center;`}
  >
    ${Array.from({ length: t }, (s, r) => e(r * Et, r + 1))}
  </span>`;
}
const Yi = Le.dgxSpark;
function sn(i) {
  return u`<ha-combo-box-item>
    ${rn(i)}
    <span slot="headline">${i.primary}</span>
    ${i.secondary ? u`<span slot="supporting-text">${i.secondary}</span>` : A}
  </ha-combo-box-item>`;
}
function an(i) {
  return (e) => {
    const t = i.find((n) => n.id === e);
    return t === void 0 ? u`<span slot="headline">${e}</span>` : u`${rn(t)}
      <span slot="headline">${t.primary}</span>`;
  };
}
const cn = {
  device: "Jetson device",
  cluster: "Cluster device",
  name: "Name override",
  accent: "Accent color",
  cpu: "CPU",
  gpu: "GPU",
  memory: "Memory",
  power: "Power",
  temperature: "Temperature",
  clocks: "CPU & GPU clocks",
  fan: "Fan & Cooling",
  inference: "Inference",
  costs: "Costs",
  network: "Network",
  diagnostics: "Diagnostics",
  engines: "Engines",
  members: "Members",
  stats: "Hero style",
  variant: "Header Details",
  header: "Header Variant",
  gauges: "Hero stats shown",
  gpu_temp: "GPU temperature",
  cpu_temp: "CPU temperature",
  prefill: "Prefill tok/s",
  decode: "Decode tok/s",
  sections: "Sections shown",
  chart_temperature: "Temperature chart",
  chart_temperature_entity: "Temperature source",
  chart_temperature_hours: "Temperature range",
  chart_clocks: "CPU & GPU clocks chart",
  chart_clocks_entity: "CPU & GPU clocks source",
  chart_clocks_hours: "CPU & GPU clocks range",
  chart_power: "Power chart",
  chart_power_entity: "Power source",
  chart_power_hours: "Power range",
  chart_engines: "Engines chart",
  chart_engines_entity: "Engines source",
  chart_engines_hours: "Engines range",
  chart_fan: "Fan & Cooling chart",
  chart_fan_entity: "Fan & Cooling source",
  chart_fan_hours: "Fan & Cooling range",
  chart_inference: "Inference chart",
  chart_inference_entity: "Inference source",
  chart_inference_hours: "Inference range",
  chart_costs: "Costs chart",
  chart_costs_entity: "Costs source",
  chart_costs_hours: "Costs range",
  charts: "Section charts",
  image_plate: "Device image plate"
};
function Vi(i) {
  return i.name !== void 0 && cn[i.name] || i.name || "";
}
const Fe = {
  gauges: "Order follows the selection; unselected stats hide",
  sections: "Only listed sections render (still gated on data existing)"
}, Je = (i, e = {}) => i.map((t) => ({
  value: t,
  label: e[t] ?? cn[t] ?? t
})), Zi = {
  none: "None",
  bars: "Bars",
  circles: "Circles",
  chips: "Chips"
}, ln = ["none", "bars", "circles", "chips"].map((i) => ({ value: i, label: Zi[i] })), un = [
  { value: "left", label: "Left" },
  { value: "center", label: "Center" }
];
function Re(i, e, t) {
  if (Array.isArray(e))
    return [...new Set(e)].filter((r) => i.includes(r));
  const n = e;
  if (t === void 0)
    return i.filter((r) => n?.[r] !== !1);
  const o = t.filter(
    (r) => i.includes(r) && n?.[r] !== !1
  ), s = i.filter(
    (r) => !t.includes(r) && n?.[r] === !0
  );
  return [...o, ...s];
}
function Qe(i, e) {
  return (Array.isArray(e) ? e : []).filter(
    (t) => i.includes(t)
  );
}
function dn(i, e) {
  const t = { ...i };
  for (const n of e) delete t[n];
  return t;
}
function pn(i) {
  return i === "center" ? { header: "center" } : {};
}
function hn(i) {
  delete i.header;
}
class fn extends de {
  static {
    this.styles = [Ei];
  }
  static {
    this.properties = {
      hass: { attribute: !1 },
      _config: { state: !0 }
    };
  }
  constructor(e) {
    super(), this.defaults = e, this._config = { ...e };
  }
  set hass(e) {
    this._hass = e, this.requestUpdate();
  }
  get hass() {
    return this._hass;
  }
  /** Lovelace calls this with the (already normalized) card config. */
  setConfig(e) {
    this._config = { ...this.defaults, ...e }, this._draft = void 0, this.requestUpdate();
  }
  get config() {
    return this._config;
  }
  /**
   * Dispatch the standard `config-changed` event upward.
   *
   * The detail is `{ config }` — HA's shell reads `event.detail.config`
   * (`_handleUIConfigChanged` / `_handleCardChanged`); a bare-config detail
   * makes `Object.keys(undefined)` throw on every GUI edit.
   */
  _fireChange(e) {
    const t = { ...this._config, ...e };
    this._config = t, this.requestUpdate(), this.dispatchEvent(
      new CustomEvent(
        "config-changed",
        {
          detail: { config: t },
          bubbles: !0,
          composed: !0
        }
      )
    );
  }
  firstUpdated(e) {
    super.firstUpdated(e), customElements.whenDefined("ha-form").then(() => this.requestUpdate());
  }
  /** ha-form `value-changed` → `config-changed` {config}. The form's
   * emitted state IS the new draft — the round-trip keeps hidden fields
   * verbatim and the re-render's `.data` push becomes a value-identical
   * no-op for the form. */
  _onFormValueChanged(e) {
    const t = e.detail?.value;
    t !== void 0 && (this._draft = t, this._fireChange(this.configFromForm(t)));
  }
  render() {
    return u`
      ${this.identityRow()}
      <ha-form
        .schema=${this._schemaFor()}
        .data=${this._draft ??= this.formData()}
        .hass=${this._hass}
        .computeLabel=${Vi}
        .computeHelper=${this.computeHelper}
        @value-changed=${this._onFormValueChanged}
      ></ha-form>
    `;
  }
  /**
   * The row rendered above the form: the editors' identity picker (device /
   * cluster). Lives OUTSIDE the ha-form — the native select selector cannot
   * carry the row graphics (see image-picker.ts) — and owns its value
   * through `_fireChange` directly; the form patches never clobber it (the
   * identity key is absent from the form data).
   */
  identityRow() {
    return A;
  }
}
class Xe {
  constructor(e, t) {
    this._generation = 0, e.addController(this), this._host = e, this._getHass = t;
  }
  /** Registry entries; undefined until a fetch lands for this connection. */
  get registry() {
    return this._registry;
  }
  /** Lit hook: runs in the host's update, before its render. */
  hostUpdate() {
    const e = this._getHass();
    if (e === void 0) return;
    const t = e.connection ?? e;
    if (t === this._connection) return;
    this._connection = t;
    const n = ++this._generation;
    Hi(e).then((o) => {
      if (n === this._generation) {
        if (o === null) {
          e.callWS !== void 0 && (this._connection = void 0);
          return;
        }
        this._registry = o, this._host.requestUpdate();
      }
    });
  }
}
const Wi = { type: Ee }, eo = Je(Be, { fan: "Fan" }), to = Je(tt);
function no(i, e) {
  return Array.isArray(i.sections) || i.panels?.interconnect !== !0 || e.includes("members") ? e : ["members", ...e];
}
function io() {
  return [
    {
      // The name override is its own fullwidth row.
      type: "grid",
      name: "",
      flatten: !0,
      schema: [{ name: "name", selector: { text: {} } }]
    },
    {
      // Hero style and header layout share ONE 2-col row (stacks ≤480px) —
      // identical to the device editor.
      type: "grid",
      name: "",
      flatten: !0,
      schema: [
        {
          name: "stats",
          selector: { select: { mode: "dropdown", options: ln } }
        },
        {
          name: "header",
          selector: { select: { mode: "dropdown", options: [...un] } }
        }
      ]
    },
    {
      // ONE multi-select — selection ⇒ the canonical `gauges` array,
      // order-bearing (the selection order is the hero render order).
      // No `name` on the wrapper: the leaf reads the top-level key.
      type: "expandable",
      title: "Hero stats",
      schema: [
        {
          name: "gauges",
          selector: {
            select: { multiple: !0, mode: "dropdown", options: eo }
          }
        }
      ]
    },
    {
      // Multi-select writing the CANONICAL `sections` list (same chip UI as
      // the device editor's Sections — parity); the legacy `panels` map is
      // honored on load and dropped on write.
      type: "expandable",
      title: "Sections",
      schema: [
        {
          name: "sections",
          // `mode:"dropdown"` forces the chip combobox at ANY option count —
          // 4 keys would otherwise degrade to the checkbox list.
          selector: {
            select: { multiple: !0, mode: "dropdown", options: to }
          }
        }
      ]
    },
    { name: "image_plate", selector: { boolean: {} } },
    { name: "accent", selector: { text: {} } }
  ];
}
class oo extends fn {
  constructor() {
    super({ ...Wi }), this._registry = new Xe(this, () => this._hass), this._pickerItems = () => this._identityItems(), this._pickerRows = (e) => sn(e), this._pickerValue = (e) => an(this._identityItems())(e), this._onPick = (e) => {
      const t = e.detail;
      if (!t) return;
      const n = t.value;
      this._fireChange({
        cluster: typeof n == "string" && n !== "" ? n : ""
      });
    }, this.computeHelper = (e) => {
      if (e.name === "gauges") return Fe.gauges;
      if (e.name === "sections") return Fe.sections;
    };
  }
  // ── identity row: the image picker (see `identityRow`) ─────────────────
  /** Confirmed clusters, tower-stacked per member count. */
  _identityItems() {
    if (this._hass === void 0) return [];
    const e = (t) => Q(this._hass.devices).filter(
      (n) => n.via_device_id === t
    ).length || 1;
    return Ke(this._hass, this._registry.registry).map((t) => ({
      id: t.id,
      primary: t.name_by_user || t.name || t.id,
      secondary: `${e(t.id)} member${e(t.id) === 1 ? "" : "s"}`,
      image: Yi,
      units: e(t.id)
    })).sort((t, n) => t.primary.localeCompare(n.primary));
  }
  /** The image picker row — the tower-stacked cluster list (module doc). */
  identityRow() {
    return u`
      <ha-generic-picker
        class="field-row"
        aria-label="Cluster device"
        .label=${"Cluster device"}
        .helper=${"Cluster devices of the integration — the card binds a cluster, members resolve through it"}
        .placeholder=${"Select cluster"}
        .searchLabel=${"Search"}
        .notFoundLabel=${"No matching clusters"}
        .emptyLabel=${"No clusters found"}
        .value=${this._config.cluster}
        .getItems=${this._pickerItems}
        .rowRenderer=${this._pickerRows}
        .valueRenderer=${this._pickerValue}
        @value-changed=${this._onPick}
      ></ha-generic-picker>
    `;
  }
  _schemaFor() {
    return this._schema === void 0 && (this._schema = io()), this._schema;
  }
  /** config → form data. Visibility maps project into the multi-select
   * ARRAYS (shared `selectionFromConfig`): canonical `sections`; legacy
   * `panels` ⇒ selection; `gauges` order-bearing on the array arm. The
   * cluster id is NOT form data — the identity row owns it (see
   * `identityRow`); form edits never clobber it. */
  formData() {
    const e = this._config;
    return {
      name: e.name,
      header: X(e),
      stats: Ie(e),
      gauges: Re(
        Be,
        e.gauges,
        pt
      ),
      // legacy `panels` maps: an explicit `interconnect: true` re-flags
      // `members` (the merged panel) — the canonical list never carries
      // the pre-merge key
      sections: no(e, Re(
        tt,
        e.sections ?? e.panels
      )),
      image_plate: e.image_plate === !0,
      accent: e.accent
    };
  }
  /** ha-form `value-changed` → the config patch for `_fireChange`.
   * Canonical writes only — mirroring the device editor: `gauges`
   * order-bearing array, `sections` list (legacy `panels` dropped),
   * `stats` canonical density, `header` emitted center-only. The cluster
   * id is not form data — the identity row owns it; the patch omits it so
   * the `_fireChange` merge preserves the picker's value. */
  configFromForm(e) {
    const t = this._config.variant, n = this._config.compact, o = dn(
      this._config,
      ro
    ), s = X({ header: e.header });
    return s !== "center" && hn(o), this._config = o, {
      name: e.name,
      ...pn(s),
      stats: Ie({
        stats: e.stats,
        variant: t,
        compact: n
      }),
      gauges: Qe(Be, e.gauges),
      sections: Qe(
        tt,
        e.sections
      ),
      image_plate: e.image_plate === !0,
      accent: e.accent
    };
  }
}
const ro = ["variant", "panels", "compact"];
customElements.define(Nt, oo);
class gn extends de {
  constructor(e) {
    super(), this._menuOpen = !1, this._onConfigChanged = (t) => {
      const { config: n } = t.detail ?? {};
      n !== void 0 && this.setConfig(n);
    }, this._onDocPointerDown = (t) => {
      if (!this._menuOpen) return;
      const n = t.composedPath(), o = this.renderRoot.querySelector(".menu"), s = this.renderRoot.querySelector(".menu-btn");
      o !== null && n.includes(o) || s !== null && n.includes(s) || (this._menuOpen = !1);
    }, this._config = { ...e };
  }
  static {
    this.properties = {
      _hass: { attribute: !1 },
      _config: { state: !0 },
      _menuOpen: { state: !0 }
    };
  }
  static {
    this.styles = [vi];
  }
  set hass(e) {
    this._hass = e;
  }
  get hass() {
    return this._hass;
  }
  /** Lovelace: store config (never throws on partial configs). */
  setConfig(e) {
    const t = { ...e };
    t.type === void 0 && (t.type = this.cardType), this._config = t, this.requestUpdate();
  }
  get config() {
    return this._config;
  }
  connectedCallback() {
    super.connectedCallback(), this.addEventListener("config-changed", this._onConfigChanged), document.addEventListener("pointerdown", this._onDocPointerDown);
  }
  disconnectedCallback() {
    super.disconnectedCallback(), this.removeEventListener("config-changed", this._onConfigChanged), document.removeEventListener("pointerdown", this._onDocPointerDown);
  }
  _toggleMenu() {
    this._menuOpen = !this._menuOpen;
  }
  _finite(e) {
    return e === void 0 ? null : M(e.state);
  }
  /** Collapsible persistence: the restored open-state and the write
   * through, keyed `jolt-card:<scope>:<section>` (the card's registry id). */
  _panelState(e) {
    return {
      open: gi(this.panelScope, e) ?? void 0,
      onToggle: (t) => mi(this.panelScope, e, t)
    };
  }
  /**
   * Native HA more-info dispatch: opens the entity's more-info view.
   * No-op when the entity id is undefined — never guess a target.
   */
  _moreInfo(e) {
    e !== void 0 && this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        detail: { entityId: e },
        bubbles: !0,
        composed: !0
      })
    );
  }
  /** HA-router navigation: a device's registry page (SPA-aware). */
  _devicePage(e) {
    window.history.pushState(
      null,
      "",
      `/config/devices/device/${e}`
    ), window.dispatchEvent(new CustomEvent("location-changed"));
  }
  /** Hero style — the density single-source (circles render real rings
   * through the shared `renderHero`). */
  get _heroStyle() {
    return Ie(this._config);
  }
  get _variant() {
    return ht(this._heroStyle);
  }
}
function Ht(i, e) {
  const t = Object.entries(i), n = e.hostname !== void 0 ? t.filter(([, s]) => s.hostname === e.hostname) : [];
  if (n.length === 1) return n[0][1];
  if (n.length > 1) {
    const s = n.filter(([r]) => r.startsWith(e.title));
    if (s.length === 1) return s[0][1];
  }
  const o = t.filter(([s]) => s.startsWith(e.title));
  return o.length === 1 ? o[0][1] : void 0;
}
function me(i) {
  return [i.title.replace(/^NVIDIA\s+/, ""), i.hostname].filter((e) => e !== void 0).join(" · ");
}
function Ae(i, e, t, n, o, s, r) {
  return u`<button
    type="button"
    class="row"
    title=${o}
    data-entity-id=${n.entity_id}
    aria-label=${s}
    @click=${r}
  >
    <span class="rcol">
      <span class="rlabel">${i}</span>
      ${t === null ? A : u`<span class="sub">${t}</span>`}
    </span>
    <span class="rval mono">${e}</span>
  </button>`;
}
class so extends gn {
  constructor() {
    super({ type: Ee }), this._registry = new Xe(this, () => this._hass);
  }
  get cardType() {
    return Ee;
  }
  /** Collapse keys hang off the CLUSTER device id. */
  get panelScope() {
    return this._config.cluster;
  }
  getCardSize() {
    const e = ht(this._heroStyle);
    return { compact: 2, chip: 4, detailed: 5 }[e];
  }
  /** GUI-editor discovery (lovelace custom-card convention). */
  static async getConfigElement() {
    return document.createElement(Nt);
  }
  /** Stub for "Add card": first cluster device if detectable. */
  static getStubConfig(e) {
    const t = { type: Ee };
    if (e !== void 0) {
      const [n] = Ke(e);
      n !== void 0 && (t.cluster = n.id);
    }
    return t;
  }
  _resolved() {
    return this._hass === void 0 || this._config.cluster === void 0 ? null : Qi(
      this._hass,
      this._config.cluster,
      this._registry.registry
    );
  }
  /**
   * The cluster power entity matching the displayed value: the finite
   * `power` aggregate wins, else the finite `gpuPower` fallback.
   */
  _displayedPowerEntity(e) {
    return this._finite(e.power) !== null ? e.power : this._finite(e.gpuPower) !== null ? e.gpuPower : e.power ?? e.gpuPower;
  }
  /**
   * Aggregates with data behind them — the resolver's availability
   * intersection keeps the data-gating; the config owns membership+ORDER.
   */
  _heroAvailable(e) {
    const t = e.members.flatMap(
      (n) => n.inferenceServers ?? []
    );
    return [
      e.cpu !== void 0 ? "cpu" : null,
      e.gpu !== void 0 ? "gpu" : null,
      e.memory !== void 0 ? "memory" : null,
      e.power !== void 0 || e.gpuPower !== void 0 ? "power" : null,
      e.fanPercent !== void 0 || e.fanRpm !== void 0 ? "fan" : null,
      e.gpuTemperature !== void 0 ? "gpu_temp" : null,
      e.cpuTemperature !== void 0 ? "cpu_temp" : null,
      pe(t, "prefill") !== null ? "prefill" : null,
      pe(t, "decode") !== null ? "decode" : null
    ].filter((n) => n !== null);
  }
  /** Cluster temperature bar ceiling from the aggregate's own limit attrs. */
  _tempScale(e) {
    let t = null;
    for (const n of ["max_temp_c", "crit_temp_c"]) {
      const o = M(e.attributes[n]);
      o !== null && o > 0 && (t === null || o > t) && (t = o);
    }
    return { scale: t ?? be, declared: t !== null };
  }
  /** Aggregate carries a usable reading: finite state or finite min/max
   * attrs — the data gate for the temperature/fan panels. */
  _hasNumericData(e) {
    return e === void 0 ? !1 : this._finite(e) !== null || B(e.attributes, "min") !== null || B(e.attributes, "max") !== null;
  }
  /** Member min–max range from the aggregate attrs (`fmtTemp` /
   * `fmtPercent` / RPM helper applied to the max endpoint). */
  _range(e, t) {
    if (e === void 0) return null;
    const n = B(e.attributes, "min"), o = B(e.attributes, "max");
    return n === null || o === null ? null : `${Math.round(n)}–${t(o)}`;
  }
  /** RPM display helper — integer RPM or em dash. */
  _fmtRpm(e) {
    return e === null ? "—" : `${Math.round(e)} RPM`;
  }
  /** True when any member's per-member CPU temperature entry came from the
   * SoC fallback zone (`source: "soc"`) — label the aggregate honestly. */
  _cpuTemperatureSoc(e) {
    const t = e?.attributes.per_member;
    if (t === null || typeof t != "object" || Array.isArray(t))
      return !1;
    for (const n of Object.values(t))
      if (n !== null && typeof n == "object" && n.source === "soc")
        return !0;
    return !1;
  }
  /**
   * The cluster power denominator — the SUM of the members'
   * `max_power_w` envelope attrs (each board's mode budget / TDP).
   * Members without the attr contribute nothing; NO member carrying it
   * ⇒ the legacy 240 W scale. The member walk reuses the cluster
   * resolution's own per-member `resolveDevice` pass (`member.power`) —
   * never a second resolution.
   */
  _powerEnvelope(e) {
    let t = 0;
    for (const n of e.members) {
      const o = n.power === void 0 ? null : B(n.power.attributes, "max_power_w");
      o !== null && o > 0 && (t += o);
    }
    return t > 0 ? t : zn;
  }
  /**
   * The members the cluster counts as offline: `online === false` (their
   * own agent_connected) OR named in the members_online `offline` attr —
   * the integration's truth carrier, which also catches members
   * whose agent state is merely `unavailable`.
   */
  _offlineMembers(e) {
    const t = e.membersOnline?.attributes.offline, n = new Set(
      Array.isArray(t) ? t.filter((o) => typeof o == "string") : []
    );
    return e.members.filter(
      (o) => o.online === !1 || n.has(o.title)
    );
  }
  /**
   * Kebab menu: Device Page ┊ Clear Cache ┊ power trio. Clear Cache fans
   * the drop-cache press out over every member that serves the button
   * (the device card's per-host action, cluster-wide); hidden until at
   * least one member exposes it. Shared `kebabMenu` body — every entry
   * iconified, device-card parity.
   */
  _menu(e) {
    if (!this._menuOpen) return A;
    const t = (o) => {
      o !== void 0 && this._hass?.callService("button", "press", { entity_id: o });
    }, n = e.members.filter(
      (o) => o.dropCache !== void 0
    );
    return Zt(
      [
        [
          {
            icon: S.devices,
            label: "Device Page",
            action: () => this._devicePage(e.clusterDeviceId)
          }
        ],
        n.length > 0 ? [
          {
            icon: S.cache,
            label: "Clear Cache",
            action: () => {
              for (const o of n)
                t(o.dropCache?.entity_id);
            }
          }
        ] : [],
        [
          e.shutdown !== void 0 ? {
            icon: S.power,
            label: "Shutdown",
            action: () => t(e.shutdown?.entity_id)
          } : null,
          e.suspend !== void 0 ? {
            icon: S.powerSleep,
            label: "Suspend",
            action: () => t(e.suspend?.entity_id)
          } : null,
          e.restart !== void 0 ? {
            icon: S.restart,
            label: "Restart",
            action: () => t(e.restart?.entity_id)
          } : null
        ].filter((o) => o !== null)
      ],
      () => {
        this._menuOpen = !1;
      }
    );
  }
  /** Status dot + members-available text: `N/TOTAL active` — the
   * members_online sensor is the availability truth; member counts pad. */
  _status(e) {
    const t = e.degraded?.state === "on", n = e.membersOnline === void 0 ? "idle" : t ? "alert" : "live", o = e.membersOnline?.state, s = /^\d+\/\d+$/.test(o ?? "") ? `${o} active` : e.members.length > 0 ? `${e.members.filter((c) => c.online === !0).length}/${e.members.length} active` : "—", r = e.membersOnline;
    return u`<div class="status">
      <span class="sr-only" role="status">${s}</span>
      ${r !== void 0 ? u`<button
            type="button"
            class="status-activate"
            data-entity-id=${r.entity_id}
            aria-label=${`Members online: ${s} — open details`}
            @click=${() => this._moreInfo(r.entity_id)}
          >
            <span class="dot ${n}" aria-hidden="true"></span>${s}
          </button>` : u`<span class="dot ${n}" aria-hidden="true"></span>${s}`}
    </div>`;
  }
  /** Degraded banner: any member offline → click-through to it. */
  _banner(e) {
    if (e.degraded?.state !== "on") return A;
    const t = this._offlineMembers(e), n = t.map((r) => U(r.title, 24)), o = n.length > 0 ? `${n.length} offline: ${n.join(", ")}` : "cluster degraded", s = t.find(
      (r) => r.moreInfoEntity !== void 0
    )?.moreInfoEntity;
    return u`<div class="banner">
      <span class="sr-only" role="status">⚠ ${o}</span>
      <button
        type="button"
        ?disabled=${s === void 0}
        data-entity-id=${s ?? A}
        title=${s === void 0 ? "" : "Open the offline member"}
        aria-label=${`Open offline member details: ⚠ ${o}`}
        @click=${() => this._moreInfo(s)}
      >
        ⚠ ${o}
      </button>
    </div>`;
  }
  /**
   * One hero gauge's value+fraction -- the CARD-specific part of the
   * hero ladder; chips/bars/circles rendering is the shared `renderHero`.
   * Memory varies by density: the GiB pair reads on rows/chips, the
   * ring carries the percent only (device-card circles contract).
   */
  _gauge(e, t, n) {
    switch (e) {
      case "cpu": {
        const o = t.cpu;
        if (o === void 0) return;
        const s = this._finite(o);
        return {
          key: e,
          label: "CPU",
          value: L(s),
          fraction: s === null ? null : s / 100,
          title: T.cpu,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "gpu": {
        const o = t.gpu;
        if (o === void 0) return;
        const s = this._finite(o);
        return {
          key: e,
          label: "GPU",
          value: L(s),
          fraction: s === null ? null : s / 100,
          title: T.gpu,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "memory": {
        const o = t.memory;
        if (o === void 0) return;
        const s = this._finite(o), r = B(o.attributes, "total_gib"), c = B(o.attributes, "percent"), a = c !== null ? c / 100 : s !== null && r !== null && r > 0 ? s / r : null;
        return {
          key: e,
          label: "RAM",
          value: n === "circles" ? L(a === null ? null : a * 100) : Jt(s, r),
          fraction: a,
          title: T.memory,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "fan": {
        const o = this._finite(t.fanPercent), s = this._finite(t.fanRpm), r = o !== null ? t.fanPercent : s !== null ? t.fanRpm : t.fanPercent ?? t.fanRpm;
        return r === void 0 ? void 0 : {
          key: e,
          label: "FAN",
          value: o !== null ? L(o) : s !== null ? this._fmtRpm(s) : "—",
          fraction: o === null ? null : o / 100,
          title: o !== null ? "Cluster fan duty median across live members" : s !== null ? "Cluster fan RPM median across live members" : "Cluster fan aggregate is unavailable",
          entityId: r.entity_id,
          onClick: () => this._moreInfo(r.entity_id)
        };
      }
      case "gpu_temp":
      case "cpu_temp": {
        const o = e === "gpu_temp" ? t.gpuTemperature : t.cpuTemperature;
        if (o === void 0) return;
        const s = this._finite(o), { scale: r, declared: c } = this._tempScale(o);
        return {
          key: e,
          label: e === "gpu_temp" ? "GPU TEMP" : "CPU TEMP",
          value: R(s),
          fraction: s === null ? null : Math.max(0, Math.min(1, s / r)),
          title: `${e === "gpu_temp" ? T.gpuTemp : T.cpuTemp} — cluster aggregate, scaled to ${c ? `${r} °C aggregate limit` : `the ${be} °C fallback (no limit reported)`}`,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "prefill":
      case "decode": {
        const o = t.members.flatMap(
          (r) => r.inferenceServers ?? []
        ), s = pe(o, e);
        return s === null ? void 0 : {
          key: e,
          label: e === "prefill" ? "PREFILL" : "DECODE",
          value: `${s.toFixed(1)} tok/s`,
          fraction: null,
          title: e === "prefill" ? T.prefill : T.decode
        };
      }
      default: {
        const o = this._finite(t.power) ?? this._finite(t.gpuPower);
        if (o === void 0) return;
        const s = this._displayedPowerEntity(t);
        return {
          key: "power",
          label: "PWR",
          value: V(o),
          fraction: o === null ? null : o / this._powerEnvelope(t),
          title: "Summed whole-board power across member devices",
          entityId: s?.entity_id,
          onClick: () => this._moreInfo(s?.entity_id)
        };
      }
    }
  }
  /** The hero ladder body for the configured gauges -- one spec build,
   * shared renderer (chips / bars / real circles). */
  _heroBody(e, t) {
    const n = Xt(
      this._config.gauges,
      Be,
      this._heroAvailable(e)
    ).map((o) => this._gauge(o, e, t)).filter((o) => o !== void 0);
    return Vt(n, t);
  }
  /** One member's GPU-clock row → `select.select_option` on THAT member's
   * entity; the same fire-and-forget path as the device card. */
  _onMemberClockChange(e, t) {
    if (e.gpuClock === void 0) return;
    const n = t.target.value;
    this._hass?.callService("select", "select_option", {
      entity_id: e.gpuClock.entity_id,
      option: n
    });
  }
  /** Collapsible panels: the merged Members roster (per-member link
   * detail as the row sub-line — the former Members + Interconnect pair),
   * aggregate power, per-member clock limits. Visibility is the shared
   * `sectionVisible` — canonical `sections` list, legacy `panels` map.
   * The merged panel answers to BOTH keys on either shape (the
   * interconnect key lives on for pre-merge configs). */
  _panels(e) {
    const t = (C) => oe(C, this._config), n = Array.isArray(this._config.sections) ? t("members") || t("interconnect") : t("members") || this._config.panels?.interconnect === !0, o = [];
    if (e.members.length > 0 && n) {
      const C = new Set(
        this._offlineMembers(e).map((h) => h.deviceId)
      ), k = e.interconnect ? e.interconnect.attributes ?? {} : {}, m = e.members.map((h) => {
        const v = C.has(h.deviceId), g = Ht(k, h), E = g?.state === "up", x = Array.isArray(g?.links) ? g.links : [], _ = x[0] ?? {}, I = typeof _.ib_device == "string" ? _.ib_device : void 0, G = typeof _.fw_ver == "string" ? _.fw_ver : void 0, N = typeof g?.speed_mbps == "number" ? g.speed_mbps : void 0, K = I !== void 0 || G !== void 0 ? [I, G !== void 0 ? `fw ${G}` : null].filter((Se) => Se !== null).join(" · ") : x.length > 0 ? "link details pending agent upgrade" : "no link data", Z = v ? "alert" : h.online === !0 || E ? "live" : "idle", J = me(h), W = N !== void 0 ? `${Math.round(N / 1e3)} Gb` : E ? "link?" : "—", fe = u`<span class="rcol">
            <span class="rlabel">${J}</span>
            <span class="sub">${K}</span>
          </span>
          <span class="rval mono">${W}</span>`, ee = g !== void 0 ? "Fabric link state from the agent's read-only sysfs probe; opens this member's details" : "Cluster member status; opens this member's details";
        return h.moreInfoEntity !== void 0 ? u`<button
              type="button"
              class="row"
              title=${ee}
              data-member=${h.deviceId}
              data-entity-id=${h.moreInfoEntity}
              @click=${() => this._moreInfo(h.moreInfoEntity)}
            >
              <span class=${`dot ${Z}`} aria-hidden="true"></span>${fe}
            </button>` : u`<div class="row" title=${ee} data-member=${h.deviceId}>
              <span class=${`dot ${Z}`} aria-hidden="true"></span>${fe}
            </div>`;
      });
      o.push(
        $(
          "members",
          S.devices,
          "Members",
          `${e.members.length} devices`,
          u`${m}`,
          void 0,
          this._panelState("members").open,
          this._panelState("members").onToggle
        )
      );
    }
    const s = this._finite(e.gpuPower), r = this._finite(e.cpuPower), c = this._finite(e.power) ?? s, a = this._displayedPowerEntity(e), l = [];
    if (a !== void 0 && l.push(
      H(
        "Total power",
        V(c),
        () => this._moreInfo(a.entity_id),
        void 0,
        "Summed whole-board power across member devices — opens the displayed aggregate power entity",
        a.entity_id,
        "Open total power aggregate details"
      )
    ), s !== null && e.gpuPower !== void 0) {
      const C = e.gpuPower;
      l.push(
        H(
          "GPU power",
          V(s),
          () => this._moreInfo(C.entity_id),
          void 0,
          "Aggregate GPU-rail power across member devices — opens the gpu_power aggregate",
          C.entity_id,
          "Open GPU power aggregate details"
        )
      );
    }
    if (r !== null && e.cpuPower !== void 0) {
      const C = e.cpuPower;
      l.push(
        H(
          "CPU power",
          V(r),
          () => this._moreInfo(C.entity_id),
          void 0,
          "Aggregate CPU-rail power across member devices — opens the cpu_power aggregate",
          C.entity_id,
          "Open CPU power aggregate details"
        )
      );
    }
    if (l.length > 0 && t("power")) {
      const C = V(c), k = a === void 0 ? void 0 : {
        entityId: a.entity_id,
        title: "Summed whole-board power across member devices — opens the displayed aggregate power entity",
        ariaLabel: `Open total power aggregate details: ${C}`,
        onClick: () => this._moreInfo(a.entity_id)
      };
      o.push(
        $(
          "power",
          S.power,
          "Power",
          C,
          l.length > 1 ? l : l[0],
          void 0,
          this._panelState("power").open,
          this._panelState("power").onToggle,
          k
        )
      );
    }
    const p = e.members.filter(
      (C) => C.gpuClock !== void 0
    );
    if (p.length > 0 && t("clocks")) {
      const C = new Set(
        this._offlineMembers(e).map((h) => h.deviceId)
      ), k = p.filter(
        (h) => h.gpuClock.state !== "default"
      ).length, m = p.map((h) => {
        const v = C.has(h.deviceId) ? "alert" : h.online === !0 ? "live" : "idle", g = h.gpuClock.attributes.options ?? [], E = me(h), x = h.gpuClock;
        return u`<div class="row" title=${T.gpuClock}>
          <span class="dot ${v}" aria-hidden="true"></span>
          <button
            type="button"
            class="rlabel"
            data-entity-id=${x?.entity_id ?? A}
            aria-label=${`Open details for ${E} GPU clock limit`}
            @click=${() => this._moreInfo(x?.entity_id)}
          >${E}</button>
          <select
            class="inline-select"
            aria-label=${`${E} GPU clock limit`}
            ?disabled=${h.online === !1}
            @change=${(_) => this._onMemberClockChange(h, _)}
          >
            ${g.map(
          (_) => u`<option
                  value=${_}
                  ?selected=${_ === x?.state}
                >
                  ${U(Wt(_), 24)}
                </option>`
        )}
          </select>
        </div>`;
      });
      o.push(
        $(
          "clocks",
          S.clock,
          "Clocks",
          k > 0 ? `${k} capped` : "—",
          u`${m}`,
          void 0,
          this._panelState("clocks").open,
          this._panelState("clocks").onToggle
        )
      );
    }
    const d = this._temperaturePanel(e);
    d !== A && o.push(d);
    const y = this._fanPanel(e);
    y !== A && o.push(y);
    const b = this._inference(e);
    b !== A && o.push(b);
    const w = e.membersDataRate;
    if (w !== void 0 && t("diagnostics")) {
      const C = w.attributes ?? {}, k = e.members.map((h) => {
        const g = Ht(C, h)?.gib_s;
        return H(
          me(h),
          g != null ? `${g} GiB/s` : "—",
          () => this._moreInfo(w.entity_id),
          void 0,
          "Per-member fabric throughput from the members_data_rate aggregate — opens the aggregate entity (state is the slowest link)",
          w.entity_id,
          `Open members_data_rate aggregate details for ${me(h)}`
        );
      }), m = U(w.state, 24);
      o.push(
        $(
          "diagnostics",
          S.activity,
          "Diagnostics",
          m,
          u`${k}`,
          void 0,
          this._panelState("diagnostics").open,
          this._panelState("diagnostics").onToggle,
          {
            entityId: w.entity_id,
            title: "Per-member fabric throughput aggregate; the entity state is the slowest link — opens the members_data_rate entity",
            ariaLabel: `Open members_data_rate details: ${m}`,
            onClick: () => this._moreInfo(w.entity_id)
          }
        )
      );
    }
    return o.length > 0 ? u`${o}` : A;
  }
  /** The Temperature panel — cluster GPU/CPU/max temperature medians with
   * min–max member ranges; each row opens its aggregate entity. Data-gated
   * on a finite reading; CPU rows label the SoC fallback honestly. */
  _temperaturePanel(e) {
    if (!oe("temperature", this._config)) return A;
    const t = e.gpuTemperature, n = e.cpuTemperature, o = e.maxTemperature, s = [t, n, o].filter(
      (l) => l !== void 0
    );
    if (s.length === 0 || s.every((l) => !this._hasNumericData(l)))
      return A;
    const r = [];
    if (t !== void 0) {
      const l = R(this._finite(t));
      r.push(
        Ae(
          "GPU temperature",
          l,
          this._range(t, R),
          t,
          "Cluster GPU temperature median across live members — opens the gpu_temperature aggregate",
          `Open GPU temperature aggregate details: ${l}`,
          () => this._moreInfo(t.entity_id)
        )
      );
    }
    if (n !== void 0) {
      const l = this._cpuTemperatureSoc(n), p = R(this._finite(n)), d = this._range(n, R), y = l && d !== null ? `${d} · SoC source` : l ? "SoC source" : d;
      r.push(
        Ae(
          l ? "CPU/SoC temperature" : "CPU temperature",
          p,
          y,
          n,
          l ? `${T.socTemp} — opens the cpu_temperature aggregate` : "Cluster CPU temperature median across live members — opens the cpu_temperature aggregate",
          `Open ${l ? "CPU/SoC" : "CPU"} temperature aggregate details: ${p}`,
          () => this._moreInfo(n.entity_id)
        )
      );
    }
    if (o !== void 0) {
      const l = R(this._finite(o));
      r.push(
        Ae(
          "Max temperature",
          l,
          this._range(o, R),
          o,
          "Hottest zone reading across live members — opens the max_temperature aggregate",
          `Open max temperature aggregate details: ${l}`,
          () => this._moreInfo(o.entity_id)
        )
      );
    }
    const c = o ?? t ?? n, a = R(this._finite(c));
    return $(
      "temperature",
      S.thermometer,
      "Temperature",
      a,
      u`${r}`,
      void 0,
      this._panelState("temperature").open,
      this._panelState("temperature").onToggle,
      c === void 0 ? void 0 : {
        entityId: c.entity_id,
        title: "Cluster temperature aggregate — opens the displayed aggregate entity",
        ariaLabel: `Open temperature aggregate details: ${a}`,
        onClick: () => this._moreInfo(c.entity_id)
      }
    );
  }
  /** The Fan panel — median RPM and duty percentage with min–max member
   * ranges; summary is the duty median when present, else RPM. */
  _fanPanel(e) {
    if (!oe("fan", this._config)) return A;
    const t = e.fanRpm, n = e.fanPercent, o = [t, n].filter(
      (p) => p !== void 0
    );
    if (o.length === 0 || o.every((p) => !this._hasNumericData(p)))
      return A;
    const s = [];
    if (t !== void 0) {
      const p = this._fmtRpm(this._finite(t));
      s.push(
        Ae(
          "Fan RPM",
          p,
          this._range(t, (d) => this._fmtRpm(d)),
          t,
          "Cluster fan RPM median across live members — opens the fan_rpm aggregate",
          `Open fan RPM aggregate details: ${p}`,
          () => this._moreInfo(t.entity_id)
        )
      );
    }
    if (n !== void 0) {
      const p = L(this._finite(n));
      s.push(
        Ae(
          "Fan duty",
          p,
          this._range(n, L),
          n,
          "Cluster fan duty median across live members — opens the fan_percent aggregate",
          `Open fan duty aggregate details: ${p}`,
          () => this._moreInfo(n.entity_id)
        )
      );
    }
    const r = this._finite(n), c = this._finite(t), a = n !== void 0 && r !== null ? n : t !== void 0 && c !== null ? t : n ?? t, l = a === n && n !== void 0 ? L(r) : this._fmtRpm(c);
    return $(
      "fan",
      S.fan,
      "Fan & Cooling",
      l,
      u`${s}`,
      void 0,
      this._panelState("fan").open,
      this._panelState("fan").onToggle,
      a === void 0 ? void 0 : {
        entityId: a.entity_id,
        title: "Cluster fan aggregate — opens the displayed aggregate entity",
        ariaLabel: `Open fan aggregate details: ${l}`,
        onClick: () => this._moreInfo(a.entity_id)
      }
    );
  }
  /** The Inference panel — aggregated member LLM servers. Missing on
   * every member ⇒ nothing (no empty panel). */
  _inference(e) {
    if (!oe("inference", this._config)) return A;
    const t = [];
    for (const s of e.members)
      for (const r of s.inferenceServers ?? [])
        t.push({ member: s, server: r });
    if (t.length === 0) return A;
    const n = this._panelState("inference"), o = t.map(({ member: s, server: r }) => {
      const c = Yt(r), a = [me(s), c.subText].filter(
        (p) => p !== null && p !== ""
      ), l = u`<span class="sub">
          ${a.join(" · ")}${c.priced ? u`<span class="priced" title="pricing known">
                \u00b7\u00a0priced
              </span>` : A}
        </span>`;
      return u`<button
        type="button"
        class="row inf-row"
        data-server="${r.kind}:${r.port}"
        data-member=${s.deviceId}
        data-entity-id=${r.state.entity_id}
        @click=${() => this._moreInfo(r.state.entity_id)}
      >
        <span class="rlabel">
          <span class="dot ${c.dot}" aria-hidden="true"></span>
          <span class="panel-icon">${ae(qt(r.kind))}</span>
          ${r.kind} · ${r.port}
        </span>
        <span class="rval mono">${c.live ? c.valueText : "—"}</span>
        ${l}
      </button>`;
    });
    return $(
      "inference",
      S.server,
      "Inference",
      `${t.length} server${t.length === 1 ? "" : "s"}`,
      u`${o}`,
      void 0,
      n.open,
      n.onToggle
    );
  }
  /**
   * The `.head` contents. Left = the classic row; center = the stacked
   * column (media / name / members line [/chip strip]) with the kebab
   * absolute top-right.
   */
  _head(e, t) {
    const n = this._heroStyle, s = !(this._config.image_plate === !0), r = this._config.name ?? e.title, c = e.clusterDeviceId, a = (p) => this._devicePage(p);
    if (X(this._config) === "center") {
      const p = ot(
        c,
        r,
        e.members.length > 0 ? jt(
          Le.dgxSpark,
          e.members.length,
          !0,
          s,
          !0
        ) : rt(S.devices, !1, s),
        a
      );
      return u`<div class="head center">
        <div class="hero-col" data-hero-media>${p}</div>
        ${Ue(c, r, U(r), a, !0)}
        <div data-hero-meta>${this._status(e)}</div>
        ${n === "chips" ? this._heroBody(e, "chips") : A}
        ${st(() => this._toggleMenu(), this._menuOpen)}
        ${this._menu(e)}
      </div>`;
    }
    const l = ot(
      c,
      r,
      e.members.length > 0 ? (
        // Stacked hero: one Spark render per member
        // (capped) — falls back to the line-art with no members.
        jt(Le.dgxSpark, e.members.length, !0, s)
      ) : rt(S.devices, t === "chip", s),
      a
    );
    return u`<div class="head">
        ${l}
        <div class="meta">
          ${Ue(c, r, U(r), a)}
          ${this._status(e)}
        </div>
        ${n === "chips" ? this._heroBody(e, "chips") : A}
        ${st(() => this._toggleMenu(), this._menuOpen)}
        ${this._menu(e)}
      </div>`;
  }
  render() {
    const e = this._variant;
    if (this._config.cluster === void 0 || this._config.cluster === "")
      return u`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Configure the Jetson cluster card: pick a cluster device in the
          editor.
        </div>
      </ha-card>`;
    const t = this._resolved();
    if (t === null)
      return u`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Cluster “${U(this._config.cluster)}” not found.
        </div>
      </ha-card>`;
    const o = t.degraded?.state === "on" ? "is-offline" : t.membersOnline !== void 0 ? "is-on" : "", s = this._config.accent === void 0 || this._config.accent === "" ? A : `--jolt-accent: ${this._config.accent}`;
    return u`<ha-card
      class=${`card ${e} ${o}${this._menuOpen ? " menu-open" : ""}`}
      data-variant=${e}
      data-header=${X(this._config)}
      style=${s === A ? "" : s}
    >
      ${this._head(t, e)}
      ${this._heroStyle === "bars" || this._heroStyle === "circles" ? this._heroBody(t, this._heroStyle) : A}
      ${this._banner(t)}
      ${this._panels(t)}
    </ha-card>`;
  }
}
customElements.define(Qt, so);
if (typeof window < "u") {
  const i = {
    type: Qt,
    name: "Jolt Cluster Card",
    description: "DGX Spark cluster summary for the Jetson integration",
    preview: !0
  };
  window.customCards = window.customCards ?? [], window.customCards.some((e) => e.type === i.type) || window.customCards.push(i);
}
const ao = { type: je }, co = Je(De, { fan: "Fan" }), lo = Je(Ce), uo = li.map((i) => ({
  value: String(i),
  label: i < 24 ? `${i} h` : `${i / 24} d`
})), po = ui.map((i) => ({
  value: i,
  label: i === "balanced" ? "Balanced (default)" : i === "full" ? "Full (every point)" : i.charAt(0).toUpperCase() + i.slice(1)
}));
function ho(i, e = {}) {
  const t = [
    {
      // Card-level point budget for every sparkline (see
      // `CHART_DENSITY_POINTS`); lives inside the charts expandable —
      // it only means something when a chart exists.
      name: "chart_density",
      selector: {
        select: { mode: "dropdown", options: po }
      }
    }
  ];
  for (const n of ue)
    t.push({ name: `chart_${n}`, selector: { boolean: {} } }), e[n] === !0 && t.push(
      {
        name: `chart_${n}_entity`,
        selector: {
          entity: {
            include_entities: i[n] ?? []
          }
        }
      },
      {
        name: `chart_${n}_hours`,
        selector: { select: { mode: "dropdown", options: uo } }
      }
    );
  return [
    {
      // The name override is its own fullwidth row.
      type: "grid",
      name: "",
      flatten: !0,
      schema: [{ name: "name", selector: { text: {} } }]
    },
    {
      // Hero style and header layout share ONE 2-col row (stacks ≤480px).
      // The hero style carries the density (see `resolveHero`); `variant`
      // is legacy-load-only and never written.
      type: "grid",
      name: "",
      flatten: !0,
      schema: [
        {
          name: "stats",
          selector: { select: { mode: "dropdown", options: ln } }
        },
        {
          name: "header",
          selector: { select: { mode: "dropdown", options: [...un] } }
        }
      ]
    },
    {
      // No `name`: the multi-select leaf reads the TOP-LEVEL `gauges` key —
      // a named expandable nests sub-data (data.gauges.gauges), which
      // renders as an empty selection.
      type: "expandable",
      title: "Hero stats",
      // ONE multi-select (ha-selector-select multiple renders the chip-set
      // UI and emits arrays on frontend 20250109.2) instead of a boolean
      // per stat. Selection ⇒ the canonical `gauges` array — order-bearing;
      // the selection order is the hero render order.
      schema: [
        {
          name: "gauges",
          selector: {
            select: {
              // `mode:"dropdown"` forces the combobox+chip skin at ANY
              // option count. Without it ha-selector-select auto-picks by
              // count — <=5 options render the plain checkbox list, and the
              // 4-key hero loses the autocomplete-chip UI the >5 Sections
              // list gets: multiple+dropdown => ha-sortable+ha-combo-box,
              // chips in value-array order.
              multiple: !0,
              mode: "dropdown",
              options: co
            }
          }
        }
      ]
    },
    {
      type: "expandable",
      title: "Sections",
      // Multi-select writing the CANONICAL `sections` list; the legacy
      // `panels` map is honored on load and dropped on write.
      schema: [
        {
          name: "sections",
          selector: {
            select: { multiple: !0, options: lo }
          }
        }
      ]
    },
    { type: "expandable", name: "charts", title: "Section charts", schema: t },
    { name: "image_plate", selector: { boolean: {} } },
    { name: "accent", selector: { text: {} } }
  ];
}
class fo extends fn {
  constructor() {
    super({ ...ao }), this._registry = new Xe(this, () => this._hass), this._pickerItems = () => this._identityItems(), this._pickerRows = (e) => sn(e), this._pickerValue = (e) => an(this._identityItems())(e), this._onPick = (e) => {
      const t = e.detail;
      if (!t) return;
      const n = t.value;
      this._fireChange({
        device: typeof n == "string" && n !== "" ? n : ""
      });
    }, this.computeHelper = (e) => {
      if (e.name === "gauges") return Fe.gauges;
      if (e.name === "sections") return Fe.sections;
      if (e.name?.endsWith("_entity"))
        return "Blank: the section's default sensor";
      if (e.name?.endsWith("_hours"))
        return "History window the sparkline fetches";
    };
  }
  // ── identity row: the image picker (see `identityRow`) ─────────────────
  /** Non-cluster integration devices, named, imaged, sorted. */
  _identityItems() {
    if (this._hass === void 0) return [];
    const e = new Set(
      Ke(this._hass, this._registry.registry).map((t) => t.id)
    );
    return en(this._hass, this._registry.registry).filter((t) => !e.has(t.id)).map((t) => {
      const n = t.name_by_user || t.name || t.id;
      return {
        id: t.id,
        primary: n,
        secondary: t.model ?? void 0,
        image: on(t.name, t.model) ?? void 0
      };
    }).sort((t, n) => t.primary.localeCompare(n.primary));
  }
  /** The image picker row — the native select selector cannot carry the
   * device renders, so the identity field lives outside the ha-form
   * (module doc). The value binds `config.device` directly; form edits
   * never touch it (no `device` key in the form data). */
  identityRow() {
    return u`
      <ha-generic-picker
        class="field-row"
        aria-label="Jetson device"
        .label=${"Jetson device"}
        .helper=${"Jetson devices of the integration — cluster devices are the Cluster Card's field"}
        .placeholder=${"Select device"}
        .searchLabel=${"Search"}
        .notFoundLabel=${"No matching devices"}
        .emptyLabel=${"No devices found"}
        .value=${this._config.device}
        .getItems=${this._pickerItems}
        .rowRenderer=${this._pickerRows}
        .valueRenderer=${this._pickerValue}
        @value-changed=${this._onPick}
      ></ha-generic-picker>
    `;
  }
  _chartsSignature(e, t) {
    return ue.map(
      (n) => `${e[n] === !0 ? 1 : 0}:${JSON.stringify(t[n] ?? [])}`
    ).join("|");
  }
  _schemaFor() {
    const e = this._config.device, t = this._hass, o = e === void 0 || e === "" || t === void 0 ? {} : Object.fromEntries(
      ue.map((c) => [
        c,
        Fi(
          t,
          e,
          c,
          this._registry.registry
        )
      ])
    ), s = Object.fromEntries(
      ue.map((c) => [
        c,
        it(this._config.charts?.[c]) !== null
      ])
    ), r = `${e ?? ""}#${this._chartsSignature(s, o)}`;
    return (this._schema === void 0 || this._schemaSig !== r) && (this._schema = ho(o, s), this._schemaSig = r), this._schema;
  }
  /** config → form data. The visibility maps project into
   * multi-select ARRAYS (canonical `sections` list; legacy `panels` map
   * ⇒ selection), and charts normalize through the canonical spec
   * (legacy bool/string included) — the form always edits the resolved
   * shape. */
  formData() {
    const e = this._config, t = {};
    for (const s of ue) {
      const r = it(e.charts?.[s]);
      t[`chart_${s}`] = r !== null, t[`chart_${s}_entity`] = r?.entity ?? "";
      const c = r?.hours ?? ie;
      t[`chart_${s}_hours`] = String(c);
    }
    t.chart_density = nt(e.chart_density);
    const n = Re(
      De,
      e.gauges,
      pt
    ), o = Re(
      Ce,
      e.sections ?? e.panels
    );
    return {
      name: e.name,
      header: X(e),
      // the hero style RESOLVES the legacy density (variant/compact map)
      stats: Ie(e),
      gauges: [...n],
      sections: [...o],
      charts: t,
      image_plate: e.image_plate === !0,
      accent: e.accent
    };
  }
  /** ha-form `value-changed` → the config patch for `_fireChange`.
   * Writes the CANONICAL shapes only: `sections` list (legacy `panels`
   * dropped), `gauges` as the ORDER-BEARING selection array (no
   * map, no extras — canonical out), charts as
   * `{enabled, entity?, hours}` objects —
   * disabled sections emit no key at all. */
  configFromForm(e) {
    const t = e.charts, n = {};
    for (const p of ue) {
      if (t?.[`chart_${p}`] !== !0) continue;
      const d = t?.[`chart_${p}_entity`], y = t?.[`chart_${p}_hours`], b = M(y), w = {
        enabled: !0,
        hours: b !== null && b > 0 ? b : ie
      };
      typeof d == "string" && d !== "" && (w.entity = d), n[p] = w;
    }
    const o = Qe(De, e.gauges), s = Qe(Ce, e.sections), r = e.stats, c = dn(
      this._config,
      ["panels", "variant", "compact"]
    ), a = X({
      header: e.header
    });
    a !== "center" && hn(c);
    const l = nt(
      e.charts?.chart_density
    );
    return l === Me && delete c.chart_density, this._config = c, {
      name: e.name,
      ...pn(a),
      stats: r,
      gauges: o,
      sections: s,
      charts: n,
      ...l !== Me ? { chart_density: l } : {},
      image_plate: e.image_plate === !0,
      accent: e.accent
    };
  }
}
customElements.define(Rt, fo);
const ye = /* @__PURE__ */ new Map(), go = 1e4;
function mo(i, e, t) {
  return i + (e - i) * t;
}
function Ao(i) {
  ye.delete(i);
}
function yo(i, e, t, n = Date.now()) {
  if (e === null || !Number.isFinite(e))
    return ye.delete(i), null;
  const o = ye.get(i);
  if (o === void 0 || n - o.at > go)
    return ye.set(i, { value: e, at: n }), e;
  const s = mo(o.value, e, t);
  return ye.set(i, { value: s, at: n }), s;
}
class vo extends gn {
  constructor() {
    super({ type: je }), this._registry = new Xe(this, () => this._hass), this._chartCache = /* @__PURE__ */ new Map(), this._chartInFlight = /* @__PURE__ */ new Set(), this._chartWarned = /* @__PURE__ */ new Set(), this._uid = Math.random().toString(36).slice(2, 8);
  }
  get cardType() {
    return je;
  }
  /** Collapse keys hang off the device registry id. */
  get panelScope() {
    return this._config.device;
  }
  getCardSize() {
    const e = ht(this._heroStyle);
    return { compact: 2, chip: 4, detailed: 6 }[e];
  }
  /** GUI-editor discovery (lovelace custom-card convention). */
  static async getConfigElement() {
    return document.createElement(Rt);
  }
  /** Stub for "Add card": first Jetson device if detectable — cluster
   * devices excluded (they belong to the cluster card's stub). */
  static getStubConfig(e) {
    const t = { type: je };
    if (e !== void 0) {
      const n = new Set(Ke(e).map((s) => s.id)), [o] = Ri(e).filter(
        (s) => !n.has(s.id)
      );
      o !== void 0 && (t.device = o.id);
    }
    return t;
  }
  _resolved() {
    return this._hass === void 0 || this._config.device === void 0 ? null : tn(
      this._hass,
      this._config.device,
      this._registry.registry
    );
  }
  /** Availability: offline devices keep stats but lose controls. */
  _offline(e) {
    return e.online === !1;
  }
  _call(e, t, n) {
    this._hass?.callService(e, t, n);
  }
  _onPowerModeChange(e) {
    const t = this._resolved();
    if (t?.powerMode === void 0) return;
    const n = e.target;
    this._call("select", "select_option", {
      entity_id: t.powerMode.entity_id,
      option: n.value
    });
  }
  _onGpuClockChange(e) {
    const t = this._resolved();
    if (t?.gpuClockSelect === void 0) return;
    const n = e.target;
    this._call("select", "select_option", {
      entity_id: t.gpuClockSelect.entity_id,
      option: n.value
    });
  }
  _onFanPresetChange(e) {
    const t = this._resolved();
    if (t?.fan === void 0) return;
    const n = e.target;
    this._call("fan", "set_preset_mode", {
      entity_id: t.fan.entity_id,
      preset_mode: n.value
    });
  }
  _onSwitchToggle(e, t) {
    const n = t.target.checked;
    this._call("switch", n ? "turn_on" : "turn_off", {
      entity_id: e.entity_id
    });
  }
  _press(e) {
    e !== void 0 && this._call("button", "press", { entity_id: e });
  }
  /**
   * Hero stats with data behind them — the resolver's availability
   * intersection keeps the data-gating (a listed stat without a backing
   * entity hides); the config solely owns membership and ORDER.
   */
  _heroAvailable(e) {
    return [
      e.cpu !== void 0 ? "cpu" : null,
      e.gpu !== void 0 ? "gpu" : null,
      e.memory !== void 0 ? "memory" : null,
      e.power !== void 0 ? "power" : null,
      e.fanSpeed !== void 0 || e.fan !== void 0 ? "fan" : null,
      e.gpuTemperature !== void 0 ? "gpu_temp" : null,
      e.cpuTemperature !== void 0 ? "cpu_temp" : null,
      pe(e.inferenceServers, "prefill") !== null ? "prefill" : null,
      pe(e.inferenceServers, "decode") !== null ? "decode" : null
    ].filter((t) => t !== null);
  }
  /** Temperature gauge title — states the per-device scale or the fallback. */
  _tempTitle(e, t, n = !1) {
    const o = t === null ? `the ${be} °C fallback (no thermal limit reported)` : `this device's ${t} °C thermal limit`;
    return `${n ? T.socTemp : e} — scaled to ${o}`;
  }
  /** The hero fan reading: duty + RPM from the fan_speed sensor when a
   * board still serves one, else from the native fan entity's
   * `percentage` / `rpm` attributes (DGX Spark read-only fans). Boards
   * without duty degrade to the raw RPM readout. */
  _fanHero(e) {
    const t = e.fan, n = e.fanSpeed !== void 0 ? this._finite(e.fanSpeed) : B(t?.attributes ?? {}, "rpm"), o = e.fanSpeed !== void 0 ? B(e.fanSpeed.attributes, "pwm_percent") : B(t?.attributes ?? {}, "percentage");
    return {
      rpm: n,
      // duty first (the fan's own unit), RPM the honest fallback
      label: o !== null ? L(o) : n !== null ? `${Math.round(n)} RPM` : "—",
      fraction: o === null ? null : o / 100
    };
  }
  /**
   * The power-bar denominator — the board's `max_power_w` envelope
   * attr (per-power-mode budget or module TDP; emitted by the
   * integration on the power entity) when present, finite and positive;
   * the legacy 60 W scale otherwise. Absent attr ⇒ a byte-identical
   * legacy render; the bars pin at full beyond the envelope either way.
   */
  _powerEnvelope(e) {
    const t = e.power === void 0 ? null : B(e.power.attributes, "max_power_w");
    return t !== null && t > 0 ? t : Nn;
  }
  /**
    * Row label: the entity's friendly name minus the device-name prefix
    * (derived — never a hardcoded list). Falls back to the entity id tail.
    */
  _label(e, t) {
    const n = e.attributes.friendly_name, o = t.device?.name_by_user || t.device?.name;
    if (typeof n == "string" && n !== "") {
      if (typeof o == "string" && n.startsWith(o)) {
        const s = n.slice(o.length).trim();
        if (s !== "") return s;
      }
      return n;
    }
    return e.entity_id.split(".")[1] ?? e.entity_id;
  }
  /** Kebab menu: Device Page ┊ Clear Cache ┊ power trio. Shared
   * `kebabMenu` body; existence-gated groups, joined by separators. */
  _menu(e) {
    if (!this._menuOpen) return A;
    const t = (n) => () => this._press(n);
    return Zt(
      [
        [
          {
            icon: S.devices,
            label: "Device Page",
            action: () => this._devicePage(e.deviceId)
          }
        ],
        e.dropCache !== void 0 ? [
          {
            icon: S.cache,
            label: "Clear Cache",
            action: t(e.dropCache?.entity_id)
          }
        ] : [],
        [
          e.shutdown !== void 0 ? {
            icon: S.power,
            label: "Shutdown",
            action: t(e.shutdown?.entity_id)
          } : null,
          e.suspend !== void 0 ? {
            icon: S.powerSleep,
            label: "Suspend",
            action: t(e.suspend?.entity_id)
          } : null,
          e.restart !== void 0 ? {
            icon: S.restart,
            label: "Restart",
            action: t(e.restart?.entity_id)
          } : null
        ].filter((n) => n !== null)
      ],
      () => {
        this._menuOpen = !1;
      }
    );
  }
  /** Status dot + label; the uptime rides in every variant (header rule). */
  _status(e) {
    const t = e.online === !0 ? "live" : e.online === !1 ? "alert" : "idle", n = e.online === !0 ? "online" : e.online === !1 ? "offline" : "unknown", o = Wn(this._finite(e.uptime)), s = `${n}${o !== null ? ` · uptime ${o}` : ""}`;
    return u`<div class="status">
      <span class="sr-only" role="status">${s}</span>
      ${e.agentConnected !== void 0 ? u`<button
            type="button"
            class="status-activate"
            data-entity-id=${e.agentConnected.entity_id}
            aria-label=${`Agent connection status: ${n} — open details`}
            @click=${() => this._moreInfo(e.agentConnected?.entity_id)}
          >
            <span class="dot ${t}" aria-hidden="true"></span>${n}
          </button>` : u`<span class="dot ${t}" aria-hidden="true"></span>${n}`}
      ${o !== null ? u`<span class="sep" aria-hidden="true">·</span>
            ${e.uptime !== void 0 ? u`<button
                  type="button"
                  class="status-activate mono"
                  data-entity-id=${e.uptime.entity_id}
                  aria-label=${`Uptime ${o} — open details`}
                  @click=${() => this._moreInfo(e.uptime?.entity_id)}
                >
                  uptime ${o}
                </button>` : u`<span class="mono">uptime ${o}</span>`}` : A}
    </div>`;
  }
  /**
   * The DISPLAYED CPU % — the raw entity state through the
   * entity-keyed EMA (smoothing.ts). Display-only: states/history stay
   * raw; the seed-on-first-sample rule keeps single renders exact.
   */
  _cpuPercent(e) {
    const t = `${e.deviceId}:cpu`;
    return e.cpu === void 0 ? (Ao(t), null) : yo(t, this._finite(e.cpu), Gn);
  }
  _memoryFraction(e) {
    if (e.memory === void 0) return null;
    const t = B(e.memory.attributes, "percent");
    if (t !== null) return t / 100;
    const n = this._finite(e.memory), o = B(e.memory.attributes, "total_gib");
    return n === null || o === null || o <= 0 ? null : n / o;
  }
  /**
   * One hero gauge's value+fraction — the CARD-specific part of the hero
   * ladder; chips/bars/circles rendering is the shared `renderHero`.
   * Memory varies by density: the chip keeps the raw percentage the
   * entity reports (never a GiB pair), the bar the GiB pair, the ring
   * the fraction as percent (device-card circles contract).
   */
  _gauge(e, t, n) {
    switch (e) {
      case "cpu": {
        const o = t.cpu;
        if (o === void 0) return;
        const s = this._cpuPercent(t);
        return {
          key: e,
          label: "CPU",
          value: L(s),
          fraction: s === null ? null : s / 100,
          title: T.cpu,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "gpu": {
        const o = t.gpu;
        if (o === void 0) return;
        const s = this._finite(o);
        return {
          key: e,
          label: "GPU",
          value: L(s),
          fraction: s === null ? null : s / 100,
          title: T.gpu,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "memory": {
        const o = t.memory;
        if (o === void 0) return;
        const s = this._memoryFraction(t), r = n === "bars" ? Jt(
          this._finite(o),
          B(o.attributes, "total_gib")
        ) : /* the percentage the entity reports — never a GiB pair */ L(n === "chips" ? B(o.attributes, "percent") : s === null ? null : s * 100);
        return {
          key: e,
          label: "MEMORY",
          value: r,
          fraction: s,
          title: T.memory,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "fan": {
        const o = t.fanSpeed ?? t.fan;
        if (o === void 0) return;
        const { label: s, fraction: r } = this._fanHero(t);
        return {
          key: e,
          label: "FAN",
          value: s,
          fraction: r,
          title: T.fanRpm,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "gpu_temp": {
        const o = t.gpuTemperature;
        if (o === void 0) return;
        const s = this._finite(o), r = t.temperatureScaleC ?? be;
        return {
          key: e,
          label: "GPU TEMP",
          value: R(s),
          fraction: s === null ? null : Math.max(0, Math.min(1, s / r)),
          title: this._tempTitle(T.gpuTemp, t.temperatureScaleC),
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "cpu_temp": {
        const o = t.cpuTemperature;
        if (o === void 0) return;
        const s = this._finite(o), r = t.temperatureScaleC ?? be, c = t.cpuTemperatureSource === "soc";
        return {
          key: e,
          label: c ? "CPU/SoC TEMP" : "CPU TEMP",
          value: R(s),
          fraction: s === null ? null : Math.max(0, Math.min(1, s / r)),
          title: this._tempTitle(
            T.cpuTemp,
            t.temperatureScaleC,
            c
          ),
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
      case "prefill":
      case "decode": {
        const o = pe(t.inferenceServers, e);
        return o === null ? void 0 : {
          key: e,
          label: e === "prefill" ? "PREFILL" : "DECODE",
          value: `${o.toFixed(1)} tok/s`,
          fraction: null,
          title: e === "prefill" ? T.prefill : T.decode
        };
      }
      default: {
        const o = t.power;
        if (o === void 0) return;
        const s = this._finite(o);
        return {
          key: "power",
          label: "PWR",
          value: V(s),
          fraction: s === null ? null : s / this._powerEnvelope(t),
          title: T.power,
          entityId: o.entity_id,
          onClick: () => this._moreInfo(o.entity_id)
        };
      }
    }
  }
  /** The hero ladder body for the configured gauges — one spec build,
   * shared renderer (chips / bars / real circles). Order-bearing gauges:
   * array config verbatim, legacy map/absent canonical; availability
   * data-gates in the resolver AND per gauge. */
  _heroBody(e, t) {
    const n = Xt(
      this._config.gauges,
      De,
      this._heroAvailable(e)
    ).map((o) => this._gauge(o, e, t)).filter((o) => o !== void 0);
    return Vt(n, t);
  }
  /**
   * The chart for one section, fetch-scheduled; undefined until data.
   * The config value normalizes through the canonical shape
   * (legacy bool/string included); the cache keys on `entity|hours` so a
   * range edit refetches immediately.
   */
  _chartFor(e, t) {
    if (this._hass === void 0) return;
    const n = it(this._config.charts?.[e]);
    if (n === null || !n.enabled) return;
    const o = this._config.charts?.[e], s = ti(
      e,
      n.entity ?? !0,
      t,
      (C) => Li(this._hass, C) === this._config.device,
      (C) => {
        const k = `${e}:${String(o)}`;
        this._chartWarned.has(k) || (this._chartWarned.add(k), console.warn(C));
      }
    );
    if (s.entityId === null) return;
    const r = s.entityId, c = `${r}|${n.hours}`, a = this._chartCache.get(c);
    !(a !== void 0 && Date.now() - a.at < 300 * 1e3) && !this._chartInFlight.has(c) && (this._chartInFlight.add(c), pi(this._hass, r, n.hours).then((C) => {
      this._chartInFlight.delete(c), this._chartCache.set(c, { points: C ?? [], at: Date.now() }), this.requestUpdate();
    }));
    const p = a?.points ?? [];
    if (a === void 0) return;
    const y = this._hass.states[r]?.attributes?.unit_of_measurement, b = typeof y == "string" && y.trim() !== "" ? y.trim() : void 0, w = e === "costs" ? this._currencyCode(b) : void 0;
    return Si(
      e,
      p,
      `jolt-chart-${this._uid}-${e}`,
      Ge[nt(this._config.chart_density)],
      {
        entityId: r,
        title: `Section history for ${r} — opens this entity`,
        ariaLabel: `Open ${e} chart entity details: ${r}`,
        onClick: () => this._moreInfo(r)
      },
      { unit: b, currency: w }
    );
  }
  /** Median of a numeric list (the temperature section summary). */
  _median(e) {
    if (e.length === 0) return null;
    const t = [...e].sort((o, s) => o - s), n = Math.floor(t.length / 2);
    return t.length % 2 === 1 ? t[n] ?? null : ((t[n - 1] ?? 0) + (t[n] ?? 0)) / 2;
  }
  /** CPU frequency from the governor's per-core kHz map (max core). */
  _cpuFreq(e) {
    const t = e.cpuGovernor?.attributes.frequencies;
    if (t === void 0 || typeof t != "object") return null;
    const n = Object.values(t).map(M).filter((o) => o !== null);
    return n.length === 0 ? null : Math.max(...n) / 1e3;
  }
  /** The display-currency code for the economics chips — the hub
   * config's currency first, the sensor's unit string as fallback; the
   * PLACEMENT lives in `fmtMoney`'s table (never a hardcoded $). The
   * values arrive pre-converted; the card only binds the unit. */
  _currencyCode(e) {
    const t = /\b(EUR|USD|GBP|JPY|PLN|SEK|DKK|NOK|HUF|CZK|RUB|TRY|KRW|ILS|CNY|INR|CHF|AUD|CAD|BRL)\b/.exec(
      e ?? ""
    )?.[1];
    return this._hass?.config?.currency ?? t;
  }
  /** Footer: FOUR chips, always — width-filling row, unavailable
   * values render a muted en-dash; the title carries a one-line
   * derivation. Hooks `data-inference-footer` / `data-chip` persist. */
  _inferenceFooter(e) {
    const t = (p) => this._finite(p), n = t(e.joulesPerToken), o = t(e.tokenCostLocal), s = t(e.tokenCostCloud), r = t(e.tokenSavingsTotal), c = (e.tokenCostLocal ?? e.tokenCostCloud)?.attributes?.unit_of_measurement, a = this._currencyCode(typeof c == "string" ? c : void 0), l = (p, d, y, b, w, C, k) => {
      const m = u`<span class="cicon" aria-hidden="true"
          >${ae(d)}</span
        ><span class="clabel">${y}</span
        ><span class="cval mono ${C ? "none" : ""}">${b}</span>`;
      return k === void 0 ? u`<span class="chip" data-chip=${p} title=${w}>
          ${m}
        </span>` : u`<button
        type="button"
        class="chip"
        data-chip=${p}
        data-entity-id=${k.entity_id}
        title=${w}
        @click=${() => this._moreInfo(k.entity_id)}
      >
        ${m}
      </button>`;
    };
    return u`<div class="inf-footer" data-inference-footer>
      ${l(
      "joules",
      S.bolt,
      "J/t",
      n === null ? "–" : F(n, 3),
      "Energy per token: instant device power draw ÷ token throughput",
      n === null,
      e.joulesPerToken
    )}
      ${l(
      "local",
      S.coins,
      "local",
      o === null ? "–" : z(F(o, 3), a),
      "Marginal energy cost per 1M tokens from your Energy-panel price",
      o === null,
      e.tokenCostLocal
    )}
      ${l(
      "cloud",
      S.cloud,
      "cloud",
      s === null ? "–" : z(F(s, 3), a),
      "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)",
      s === null,
      e.tokenCostCloud
    )}
      ${l(
      "saved",
      S.savings,
      "saved",
      r === null ? "–" : z(F(r, 2), a),
      "cloud − local, accrued over served tokens in token_savings_total",
      r === null,
      e.tokenSavingsTotal
    )}
    </div>`;
  }
  /** The Inference section — one row per tps server, footer under. */
  _inference(e) {
    if (e.inferenceServers.length === 0 || !oe("inference", this._config))
      return A;
    const t = this._panelState("inference"), n = e.inferenceServers.map((o) => {
      const s = Yt(o), r = s.subText === null ? A : u`<span class="sub">
              ${s.subText}${s.priced ? u`<span class="priced" title="pricing known">
                    \u00b7\u00a0priced
                  </span>` : A}
            </span>`;
      return u`<button
        type="button"
        class="row inf-row"
        data-server="${o.kind}:${o.port}"
        data-entity-id=${o.state.entity_id}
        @click=${() => this._moreInfo(o.state.entity_id)}
      >
        <span class="rlabel">
          <span class="dot ${s.dot}" aria-hidden="true"></span>
          <span class="panel-icon">${ae(qt(o.kind))}</span>
          ${o.kind} · ${o.port}
        </span>
        <span class="rval mono">${s.live ? s.valueText : "—"}</span>
        ${r}
      </button>`;
    });
    return $(
      "inference",
      S.server,
      "Inference",
      `${e.inferenceServers.length} server${e.inferenceServers.length === 1 ? "" : "s"}`,
      u`${n}${this._inferenceFooter(e)}`,
      this._chartFor("inference", e),
      t.open,
      t.onToggle
    );
  }
  /** Device-level token economics — the money rows plus the
   * per-model savings ledger. Existence-gated: any of the six entities;
   * the ledger only when `token_savings_total` carries `per_model`. */
  _costs(e) {
    if (!oe("costs", this._config)) return A;
    const t = (v) => this._finite(v), n = e.tokenSavingsTotal, o = (e.tokenCostLocal ?? e.tokenCostCloud)?.attributes?.unit_of_measurement, s = this._currencyCode(typeof o == "string" ? o : void 0), r = (v, g) => t(v) === null ? "—" : z(F(t(v), g), s), c = (v, g, E, x, _) => u`<button
      type="button"
      class="row cost-row"
      data-cost-row=${v}
      data-entity-id=${_.entity_id}
      @click=${() => this._moreInfo(_.entity_id)}
    >
      <span class="rlabel" title=${E}>${g}</span
      ><span class="rval mono">${x}</span>
    </button>`, a = [], l = (v, g, E, x, _) => {
      x !== void 0 && a.push(c(v, g, E, _(t(x)), x));
    };
    l(
      "local",
      "local",
      "Marginal energy cost per 1M tokens from your Energy-panel price",
      e.tokenCostLocal,
      (v) => v === null ? "—" : z(F(v, 3), s)
    ), l(
      "cloud",
      "cloud",
      "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)",
      e.tokenCostCloud,
      (v) => v === null ? "—" : z(F(v, 3), s)
    ), l(
      "saved rate",
      "saved rate",
      "cloud minus local per 1M tokens — the instantaneous savings rate",
      e.tokenSavingsRate,
      (v) => v === null ? "—" : z(F(v, 3), s)
    ), l(
      "saved total",
      "saved total",
      "cloud minus local accrued over served tokens; restored across restarts",
      e.tokenSavingsTotal,
      (v) => v === null ? "—" : z(F(v, 2), s)
    ), l(
      "spent",
      "spent",
      "Energy money spent while serving tokens",
      e.tokenSpendTotal,
      (v) => v === null ? "—" : z(F(v, 2), s)
    ), l(
      "energy",
      "energy",
      "Device energy integrated from the power draw, in kWh",
      e.energy,
      (v) => v === null ? "—" : `${F(v, 3)} kWh`
    );
    const p = n?.attributes?.per_model, d = p !== null && typeof p == "object" ? Object.entries(
      p
    ) : [], y = 12, b = d.map(([v, g]) => ({
      name: v,
      label: Kt(v, g.display_name),
      // Only real, finite numbers are accrued totals; null/undefined/
      // non-numbers render as an em dash (never a fake $0.00).
      saved: typeof g.saved_total == "number" && Number.isFinite(g.saved_total) ? g.saved_total : null,
      tokens: typeof g.tokens == "number" && Number.isFinite(g.tokens) ? g.tokens : null
    })).sort((v, g) => v.saved === null && g.saved === null ? v.name.localeCompare(g.name) : v.saved === null ? 1 : g.saved === null ? -1 : g.saved - v.saved || v.name.localeCompare(g.name)), w = b.length === 0 ? A : u`<div class="model-ledger" data-model-ledger>
            <div class="ledger-head"><span>model</span><span>tokens</span><span>saved</span></div>
            ${b.slice(0, y).map(
      (v) => u`<button
                type="button"
                class="ledger-row"
                data-entity-id=${n?.entity_id ?? A}
                title="Per-model savings from the token_savings_total per_model attribute — opens the token_savings_total entity"
                aria-label=${`Open token_savings_total details for ${v.label}`}
                @click=${() => this._moreInfo(n?.entity_id)}
              >
                <span>${U(v.label, 28)}</span
                ><span class="ledger-num"
                  >${v.tokens === null ? "—" : Pt(v.tokens)}</span
                ><span class="ledger-num"
                  >${v.saved === null ? "—" : z(F(v.saved, 2), s)}</span
                >
              </button>`
    )}
            ${b.length > y ? u`<div class="ledger-more">+${b.length - y} more</div>` : A}
          </div>`;
    if (![
      e.tokenCostLocal,
      e.tokenCostCloud,
      e.tokenSavingsRate,
      e.tokenSavingsTotal,
      e.tokenSpendTotal,
      e.energy
    ].some((v) => v !== void 0)) return A;
    const k = e.tokenSavingsTotal, m = k !== void 0 ? `Saved ${r(k, 2)}` : "—", h = k === void 0 ? void 0 : {
      entityId: k.entity_id,
      title: "Cloud minus local accrued over served tokens; restored across restarts — opens the token_savings_total entity",
      ariaLabel: `Open token savings total details: ${m}`,
      onClick: () => this._moreInfo(k.entity_id)
    };
    return $(
      "costs",
      S.receipt,
      "Costs",
      m,
      u`${a}${w}`,
      this._chartFor("costs", e),
      this._panelState("costs").open,
      this._panelState("costs").onToggle,
      h
    );
  }
  /**
   * Render sections in CONFIG order — the editor list / YAML array
   * leads (only listed sections render, still data-gated);
   * unknown names are skipped, duplicates collapse. WITHOUT the key the
   * canonical order stands.
   */
  _sectionOrder() {
    return Array.isArray(this._config.sections) ? [...new Set(this._config.sections)].filter(
      (e) => Ce.includes(e)
    ) : [...Ce];
  }
  /** Collapsible sections; each renders only while its entities exist.
   * Visibility: the canonical `sections` list, else the legacy `panels`
   * map (identical rendering for legacy configs). */
  _sections(e) {
    const t = (f) => oe(f, this._config), n = this._offline(e), o = /* @__PURE__ */ new Map();
    if (e.temperatures.length > 0 && t("temperature")) {
      const f = e.temperatures.map((j) => this._finite(j)).filter((j) => j !== null), P = R(this._median(f)), O = e.temperatures.map(
        (j) => H(
          // the section context makes the leading token noise
          Ai(this._label(j, e), "temperature"),
          R(this._finite(j)),
          () => this._moreInfo(j.entity_id),
          void 0,
          T.temp,
          j.entity_id
        )
      );
      o.set(
        "temperature",
        $(
          "temperature",
          S.thermometer,
          "Temperature",
          P,
          u`${O}`,
          this._chartFor("temperature", e),
          this._panelState("temperature").open,
          this._panelState("temperature").onToggle
        )
      );
    }
    const s = this._cpuFreq(e), r = e.gpuFrequency !== void 0 ? this._finite(e.gpuFrequency) : null, c = [];
    if (s !== null && e.cpuGovernor !== void 0) {
      const f = e.cpuGovernor;
      c.push(
        H(
          "CPU freq (governor)",
          `${Math.round(s)} MHz`,
          () => this._moreInfo(f.entity_id),
          void 0,
          "Fastest per-core frequency from the CPU governor sensor's frequencies attribute — opens the CPU governor entity",
          f.entity_id,
          "CPU frequency from the CPU governor sensor — opens the CPU governor entity"
        )
      );
    }
    if (r !== null && e.gpuFrequency !== void 0) {
      const f = e.gpuFrequency;
      c.push(
        H(
          "GPU freq",
          `${Math.round(r)} MHz`,
          () => this._moreInfo(f.entity_id),
          void 0,
          "GPU frequency as reported by the clock subsystem — opens the GPU frequency entity",
          f.entity_id
        )
      );
    }
    if (e.jetsonClocksSwitch !== void 0) {
      const f = e.jetsonClocksSwitch, P = f.state === "on", O = this._label(f, e);
      c.push(u`<div class="row" title=${T.jetson}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${f.entity_id}
          aria-label=${`Open details for ${O}`}
          @click=${() => this._moreInfo(f.entity_id)}
        >${O}</button>
        <input
          class="toggle"
          type="checkbox"
          role="switch"
          aria-label=${O}
          .checked=${P}
          ?disabled=${n}
          @change=${(j) => this._onSwitchToggle(f, j)}
        />
      </div>`);
    }
    if (e.gpuClockSelect !== void 0) {
      const f = e.gpuClockSelect, P = f.attributes.options ?? [];
      c.push(u`<div class="row" title=${T.gpuClock}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${f.entity_id}
          aria-label="Open GPU clock limit details"
          @click=${() => this._moreInfo(f.entity_id)}
        >GPU clock limit</button>
        <select
          class="inline-select"
          aria-label="GPU clock limit"
          ?disabled=${n}
          @change=${(O) => this._onGpuClockChange(O)}
        >
          ${P.map(
        (O) => u`<option
                value=${O}
                ?selected=${O === f.state}
              >
                ${U(Wt(O), 24)}
              </option>`
      )}
        </select>
      </div>`);
    }
    const a = s !== null || r !== null || e.jetsonClocksSwitch !== void 0 || e.gpuClockSelect !== void 0, l = s !== null ? `${Math.round(s)} MHz` : r !== null ? `${Math.round(r)} MHz` : "—", p = s !== null && e.cpuGovernor !== void 0 ? e.cpuGovernor : r !== null && e.gpuFrequency !== void 0 ? e.gpuFrequency : void 0, d = s !== null && e.cpuGovernor !== void 0;
    if (a && t("clocks")) {
      const f = p === void 0 ? void 0 : {
        entityId: p.entity_id,
        title: d ? "CPU frequency from the CPU governor sensor — opens the CPU governor entity" : "GPU frequency as reported by the clock subsystem — opens the GPU frequency entity",
        ariaLabel: d ? `Open CPU governor details: ${l}` : `Open GPU frequency details: ${l}`,
        onClick: () => this._moreInfo(p.entity_id)
      };
      o.set(
        "clocks",
        $(
          "clocks",
          S.clock,
          "CPU & GPU clocks",
          l,
          u`${c}`,
          this._chartFor("clocks", e),
          this._panelState("clocks").open,
          this._panelState("clocks").onToggle,
          f
        )
      );
    }
    const y = [];
    if (e.power !== void 0) {
      const f = e.power;
      y.push(
        H(
          "Power total",
          V(this._finite(f)),
          () => this._moreInfo(f.entity_id),
          void 0,
          T.power,
          f.entity_id
        )
      );
    }
    for (const f of e.powerRails)
      y.push(
        H(
          this._label(f, e),
          V(this._finite(f)),
          () => this._moreInfo(f.entity_id),
          void 0,
          T.rail,
          f.entity_id
        )
      );
    if (e.powerMode !== void 0) {
      const f = e.powerMode, P = f.attributes.options ?? [], O = this._label(f, e);
      y.push(u`<div class="row" title=${T.powerMode}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${f.entity_id}
          aria-label=${`Open details for ${O}`}
          @click=${() => this._moreInfo(f.entity_id)}
        >${O}</button>
        <select
          class="inline-select"
          aria-label=${O}
          ?disabled=${n}
          @change=${(j) => this._onPowerModeChange(j)}
        >
          ${P.map(
        (j) => u`<option value=${j} ?selected=${j === f.state}>
                ${U(j, 24)}
              </option>`
      )}
        </select>
      </div>`);
    }
    const b = e.power !== void 0 || e.powerRails.length > 0 || e.powerMode !== void 0, w = e.powerMode, C = w?.state ?? "—";
    if (b && t("power")) {
      const f = w === void 0 ? void 0 : {
        entityId: w.entity_id,
        title: `${T.powerMode} — opens the power mode entity`,
        ariaLabel: `Open power mode details: ${C}`,
        onClick: () => this._moreInfo(w.entity_id)
      };
      o.set(
        "power",
        $(
          "power",
          S.power,
          "Power",
          C,
          u`${y}`,
          this._chartFor("power", e),
          this._panelState("power").open,
          this._panelState("power").onToggle,
          f
        )
      );
    }
    const k = e.fans, m = e.fan, h = (() => {
      const f = B(m?.attributes ?? {}, "percentage");
      return f !== null ? f : B(e.fanSpeed?.attributes ?? {}, "pwm_percent");
    })(), v = m !== void 0 && B(m.attributes, "percentage") !== null ? m : e.fanSpeed, g = e.fanSpeed !== void 0 ? this._finite(e.fanSpeed) : B(m?.attributes ?? {}, "rpm"), E = m?.attributes.preset_modes ?? [], x = m?.attributes.preset_mode;
    if ((e.fan !== void 0 || e.fanSpeed !== void 0) && t("fan")) {
      const f = [];
      if (e.fanSpeed !== void 0) {
        if (h !== null && v !== void 0) {
          const D = v;
          f.push(
            H(
              this._label(D, e),
              `${Math.round(h)}%`,
              () => this._moreInfo(D.entity_id),
              void 0,
              T.fanPercent,
              D.entity_id
            )
          );
        }
        if (g !== null) {
          const D = e.fanSpeed;
          f.push(
            H(
              this._label(D, e),
              Number.isFinite(g) ? `${Math.round(g)} RPM` : "—",
              () => this._moreInfo(D.entity_id),
              void 0,
              T.fanRpm,
              D.entity_id
            )
          );
        }
      } else
        for (const D of k) {
          const q = B(D.attributes ?? {}, "percentage");
          q !== null && f.push(
            H(
              this._label(D, e),
              `${Math.round(q)}%`,
              () => this._moreInfo(D.entity_id),
              void 0,
              T.fanPercent,
              D.entity_id
            )
          );
          const qe = B(D.attributes ?? {}, "rpm");
          qe !== null && f.push(
            H(
              `${this._label(D, e)} speed`,
              Number.isFinite(qe) ? `${Math.round(qe)} RPM` : "—",
              () => this._moreInfo(D.entity_id),
              void 0,
              T.fanRpm,
              D.entity_id
            )
          );
        }
      if (m !== void 0 && E.length > 0) {
        const D = m;
        f.push(u`<div class="row" title=${T.fanPreset}>
          <button
            type="button"
            class="rlabel"
            data-entity-id=${D.entity_id}
            aria-label="Open fan details"
            @click=${() => this._moreInfo(D.entity_id)}
          >Preset</button>
          <select
            class="inline-select"
            aria-label="Fan preset"
            ?disabled=${n}
            @change=${(q) => this._onFanPresetChange(q)}
          >
            ${E.map(
          (q) => u`<option value=${q} ?selected=${q === x}>
                  ${U(q, 24)}
                </option>`
        )}
          </select>
        </div>`);
      }
      const P = typeof x == "string" && x ? x : null, O = P ?? (h !== null ? L(h) : "—"), j = P !== null ? m : h !== null ? v : void 0, ce = j === void 0 ? void 0 : {
        entityId: j.entity_id,
        title: P !== null ? `${T.fanPreset} — opens the fan entity` : `${T.fanPercent} — opens the fan entity reporting it`,
        ariaLabel: P !== null ? `Open fan preset details: ${O}` : `Open fan duty details: ${O}`,
        onClick: () => this._moreInfo(j.entity_id)
      };
      o.set(
        "fan",
        $(
          "fan",
          S.fan,
          "Fan & Cooling",
          O,
          u`${f}`,
          this._chartFor("fan", e),
          this._panelState("fan").open,
          this._panelState("fan").onToggle,
          ce
        )
      );
    }
    const I = this._inference(e);
    I !== A && o.set("inference", I);
    const G = this._costs(e);
    G !== A && o.set("costs", G);
    const N = [];
    if (e.hostname !== void 0) {
      const f = e.hostname;
      N.push(
        H(
          this._label(f, e),
          f.state,
          () => this._moreInfo(f.entity_id),
          void 0,
          T.hostname,
          f.entity_id
        )
      );
    }
    if (e.ip !== void 0) {
      const f = e.ip;
      N.push(
        H(
          this._label(f, e),
          f.state,
          () => this._moreInfo(f.entity_id),
          void 0,
          T.ip,
          f.entity_id
        )
      );
    }
    e.device?.via_device_id && N.push(H("ConnectX-7", "Yes", void 0, void 0, T.connect));
    const K = e.hostname, Z = K?.state ?? "—";
    if (N.length > 0 && t("network")) {
      const f = K === void 0 ? void 0 : {
        entityId: K.entity_id,
        title: `${T.hostname} — opens the hostname entity`,
        ariaLabel: `Open hostname details: ${Z}`,
        onClick: () => this._moreInfo(K.entity_id)
      };
      o.set(
        "network",
        $(
          "network",
          S.globe,
          "Network",
          Z,
          u`${N}`,
          void 0,
          this._panelState("network").open,
          this._panelState("network").onToggle,
          f
        )
      );
    }
    const J = [];
    for (const f of [e.system, e.jetpack, e.l4t])
      if (f !== void 0) {
        const P = f === e.system ? T.system : f === e.jetpack ? T.jetpack : T.l4t;
        J.push(
          H(
            this._label(f, e),
            f.state,
            () => this._moreInfo(f.entity_id),
            void 0,
            P,
            f.entity_id
          )
        );
      }
    if (e.throttleActive !== void 0) {
      const f = e.throttleActive;
      J.push(
        H(
          this._label(f, e),
          f.state,
          () => this._moreInfo(f.entity_id),
          void 0,
          T.throttle,
          f.entity_id
        )
      );
    }
    if (e.ocCounters.length > 0) {
      const f = e.ocCounters.map((P, O) => {
        const j = this._label(P, e).replace(/^oc\s+/, "").replace(/\s+events$/, ""), ce = M(P.state);
        return u`${O > 0 ? " · " : A}<button
          type="button"
          class="oc-seg"
          data-entity-id=${P.entity_id}
          @click=${() => this._moreInfo(P.entity_id)}
        >
          ${j} ${ce !== null ? Pt(ce) : P.state.trim() !== "" ? P.state : "—"}
        </button>`;
      });
      J.push(
        H(
          "oc events",
          u`${f}`,
          void 0,
          void 0,
          T.ocEvents
        )
      );
    }
    const W = e.jetpack, fe = W === void 0 ? "—" : `Jetpack ${W.state}`;
    if (J.length > 0 && t("diagnostics")) {
      const f = W === void 0 ? void 0 : {
        entityId: W.entity_id,
        title: `${T.jetpack} — opens the Jetpack entity`,
        ariaLabel: `Open Jetpack details: ${fe}`,
        onClick: () => this._moreInfo(W.entity_id)
      };
      o.set(
        "diagnostics",
        $(
          "diagnostics",
          S.activity,
          "Diagnostics",
          // the collapsed chip names the figure — Jetpack <version>
          fe,
          u`${J}`,
          void 0,
          this._panelState("diagnostics").open,
          this._panelState("diagnostics").onToggle,
          f
        )
      );
    }
    const ee = [];
    let Se = 0;
    for (const f of e.engines) {
      const P = M(f.state);
      if (P === null) continue;
      Se++;
      const O = this._label(f, e).replace(/^engine\s+/, "").replace(/\s+load$/, "").toUpperCase();
      ee.push(
        H(
          O,
          `${P.toFixed(1)} %`,
          () => this._moreInfo(f.entity_id),
          void 0,
          T.engine,
          f.entity_id
        )
      );
    }
    for (const f of e.codecUtilization) {
      const P = M(f.state);
      P !== null && ee.push(
        H(
          this._label(f, e),
          `${P.toFixed(1)} %`,
          () => this._moreInfo(f.entity_id),
          void 0,
          T.codec,
          f.entity_id
        )
      );
    }
    if (ee.length > 0 && t("engines")) {
      const f = e.codecUtilization.find(
        (ce) => ce.entity_id.endsWith("_encoder_utilization")
      ), P = f !== void 0 ? M(f.state) : null, O = P !== null ? `encoder ${P.toFixed(0)} %` : `${Se} engines`, j = f !== void 0 && P !== null ? {
        entityId: f.entity_id,
        title: `${T.codec} — opens the encoder utilization entity`,
        ariaLabel: `Open encoder utilization details: ${O}`,
        onClick: () => this._moreInfo(f.entity_id)
      } : void 0;
      o.set(
        "engines",
        $(
          "engines",
          S.chip,
          "Engines",
          O,
          u`${ee}`,
          this._chartFor("engines", e),
          this._panelState("engines").open,
          this._panelState("engines").onToggle,
          j
        )
      );
    }
    const gt = this._sectionOrder().map((f) => o.get(f)).filter((f) => f !== void 0);
    return gt.length > 0 ? u`${gt}` : A;
  }
  /** Hero inner content per variant (the `.head` flex children). */
  _hero(e, t) {
    const n = this._heroStyle, o = this._config.name ?? e.title, s = e.deviceId, r = (b) => this._devicePage(b), c = Ue(
      s,
      o,
      U(o),
      r
    ), a = st(() => this._toggleMenu(), this._menuOpen), l = this._config.image_plate === !0, p = on(
      e.device?.name,
      e.device?.model,
      this._config.name
    ), d = ot(
      s,
      o,
      p ? bi(p, t === "chip", !l) : rt(S.devices, t === "chip", !l),
      r
    ), y = u`<div class="meta">
      ${c}
      ${this._status(e)}
    </div>`;
    if (X(this._config) === "center") {
      const b = n === "chips" ? this._heroBody(e, "chips") : A;
      return u`<div class="hero-col" data-hero-media>${d}</div>
        ${Ue(s, o, U(o), r, !0)}
        <div data-hero-meta>${this._status(e)}</div>
        ${b}
        ${a}
        ${this._menu(e)}`;
    }
    if (t === "chip") {
      const b = n === "chips" ? this._heroBody(e, "chips") : A;
      return u`${d}
        ${y}
        ${b}
        ${a}
        ${this._menu(e)}`;
    }
    return u`${d} ${y} ${a} ${this._menu(e)}`;
  }
  render() {
    const e = this._variant;
    if (this._config.device === void 0 || this._config.device === "")
      return u`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Configure the Jetson device card: pick a device in the editor.
        </div>
      </ha-card>`;
    const t = this._resolved();
    if (t === null)
      return u`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Device “${U(this._config.device)}” not found.
        </div>
      </ha-card>`;
    const o = X(this._config) === "center" ? "head center" : "head", s = t.online === !0 ? "is-on" : t.online === !1 ? "is-offline" : "", r = this._config.accent === void 0 || this._config.accent === "" ? A : `--jolt-accent: ${this._config.accent}`;
    return u`<ha-card
      class=${`card ${e} ${s}${this._menuOpen ? " menu-open" : ""}`}
      data-variant=${e}
      data-stats-style=${this._heroStyle}
      data-header=${X(this._config)}
      style=${r === A ? "" : r}
    >
      <div class=${o}>${this._hero(t, e)}</div>
      ${this._heroStyle === "bars" ? this._heroBody(t, "bars") : A}
      ${this._heroStyle === "circles" ? this._heroBody(t, "circles") : A}
      ${this._sections(t)}
    </ha-card>`;
  }
}
customElements.define(Ft, vo);
if (typeof window < "u") {
  const i = [
    {
      type: Ft,
      name: "Jolt Device Card",
      description: "Per-host dashboard for the Jolt integration",
      preview: !0
    }
  ];
  window.customCards = window.customCards ?? [];
  for (const e of i)
    window.customCards.some((t) => t.type === e.type) || window.customCards.push(e);
}
