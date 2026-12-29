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
// node_modules/@lit/reactive-element/css-tag.js
var o = globalThis, h = o.ShadowRoot && (o.ShadyCSS === void 0 || o.ShadyCSS.nativeShadow) && "adoptedStyleSheets" in Document.prototype && "replace" in CSSStyleSheet.prototype, g = Symbol(), v = /* @__PURE__ */ new WeakMap(), i = class {
	constructor(e, t, n) {
		if (this._$cssResult$ = !0, n !== g) throw Error("CSSResult is not constructable. Use `unsafeCSS` or `css` instead.");
		this.cssText = e, this.t = t;
	}
	get styleSheet() {
		let e = this.o, t = this.t;
		if (h && e === void 0) {
			let n = t !== void 0 && t.length === 1;
			n && (e = v.get(t)), e === void 0 && ((this.o = e = new CSSStyleSheet()).replaceSync(this.cssText), n && v.set(t, e));
		}
		return e;
	}
	toString() {
		return this.cssText;
	}
}, a = (e) => new i(typeof e == "string" ? e : e + "", void 0, g), e = (e, ...t) => new i(e.length === 1 ? e[0] : t.reduce((t, n, r) => t + ((e) => {
	if (!0 === e._$cssResult$) return e.cssText;
	if (typeof e == "number") return e;
	throw Error("Value passed to 'css' function must be a 'css' function result: " + e + ". Use 'unsafeCSS' to pass non-literal values, but take care to ensure page security.");
})(n) + e[r + 1], e[0]), e, g), s = (e, t) => {
	if (h) e.adoptedStyleSheets = t.map((e) => e instanceof CSSStyleSheet ? e : e.styleSheet);
	else for (let n of t) {
		let t = document.createElement("style"), r = o.litNonce;
		r !== void 0 && t.setAttribute("nonce", r), t.textContent = n.cssText, e.appendChild(t);
	}
}, c = h ? (e) => e : (e) => e instanceof CSSStyleSheet ? ((e) => {
	let t = "";
	for (let n of e.cssRules) t += n.cssText;
	return a(t);
})(e) : e, 
// node_modules/@lit/reactive-element/reactive-element.js
{ is: l, defineProperty: u, getOwnPropertyDescriptor: d, getOwnPropertyNames: f, getOwnPropertySymbols: p, getPrototypeOf: m } = Object, t = globalThis, n = t.trustedTypes, _ = n ? n.emptyScript : "", r = t.reactiveElementPolyfillSupport, y = (e, t) => e, b = {
	toAttribute(e, t) {
		switch (t) {
			case Boolean:
				e = e ? _ : null;
				break;
			case Object:
			case Array: e = e == null ? e : JSON.stringify(e);
		}
		return e;
	},
	fromAttribute(e, t) {
		let n = e;
		switch (t) {
			case Boolean:
				n = e !== null;
				break;
			case Number:
				n = e === null ? null : Number(e);
				break;
			case Object:
			case Array: try {
				n = JSON.parse(e);
			} catch {
				n = null;
			}
		}
		return n;
	}
}, ee = (e, t) => !l(e, t), te = {
	attribute: !0,
	type: String,
	converter: b,
	reflect: !1,
	useDefault: !1,
	hasChanged: ee
};
Symbol.metadata ??= Symbol("metadata"), t.litPropertyMetadata ??= /* @__PURE__ */ new WeakMap();
var x = class extends HTMLElement {
	static addInitializer(e) {
		this._$Ei(), (this.l ??= []).push(e);
	}
	static get observedAttributes() {
		return this.finalize(), this._$Eh && [...this._$Eh.keys()];
	}
	static createProperty(e, t = te) {
		if (t.state && (t.attribute = !1), this._$Ei(), this.prototype.hasOwnProperty(e) && ((t = Object.create(t)).wrapped = !0), this.elementProperties.set(e, t), !t.noAccessor) {
			let n = Symbol(), r = this.getPropertyDescriptor(e, n, t);
			r !== void 0 && u(this.prototype, e, r);
		}
	}
	static getPropertyDescriptor(e, t, n) {
		let { get: r, set: i } = d(this.prototype, e) ?? {
			get() {
				return this[t];
			},
			set(e) {
				this[t] = e;
			}
		};
		return {
			get: r,
			set(t) {
				let a = r?.call(this);
				i?.call(this, t), this.requestUpdate(e, a, n);
			},
			configurable: !0,
			enumerable: !0
		};
	}
	static getPropertyOptions(e) {
		return this.elementProperties.get(e) ?? te;
	}
	static _$Ei() {
		if (this.hasOwnProperty(y("elementProperties"))) return;
		let e = m(this);
		e.finalize(), e.l !== void 0 && (this.l = [...e.l]), this.elementProperties = new Map(e.elementProperties);
	}
	static finalize() {
		if (this.hasOwnProperty(y("finalized"))) return;
		if (this.finalized = !0, this._$Ei(), this.hasOwnProperty(y("properties"))) {
			let e = this.properties, t = [...f(e), ...p(e)];
			for (let n of t) this.createProperty(n, e[n]);
		}
		let e = this[Symbol.metadata];
		if (e !== null) {
			let t = litPropertyMetadata.get(e);
			if (t !== void 0) for (let [e, n] of t) this.elementProperties.set(e, n);
		}
		this._$Eh = /* @__PURE__ */ new Map();
		for (let [e, t] of this.elementProperties) {
			let n = this._$Eu(e, t);
			n !== void 0 && this._$Eh.set(n, e);
		}
		this.elementStyles = this.finalizeStyles(this.styles);
	}
	static finalizeStyles(e) {
		let t = [];
		if (Array.isArray(e)) {
			let n = new Set(e.flat(1 / 0).reverse());
			for (let e of n) t.unshift(c(e));
		} else e !== void 0 && t.push(c(e));
		return t;
	}
	static _$Eu(e, t) {
		let n = t.attribute;
		return !1 === n ? void 0 : typeof n == "string" ? n : typeof e == "string" ? e.toLowerCase() : void 0;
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
		let e = /* @__PURE__ */ new Map(), t = this.constructor.elementProperties;
		for (let n of t.keys()) this.hasOwnProperty(n) && (e.set(n, this[n]), delete this[n]);
		e.size > 0 && (this._$Ep = e);
	}
	createRenderRoot() {
		let e = this.shadowRoot ?? this.attachShadow(this.constructor.shadowRootOptions);
		return s(e, this.constructor.elementStyles), e;
	}
	connectedCallback() {
		this.renderRoot ??= this.createRenderRoot(), this.enableUpdating(!0), this._$EO?.forEach((e) => e.hostConnected?.());
	}
	enableUpdating(e) {}
	disconnectedCallback() {
		this._$EO?.forEach((e) => e.hostDisconnected?.());
	}
	attributeChangedCallback(e, t, n) {
		this._$AK(e, n);
	}
	_$ET(e, t) {
		let n = this.constructor.elementProperties.get(e), r = this.constructor._$Eu(e, n);
		if (r !== void 0 && !0 === n.reflect) {
			let i = (n.converter?.toAttribute === void 0 ? b : n.converter).toAttribute(t, n.type);
			this._$Em = e, i == null ? this.removeAttribute(r) : this.setAttribute(r, i), this._$Em = null;
		}
	}
	_$AK(e, t) {
		let n = this.constructor, r = n._$Eh.get(e);
		if (r !== void 0 && this._$Em !== r) {
			let e = n.getPropertyOptions(r), i = typeof e.converter == "function" ? { fromAttribute: e.converter } : e.converter?.fromAttribute === void 0 ? b : e.converter;
			this._$Em = r;
			let a = i.fromAttribute(t, e.type);
			this[r] = a ?? this._$Ej?.get(r) ?? a, this._$Em = null;
		}
	}
	requestUpdate(e, t, n, r = !1, i) {
		if (e !== void 0) {
			let a = this.constructor;
			if (!1 === r && (i = this[e]), n ??= a.getPropertyOptions(e), !((n.hasChanged ?? ee)(i, t) || n.useDefault && n.reflect && i === this._$Ej?.get(e) && !this.hasAttribute(a._$Eu(e, n)))) return;
			this.C(e, t, n);
		}
		!1 === this.isUpdatePending && (this._$ES = this._$EP());
	}
	C(e, t, { useDefault: n, reflect: r, wrapped: i }, a) {
		n && !(this._$Ej ??= /* @__PURE__ */ new Map()).has(e) && (this._$Ej.set(e, a ?? t ?? this[e]), !0 !== i || a !== void 0) || (this._$AL.has(e) || (this.hasUpdated || n || (t = void 0), this._$AL.set(e, t)), !0 === r && this._$Em !== e && (this._$Eq ??= /* @__PURE__ */ new Set()).add(e));
	}
	async _$EP() {
		this.isUpdatePending = !0;
		try {
			await this._$ES;
		} catch (e) {
			Promise.reject(e);
		}
		let e = this.scheduleUpdate();
		return e != null && await e, !this.isUpdatePending;
	}
	scheduleUpdate() {
		return this.performUpdate();
	}
	performUpdate() {
		if (!this.isUpdatePending) return;
		if (!this.hasUpdated) {
			if (this.renderRoot ??= this.createRenderRoot(), this._$Ep) {
				for (let [e, t] of this._$Ep) this[e] = t;
				this._$Ep = void 0;
			}
			let e = this.constructor.elementProperties;
			if (e.size > 0) for (let [t, n] of e) {
				let { wrapped: e } = n, r = this[t];
				!0 !== e || this._$AL.has(t) || r === void 0 || this.C(t, void 0, n, r);
			}
		}
		let e = !1, t = this._$AL;
		try {
			(e = this.shouldUpdate(t)) ? (this.willUpdate(t), this._$EO?.forEach((e) => e.hostUpdate?.()), this.update(t)) : this._$EM();
		} catch (t) {
			throw e = !1, this._$EM(), t;
		}
		e && this._$AE(t);
	}
	willUpdate(e) {}
	_$AE(e) {
		this._$EO?.forEach((e) => e.hostUpdated?.()), this.hasUpdated || (this.hasUpdated = !0, this.firstUpdated(e)), this.updated(e);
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
		this._$Eq &&= this._$Eq.forEach((e) => this._$ET(e, this[e])), this._$EM();
	}
	updated(e) {}
	firstUpdated(e) {}
};
x.elementStyles = [], x.shadowRootOptions = { mode: "open" }, x[y("elementProperties")] = /* @__PURE__ */ new Map(), x[y("finalized")] = /* @__PURE__ */ new Map(), r?.({ ReactiveElement: x }), (t.reactiveElementVersions ??= []).push("2.1.2");
// node_modules/lit-html/lit-html.js
var ne = globalThis, re = (e) => e, S = ne.trustedTypes, C = S ? S.createPolicy("lit-html", { createHTML: (e) => e }) : void 0, ie = "$lit$", w = `lit$${Math.random().toFixed(9).slice(2)}$`, T = "?" + w, ae = `<${T}>`, E = document, D = () => E.createComment(""), O = (e) => e === null || typeof e != "object" && typeof e != "function", oe = Array.isArray, se = "[ 	\n\f\r]", ce = /<(?:(!--|\/[^a-zA-Z])|(\/?[a-zA-Z][^>\s]*)|(\/?$))/g, le = /-->/g, ue = />/g, k = RegExp(`>|${se}(?:([^\\s"'>=/]+)(${se}*=${se}*(?:[^ 	
\f\r"'\`<>=]|("|')|))|$)`, "g"), de = /'/g, et = /"/g, tt = /^(?:script|style|textarea|title)$/i, A = ((e) => (t, ...n) => ({
	_$litType$: e,
	strings: t,
	values: n
}))(1), j = Symbol.for("lit-noChange"), M = Symbol.for("lit-nothing"), nt = /* @__PURE__ */ new WeakMap(), N = E.createTreeWalker(E, 129);
function rt(e, t) {
	if (!oe(e) || !e.hasOwnProperty("raw")) throw Error("invalid template strings array");
	return C === void 0 ? t : C.createHTML(t);
}
var it = (e, t) => {
	let n = e.length - 1, r = [], i, a = t === 2 ? "<svg>" : t === 3 ? "<math>" : "", o = ce;
	for (let t = 0; t < n; t++) {
		let n = e[t], s, c, l = -1, u = 0;
		for (; u < n.length && (o.lastIndex = u, (c = o.exec(n)) !== null);) u = o.lastIndex, o === ce ? c[1] === "!--" ? o = le : c[1] === void 0 ? c[2] === void 0 ? c[3] !== void 0 && (o = k) : (tt.test(c[2]) && (i = RegExp("</" + c[2], "g")), o = k) : o = ue : o === k ? c[0] === ">" ? (o = i ?? ce, l = -1) : c[1] === void 0 ? l = -2 : (l = o.lastIndex - c[2].length, s = c[1], o = c[3] === void 0 ? k : c[3] === "\"" ? et : de) : o === et || o === de ? o = k : o === le || o === ue ? o = ce : (o = k, i = void 0);
		let d = o === k && e[t + 1].startsWith("/>") ? " " : "";
		a += o === ce ? n + ae : l >= 0 ? (r.push(s), n.slice(0, l) + ie + n.slice(l) + w + d) : n + w + (l === -2 ? t : d);
	}
	return [rt(e, a + (e[n] || "<?>") + (t === 2 ? "</svg>" : t === 3 ? "</math>" : "")), r];
}, at = class e {
	constructor({ strings: t, _$litType$: n }, r) {
		let i;
		this.parts = [];
		let a = 0, o = 0, s = t.length - 1, c = this.parts, [l, u] = it(t, n);
		if (this.el = e.createElement(l, r), N.currentNode = this.el.content, n === 2 || n === 3) {
			let e = this.el.content.firstChild;
			e.replaceWith(...e.childNodes);
		}
		for (; (i = N.nextNode()) !== null && c.length < s;) {
			if (i.nodeType === 1) {
				if (i.hasAttributes()) for (let e of i.getAttributeNames()) if (e.endsWith(ie)) {
					let t = u[o++], n = i.getAttribute(e).split(w), r = /([.?@])?(.*)/.exec(t);
					c.push({
						type: 1,
						index: a,
						name: r[2],
						strings: n,
						ctor: r[1] === "." ? lt : r[1] === "?" ? ut : r[1] === "@" ? dt : ct
					}), i.removeAttribute(e);
				} else e.startsWith(w) && (c.push({
					type: 6,
					index: a
				}), i.removeAttribute(e));
				if (tt.test(i.tagName)) {
					let e = i.textContent.split(w), t = e.length - 1;
					if (t > 0) {
						i.textContent = S ? S.emptyScript : "";
						for (let n = 0; n < t; n++) i.append(e[n], D()), N.nextNode(), c.push({
							type: 2,
							index: ++a
						});
						i.append(e[t], D());
					}
				}
			} else if (i.nodeType === 8) {
				if (i.data === T) c.push({
					type: 2,
					index: a
				});
				else {
					let e = -1;
					for (; (e = i.data.indexOf(w, e + 1)) !== -1;) c.push({
						type: 7,
						index: a
					}), e += w.length - 1;
				}
			}
			a++;
		}
	}
	static createElement(e, t) {
		let n = E.createElement("template");
		return n.innerHTML = e, n;
	}
};
function P(e, t, n = e, r) {
	if (t === j) return t;
	let i = r === void 0 ? n._$Cl : n._$Co?.[r], a = O(t) ? void 0 : t._$litDirective$;
	return i?.constructor !== a && (i?._$AO?.(!1), a === void 0 ? i = void 0 : (i = new a(e))._$AT(e, n, r), r === void 0 ? n._$Cl = i : (n._$Co ??= [])[r] = i), i !== void 0 && (t = P(e, i._$AS(e, t.values), i, r)), t;
}
var ot = class {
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
		let { el: { content: t }, parts: n } = this._$AD, r = (e?.creationScope ?? E).importNode(t, !0);
		N.currentNode = r;
		let i = N.nextNode(), a = 0, o = 0, s = n[0];
		for (; s !== void 0;) {
			if (a === s.index) {
				let t;
				s.type === 2 ? t = new st(i, i.nextSibling, this, e) : s.type === 1 ? t = new s.ctor(i, s.name, s.strings, this, e) : s.type === 6 && (t = new en(i, this, e)), this._$AV.push(t), s = n[++o];
			}
			a !== s?.index && (i = N.nextNode(), a++);
		}
		return N.currentNode = E, r;
	}
	p(e) {
		let t = 0;
		for (let n of this._$AV) n !== void 0 && (n.strings === void 0 ? n._$AI(e[t]) : (n._$AI(e, n, t), t += n.strings.length - 2)), t++;
	}
}, st = class e {
	get _$AU() {
		return this._$AM?._$AU ?? this._$Cv;
	}
	constructor(e, t, n, r) {
		this.type = 2, this._$AH = M, this._$AN = void 0, this._$AA = e, this._$AB = t, this._$AM = n, this.options = r, this._$Cv = r?.isConnected ?? !0;
	}
	get parentNode() {
		let e = this._$AA.parentNode, t = this._$AM;
		return t !== void 0 && e?.nodeType === 11 && (e = t.parentNode), e;
	}
	get startNode() {
		return this._$AA;
	}
	get endNode() {
		return this._$AB;
	}
	_$AI(e, t = this) {
		e = P(this, e, t), O(e) ? e === M || e == null || e === "" ? (this._$AH !== M && this._$AR(), this._$AH = M) : e !== this._$AH && e !== j && this._(e) : e._$litType$ === void 0 ? e.nodeType === void 0 ? ((e) => oe(e) || typeof e?.[Symbol.iterator] == "function")(e) ? this.k(e) : this._(e) : this.T(e) : this.$(e);
	}
	O(e) {
		return this._$AA.parentNode.insertBefore(e, this._$AB);
	}
	T(e) {
		this._$AH !== e && (this._$AR(), this._$AH = this.O(e));
	}
	_(e) {
		this._$AH !== M && O(this._$AH) ? this._$AA.nextSibling.data = e : this.T(E.createTextNode(e)), this._$AH = e;
	}
	$(e) {
		let { values: t, _$litType$: n } = e, r = typeof n == "number" ? this._$AC(e) : (n.el === void 0 && (n.el = at.createElement(rt(n.h, n.h[0]), this.options)), n);
		if (this._$AH?._$AD === r) this._$AH.p(t);
		else {
			let e = new ot(r, this), n = e.u(this.options);
			e.p(t), this.T(n), this._$AH = e;
		}
	}
	_$AC(e) {
		let t = nt.get(e.strings);
		return t === void 0 && nt.set(e.strings, t = new at(e)), t;
	}
	k(t) {
		oe(this._$AH) || (this._$AH = [], this._$AR());
		let n = this._$AH, r, i = 0;
		for (let a of t) i === n.length ? n.push(r = new e(this.O(D()), this.O(D()), this, this.options)) : r = n[i], r._$AI(a), i++;
		i < n.length && (this._$AR(r && r._$AB.nextSibling, i), n.length = i);
	}
	_$AR(e = this._$AA.nextSibling, t) {
		for (this._$AP?.(!1, !0, t); e !== this._$AB;) {
			let t = re(e).nextSibling;
			re(e).remove(), e = t;
		}
	}
	setConnected(e) {
		this._$AM === void 0 && (this._$Cv = e, this._$AP?.(e));
	}
}, ct = class {
	get tagName() {
		return this.element.tagName;
	}
	get _$AU() {
		return this._$AM._$AU;
	}
	constructor(e, t, n, r, i) {
		this.type = 1, this._$AH = M, this._$AN = void 0, this.element = e, this.name = t, this._$AM = r, this.options = i, n.length > 2 || n[0] !== "" || n[1] !== "" ? (this._$AH = Array(n.length - 1).fill(/* @__PURE__ */ new String()), this.strings = n) : this._$AH = M;
	}
	_$AI(e, t = this, n, r) {
		let i = this.strings, a = !1;
		if (i === void 0) e = P(this, e, t, 0), (a = !O(e) || e !== this._$AH && e !== j) && (this._$AH = e);
		else {
			let r = e, o, s;
			for (e = i[0], o = 0; o < i.length - 1; o++) (s = P(this, r[n + o], t, o)) === j && (s = this._$AH[o]), a ||= !O(s) || s !== this._$AH[o], s === M ? e = M : e !== M && (e += (s ?? "") + i[o + 1]), this._$AH[o] = s;
		}
		a && !r && this.j(e);
	}
	j(e) {
		e === M ? this.element.removeAttribute(this.name) : this.element.setAttribute(this.name, e ?? "");
	}
}, lt = class extends ct {
	constructor() {
		super(...arguments), this.type = 3;
	}
	j(e) {
		this.element[this.name] = e === M ? void 0 : e;
	}
}, ut = class extends ct {
	constructor() {
		super(...arguments), this.type = 4;
	}
	j(e) {
		this.element.toggleAttribute(this.name, !!e && e !== M);
	}
}, dt = class extends ct {
	constructor(e, t, n, r, i) {
		super(e, t, n, r, i), this.type = 5;
	}
	_$AI(e, t = this) {
		if ((e = P(this, e, t, 0) ?? M) === j) return;
		let n = this._$AH, r = e === M && n !== M || e.capture !== n.capture || e.once !== n.once || e.passive !== n.passive, i = e !== M && (n === M || r);
		r && this.element.removeEventListener(this.name, this, n), i && this.element.addEventListener(this.name, this, e), this._$AH = e;
	}
	handleEvent(e) {
		typeof this._$AH == "function" ? this._$AH.call(this.options?.host ?? this.element, e) : this._$AH.handleEvent(e);
	}
}, en = class {
	constructor(e, t, n) {
		this.element = e, this.type = 6, this._$AN = void 0, this._$AM = t, this.options = n;
	}
	get _$AU() {
		return this._$AM._$AU;
	}
	_$AI(e) {
		P(this, e);
	}
};
(0, ne.litHtmlPolyfillSupport)?.(at, st), (ne.litHtmlVersions ??= []).push("3.3.3");
var tn = (e, t, n) => {
	let r = n?.renderBefore ?? t, i = r._$litPart$;
	if (i === void 0) {
		let e = n?.renderBefore ?? null;
		r._$litPart$ = i = new st(t.insertBefore(D(), e), e, void 0, n ?? {});
	}
	return i._$AI(e), i;
}, 
// node_modules/lit-element/lit-element.js
nn = globalThis, F = class extends x {
	constructor() {
		super(...arguments), this.renderOptions = { host: this }, this._$Do = void 0;
	}
	createRenderRoot() {
		let e = super.createRenderRoot();
		return this.renderOptions.renderBefore ??= e.firstChild, e;
	}
	update(e) {
		let t = this.render();
		this.hasUpdated || (this.renderOptions.isConnected = this.isConnected), super.update(e), this._$Do = tn(t, this.renderRoot, this.renderOptions);
	}
	connectedCallback() {
		super.connectedCallback(), this._$Do?.setConnected(!0);
	}
	disconnectedCallback() {
		super.disconnectedCallback(), this._$Do?.setConnected(!1);
	}
	render() {
		return j;
	}
};
F._$litElement$ = !0, F.finalized = !0, nn.litElementHydrateSupport?.({ LitElement: F }), (0, nn.litElementPolyfillSupport)?.({ LitElement: F }), (nn.litElementVersions ??= []).push("4.2.2");
// node_modules/lit-html/directive.js
var rn = {
	ATTRIBUTE: 1,
	CHILD: 2,
	PROPERTY: 3,
	BOOLEAN_ATTRIBUTE: 4,
	EVENT: 5,
	ELEMENT: 6
}, an = class {
	constructor(e) {}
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
}, 
// node_modules/lit-html/directives/unsafe-html.js
on = class extends an {
	constructor(e) {
		if (super(e), this.it = M, e.type !== rn.CHILD) throw Error(this.constructor.directiveName + "() can only be used in child bindings");
	}
	render(e) {
		if (e === M || e == null) return this._t = void 0, this.it = e;
		if (e === j) return e;
		if (typeof e != "string") throw Error(this.constructor.directiveName + "() called with a non-string value");
		if (e === this.it) return this._t;
		this.it = e;
		let t = [e];
		return t.raw = t, this._t = {
			_$litType$: this.constructor.resultType,
			strings: t,
			values: []
		};
	}
};
on.directiveName = "unsafeHTML", on.resultType = 1;
var I = ((e) => (...t) => ({
	_$litDirective$: e,
	values: t
}))(on), 
// src/const.ts
sn = "jolt-device-card", cn = "jolt-device-card-editor", ln = "custom:jolt-device-card", un = "jolt-cluster-card", dn = "jolt-cluster-card-editor", er = "custom:jolt-cluster-card", tr = [
	"cpu",
	"gpu",
	"memory",
	"power",
	"fan",
	"gpu_temp",
	"cpu_temp",
	"prefill",
	"decode"
], nr = [
	"compact",
	"chip",
	"detailed"
], rr = "chip", ir = [
	"temperature",
	"clocks",
	"power",
	"engines",
	"fan",
	"inference",
	"costs",
	"network",
	"diagnostics"
], ar = [
	"members",
	"power",
	"clocks",
	"temperature",
	"fan",
	"inference",
	"diagnostics"
], or = "cluster-", sr = {
	cpu: "cpu_utilization",
	gpu: "gpu_utilization",
	memoryUsed: "memory_used",
	powerTotal: "total_power",
	power: "gpu_power",
	powerCpu: "cpu_power",
	gpuTemperature: "gpu_temperature",
	cpuTemperature: "cpu_temperature",
	maxTemperature: "max_temperature",
	fanRpm: "fan_rpm",
	fanPercent: "fan_percent",
	membersOnline: "members_online",
	interconnect: "interconnect",
	interconnectSpeed: "interconnect_speed",
	membersDataRate: "members_data_rate",
	degraded: "degraded"
}, cr = .35, L = [
	"temperature",
	"clocks",
	"power",
	"engines",
	"fan",
	"inference",
	"costs"
], lr = [
	"cpu",
	"gpu",
	"memory",
	"power",
	"fan",
	"gpu_temp",
	"cpu_temp",
	"prefill",
	"decode"
], ur = [
	"gpu",
	"cpu",
	"memory",
	"power",
	"fan"
], dr = {
	cpu: "cpu_utilization",
	cpuFrequency: "cpu_frequency",
	cpuGovernor: "cpu_governor",
	gpu: "gpu_utilization",
	gpuFrequency: "gpu_frequency",
	memoryUsed: "memory_used",
	powerTotal: "power_total",
	powerRailFamily: "power_",
	temperatureFamily: "temperature_",
	temperatureTj: "temperature_tj",
	temperatureGpu: "temperature_gpu",
	temperatureGpuFallback: "temperature_tgpu",
	temperatureCpu: "temperature_cpu",
	temperatureCpuFallback: "temperature_tsoc",
	uptime: "uptime",
	fanSpeedFamily: "fan_speed",
	llmFamily: "llm_",
	energy: "energy",
	externalEnergy: "external_energy",
	totalEnergyCost: "total_energy_cost",
	joulesPerToken: "joules_per_token",
	tokenCostLocal: "token_cost_local",
	tokenCostOwnedLegacy: "token_cost_owned",
	tokenCostCloud: "token_cost_cloud",
	tokenSavingsRate: "token_savings_rate",
	tokenSavingsTotal: "token_savings_total",
	tokenSpendTotal: "token_spend_total",
	boardHostname: "board_hostname",
	boardIp: "board_ip",
	boardSystem: "board_system",
	boardJetpack: "board_jetpack",
	boardL4t: "board_l4t",
	fanFamily: "fan_",
	fanSingle: "fan",
	ocCounterFamily: "oc_",
	ocCounterTail: "_events",
	codecFamily: "codec_",
	codecTail: "_utilization",
	throttleActive: "throttle_active",
	engineFamily: "engine_",
	engineTail: "_load",
	powerMode: "power_mode",
	gpuClock: "gpu_clock",
	jetsonClocksSwitch: "jetson_clocks_switch",
	dropCache: "drop_cache",
	restart: "restart",
	shutdown: "shutdown",
	suspend: "suspend",
	agentConnected: "agent_connected"
};
// src/format.ts
function R(e, t) {
	let n = e[t];
	return typeof n == "number" && Number.isFinite(n) ? n : null;
}
function z(e) {
	if (typeof e == "number") return Number.isFinite(e) ? e : null;
	if (typeof e != "string") return null;
	let t = e.trim();
	if (t === "") return null;
	let n = Number(t);
	return Number.isFinite(n) ? n : null;
}
function B(e, t = 48) {
	return e.length > t ? `${e.slice(0, t - 1)}…` : e;
}
var ei = /(?:[-_.](?:derisked|abliterated))+$/i;
function ti(e, t) {
	if (typeof t == "string") {
		let e = t.trim();
		if (e !== "") return e;
	}
	let n = e.trim();
	if (n === "") return "";
	let r = ei.exec(n);
	return r !== null && r.index > 0 ? n.slice(0, r.index).trimEnd() : n;
}
function V(e) {
	return e === null ? "—" : `${Math.round(e)}%`;
}
function ni(e, t) {
	if (e === null && t === null) return "—";
	let n = (e) => e === null ? "—" : `${e.toFixed(1)}G`;
	return `${n(e)}/${n(t)}`;
}
function H(e) {
	return e === null ? "—" : `${Math.round(e)} W`;
}
function U(e) {
	return e === null ? "—" : `${Math.round(e)} °C`;
}
function ri(e) {
	return e >= 1e6 ? `${(e / 1e6).toFixed(1)}M` : e >= 1e5 ? `${Math.round(e / 1e3)}K` : e >= 1e3 ? `${(e / 1e3).toFixed(1)}K` : `${Math.round(e)}`;
}
var ii = {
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
	PLN: {
		symbol: "zł",
		suffix: !0
	},
	SEK: {
		symbol: "kr",
		suffix: !0
	},
	DKK: {
		symbol: "kr",
		suffix: !0
	},
	NOK: {
		symbol: "kr",
		suffix: !0
	},
	HUF: {
		symbol: "Ft",
		suffix: !0
	},
	CZK: {
		symbol: "Kč",
		suffix: !0
	},
	RUB: {
		symbol: "₽",
		suffix: !0
	},
	TRY: {
		symbol: "₺",
		suffix: !0
	},
	KRW: { symbol: "₩" },
	ILS: { symbol: "₪" }
};
function W(e, t) {
	let n = t === void 0 ? void 0 : ii[t.toUpperCase()];
	return n === void 0 ? t ? `${e} ${t}` : e : n.suffix ? `${e} ${n.symbol}` : `${n.symbol}${e}`;
}
function G(e, t) {
	return e.toFixed(t);
}
// src/charts.ts
function ai(e) {
	return e.find((e) => z(e.state) !== null);
}
function oi(e, t, n, r, i = () => {}) {
	if (t === !1 || t === void 0) return {
		entityId: null,
		source: "off"
	};
	if (typeof t == "string" && t !== "") {
		if (r(t)) return {
			entityId: t,
			source: "override"
		};
		i(`jolt-card: charts.${e} override "${t}" is not an entity of this device — using the default`);
	}
	let a = function(e, t) {
		switch (e) {
			case "temperature": return t.temperatureTj?.entity_id ?? t.temperatures[0]?.entity_id;
			case "clocks":
			case "power": return t.power?.entity_id;
			case "engines": return ai(t.engines)?.entity_id ?? ai(t.codecUtilization)?.entity_id;
			case "fan": return t.fanSpeed?.entity_id;
			case "inference": return ai(t.inferenceServers.map((e) => e.state))?.entity_id;
			case "costs": return t.tokenSavingsTotal?.entity_id;
		}
	}(e, n);
	return a ? {
		entityId: a,
		source: "default"
	} : {
		entityId: null,
		source: "off"
	};
}
var si = /* @__PURE__ */ new WeakSet();
function ci(e) {
	let t, n;
	if (Array.isArray(e)) [t, n] = e;
	else if (typeof e == "object" && e) t = e.state, n = e.last_updated ?? e.last_changed;
	else return null;
	let r = z(t), i = Date.parse(typeof n == "string" ? n : "");
	return r === null || Number.isNaN(i) ? null : {
		t: Math.floor(i / 1e3),
		v: r
	};
}
function li(e) {
	let t = Array.isArray(e) ? e[0] : void 0;
	if (!Array.isArray(t)) return [];
	let n = t.map(ci).filter((e) => e !== null);
	return n.sort((e, t) => e.t - t.t), si.add(n), n;
}
function ui(e, t = /* @__PURE__ */ new Date()) {
	return (/* @__PURE__ */ new Date(t.getTime() - e * 3600 * 1e3)).toISOString();
}
function di(e, t = 24, n = /* @__PURE__ */ new Date()) {
	return `history/period/${ui(t, n)}?filter_entity_id=${encodeURIComponent(e)}&minimal_response&no_attributes`;
}
var ea = [
	1,
	6,
	24,
	72,
	168
], ta = {
	low: 60,
	balanced: 150,
	high: 300,
	full: 1e400
}, na = Object.keys(ta), ra = "balanced";
function ia(e) {
	return typeof e == "string" && e in ta ? e : ra;
}
function aa(e) {
	if (e == null || e === !1) return null;
	if (e === !0) return {
		enabled: !0,
		hours: 24
	};
	if (typeof e == "string") return e === "" ? {
		enabled: !0,
		hours: 24
	} : {
		enabled: !0,
		entity: e,
		hours: 24
	};
	if (typeof e == "object") {
		if (e.enabled === !1) return null;
		let t = typeof e.hours == "number" && Number.isFinite(e.hours) && e.hours > 0 ? e.hours : 24;
		return {
			enabled: !0,
			entity: typeof e.entity == "string" && e.entity !== "" ? e.entity : void 0,
			hours: t
		};
	}
	return null;
}
async function oa(e, t, n = 24) {
	if (e.callApi === void 0) return null;
	try {
		return li(await e.callApi("GET", di(t, n)));
	} catch {
		return null;
	}
}
var sa = class {
	constructor(e, t, n) {
		this.points = e, this.coords = t, this.formatValue = n, this.boundRoot = null, this.refs = null;
	}
	refsFor(e) {
		return this.refs !== null && this.boundRoot === e || (this.boundRoot = e, this.refs = {
			crosshair: e.querySelector(".chart-crosshair"),
			marker: e.querySelector(".chart-marker"),
			tooltip: e.querySelector(".chart-tooltip"),
			timeEl: e.querySelector(".chart-tip-time"),
			valueEl: e.querySelector(".chart-tip-value"),
			live: e.parentElement?.querySelector(".chart-live") ?? null
		}), this.refs;
	}
	clear(e) {
		let t = this.refsFor(e);
		t.crosshair?.setAttribute("hidden", ""), t.marker?.setAttribute("hidden", ""), t.tooltip !== null && (t.tooltip.setAttribute("hidden", ""), t.tooltip.style.visibility = ""), t.live !== null && (t.live.textContent = ""), delete e.dataset.chartCursor;
	}
	showIndex(e, t) {
		let n = this.points[t], r = this.coords[t];
		if (n === void 0 || r === void 0) return;
		let i = this.refsFor(e), a = function(e) {
			let t = /* @__PURE__ */ new Date(e * 1e3);
			return Number.isNaN(t.getTime()) ? "—" : t.toLocaleString(void 0, {
				month: "short",
				day: "numeric",
				hour: "2-digit",
				minute: "2-digit"
			});
		}(n.t), o = this.formatValue(n.v);
		if (i.crosshair !== null && (i.crosshair.setAttribute("x1", r.x.toFixed(2)), i.crosshair.setAttribute("x2", r.x.toFixed(2)), i.crosshair.removeAttribute("hidden")), i.marker !== null && (i.marker.style.left = `clamp(6px, ${r.x}%, calc(100% - 6px))`, i.marker.style.top = `${r.y / 40 * 100}%`, i.marker.removeAttribute("hidden")), i.tooltip !== null) {
			i.timeEl !== null && (i.timeEl.textContent = a), i.valueEl !== null && (i.valueEl.textContent = o), i.tooltip.dataset.chartTime = String(n.t), i.tooltip.dataset.chartValue = String(n.v), i.tooltip.style.visibility = "hidden", i.tooltip.removeAttribute("hidden");
			let t = e.getBoundingClientRect(), s = i.tooltip.offsetWidth || 0;
			if (t.width > 0) {
				let e = (
				// src/chart-readout.ts
				function(e, t, n) {
					if (!(t > 0)) return null;
					let r = Math.max(0, n), i = e / 100 * t - r / 2, a = Math.max(0, t - r - 4);
					return Math.max(Math.min(4, a), Math.min(a, i));
				})(r.x, t.width, s);
				i.tooltip.style.left = e === null ? `${r.x}%` : `${e}px`;
			} else i.tooltip.style.left = `${r.x}%`;
			i.tooltip.style.visibility = "";
		}
		i.live !== null && (i.live.textContent = `${a} — ${o}`), e.dataset.chartCursor = String(t);
	}
	showFromPointer(e, t) {
		let n = e.getBoundingClientRect();
		if (n.width <= 0) return;
		let r = (t - n.left) / n.width, i = function(e, t) {
			if (e.length === 0) return null;
			let n = Number.isFinite(t) ? Math.min(1, Math.max(0, t)) : 0;
			if (e.length === 1) return {
				index: 0,
				point: e[0]
			};
			let r = e[0].t, i = r + n * (e[e.length - 1].t - r);
			if (!si.has(e)) {
				if (!function(e) {
					for (let t = 1; t < e.length; t++) if (e[t].t < e[t - 1].t) return !1;
					return !0;
				}(e)) return function(e, t) {
					let n = 0, r = 1e400;
					for (let i = 0; i < e.length; i++) {
						let a = Math.abs(e[i].t - t);
						a < r && (r = a, n = i);
					}
					return {
						index: n,
						point: e[n]
					};
				}(e, i);
				si.add(e);
			}
			let a = 0, o = e.length - 1;
			for (; a < o;) {
				let t = a + o >>> 1;
				e[t].t < i ? a = t + 1 : o = t;
			}
			let s = a;
			if (s === 0) return {
				index: 0,
				point: e[0]
			};
			let c = s - 1, l = Math.abs(e[s].t - i), u = Math.abs(e[c].t - i) <= l ? c : s, d = e[u].t;
			for (; u > 0 && e[u - 1].t === d;) u--;
			return {
				index: u,
				point: e[u]
			};
		}(this.points, r);
		i !== null && this.showIndex(e, i.index);
	}
	handleKeyDown(e, t) {
		let n = this.points.length - 1, r = e.dataset.chartCursor, i = r === void 0 ? null : Number(r), a = null;
		switch (t.key) {
			case "ArrowRight":
				a = i === null ? 0 : Math.min(n, i + 1);
				break;
			case "ArrowLeft":
				a = i === null ? n : Math.max(0, i - 1);
				break;
			case "Home":
				a = 0;
				break;
			case "End":
				a = n;
				break;
			case "Escape":
				t.preventDefault(), this.clear(e);
				return;
		}
		a !== null && (t.preventDefault(), this.showIndex(e, Math.max(0, Math.min(n, a))));
	}
};
// src/card-ui.ts
function K(e, t) {
	return Array.isArray(t.sections) ? t.sections.includes(e) : t.panels?.[e] !== !1;
}
function ca(e) {
	let t = e.stats;
	if (t === "none" || t === "bars" || t === "circles" || t === "chips") return t;
	if (e.variant === void 0 && e.compact === void 0) return "circles";
	let n = e.variant === "compact" || e.variant === "chip" || e.variant === "detailed" ? e.variant : e.variant === "tile" ? "compact" : e.variant === "feature" ? "detailed" : e.variant === void 0 && e.compact === !0 ? "compact" : rr;
	return n === "detailed" ? "bars" : n === "compact" ? "none" : "chips";
}
function la(e) {
	return e === "chips" ? "chip" : e === "none" ? "compact" : "detailed";
}
function ua(e, t, n) {
	let r = ur, i;
	if (Array.isArray(e)) {
		let n = /* @__PURE__ */ new Set();
		i = [];
		for (let r of e) !n.has(r) && t.includes(r) && (n.add(r), i.push(r));
	} else {
		let n = e, a = r.filter((e) => t.includes(e) && n?.[e] !== !1), o = t.filter((e) => !r.includes(e) && n?.[e] === !0);
		i = [...a, ...o];
	}
	let a = new Set(n);
	return i.filter((e) => a.has(e));
}
function q(e) {
	return e.header === "center" ? "center" : "left";
}
var da = e`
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
`, J = {
	restart: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M21 12a9 9 0 1 1-2.64-6.36\"/><path d=\"M21 3v5h-5\"/></svg>",
	cache: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M4 6c0 1.7 3.6 3 8 3s8-1.3 8-3-3.6-3-8-3-8 1.3-8 3Z\"/><path d=\"M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6\"/><path d=\"M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6\"/></svg>",
	chevron: "<svg class=\"chevron\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"m9 18 6-6-6-6\"/></svg>",
	devices: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"3\" y=\"4\" width=\"13\" height=\"10\" rx=\"1.5\"/><path d=\"M8 18h3\"/><path d=\"M9.5 14v4\"/><rect x=\"15\" y=\"9\" width=\"6\" height=\"11\" rx=\"1.5\"/></svg>",
	power: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M12 3v8\"/><path d=\"M18.4 6.6a9 9 0 1 1-12.8 0\"/></svg>",
	powerSleep: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z\"/></svg>",
	thermometer: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M14 4a2 2 0 0 0-4 0v10.1a4 4 0 1 0 4 0Z\"/></svg>",
	clock: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"12\" r=\"9\"/><path d=\"M12 7v5l3 2\"/></svg>",
	fan: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"12\" r=\"1.6\"/><path d=\"M12 10.4C12 7.2 13.8 4.8 16 5.6s.4 4-4 4.8Z\"/><path d=\"M13.4 13.2c2.8 1.6 3.6 4.4 1.6 5.8s-3.6-1.6-1.6-5.8Z\"/><path d=\"M10.6 13.2c-2.8 1.6-5.2.8-5.6-1.6S8.2 9.6 10.6 13.2Z\"/></svg>",
	globe: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"12\" r=\"9\"/><path d=\"M3 12h18\"/><path d=\"M12 3a13.5 13.5 0 0 1 3.5 9 13.5 13.5 0 0 1-3.5 9 13.5 13.5 0 0 1-3.5-9A13.5 13.5 0 0 1 12 3Z\"/></svg>",
	activity: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M22 12h-4l-3 9L9 3l-3 9H2\"/></svg>",
	bolt: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M13 2 5.5 13.5H11L10.5 22l8-11.5H12L13 2Z\"/></svg>",
	chip: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"7\" y=\"7\" width=\"10\" height=\"10\" rx=\"1.5\"/><path d=\"M10 10h4v4h-4z\"/><path d=\"M12 4v3M12 17v3M4 12h3M17 12h3M8.5 4.5v2.5M15.5 4.5v2.5M8.5 17v2.5M15.5 17v2.5M4.5 8.5H7M4.5 15.5H7M17 8.5h2.5M17 15.5h2.5\" stroke-width=\"1.5\"/></svg>",
	receipt: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M6 3h12v16l-2 1-2-1-2 1-2-1-2 1-2-1z\"/><path d=\"M9 7.5h6\"/><path d=\"M9 11.5h6\"/></svg>",
	ollama: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"5\" y=\"7\" width=\"14\" height=\"11\" rx=\"3\"/><path d=\"M9 12h.01M15 12h.01\"/><path d=\"M12 7V4M8 4.5 9.5 7M16 4.5 14.5 7\"/></svg>",
	vllm: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M13 2 4.5 13.5H11L10 22l8.5-11.5H12L13 2Z\"/></svg>",
	litellm: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M4 7h13l-3-3M20 17H7l3 3\"/></svg>",
	tensorfold: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"m12 3 8 4.5v9L12 21l-8-4.5v-9Z\"/><path d=\"m4 7.5 8 4.5 8-4.5\"/><path d=\"M12 12v9\"/></svg>",
	server: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"4\" y=\"4\" width=\"16\" height=\"7\" rx=\"1.5\"/><rect x=\"4\" y=\"13\" width=\"16\" height=\"7\" rx=\"1.5\"/><path d=\"M8 7.5h.01M8 16.5h.01\"/></svg>",
	coins: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><ellipse cx=\"12\" cy=\"6.5\" rx=\"7\" ry=\"3\"/><path d=\"M5 6.5v11c0 1.66 3.1 3 7 3s7-1.34 7-3v-11\"/><path d=\"M5 12c0 1.66 3.1 3 7 3s7-1.34 7-3\"/></svg>",
	cloud: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M17.5 19a4.5 4.5 0 0 0 .42-8.98 7 7 0 0 0-13.6 1.9A4 4 0 0 0 6 19Z\"/></svg>",
	savings: "<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><ellipse cx=\"12\" cy=\"16.5\" rx=\"7\" ry=\"3\"/><path d=\"M5 16.5v1.5c0 1.66 3.1 3 7 3s7-1.34 7-3v-1.5\"/><path d=\"M12 11V4.5\"/><path d=\"m9.5 7 2.5-2.5L14.5 7\"/></svg>"
};
function eo(e) {
	let t = e.toLowerCase();
	return t === "ollama" ? J.ollama : t === "vllm" ? J.vllm : t === "litellm" ? J.litellm : t === "tensorfold" ? J.tensorfold : J.server;
}
function to(e) {
	let t = z(e.state.state), n = e.state.attributes?.completion_tps, r = (typeof n == "number" && Number.isFinite(n) && n > 0 ? n : null) ?? t, i = r !== null, a = e.reachability?.state, o = a === "on" ? "live" : a === "off" ? "muted" : i ? "live" : "muted", s = e.reachability?.attributes?.auth_required === !0, c = e.state.attributes?.models, l = typeof c == "object" && !!c, u = l ? Object.entries(c) : [], d = z(e.modelsCount?.state) ?? (l ? Object.keys(c).length : null), f = null, p = null, m = !1;
	if (i) {
		let e = u.filter(([, e]) => typeof e.tok_s == "number").sort((e, t) => t[1].tok_s - e[1].tok_s);
		f = e.length > 0 ? `${ti(e[0][0], e[0][1].display_name)} · ${r.toFixed(1)} tok/s` : `${r.toFixed(1)} tok/s`, (d ?? 0) > 1 && (p = `${d} models`);
	} else p = d === null ? s ? "auth required" : "no data" : `${d} model${d === 1 ? "" : "s"}`, m = u.some(([, e]) => e.usd_per_mtok !== void 0);
	return {
		dot: o,
		live: i,
		valueText: f,
		subText: p,
		priced: m
	};
}
nr.map((e) => ({
	value: e,
	label: {
		compact: "Compact",
		chip: "Chip",
		detailed: "Detailed"
	}[e]
}));
function no(e, t, n, r) {
	return e === void 0 || e === "" ? n : A`<button
    type="button"
    class="hero-media-btn"
    data-device-page=${e}
    title="Open device page"
    aria-label=${`Open device page for ${t} (device image)`}
    @click=${() => r(e)}
  >${n}</button>`;
}
function ro(e, t, n, r, i = !1) {
	return e === void 0 || e === "" ? A`<div class="name" ?data-hero-name=${i}>${n}</div>` : A`<button
    type="button"
    class="name name-btn"
    data-device-page=${e}
    ?data-hero-name=${i}
    title="Open device page"
    aria-label=${`Open device page for ${t}`}
    @click=${() => r(e)}
  >${n}</button>`;
}
function io(e, t = !1, n = !1) {
	let r = t ? "icon-box lg" : "icon-box";
	return A`<span class=${n ? `${r} bare` : r} aria-hidden="true">
    ${I(e)}
  </span>`;
}
function ao(e, t = !1, n = !1) {
	let r = t ? "icon-box lg" : "icon-box";
	return A`<span class=${n ? `${r} bare` : r} aria-hidden="true">
    <img src=${e} alt="" decoding="async" />
  </span>`;
}
var oo = .16;
function so(e, t, n = !0, r = !1, i = !1) {
	let a = Math.max(1, Math.min(t, 4)), o = i ? 144 : n ? 52 : 44, s = 219 / 256 * o, c = o * oo, l = i ? o / 52 * 3 : 3, u = s + (a - 1) * c, d = Math.max(o, Math.round(u + 2 * l)), f = (d - u) / 2, p = [];
	for (let t = 0; t < a; t++) {
		let n = `bottom:${Math.round(f + t * c)}px;z-index:${t + 1};`;
		p.push(A`<img src=${e} alt="" decoding="async" style=${n} />`);
	}
	return A`<span
    class=${r ? n ? "icon-box lg stack bare" : "icon-box stack bare" : n ? "icon-box lg stack" : "icon-box stack"}
    data-stack=${a}
    style=${d > o ? `min-height:${d}px;` : ""}
    aria-hidden="true"
  >
    ${p}
  </span>`;
}
function co(e, t, n, r, i, a) {
	let o = A`<span class="mlabel">${t}</span
    ><span class="mval mono">${n}</span>`;
	return a === void 0 ? A`<div class="mini-stat" data-stat=${e} title=${r}>
      ${o}
    </div>` : A`<button
    type="button"
    class="mini-stat stat-cell"
    data-stat=${e}
    data-entity-id=${i ?? M}
    title=${r}
    @click=${a}
  >
    ${o}
  </button>`;
}
function lo(e, t, n, r, i, a, o) {
	let s = A`<span class="metric-head">
      <span class="mlabel">${t}</span>
      <span class="mval mono">${n}</span>
    </span>
    <span class="metric-bar">
      <span class="fill" style="width: ${r === null ? 0 : Math.round(Math.min(1, Math.max(0, r)) * 100)}%"></span>
    </span>`;
	return o === void 0 ? A`<div class="metric" data-stat=${e} title=${i}>
      ${s}
    </div>` : A`<button
    type="button"
    class="metric stat-cell"
    data-stat=${e}
    data-entity-id=${a ?? M}
    title=${i}
    @click=${o}
  >
    ${s}
  </button>`;
}
function Y(e, t, n, r, i, a, o, s, c) {
	let l = c === void 0 ? A`<span class="panel-summary">${r}</span>` : A`<button
          type="button"
          class="panel-summary panel-summary-activate"
          data-entity-id=${c.entityId}
          title=${c.title ?? M}
          aria-label=${c.ariaLabel ?? `Open ${n} details: ${r}`}
          @click=${(e) => {
		e.preventDefault(), e.stopPropagation(), c.onClick();
	}}
        >${r}</button>`;
	return A`<details
    class="panel"
    data-panel=${e}
    ?open=${o === !0 || void 0}
    @toggle=${s ? (e) => {
		s(e.target.open);
	} : M}
  >
    <summary>
      ${I(J.chevron)}
      <span class="panel-icon">${I(t)}</span>
      <span class="panel-label">${n}</span>
      ${l}
    </summary>
    <div class="panel-body">
      ${a ?? M}
      ${i}
    </div>
  </details>`;
}
function uo(e, t, n, r, i, a, o) {
	let s = 2 * Math.PI * 26, c = A`<span class="circle-ring">
      <svg viewBox="0 0 64 64" role="img" aria-label="${t} ${n}">
        <circle class="ring-track" cx="32" cy="32" r="${26}"></circle>
        <circle
          class="ring-value"
          cx="32"
          cy="32"
          r="${26}"
          stroke-dasharray=${`${(s * (r === null ? 0 : Math.min(1, Math.max(0, r)))).toFixed(2)} ${s.toFixed(2)}`}
        ></circle>
      </svg>
      <span class="ring-value-text mono">${n}</span>
    </span>
    <span class="circle-label">${t}</span>`;
	return o === void 0 ? A`<div class="circle-stat" data-stat=${e} title=${i}>
      ${c}
    </div>` : A`<button
    type="button"
    class="circle-stat stat-cell"
    data-stat=${e}
    data-entity-id=${a ?? M}
    title=${i}
    aria-label="${t} ${n}"
    @click=${o}
  >
    ${c}
  </button>`;
}
function es(e) {
	return A`<div class="circles" role="group" aria-label="Hero statistics">
    ${e}
  </div>`;
}
function ts(e, t) {
	let n = e.map(({ key: e, label: n, value: r, fraction: i, title: a, entityId: o, onClick: s }) => {
		switch (t) {
			case "chips": return co(e, n, r, a, o, s);
			case "bars": return lo(e, n, r, i, a, o, s);
			default: return uo(e, n, r, i, a, o, s);
		}
	});
	if (n.length === 0) return M;
	switch (t) {
		case "chips": return A`<div class="mini-stats">${n}</div>`;
		case "bars": return A`<div class="metrics">${n}</div>`;
		default: return es(n);
	}
}
function ns(e, t, n, r = ta[ra], i, a) {
	let o = (t, n) => {
		let r = n?.pointermove === void 0 ? M : n.pointermove, a = n?.pointerdown === void 0 ? M : n.pointerdown, o = n?.pointerleave === void 0 ? M : n.pointerleave, s = n?.pointercancel === void 0 ? M : n.pointercancel, c = n?.keydown === void 0 ? M : n.keydown, l = n?.blur === void 0 ? M : n.blur;
		return i === void 0 ? A`<div class="section-chart-shell">
        <div
          class="section-chart"
          data-section-chart=${e}
          @pointermove=${r}
          @pointerdown=${a}
          @pointerleave=${o}
          @pointercancel=${s}
        >
          ${t}
        </div>
        <span class="chart-live sr-only" role="status" aria-live="polite"></span>
      </div>` : A`<div class="section-chart-shell">
      <button
        type="button"
        class="section-chart section-chart-activate"
        data-section-chart=${e}
        data-entity-id=${i.entityId}
        title=${i.title ?? M}
        aria-label=${i.ariaLabel ?? `Open ${e} chart details`}
        @click=${i.onClick}
        @pointermove=${r}
        @pointerdown=${a}
        @pointerleave=${o}
        @pointercancel=${s}
        @keydown=${c}
        @blur=${l}
      >
        ${t}
      </button>
      <span class="chart-live sr-only" role="status" aria-live="polite"></span>
    </div>`;
	};
	if (t.length < 2) return o(A`<div class="chart-empty">no history</div>`);
	let s = function(e, t) {
		if (e.length <= t) return [...e];
		let n = Math.max(1, Math.floor((t - 2) / 2)), r = e[0].t, i = e[e.length - 1].t, a = Math.max(1, i - r), o = Array(n), s = Array(n);
		for (let t of e) {
			let e = Math.min(n - 1, Math.floor((t.t - r) / a * n)), i = o[e];
			(i === void 0 || t.v < i.v) && (o[e] = t);
			let c = s[e];
			(c === void 0 || t.v > c.v) && (s[e] = t);
		}
		let c = [];
		for (let e = 0; e < n; e++) {
			let t = o[e], n = s[e];
			t !== void 0 && (c.push(t), n !== void 0 && n !== t && c.push(n));
		}
		let l = e[0], u = e[e.length - 1];
		return c.includes(l) || c.push(l), c.includes(u) || c.push(u), c.sort((e, t) => e.t - t.t), si.add(c), c;
	}(t, r), c = s.map((e) => e.v), l = Math.min(...c), u = Math.max(...c) - l || 1, d = s[0].t, f = s[s.length - 1].t, p = Math.max(1, f - d), m = s.map((e) => ({
		x: (e.t - d) / p * 100,
		y: 36 - (e.v - l) / u * 32
	})), h = `M${m.map(({ x: e, y: t }) => `${e.toFixed(2)} ${t.toFixed(2)}`).join(" L")}`, g = `${h} L100 40 L0 40 Z`, _ = new sa(s, m, (e) => function(e, t, n) {
		let r = Number.isFinite(e) ? String(Number(e.toPrecision(4))) : "—", i = t?.trim() ?? "", a = n?.trim();
		if (a !== void 0 && a !== "") {
			let t = function(e, t) {
				if (e === "") return "";
				let n = t.toUpperCase(), r = e.toUpperCase();
				return r === n ? "" : r.startsWith(`${n}/`) ? e.slice(n.length) : null;
			}(i, a);
			if (t !== null) return Number.isFinite(e) ? `${W(r, a)}${t}` : "—";
		}
		return i === "" ? r : `${r} ${i}`;
	}(e, a?.unit, a?.currency));
	return o(A`<svg
        viewBox="0 0 100 40"
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <defs>
          <linearGradient id=${n} x1="0" y1="0" x2="0" y2="1">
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
        <path class="chart-area" d=${g} fill=${`url(#${n})`}></path>
        <path
          class="chart-line"
          d=${h}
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
      </span>`, {
		pointermove: (e) => {
			let t = e.currentTarget;
			t !== null && _.showFromPointer(t, e.clientX);
		},
		pointerdown: (e) => {
			let t = e.currentTarget;
			t !== null && _.showFromPointer(t, e.clientX);
		},
		pointerleave: (e) => {
			let t = e.currentTarget;
			t !== null && _.clear(t);
		},
		pointercancel: (e) => {
			let t = e.currentTarget;
			t !== null && _.clear(t);
		},
		keydown: (e) => {
			let t = e.currentTarget;
			t !== null && _.handleKeyDown(t, e);
		},
		blur: (e) => {
			let t = e.currentTarget;
			t !== null && _.clear(t);
		}
	});
}
function X(e, t, n, r, i, a, o) {
	let s = r === void 0 ? A`` : A`<span class=${`dot ${r}`} aria-hidden="true"></span>`, c = i ?? M, l = a === void 0 ? M : a;
	return n === void 0 ? A`<div class="row" title=${c} data-entity-id=${l}>
      ${s}<span class="rlabel">${e}</span
      ><span class="rval mono">${t}</span>
    </div>` : A`<button
    type="button"
    class="row"
    title=${c}
    data-entity-id=${l}
    aria-label=${o ?? M}
    @click=${n}
  >
    ${s}<span class="rlabel">${e}</span
    ><span class="rval mono">${t}</span>
  </button>`;
}
var rs = "jolt-menu";
function is(e, t) {
	return A`<button
    type="button"
    class="menu-btn"
    aria-label="Card menu"
    aria-haspopup="menu"
    aria-expanded=${t === !0 ? "true" : "false"}
    aria-controls=${rs}
    @click=${e}
    @keydown=${(n) => function(e, t, n) {
		if (!n) return;
		if (e.key === "Escape") {
			t();
			return;
		}
		if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
		let r = e.currentTarget.getRootNode(), i = r instanceof ShadowRoot ? function(e) {
			return Array.from(e.querySelectorAll(`#${rs} button`));
		}(r) : [], a = e.key === "ArrowDown" ? i[0] : i[i.length - 1];
		a !== void 0 && (e.preventDefault(), a.focus());
	}(n, e, t === !0)}
  >
    ⋮
  </button>`;
}
function as(e, t) {
	let n = A`<hr aria-hidden="true" />`, r = [];
	for (let i of e) if (i.length !== 0) {
		r.length > 0 && r.push(n);
		for (let e of i) r.push(A`<button
        type="button"
        role="menuitem"
        @click=${() => {
			e.action(), t();
		}}
      >
        ${I(e.icon)}${e.label}
      </button>`);
	}
	return A`<div
    class="menu"
    role="menu"
    id=${rs}
    @keydown=${(e) => function(e, t) {
		let n = e.key;
		if (n !== "ArrowDown" && n !== "ArrowUp" && n !== "Escape") return;
		let r = e.currentTarget;
		if (n === "Escape") {
			t();
			let e = r.getRootNode();
			e instanceof ShadowRoot && e.querySelector(".menu-btn")?.focus();
			return;
		}
		let i = Array.from(r.querySelectorAll("button")), a = i.indexOf(e.target);
		a !== -1 && (i.length < 2 || (e.preventDefault(), (n === "ArrowDown" ? i[(a + 1) % i.length] : i[(a - 1 + i.length) % i.length])?.focus()));
	}(e, t)}
  >
    ${r}
  </div>`;
}
var os = e`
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
function ss(e) {
	return e === "default" ? "Default" : e;
}
var Z = {
	cpu: "CPU utilization across all cores",
	gpu: "GPU utilization as reported by the driver",
	memory: "Memory share of the capacity the module reports",
	power: "Instant onboard module/GPU power draw (not wall power)",
	temp: "Zone temperature from the onboard thermal sensors",
	gpuTemp: "GPU temperature from the onboard thermal sensor",
	cpuTemp: "CPU temperature from the onboard thermal sensor",
	socTemp: "CPU/SoC temperature from the board thermal zone (no dedicated CPU sensor)",
	prefill: "Summed prefill tokens/s across every engine and model",
	decode: "Summed decode tokens/s across every engine and model",
	cpuFreq: "Fastest per-core frequency, from the governor's kHz map",
	gpuFreq: "GPU frequency as reported by the clock subsystem",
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
// src/ha-data.ts
function Q(e) {
	return e === void 0 ? [] : Array.isArray(e) ? [...e] : Object.values(e);
}
async function cs(e) {
	if (e.callWS === void 0) return null;
	try {
		return await e.callWS({ type: "config/entity_registry/list" });
	} catch {
		return null;
	}
}
var ls = Object.values(dr);
function us(e) {
	let t = /^llm_(.+)_(\d+)_tokens_per_second$/.exec(e);
	return t ? {
		kind: t[1],
		port: Number(t[2])
	} : null;
}
function ds(e) {
	let t = /^llm_(.+)_(\d+)_(prefill|decode)_tokens_(per_second|total)$/.exec(e);
	return t === null ? null : {
		kind: t[1],
		port: Number(t[2]),
		phase: t[3],
		metric: t[4] === "per_second" ? "tps" : "total"
	};
}
function $(e, t) {
	let n = 0, r = !1;
	for (let i of e) {
		let e = t === "prefill" ? i.prefillTps : i.decodeTps, a;
		if (e !== void 0) a = z(e.state);
		else {
			let e = i.state.state;
			if (e === "unavailable" || e === "unknown") continue;
			a = z(i.state.attributes[t === "prefill" ? "prompt_tps" : "completion_tps"]);
		}
		a === null || a < 0 || (n += a, r = !0);
	}
	return r && Number.isFinite(n) ? n : null;
}
function ec(e) {
	let t = /^llm_(.+?)_(\d+)$/.exec(e);
	if (t) return {
		kind: t[1],
		port: Number(t[2])
	};
	let n = /^llm_(.+)$/.exec(e);
	return n ? { kind: n[1] } : null;
}
function tc(e) {
	let t = /^llm_(.+?)_(\d+)_models$/.exec(e);
	if (t) return {
		kind: t[1],
		port: Number(t[2])
	};
	let n = /^llm_(.+)_models$/.exec(e);
	return n ? { kind: n[1] } : null;
}
function nc(e) {
	if (e === void 0) return null;
	for (let t = e.indexOf("-"); t >= 0; t = e.indexOf("-", t + 1)) {
		let n = e.slice(t + 1);
		if (ls.some((e) => n.startsWith(e))) return n;
	}
	return null;
}
function rc(e, t, n) {
	return Q(n ?? e.entities).filter((e) => e.device_id === t).sort((e, t) => e.entity_id.localeCompare(t.entity_id));
}
function ic(e, t) {
	let n = /* @__PURE__ */ new Set();
	for (let r of Q(t ?? e.entities)) r.platform === "jolt" && r.device_id && n.add(r.device_id);
	return Q(e.devices).filter((e) => n.has(e.id));
}
function ac(e, t, n) {
	let r = Q(e.devices).find((e) => e.id === t), i = rc(e, t, n);
	if (r === void 0 && i.length === 0) return null;
	let a = {
		deviceId: t,
		device: r,
		title: r?.name_by_user || r?.name || t,
		online: null,
		powerRails: [],
		temperatures: [],
		temperatureScaleC: null,
		fans: [],
		inferenceServers: [],
		ocCounters: [],
		codecUtilization: [],
		engines: []
	}, o = /* @__PURE__ */ new Map(), s = /* @__PURE__ */ new Map(), c = /* @__PURE__ */ new Map(), l = /* @__PURE__ */ new Map(), u, d, f, p = (e) => e.port === void 0 ? e.kind : `${e.kind}:${e.port}`;
	for (let t of i) {
		let n = e.states[t.entity_id];
		if (n === void 0) continue;
		let r = nc(t.unique_id);
		if (r === null) continue;
		let i = t.entity_id.split(".")[0], m = dr;
		if (i === "sensor") {
			if (r === m.cpu && !a.cpu) a.cpu = n;
			else if (r === m.cpuFrequency && !a.cpuFrequency) a.cpuFrequency = n;
			else if (r === m.cpuGovernor && !a.cpuGovernor) a.cpuGovernor = n;
			else if (r === m.gpu && !a.gpu) a.gpu = n;
			else if (r === m.gpuFrequency && !a.gpuFrequency) a.gpuFrequency = n;
			else if (r === m.memoryUsed && !a.memory) a.memory = n;
			else if (r === m.powerTotal && !a.power) a.power = n;
			else if (r.startsWith(m.powerRailFamily) && r !== m.powerTotal) a.powerRails.push(n);
			else if (r.startsWith(m.temperatureFamily)) a.temperatures.push(n), r === m.temperatureTj && (a.temperatureTj = n), r === m.temperatureGpu && !a.gpuTemperature ? a.gpuTemperature = n : r === m.temperatureGpuFallback && !u && (u = n), r === m.temperatureCpu && !a.cpuTemperature ? a.cpuTemperature = n : r === m.temperatureCpuFallback && !d && (d = n);
			else if (r.startsWith(m.fanSpeedFamily) && !a.fanSpeed) a.fanSpeed = n;
			else if (r === m.uptime && !a.uptime) a.uptime = n;
			else if (r === m.boardHostname && !a.hostname) a.hostname = n;
			else if (r === m.boardIp && !a.ip) a.ip = n;
			else if (r === m.boardSystem && !a.system) a.system = n;
			else if (r === m.boardJetpack && !a.jetpack) a.jetpack = n;
			else if (r === m.boardL4t && !a.l4t) a.l4t = n;
			else if (r.startsWith(m.ocCounterFamily) && r.endsWith(m.ocCounterTail)) a.ocCounters.push(n);
			else if (r.startsWith(m.engineFamily) && r.endsWith(m.engineTail)) a.engines.push(n);
			else if (r.startsWith(m.codecFamily) && r.endsWith(m.codecTail)) a.codecUtilization.push(n);
			else if (r === m.energy && !a.energy) a.energy = n;
			else if (r === m.externalEnergy && !a.externalEnergy) a.externalEnergy = n;
			else if (r === m.totalEnergyCost && !a.totalEnergyCost) a.totalEnergyCost = n;
			else if (r === m.joulesPerToken && !a.joulesPerToken) a.joulesPerToken = n;
			else if (r === m.tokenCostLocal && !a.tokenCostLocal) a.tokenCostLocal = n;
			else if (r === m.tokenCostOwnedLegacy && !a.tokenCostLocal && f === void 0) f = n;
			else if (r === m.tokenCostCloud && !a.tokenCostCloud) a.tokenCostCloud = n;
			else if (r === m.tokenSavingsRate && !a.tokenSavingsRate) a.tokenSavingsRate = n;
			else if (r === m.tokenSavingsTotal && !a.tokenSavingsTotal) a.tokenSavingsTotal = n;
			else if (r === m.tokenSpendTotal && !a.tokenSpendTotal) a.tokenSpendTotal = n;
			else if (r.startsWith(m.llmFamily)) {
				let e = us(r);
				if (e !== null) a.inferenceServers.push({
					...e,
					state: n
				});
				else {
					let e = ds(r);
					if (e !== null) {
						if (e.metric === "tps") {
							let t = p(e), r = e.phase === "prefill" ? c : l;
							r.has(t) || r.set(t, n);
						}
					} else {
						let e = tc(r);
						e !== null && s.set(p(e), n);
					}
				}
			}
		} else if (i === "switch") r === m.jetsonClocksSwitch && !a.jetsonClocksSwitch && (a.jetsonClocksSwitch = n);
		else if (i === "binary_sensor") {
			if (r === m.agentConnected && !a.agentConnected) a.agentConnected = n;
			else if (r === m.throttleActive && !a.throttleActive) a.throttleActive = n;
			else if (r.startsWith(m.llmFamily)) {
				let e = ec(r);
				e !== null && o.set(p(e), n);
			}
		} else i === "fan" ? (r === m.fanSingle || r.startsWith(m.fanFamily)) && (a.fans.push(n), a.fan ||= n) : i === "select" ? r === m.powerMode && !a.powerMode ? a.powerMode = n : r === m.gpuClock && !a.gpuClockSelect && (a.gpuClockSelect = n) : i === "button" && (r === m.dropCache && !a.dropCache ? a.dropCache = n : r === m.restart && !a.restart ? a.restart = n : r === m.shutdown && !a.shutdown ? a.shutdown = n : r === m.suspend && !a.suspend && (a.suspend = n));
	}
	a.agentConnected !== void 0 && (a.online = a.agentConnected.state === "on" || a.agentConnected.state !== "off" && null), a.tokenCostLocal ??= f, !a.gpuTemperature && u !== void 0 && (a.gpuTemperature = u), !a.cpuTemperature && d !== void 0 ? (a.cpuTemperature = d, a.cpuTemperatureSource = "soc") : a.cpuTemperature !== void 0 && (a.cpuTemperatureSource = "cpu");
	let m = null;
	for (let e of a.temperatures) for (let t of ["max_temp_c", "crit_temp_c"]) {
		let n = z(e.attributes[t]);
		n !== null && n > 0 && (m === null || n > m) && (m = n);
	}
	a.temperatureScaleC = m;
	for (let e of a.inferenceServers) {
		let t = `${e.kind}:${e.port}`;
		e.reachability = o.get(t) ?? o.get(e.kind), e.modelsCount = s.get(t) ?? s.get(e.kind), e.prefillTps = c.get(t), e.decodeTps = l.get(t);
	}
	return a.inferenceServers.sort((e, t) => e.kind.localeCompare(t.kind) || e.port - t.port), a;
}
function oc(e) {
	if (e === void 0 || !e.startsWith("cluster-")) return null;
	let t = e.slice(or.length);
	return t.length <= 37 || t[36] !== "-" ? null : t.slice(37);
}
function sc(e, t) {
	let n = /* @__PURE__ */ new Set();
	for (let r of Q(t ?? e.entities)) r.platform === "jolt" && r.device_id !== void 0 && r.device_id !== null && oc(r.unique_id) !== null && n.add(r.device_id);
	if (t === void 0) {
		let t = new Set(ic(e).map((e) => e.id));
		for (let r of Q(e.devices)) {
			let e = r.via_device_id;
			e != null && e !== r.id && t.has(r.id) && t.has(e) && n.add(e);
		}
	}
	return Q(e.devices).filter((e) => n.has(e.id));
}
// src/device-images.ts
var cc = {
	agxThor: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAQAAAADKCAMAAAB9qG4yAAAACXBIWXMAAAAAAAAAAQCEeRdzAAADAFBMVEUAAAAAAAABAQEBAQECAgIEBAQKCQkXFRQjIiErKCYwLi0xMTE0MzM3Nzc5OTk9PT1CQkJGRkZHR0dISEhISEhJSUlKSktKTSVLS0tMSkpMS0lOTk5PRmRRUVNSUlJUVFRWU1JWVFRWVztXV1dYWFhaWlpbW1tcXFxeWWxeXl5gX15mYmJnZmZsbGtvb292dnWFhISTkpKfn5+lpaWoqKiysbHAvr7DwMHDwcHHxcbOzMzZ2dnb29vd3d3k5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OQA/wC7EWmdAAABAHRSTlP///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8AU/cHJQAAEABJREFUeJztnQt3osjWhnt9azreuBSyNJyhNZMxxpY7CHhJJ///X/HtAlTAAqoQ1Kxz9prpWZOOl/2w91v7pcrkR/RfHj/u/QbuHf8D0MmzOp08ayfRBQB7fzi4HTxvJ9EBgPCwDcPD3mr/mbuI1gH4h1243cG/h6Dtp+4kWgbgHvaQ/nYL/4b7g9fuk3cSrQKA5g/D7SkAweOrYZsAAkgfAOz2OHZQAyAF2xafv5NoD8AGmh/kf78LwwAi3OL/2T68FLQFwDns94d94NrGUkXyfCJNZrrlbEKohceWgnYAmFu48r49V15UkRdfrTUSJH0tcuKL6UJZ7B9YCloBEID2u++C8G4tkTgzjamA1tYKiaqpi9zEDg6HsI2X6SRaAOBBr3sLTlhaGuLHhjkTxIWlS7ykWy8i1IAsYgT+9S/USVwNwIEK9w2ehws/4ZFmLUVBNU2FF1fWWuSnhqmKojp3t486HV8LAGbewIY6z194QZhbhsQj3VrEPKTRwgNQditvud24DoB/OGxdZXS88Mbxwitw4QUx7gk5RrPUkQHf/IBL4jUAXNz8S058s3TESwa+8C/nCw89IZ96wlDhTyc8HDatvfOWojkAG6/7psAnFx5Un3DhF2c0c0vjJ+7u4aSgMQBo/tBB3Niw5vjCJ81/ceFzaNCbugIp2D2UUW4IAPp556ojlGRnni78JHfhL9AonGgFjyUFjQDg5t+sOWFxzm5uGuPzhZ8eL3wRzZslIywFjzMdNwBg76D5LZFT4+zeYe49ZaelFx6m4TI0IlIX7gNNx+wA8NzrSBxk93rO7i298NAT76KgENHAkAhoYJ1AnLbZP8p0zApgg5t/zuHlHsVzXi6744WvQbNeo4eRAjYADjS/r/N4uc9kNzlnp6QXvgbNVBTnDyIFLACw6cVzb2a5T7Jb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",
	agxOrin: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAMAAABrrFhUAAAACXBIWXMAAAAAAAAAAQCEeRdzAAADAFBMVEUAAAAAAAABAQEBAQEBAQECAgICAgIHBwcQDw4bFxUjIB8yMDMzLS03LxA5ODk6Ojo7Ozs8PDw+Oko/Pz5CQkJISEhJSUlKR1NKSkpMTEtRUFFXVldbW1tcXFxfW2hfXl5fX19gXl9iYGBkVIpmYmRnY2JnZWVsa2tzc3N7e3uCgoKMi4yVlJSenZ2mpaWrqaqtqqutq6ywr6+xsbGzs7O3tra6ubrAvr/DwcHGxMXHxcbLyMnOzM3S0tLg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eHg4eEA/wCCeZdOAAABAHRSTlP///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8AU/cHJQAAEABJREFUeJztnQmP2kqzho+udHUyS5ghmAl4OTAOeF/wbmOY//+vcqvbC7bptg3YEOmm9ek7UYIS99P9Vr3VXR7++f3/fPzz6Ad49PgL4NEP8OjxF8CjH+DR4y+ARz/Ao8dfAI9+gEePvwAe/O/z/IMf4LEAWFmS5OVDH+GRAGaSvNlsN7I0e+BDPBCAKG832ZDFxz3FwwBwsrQphyRzj3qOBwFYVKefIVg85kkeAmCKxN8csvT2iGd5BABBkrbnAADB6gEPc38A5sFWhI1EIiDJ7N0f594A1DSNktiUVzQEzJ0f6M4AokMUxft4H+qbT4mIQN7c94nuCmB3jKMo1XVAkLrqp0hEIMl3dcd3BGAc9lEcR6m6kK0kSvbWHxEK7gZA2adxEsRxvFc4jlVhK+wjQ1qRNgFyx3cLBfcCEB5A+KqK9oDMCdwG7YV4H2jimqiD7d1CwX0AWEj8xnqhpVEcaZq6VhLYC0kS7x16KLiPO74HAP0A8w5klmd1BMB2bV0HAIlmgioSU6aGgnsUyuMDUGJIfdHeYnmeNRAAz/McF20AiVX9fZRCKCCmRBQKpqM/3ugA/EOcoNhvcjy/sfYZADcEAJHMsZyRRHEKoYCsgzsUyiMDMA8gdCNIotRgt6qB510C0ESBVfY4GtoKWMOHhIJRAWhpGu8tmcMAZN1yIzRvtwBg6QqngijAFyF3TA0F8zGfcUwA4HtjX+VYCfZ9YpkwcQQgLAF4rqUZSBS6D6AiujuWRnzI8QC4kPriRF7ynASzjQOY9wlAvhV824UAEfK8DhVS6mtrWigQRnvMsQAYhwRPUuJ4Did9IgC8FZJgDbskd8fUKnEsdzwOACh64wRt81DkPmWjAODHOYCaFpJAWfFL7JH2sSET3TFsgpEK5VEAIN8bKJD0YXElzcTz9l3P9Sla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",
	orinNano: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAQAAAAC0CAMAAABMgAKDAAAACXBIWXMAAAAAAAAAAQCEeRdzAAADAFBMVEUAAAAAAAABAQEHBwcQEBAWFhUgIB8hJR8iIigiJB0jIx8kJiEnKS0sLCwxHF8zTFE0My88PT1GOHRGSEhHKoJHR0FHYGZKSkpMeGJOTk1UUk5XV1dYWFhbW1tbaGZfXlliUoZjY2NlZWVnZ2lra2trhU1sbGxwb3B3mlV5eXl+fn2AgICHr1+H0wWMi4yPj4+Tk5Oc3VehoaGjvIunp6aoqKixsbG7u7u/v7/AwMDHx8fHx8fHx8fS1dDo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6ejo6egA/wC7rb7nAAABAHRSTlP///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8AU/cHJQAAEABJREFUeJztnQlzo8iytjtsg0dC2GCGS7MNZrFpRLfE6JPQEiH//3/lL7OqgCoWWbIleSLuzTjjOO1erPcht0qq4Mf7/3L78d0f4Lvt/wB8z48Nre/5uV37FgBuEsaR/h0/uWvfAMBKohAs8a//o3vs+gDCJKQWJc7Vf3jXrg3Ar+SjxbFx5R/ftesCcKj3N5aEV/35PXZNAGYchx1LvCt+gh67IoAw6conqcC+3mfo2tUAeP3ySSr4zpJ4JQBWO/hbcRBc52P02FUA6FFP8LcQfFdJvAaAYNj7+VTwPSXx8gCcY+QTJ/iWknhpAEZf6RtE8A3d8YUBDJS+4Ti4ekm8KIC6741iZtHBYhBid2xe8hN17YIA7BiVJ0kc+p5jW2C27fqgEb91IA6umwouBkCPkzgJPUObSHe3tzc/0G5ubm/vpLGm20F0AELiXupD9dilAIRp5OrKXSUclFd2g7+6kzU7GMyPUXK9gdFlAPipp0konhPeMUm1wqEG8Xrd8SUA2Ikl3xwUf4eGDDQvHkBwrZJ4AQCRIR1Sf8fb7Z3qDCC40sDo7ABCG+R/rJyZBP9p/kAuuEpJPDMAL1QG5PdCkNDuJGOoPbhCSTwrADO1b1vy7+hXSZbH47EsSaJ2ZndqMNQgXTwVnBNAmGo/Wtcb/pNV3fYgpCO8zL5r6dAYCPLRZHe4JF62Oz4fAC+J1R+CepAv604IjV9zfaE1jANLk0QEsiQ7g43RZUviuQDYSRSpN5x4lK/Y/YU+jn1dZgjkygZ94LIDo/MAwJFPrN/c8WnuVraHl8JREuiceLSxf2ChdLnu+CwAcOQT260Ur4WHJwGJM+YJjGXt0ErxYgOjMwBgIx9ZBKB/OAmIA7WRjzXCOkTMv1A5+DIANvJJzFP1w1UNJ0w7NfXAn3StCxWDrwKoRj6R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",
	dgxSpark: "data:image/png;base64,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"
}, lc = [
	["agxThor", /thor/],
	["dgxSpark", /dgx|spark/],
	["agxOrin", /agx_orin|agx.*orin/],
	["orinNano", /orin_nano|nano/]
];
function uc(...e) {
	let t = (e.filter(Boolean).join(" ") ?? "").toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "_");
	if (t === "") return null;
	for (let [e, n] of lc) if (n.test(t)) return cc[e];
	return null;
}
var dc = 5, el = 4;
function tl(e) {
	if (e.image === void 0) return M;
	let t = Math.max(1, Math.min(e.units ?? 1, el));
	return t === 1 ? A`<img
      slot="start"
      src=${e.image}
      alt=""
      decoding="async"
      style=${"width:32px;height:auto;"}
    />` : A`<span
    slot="start"
    style=${`position:relative;display:block;width:32px;height:${27 + (t - 1) * dc}px;flex:none;align-self:center;`}
  >
    ${Array.from({ length: t }, (t, n) => ((t, n) => A`<img
      slot="start"
      src=${e.image}
      alt=""
      decoding="async"
      style=${`position:absolute;left:0;bottom:${t}px;width:32px;z-index:${n};`}
    />`)(n * dc, n + 1))}
  </span>`;
}
var nl = cc.dgxSpark;
function rl(e) {
	return A`<ha-combo-box-item>
    ${tl(e)}
    <span slot="headline">${e.primary}</span>
    ${e.secondary ? A`<span slot="supporting-text">${e.secondary}</span>` : M}
  </ha-combo-box-item>`;
}
function il(e) {
	return (t) => {
		let n = e.find((e) => e.id === t);
		return n === void 0 ? A`<span slot="headline">${t}</span>` : A`${tl(n)}
      <span slot="headline">${n.primary}</span>`;
	};
}
// src/editor-common.ts
var al = {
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
function ol(e) {
	return e.name !== void 0 && al[e.name] || e.name || "";
}
var sl = {
	gauges: "Order follows the selection; unselected stats hide",
	sections: "Only listed sections render (still gated on data existing)"
}, cl = (e, t = {}) => e.map((e) => ({
	value: e,
	label: t[e] ?? al[e] ?? e
})), ll = {
	none: "None",
	bars: "Bars",
	circles: "Circles",
	chips: "Chips"
}, ul = [
	"none",
	"bars",
	"circles",
	"chips"
].map((e) => ({
	value: e,
	label: ll[e]
})), dl = [{
	value: "left",
	label: "Left"
}, {
	value: "center",
	label: "Center"
}];
function eu(e, t, n) {
	if (Array.isArray(t)) return [...new Set(t)].filter((t) => e.includes(t));
	let r = t;
	if (n === void 0) return e.filter((e) => r?.[e] !== !1);
	let i = n.filter((t) => e.includes(t) && r?.[t] !== !1), a = e.filter((e) => !n.includes(e) && r?.[e] === !0);
	return [...i, ...a];
}
function tu(e, t) {
	return (Array.isArray(t) ? t : []).filter((t) => e.includes(t));
}
function nu(e, t) {
	let n = { ...e };
	for (let e of t) delete n[e];
	return n;
}
function ru(e) {
	return e === "center" ? { header: "center" } : {};
}
function iu(e) {
	delete e.header;
}
// src/editor-base.ts
var au = class extends F {
	static {
		this.styles = [os];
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
	setConfig(e) {
		this._config = {
			...this.defaults,
			...e
		}, this._draft = void 0, this.requestUpdate();
	}
	get config() {
		return this._config;
	}
	_fireChange(e) {
		let t = {
			...this._config,
			...e
		};
		this._config = t, this.requestUpdate(), this.dispatchEvent(new CustomEvent("config-changed", {
			detail: { config: t },
			bubbles: !0,
			composed: !0
		}));
	}
	firstUpdated(e) {
		super.firstUpdated(e), customElements.whenDefined("ha-form").then(() => this.requestUpdate());
	}
	_onFormValueChanged(e) {
		let t = e.detail?.value;
		t !== void 0 && (this._draft = t, this._fireChange(this.configFromForm(t)));
	}
	render() {
		return A`
      ${this.identityRow()}
      <ha-form
        .schema=${this._schemaFor()}
        .data=${this._draft ??= this.formData()}
        .hass=${this._hass}
        .computeLabel=${ol}
        .computeHelper=${this.computeHelper}
        @value-changed=${this._onFormValueChanged}
      ></ha-form>
    `;
	}
	identityRow() {
		return M;
	}
}, 
// src/registry-binding.ts
ou = class {
	constructor(e, t) {
		this._generation = 0, e.addController(this), this._host = e, this._getHass = t;
	}
	get registry() {
		return this._registry;
	}
	hostUpdate() {
		let e = this._getHass();
		if (e === void 0) return;
		let t = e.connection ?? e;
		if (t === this._connection) return;
		this._connection = t;
		let n = ++this._generation;
		cs(e).then((t) => {
			n === this._generation && (t === null ? e.callWS !== void 0 && (this._connection = void 0) : (this._registry = t, this._host.requestUpdate()));
		});
	}
}, 
// src/cluster-editor.ts
su = { type: er }, cu = cl(tr, { fan: "Fan" }), lu = cl(ar), uu = class extends au {
	constructor() {
		super({ ...su }), this._registry = new ou(this, () => this._hass), this._pickerItems = () => this._identityItems(), this._pickerRows = (e) => rl(e), this._pickerValue = (e) => il(this._identityItems())(e), this._onPick = (e) => {
			let t = e.detail;
			if (!t) return;
			let n = t.value;
			this._fireChange({ cluster: typeof n == "string" && n !== "" ? n : "" });
		}, this.computeHelper = (e) => {
			if (e.name === "gauges") return sl.gauges;
			if (e.name === "sections") return sl.sections;
		};
	}
	_identityItems() {
		if (this._hass === void 0) return [];
		let e = (e) => Q(this._hass.devices).filter((t) => t.via_device_id === e).length || 1;
		return sc(this._hass, this._registry.registry).map((t) => ({
			id: t.id,
			primary: t.name_by_user || t.name || t.id,
			secondary: `${e(t.id)} member${e(t.id) === 1 ? "" : "s"}`,
			image: nl,
			units: e(t.id)
		})).sort((e, t) => e.primary.localeCompare(t.primary));
	}
	identityRow() {
		return A`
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
		return this._schema === void 0 && (this._schema = [
			{
				type: "grid",
				name: "",
				flatten: !0,
				schema: [{
					name: "name",
					selector: { text: {} }
				}]
			},
			{
				type: "grid",
				name: "",
				flatten: !0,
				schema: [{
					name: "stats",
					selector: { select: {
						mode: "dropdown",
						options: ul
					} }
				}, {
					name: "header",
					selector: { select: {
						mode: "dropdown",
						options: [...dl]
					} }
				}]
			},
			{
				type: "expandable",
				title: "Hero stats",
				schema: [{
					name: "gauges",
					selector: { select: {
						multiple: !0,
						mode: "dropdown",
						options: cu
					} }
				}]
			},
			{
				type: "expandable",
				title: "Sections",
				schema: [{
					name: "sections",
					selector: { select: {
						multiple: !0,
						mode: "dropdown",
						options: lu
					} }
				}]
			},
			{
				name: "image_plate",
				selector: { boolean: {} }
			},
			{
				name: "accent",
				selector: { text: {} }
			}
		]), this._schema;
	}
	formData() {
		let e = this._config;
		return {
			name: e.name,
			header: q(e),
			stats: ca(e),
			gauges: eu(tr, e.gauges, ur),
			sections: function(e, t) {
				return Array.isArray(e.sections) || e.panels?.interconnect !== !0 || t.includes("members") ? t : ["members", ...t];
			}(e, eu(ar, e.sections ?? e.panels)),
			image_plate: e.image_plate === !0,
			accent: e.accent
		};
	}
	configFromForm(e) {
		let t = this._config.variant, n = this._config.compact, r = nu(this._config, du), i = q({ header: e.header });
		return i !== "center" && iu(r), this._config = r, {
			name: e.name,
			...ru(i),
			stats: ca({
				stats: e.stats,
				variant: t,
				compact: n
			}),
			gauges: tu(tr, e.gauges),
			sections: tu(ar, e.sections),
			image_plate: e.image_plate === !0,
			accent: e.accent
		};
	}
}, du = [
	"variant",
	"panels",
	"compact"
];
customElements.define(dn, uu);
// src/card-base.ts
var ed = class extends F {
	static {
		this.properties = {
			_hass: { attribute: !1 },
			_config: { state: !0 },
			_menuOpen: { state: !0 }
		};
	}
	static {
		this.styles = [da];
	}
	constructor(e) {
		super(), this._menuOpen = !1, this._onConfigChanged = (e) => {
			let { config: t } = e.detail ?? {};
			t !== void 0 && this.setConfig(t);
		}, this._onDocPointerDown = (e) => {
			if (!this._menuOpen) return;
			let t = e.composedPath(), n = this.renderRoot.querySelector(".menu"), r = this.renderRoot.querySelector(".menu-btn");
			n !== null && t.includes(n) || r !== null && t.includes(r) || (this._menuOpen = !1);
		}, this._config = { ...e };
	}
	set hass(e) {
		this._hass = e;
	}
	get hass() {
		return this._hass;
	}
	setConfig(e) {
		let t = { ...e };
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
		return e === void 0 ? null : z(e.state);
	}
	_panelState(e) {
		return {
			open: function(e, t) {
				try {
					let n = window.localStorage.getItem(`jolt-card:${e ?? ""}:${t}`);
					return n === "open" || n !== "closed" && null;
				} catch {
					return null;
				}
			}(this.panelScope, e) ?? void 0,
			onToggle: (t) => function(e, t, n) {
				try {
					window.localStorage.setItem(`jolt-card:${e ?? ""}:${t}`, n ? "open" : "closed");
				} catch {}
			}(this.panelScope, e, t)
		};
	}
	_moreInfo(e) {
		e !== void 0 && this.dispatchEvent(new CustomEvent("hass-more-info", {
			detail: { entityId: e },
			bubbles: !0,
			composed: !0
		}));
	}
	_devicePage(e) {
		window.history.pushState(null, "", `/config/devices/device/${e}`), window.dispatchEvent(new CustomEvent("location-changed"));
	}
	get _heroStyle() {
		return ca(this._config);
	}
	get _variant() {
		return la(this._heroStyle);
	}
};
// src/jolt-cluster-card.ts
function td(e, t) {
	let n = Object.entries(e), r = t.hostname === void 0 ? [] : n.filter(([, e]) => e.hostname === t.hostname);
	if (r.length === 1) return r[0][1];
	if (r.length > 1) {
		let e = r.filter(([e]) => e.startsWith(t.title));
		if (e.length === 1) return e[0][1];
	}
	let i = n.filter(([e]) => e.startsWith(t.title));
	return i.length === 1 ? i[0][1] : void 0;
}
function nd(e) {
	return [e.title.replace(/^NVIDIA\s+/, ""), e.hostname].filter((e) => e !== void 0).join(" · ");
}
function rd(e, t, n, r, i, a, o) {
	return A`<button
    type="button"
    class="row"
    title=${i}
    data-entity-id=${r.entity_id}
    aria-label=${a}
    @click=${o}
  >
    <span class="rcol">
      <span class="rlabel">${e}</span>
      ${n === null ? M : A`<span class="sub">${n}</span>`}
    </span>
    <span class="rval mono">${t}</span>
  </button>`;
}
var id = class extends ed {
	constructor() {
		super({ type: er }), this._registry = new ou(this, () => this._hass);
	}
	get cardType() {
		return er;
	}
	get panelScope() {
		return this._config.cluster;
	}
	getCardSize() {
		return {
			compact: 2,
			chip: 4,
			detailed: 5
		}[la(this._heroStyle)];
	}
	static async getConfigElement() {
		return document.createElement(dn);
	}
	static getStubConfig(e) {
		let t = { type: er };
		if (e !== void 0) {
			let [n] = sc(e);
			n !== void 0 && (t.cluster = n.id);
		}
		return t;
	}
	_resolved() {
		return this._hass === void 0 || this._config.cluster === void 0 ? null : function(e, t, n) {
			let r = Q(e.devices), i = r.find((e) => e.id === t), a = rc(e, t, n);
			if (i === void 0 && a.length === 0) return null;
			let o = {
				clusterDeviceId: t,
				device: i,
				title: i?.name_by_user || i?.name || t,
				members: []
			};
			for (let t of a) {
				let n = e.states[t.entity_id];
				if (n === void 0) continue;
				let r = oc(t.unique_id);
				if (r === null) continue;
				let i = t.entity_id.split(".")[0], a = sr;
				i === "sensor" ? r === a.cpu && !o.cpu ? o.cpu = n : r === a.gpu && !o.gpu ? o.gpu = n : r === a.memoryUsed && !o.memory ? o.memory = n : r === a.powerTotal && !o.power ? o.power = n : r === a.power && !o.gpuPower ? o.gpuPower = n : r === a.powerCpu && !o.cpuPower ? o.cpuPower = n : r === a.gpuTemperature && !o.gpuTemperature ? o.gpuTemperature = n : r === a.cpuTemperature && !o.cpuTemperature ? o.cpuTemperature = n : r === a.maxTemperature && !o.maxTemperature ? o.maxTemperature = n : r === a.fanRpm && !o.fanRpm ? o.fanRpm = n : r === a.fanPercent && !o.fanPercent ? o.fanPercent = n : r === a.interconnectSpeed && !o.interconnectSpeed ? o.interconnectSpeed = n : r === a.membersDataRate && !o.membersDataRate ? o.membersDataRate = n : r === a.membersOnline && !o.membersOnline ? o.membersOnline = n : r === a.interconnect && !o.interconnect && (o.interconnect = n) : i === "button" ? r === "restart" && !o.restart ? o.restart = n : r === "shutdown" && !o.shutdown ? o.shutdown = n : r === "suspend" && !o.suspend && (o.suspend = n) : i === "binary_sensor" && r === a.degraded && !o.degraded && (o.degraded = n);
			}
			return o.members = r.filter((e) => e.via_device_id === t).map((t) => {
				let r = ac(e, t.id, n), i = r?.agentConnected?.entity_id ?? rc(e, t.id, n)[0]?.entity_id;
				return {
					deviceId: t.id,
					title: r?.title ?? (t.name_by_user || t.name || t.id),
					online: r?.online ?? null,
					moreInfoEntity: i,
					power: r?.power,
					gpuClock: r?.gpuClockSelect,
					hostname: r?.hostname?.state,
					dropCache: r?.dropCache,
					inferenceServers: r?.inferenceServers ?? []
				};
			}).sort((e, t) => e.title.localeCompare(t.title)), o;
		}(this._hass, this._config.cluster, this._registry.registry);
	}
	_displayedPowerEntity(e) {
		return this._finite(e.power) === null ? this._finite(e.gpuPower) === null ? e.power ?? e.gpuPower : e.gpuPower : e.power;
	}
	_heroAvailable(e) {
		let t = e.members.flatMap((e) => e.inferenceServers ?? []);
		return [
			e.cpu === void 0 ? null : "cpu",
			e.gpu === void 0 ? null : "gpu",
			e.memory === void 0 ? null : "memory",
			e.power !== void 0 || e.gpuPower !== void 0 ? "power" : null,
			e.fanPercent !== void 0 || e.fanRpm !== void 0 ? "fan" : null,
			e.gpuTemperature === void 0 ? null : "gpu_temp",
			e.cpuTemperature === void 0 ? null : "cpu_temp",
			$(t, "prefill") === null ? null : "prefill",
			$(t, "decode") === null ? null : "decode"
		].filter((e) => e !== null);
	}
	_tempScale(e) {
		let t = null;
		for (let n of ["max_temp_c", "crit_temp_c"]) {
			let r = z(e.attributes[n]);
			r !== null && r > 0 && (t === null || r > t) && (t = r);
		}
		return {
			scale: t ?? 100,
			declared: t !== null
		};
	}
	_hasNumericData(e) {
		return e === void 0 ? !1 : this._finite(e) !== null || R(e.attributes, "min") !== null || R(e.attributes, "max") !== null;
	}
	_range(e, t) {
		if (e === void 0) return null;
		let n = R(e.attributes, "min"), r = R(e.attributes, "max");
		return n === null || r === null ? null : `${Math.round(n)}–${t(r)}`;
	}
	_fmtRpm(e) {
		return e === null ? "—" : `${Math.round(e)} RPM`;
	}
	_cpuTemperatureSoc(e) {
		let t = e?.attributes.per_member;
		if (typeof t != "object" || !t || Array.isArray(t)) return !1;
		for (let e of Object.values(t)) if (typeof e == "object" && e && e.source === "soc") return !0;
		return !1;
	}
	_powerEnvelope(e) {
		let t = 0;
		for (let n of e.members) {
			let e = n.power === void 0 ? null : R(n.power.attributes, "max_power_w");
			e !== null && e > 0 && (t += e);
		}
		return t > 0 ? t : 240;
	}
	_offlineMembers(e) {
		let t = e.membersOnline?.attributes.offline, n = new Set(Array.isArray(t) ? t.filter((e) => typeof e == "string") : []);
		return e.members.filter((e) => e.online === !1 || n.has(e.title));
	}
	_menu(e) {
		if (!this._menuOpen) return M;
		let t = (e) => {
			e !== void 0 && this._hass?.callService("button", "press", { entity_id: e });
		}, n = e.members.filter((e) => e.dropCache !== void 0);
		return as([
			[{
				icon: J.devices,
				label: "Device Page",
				action: () => this._devicePage(e.clusterDeviceId)
			}],
			n.length > 0 ? [{
				icon: J.cache,
				label: "Clear Cache",
				action: () => {
					for (let e of n) t(e.dropCache?.entity_id);
				}
			}] : [],
			[
				e.shutdown === void 0 ? null : {
					icon: J.power,
					label: "Shutdown",
					action: () => t(e.shutdown?.entity_id)
				},
				e.suspend === void 0 ? null : {
					icon: J.powerSleep,
					label: "Suspend",
					action: () => t(e.suspend?.entity_id)
				},
				e.restart === void 0 ? null : {
					icon: J.restart,
					label: "Restart",
					action: () => t(e.restart?.entity_id)
				}
			].filter((e) => e !== null)
		], () => {
			this._menuOpen = !1;
		});
	}
	_status(e) {
		let t = e.degraded?.state === "on", n = e.membersOnline === void 0 ? "idle" : t ? "alert" : "live", r = e.membersOnline?.state, i = /^\d+\/\d+$/.test(r ?? "") ? `${r} active` : e.members.length > 0 ? `${e.members.filter((e) => e.online === !0).length}/${e.members.length} active` : "—", a = e.membersOnline;
		return A`<div class="status">
      <span class="sr-only" role="status">${i}</span>
      ${a === void 0 ? A`<span class="dot ${n}" aria-hidden="true"></span>${i}` : A`<button
            type="button"
            class="status-activate"
            data-entity-id=${a.entity_id}
            aria-label=${`Members online: ${i} — open details`}
            @click=${() => this._moreInfo(a.entity_id)}
          >
            <span class="dot ${n}" aria-hidden="true"></span>${i}
          </button>`}
    </div>`;
	}
	_banner(e) {
		if (e.degraded?.state !== "on") return M;
		let t = this._offlineMembers(e), n = t.map((e) => B(e.title, 24)), r = n.length > 0 ? `${n.length} offline: ${n.join(", ")}` : "cluster degraded", i = t.find((e) => e.moreInfoEntity !== void 0)?.moreInfoEntity;
		return A`<div class="banner">
      <span class="sr-only" role="status">⚠ ${r}</span>
      <button
        type="button"
        ?disabled=${i === void 0}
        data-entity-id=${i ?? M}
        title=${i === void 0 ? "" : "Open the offline member"}
        aria-label=${`Open offline member details: ⚠ ${r}`}
        @click=${() => this._moreInfo(i)}
      >
        ⚠ ${r}
      </button>
    </div>`;
	}
	_gauge(e, t, n) {
		switch (e) {
			case "cpu": {
				let n = t.cpu;
				if (n === void 0) return;
				let r = this._finite(n);
				return {
					key: e,
					label: "CPU",
					value: V(r),
					fraction: r === null ? null : r / 100,
					title: Z.cpu,
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "gpu": {
				let n = t.gpu;
				if (n === void 0) return;
				let r = this._finite(n);
				return {
					key: e,
					label: "GPU",
					value: V(r),
					fraction: r === null ? null : r / 100,
					title: Z.gpu,
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "memory": {
				let r = t.memory;
				if (r === void 0) return;
				let i = this._finite(r), a = R(r.attributes, "total_gib"), o = R(r.attributes, "percent"), s = o === null ? i !== null && a !== null && a > 0 ? i / a : null : o / 100;
				return {
					key: e,
					label: "RAM",
					value: n === "circles" ? V(s === null ? null : s * 100) : ni(i, a),
					fraction: s,
					title: Z.memory,
					entityId: r.entity_id,
					onClick: () => this._moreInfo(r.entity_id)
				};
			}
			case "fan": {
				let n = this._finite(t.fanPercent), r = this._finite(t.fanRpm), i = n === null ? r === null ? t.fanPercent ?? t.fanRpm : t.fanRpm : t.fanPercent;
				return i === void 0 ? void 0 : {
					key: e,
					label: "FAN",
					value: n === null ? r === null ? "—" : this._fmtRpm(r) : V(n),
					fraction: n === null ? null : n / 100,
					title: n === null ? r === null ? "Cluster fan aggregate is unavailable" : "Cluster fan RPM median across live members" : "Cluster fan duty median across live members",
					entityId: i.entity_id,
					onClick: () => this._moreInfo(i.entity_id)
				};
			}
			case "gpu_temp":
			case "cpu_temp": {
				let n = e === "gpu_temp" ? t.gpuTemperature : t.cpuTemperature;
				if (n === void 0) return;
				let r = this._finite(n), { scale: i, declared: a } = this._tempScale(n);
				return {
					key: e,
					label: e === "gpu_temp" ? "GPU TEMP" : "CPU TEMP",
					value: U(r),
					fraction: r === null ? null : Math.max(0, Math.min(1, r / i)),
					title: `${e === "gpu_temp" ? Z.gpuTemp : Z.cpuTemp} — cluster aggregate, scaled to ${a ? `${i} °C aggregate limit` : "the 100 °C fallback (no limit reported)"}`,
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "prefill":
			case "decode": {
				let n = $(t.members.flatMap((e) => e.inferenceServers ?? []), e);
				return n === null ? void 0 : {
					key: e,
					label: e === "prefill" ? "PREFILL" : "DECODE",
					value: `${n.toFixed(1)} tok/s`,
					fraction: null,
					title: e === "prefill" ? Z.prefill : Z.decode
				};
			}
			default: {
				let e = this._finite(t.power) ?? this._finite(t.gpuPower);
				if (e === void 0) return;
				let n = this._displayedPowerEntity(t);
				return {
					key: "power",
					label: "PWR",
					value: H(e),
					fraction: e === null ? null : e / this._powerEnvelope(t),
					title: "Summed onboard module/GPU power across member devices (not wall power)",
					entityId: n?.entity_id,
					onClick: () => this._moreInfo(n?.entity_id)
				};
			}
		}
	}
	_heroBody(e, t) {
		return ts(ua(this._config.gauges, tr, this._heroAvailable(e)).map((n) => this._gauge(n, e, t)).filter((e) => e !== void 0), t);
	}
	_onMemberClockChange(e, t) {
		if (e.gpuClock === void 0) return;
		let n = t.target.value;
		this._hass?.callService("select", "select_option", {
			entity_id: e.gpuClock.entity_id,
			option: n
		});
	}
	_panels(e) {
		let t = (e) => K(e, this._config), n = Array.isArray(this._config.sections) ? t("members") || t("interconnect") : t("members") || this._config.panels?.interconnect === !0, r = [];
		if (e.members.length > 0 && n) {
			let t = new Set(this._offlineMembers(e).map((e) => e.deviceId)), n = e.interconnect ? e.interconnect.attributes ?? {} : {}, i = e.members.map((e) => {
				let r = t.has(e.deviceId), i = td(n, e), a = i?.state === "up", o = Array.isArray(i?.links) ? i.links : [], s = o[0] ?? {}, c = typeof s.ib_device == "string" ? s.ib_device : void 0, l = typeof s.fw_ver == "string" ? s.fw_ver : void 0, u = typeof i?.speed_mbps == "number" ? i.speed_mbps : void 0, d = c !== void 0 || l !== void 0 ? [c, l === void 0 ? null : `fw ${l}`].filter((e) => e !== null).join(" · ") : o.length > 0 ? "link details pending agent upgrade" : "no link data", f = r ? "alert" : e.online === !0 || a ? "live" : "idle", p = A`<span class="rcol">
            <span class="rlabel">${nd(e)}</span>
            <span class="sub">${d}</span>
          </span>
          <span class="rval mono">${u === void 0 ? a ? "link?" : "—" : `${Math.round(u / 1e3)} Gb`}</span>`, m = i === void 0 ? "Cluster member status; opens this member's details" : "Fabric link state from the agent's read-only sysfs probe; opens this member's details";
				return e.moreInfoEntity === void 0 ? A`<div class="row" title=${m} data-member=${e.deviceId}>
              <span class=${`dot ${f}`} aria-hidden="true"></span>${p}
            </div>` : A`<button
              type="button"
              class="row"
              title=${m}
              data-member=${e.deviceId}
              data-entity-id=${e.moreInfoEntity}
              @click=${() => this._moreInfo(e.moreInfoEntity)}
            >
              <span class=${`dot ${f}`} aria-hidden="true"></span>${p}
            </button>`;
			});
			r.push(Y("members", J.devices, "Members", `${e.members.length} devices`, A`${i}`, void 0, this._panelState("members").open, this._panelState("members").onToggle));
		}
		let i = this._finite(e.gpuPower), a = this._finite(e.cpuPower), o = this._finite(e.power) ?? i, s = this._displayedPowerEntity(e), c = [];
		if (s !== void 0 && c.push(X("Total power", H(o), () => this._moreInfo(s.entity_id), void 0, "Summed onboard module/GPU power across member devices (not wall power) — opens the displayed aggregate power entity", s.entity_id, "Open onboard power aggregate details")), i !== null && e.gpuPower !== void 0) {
			let t = e.gpuPower;
			c.push(X("GPU power", H(i), () => this._moreInfo(t.entity_id), void 0, "Aggregate GPU-rail power across member devices — opens the gpu_power aggregate", t.entity_id, "Open GPU power aggregate details"));
		}
		if (a !== null && e.cpuPower !== void 0) {
			let t = e.cpuPower;
			c.push(X("CPU power", H(a), () => this._moreInfo(t.entity_id), void 0, "Aggregate CPU-rail power across member devices — opens the cpu_power aggregate", t.entity_id, "Open CPU power aggregate details"));
		}
		if (c.length > 0 && t("power")) {
			let e = H(o), t = s === void 0 ? void 0 : {
				entityId: s.entity_id,
				title: "Summed onboard module/GPU power across member devices (not wall power) — opens the displayed aggregate power entity",
				ariaLabel: `Open onboard power aggregate details: ${e}`,
				onClick: () => this._moreInfo(s.entity_id)
			};
			r.push(Y("power", J.power, "Power", e, c.length > 1 ? c : c[0], void 0, this._panelState("power").open, this._panelState("power").onToggle, t));
		}
		let l = e.members.filter((e) => e.gpuClock !== void 0);
		if (l.length > 0 && t("clocks")) {
			let t = new Set(this._offlineMembers(e).map((e) => e.deviceId)), n = l.filter((e) => e.gpuClock.state !== "default").length, i = l.map((e) => {
				let n = t.has(e.deviceId) ? "alert" : e.online === !0 ? "live" : "idle", r = e.gpuClock.attributes.options ?? [], i = nd(e), a = e.gpuClock;
				return A`<div class="row" title=${Z.gpuClock}>
          <span class="dot ${n}" aria-hidden="true"></span>
          <button
            type="button"
            class="rlabel"
            data-entity-id=${a?.entity_id ?? M}
            aria-label=${`Open details for ${i} GPU clock limit`}
            @click=${() => this._moreInfo(a?.entity_id)}
          >${i}</button>
          <select
            class="inline-select"
            aria-label=${`${i} GPU clock limit`}
            ?disabled=${e.online === !1}
            @change=${(t) => this._onMemberClockChange(e, t)}
          >
            ${r.map((e) => A`<option
                  value=${e}
                  ?selected=${e === a?.state}
                >
                  ${B(ss(e), 24)}
                </option>`)}
          </select>
        </div>`;
			});
			r.push(Y("clocks", J.clock, "Clocks", n > 0 ? `${n} capped` : "—", A`${i}`, void 0, this._panelState("clocks").open, this._panelState("clocks").onToggle));
		}
		let u = this._temperaturePanel(e);
		u !== M && r.push(u);
		let d = this._fanPanel(e);
		d !== M && r.push(d);
		let f = this._inference(e);
		f !== M && r.push(f);
		let p = e.membersDataRate;
		if (p !== void 0 && t("diagnostics")) {
			let t = p.attributes ?? {}, n = e.members.map((e) => {
				let n = td(t, e)?.gib_s;
				return X(nd(e), n == null ? "—" : `${n} GiB/s`, () => this._moreInfo(p.entity_id), void 0, "Per-member fabric throughput from the members_data_rate aggregate — opens the aggregate entity (state is the slowest link)", p.entity_id, `Open members_data_rate aggregate details for ${nd(e)}`);
			}), i = B(p.state, 24);
			r.push(Y("diagnostics", J.activity, "Diagnostics", i, A`${n}`, void 0, this._panelState("diagnostics").open, this._panelState("diagnostics").onToggle, {
				entityId: p.entity_id,
				title: "Per-member fabric throughput aggregate; the entity state is the slowest link — opens the members_data_rate entity",
				ariaLabel: `Open members_data_rate details: ${i}`,
				onClick: () => this._moreInfo(p.entity_id)
			}));
		}
		return r.length > 0 ? A`${r}` : M;
	}
	_temperaturePanel(e) {
		if (!K("temperature", this._config)) return M;
		let t = e.gpuTemperature, n = e.cpuTemperature, r = e.maxTemperature, i = [
			t,
			n,
			r
		].filter((e) => e !== void 0);
		if (i.length === 0 || i.every((e) => !this._hasNumericData(e))) return M;
		let a = [];
		if (t !== void 0) {
			let e = U(this._finite(t));
			a.push(rd("GPU temperature", e, this._range(t, U), t, "Cluster GPU temperature median across live members — opens the gpu_temperature aggregate", `Open GPU temperature aggregate details: ${e}`, () => this._moreInfo(t.entity_id)));
		}
		if (n !== void 0) {
			let e = this._cpuTemperatureSoc(n), t = U(this._finite(n)), r = this._range(n, U), i = e && r !== null ? `${r} · SoC source` : e ? "SoC source" : r;
			a.push(rd(e ? "CPU/SoC temperature" : "CPU temperature", t, i, n, e ? `${Z.socTemp} — opens the cpu_temperature aggregate` : "Cluster CPU temperature median across live members — opens the cpu_temperature aggregate", `Open ${e ? "CPU/SoC" : "CPU"} temperature aggregate details: ${t}`, () => this._moreInfo(n.entity_id)));
		}
		if (r !== void 0) {
			let e = U(this._finite(r));
			a.push(rd("Max temperature", e, this._range(r, U), r, "Hottest zone reading across live members — opens the max_temperature aggregate", `Open max temperature aggregate details: ${e}`, () => this._moreInfo(r.entity_id)));
		}
		let o = r ?? t ?? n, s = U(this._finite(o));
		return Y("temperature", J.thermometer, "Temperature", s, A`${a}`, void 0, this._panelState("temperature").open, this._panelState("temperature").onToggle, o === void 0 ? void 0 : {
			entityId: o.entity_id,
			title: "Cluster temperature aggregate — opens the displayed aggregate entity",
			ariaLabel: `Open temperature aggregate details: ${s}`,
			onClick: () => this._moreInfo(o.entity_id)
		});
	}
	_fanPanel(e) {
		if (!K("fan", this._config)) return M;
		let t = e.fanRpm, n = e.fanPercent, r = [t, n].filter((e) => e !== void 0);
		if (r.length === 0 || r.every((e) => !this._hasNumericData(e))) return M;
		let i = [];
		if (t !== void 0) {
			let e = this._fmtRpm(this._finite(t));
			i.push(rd("Fan RPM", e, this._range(t, (e) => this._fmtRpm(e)), t, "Cluster fan RPM median across live members — opens the fan_rpm aggregate", `Open fan RPM aggregate details: ${e}`, () => this._moreInfo(t.entity_id)));
		}
		if (n !== void 0) {
			let e = V(this._finite(n));
			i.push(rd("Fan duty", e, this._range(n, V), n, "Cluster fan duty median across live members — opens the fan_percent aggregate", `Open fan duty aggregate details: ${e}`, () => this._moreInfo(n.entity_id)));
		}
		let a = this._finite(n), o = this._finite(t), s = n !== void 0 && a !== null ? n : t !== void 0 && o !== null ? t : n ?? t, c = s === n && n !== void 0 ? V(a) : this._fmtRpm(o);
		return Y("fan", J.fan, "Fan & Cooling", c, A`${i}`, void 0, this._panelState("fan").open, this._panelState("fan").onToggle, s === void 0 ? void 0 : {
			entityId: s.entity_id,
			title: "Cluster fan aggregate — opens the displayed aggregate entity",
			ariaLabel: `Open fan aggregate details: ${c}`,
			onClick: () => this._moreInfo(s.entity_id)
		});
	}
	_inference(e) {
		if (!K("inference", this._config)) return M;
		let t = [];
		for (let n of e.members) for (let e of n.inferenceServers ?? []) t.push({
			member: n,
			server: e
		});
		if (t.length === 0) return M;
		let n = this._panelState("inference"), r = t.map(({ member: e, server: t }) => {
			let n = to(t), r = A`<span class="sub">
          ${[nd(e), n.subText].filter((e) => e !== null && e !== "").join(" · ")}${n.priced ? A`<span class="priced" title="pricing known">
                \u00b7\u00a0priced
              </span>` : M}
        </span>`;
			return A`<button
        type="button"
        class="row inf-row"
        data-server="${t.kind}:${t.port}"
        data-member=${e.deviceId}
        data-entity-id=${t.state.entity_id}
        @click=${() => this._moreInfo(t.state.entity_id)}
      >
        <span class="rlabel">
          <span class="dot ${n.dot}" aria-hidden="true"></span>
          <span class="panel-icon">${I(eo(t.kind))}</span>
          ${t.kind} · ${t.port}
        </span>
        <span class="rval mono">${n.live ? n.valueText : "—"}</span>
        ${r}
      </button>`;
		});
		return Y("inference", J.server, "Inference", `${t.length} server${t.length === 1 ? "" : "s"}`, A`${r}`, void 0, n.open, n.onToggle);
	}
	_head(e, t) {
		let n = this._heroStyle, r = this._config.image_plate !== !0, i = this._config.name ?? e.title, a = e.clusterDeviceId, o = (e) => this._devicePage(e);
		return q(this._config) === "center" ? A`<div class="head center">
        <div class="hero-col" data-hero-media>${no(a, i, e.members.length > 0 ? so(cc.dgxSpark, e.members.length, !0, r, !0) : io(J.devices, !1, r), o)}</div>
        ${ro(a, i, B(i), o, !0)}
        <div data-hero-meta>${this._status(e)}</div>
        ${n === "chips" ? this._heroBody(e, "chips") : M}
        ${is(() => this._toggleMenu(), this._menuOpen)}
        ${this._menu(e)}
      </div>` : A`<div class="head">
        ${no(a, i, e.members.length > 0 ? so(cc.dgxSpark, e.members.length, !0, r) : io(J.devices, t === "chip", r), o)}
        <div class="meta">
          ${ro(a, i, B(i), o)}
          ${this._status(e)}
        </div>
        ${n === "chips" ? this._heroBody(e, "chips") : M}
        ${is(() => this._toggleMenu(), this._menuOpen)}
        ${this._menu(e)}
      </div>`;
	}
	render() {
		let e = this._variant;
		if (this._config.cluster === void 0 || this._config.cluster === "") return A`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Configure the Jetson cluster card: pick a cluster device in the
          editor.
        </div>
      </ha-card>`;
		let t = this._resolved();
		if (t === null) return A`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Cluster “${B(this._config.cluster)}” not found.
        </div>
      </ha-card>`;
		let n = t.degraded?.state === "on" ? "is-offline" : t.membersOnline === void 0 ? "" : "is-on", r = this._config.accent === void 0 || this._config.accent === "" ? M : `--jolt-accent: ${this._config.accent}`;
		return A`<ha-card
      class=${`card ${e} ${n}${this._menuOpen ? " menu-open" : ""}`}
      data-variant=${e}
      data-header=${q(this._config)}
      style=${r === M ? "" : r}
    >
      ${this._head(t, e)}
      ${this._heroStyle === "bars" || this._heroStyle === "circles" ? this._heroBody(t, this._heroStyle) : M}
      ${this._banner(t)}
      ${this._panels(t)}
    </ha-card>`;
	}
};
if (customElements.define(un, id), typeof window < "u") {
	let e = {
		type: un,
		name: "Jolt Cluster Card",
		description: "DGX Spark cluster summary for the Jetson integration",
		preview: !0
	};
	window.customCards = window.customCards ?? [], window.customCards.some((t) => t.type === e.type) || window.customCards.push(e);
}
// src/editor.ts
var ad = { type: ln }, od = cl(lr, { fan: "Fan" }), sd = cl(ir), cd = ea.map((e) => ({
	value: String(e),
	label: e < 24 ? `${e} h` : `${e / 24} d`
})), ld = na.map((e) => ({
	value: e,
	label: e === "balanced" ? "Balanced (default)" : e === "full" ? "Full (every point)" : e.charAt(0).toUpperCase() + e.slice(1)
}));
function ud(e, t = {}) {
	let n = [{
		name: "chart_density",
		selector: { select: {
			mode: "dropdown",
			options: ld
		} }
	}];
	for (let r of L) n.push({
		name: `chart_${r}`,
		selector: { boolean: {} }
	}), t[r] === !0 && n.push({
		name: `chart_${r}_entity`,
		selector: { entity: { include_entities: e[r] ?? [] } }
	}, {
		name: `chart_${r}_hours`,
		selector: { select: {
			mode: "dropdown",
			options: cd
		} }
	});
	return [
		{
			type: "grid",
			name: "",
			flatten: !0,
			schema: [{
				name: "name",
				selector: { text: {} }
			}]
		},
		{
			type: "grid",
			name: "",
			flatten: !0,
			schema: [{
				name: "stats",
				selector: { select: {
					mode: "dropdown",
					options: ul
				} }
			}, {
				name: "header",
				selector: { select: {
					mode: "dropdown",
					options: [...dl]
				} }
			}]
		},
		{
			type: "expandable",
			title: "Hero stats",
			schema: [{
				name: "gauges",
				selector: { select: {
					multiple: !0,
					mode: "dropdown",
					options: od
				} }
			}]
		},
		{
			type: "expandable",
			title: "Sections",
			schema: [{
				name: "sections",
				selector: { select: {
					multiple: !0,
					options: sd
				} }
			}]
		},
		{
			type: "expandable",
			name: "charts",
			title: "Section charts",
			schema: n
		},
		{
			name: "image_plate",
			selector: { boolean: {} }
		},
		{
			name: "accent",
			selector: { text: {} }
		}
	];
}
var dd = class extends au {
	constructor() {
		super({ ...ad }), this._registry = new ou(this, () => this._hass), this._pickerItems = () => this._identityItems(), this._pickerRows = (e) => rl(e), this._pickerValue = (e) => il(this._identityItems())(e), this._onPick = (e) => {
			let t = e.detail;
			if (!t) return;
			let n = t.value;
			this._fireChange({ device: typeof n == "string" && n !== "" ? n : "" });
		}, this.computeHelper = (e) => {
			if (e.name === "gauges") return sl.gauges;
			if (e.name === "sections") return sl.sections;
			if (e.name?.endsWith("_entity")) return "Blank: the section's default sensor";
			if (e.name?.endsWith("_hours")) return "History window the sparkline fetches";
		};
	}
	_identityItems() {
		if (this._hass === void 0) return [];
		let e = new Set(sc(this._hass, this._registry.registry).map((e) => e.id));
		return ic(this._hass, this._registry.registry).filter((t) => !e.has(t.id)).map((e) => {
			let t = e.name_by_user || e.name || e.id;
			return {
				id: e.id,
				primary: t,
				secondary: e.model ?? void 0,
				image: uc(e.name, e.model) ?? void 0
			};
		}).sort((e, t) => e.primary.localeCompare(t.primary));
	}
	identityRow() {
		return A`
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
		return L.map((n) => `${+(e[n] === !0)}:${JSON.stringify(t[n] ?? [])}`).join("|");
	}
	_schemaFor() {
		let e = this._config.device, t = this._hass, n = e === void 0 || e === "" || t === void 0 ? {} : Object.fromEntries(L.map((n) => [n, function(e, t, n, r) {
			let i = /^(w|kw|mw)$/i, a = /^(hz|khz|mhz|ghz|thz)$/i, o = /^(v|mv|kv)$/i, s = /(?:^|_)(?:engine_[a-z0-9_]+_load|codec_[a-z0-9_]+_utilization)$/i, c = /(?:^|_)llm_.+_tokens_per_second$/i;
			return (Q(e.entities).length > 0 ? rc(e, t) : r === void 0 ? [] : rc(e, t, r)).filter((t) => {
				let r = t.entity_id.split(".")[0], l = e.states[t.entity_id]?.attributes ?? {}, u = typeof l.device_class == "string" ? l.device_class : "", d = typeof l.unit_of_measurement == "string" ? l.unit_of_measurement : "";
				switch (n) {
					case "temperature": return r === "sensor" && (u === "temperature" || d === "°C" || d === "°F");
					case "clocks": return r === "sensor" && (u === "power" || u === "voltage" || u === "frequency" || i.test(d) || a.test(d) || o.test(d));
					case "power": return r === "sensor" && (u === "power" || i.test(d));
					case "engines": return r === "sensor" && d === "%" && s.test(t.entity_id);
					case "fan": return r === "fan" || r === "sensor" && (d === "RPM" || d === "%");
					case "inference": return r === "sensor" && d === "tok/s" && c.test(t.entity_id);
					case "costs": return r === "sensor" && /_(token_savings_total|token_spend_total)$/.test(t.entity_id);
				}
			}).map((e) => e.entity_id).sort((e, t) => e.localeCompare(t));
		}(t, e, n, this._registry.registry)])), r = Object.fromEntries(L.map((e) => [e, aa(this._config.charts?.[e]) !== null])), i = `${e ?? ""}#${this._chartsSignature(r, n)}`;
		return (this._schema === void 0 || this._schemaSig !== i) && (this._schema = ud(n, r), this._schemaSig = i), this._schema;
	}
	formData() {
		let e = this._config, t = {};
		for (let n of L) {
			let r = aa(e.charts?.[n]);
			t[`chart_${n}`] = r !== null, t[`chart_${n}_entity`] = r?.entity ?? "";
			let i = r?.hours ?? 24;
			t[`chart_${n}_hours`] = String(i);
		}
		t.chart_density = ia(e.chart_density);
		let n = eu(lr, e.gauges, ur), r = eu(ir, e.sections ?? e.panels);
		return {
			name: e.name,
			header: q(e),
			stats: ca(e),
			gauges: [...n],
			sections: [...r],
			charts: t,
			image_plate: e.image_plate === !0,
			accent: e.accent
		};
	}
	configFromForm(e) {
		let t = e.charts, n = {};
		for (let e of L) {
			if (t?.[`chart_${e}`] !== !0) continue;
			let r = t?.[`chart_${e}_entity`], i = z(t?.[`chart_${e}_hours`]), a = {
				enabled: !0,
				hours: i !== null && i > 0 ? i : 24
			};
			typeof r == "string" && r !== "" && (a.entity = r), n[e] = a;
		}
		let r = tu(lr, e.gauges), i = tu(ir, e.sections), a = e.stats, o = nu(this._config, [
			"panels",
			"variant",
			"compact"
		]), s = q({ header: e.header });
		s !== "center" && iu(o);
		let c = ia(e.charts?.chart_density);
		return c === "balanced" && delete o.chart_density, this._config = o, {
			name: e.name,
			...ru(s),
			stats: a,
			gauges: r,
			sections: i,
			charts: n,
			...c === "balanced" ? {} : { chart_density: c },
			image_plate: e.image_plate === !0,
			accent: e.accent
		};
	}
};
customElements.define(cn, dd);
// src/smoothing.ts
var ef = /* @__PURE__ */ new Map();
function tf(e, t, n, r = Date.now()) {
	if (t === null || !Number.isFinite(t)) return ef.delete(e), null;
	let i = ef.get(e);
	if (i === void 0 || r - i.at > 1e4) return ef.set(e, {
		value: t,
		at: r
	}), t;
	let a = function(e, t, n) {
		return e + (t - e) * n;
	}(i.value, t, n);
	return ef.set(e, {
		value: a,
		at: r
	}), a;
}
// src/jolt-device-card.ts
var nf = class extends ed {
	constructor() {
		super({ type: ln }), this._registry = new ou(this, () => this._hass), this._chartCache = /* @__PURE__ */ new Map(), this._chartInFlight = /* @__PURE__ */ new Set(), this._chartWarned = /* @__PURE__ */ new Set(), this._uid = Math.random().toString(36).slice(2, 8);
	}
	get cardType() {
		return ln;
	}
	get panelScope() {
		return this._config.device;
	}
	getCardSize() {
		return {
			compact: 2,
			chip: 4,
			detailed: 6
		}[la(this._heroStyle)];
	}
	static async getConfigElement() {
		return document.createElement(cn);
	}
	static getStubConfig(e) {
		let t = { type: ln };
		if (e !== void 0) {
			let n = new Set(sc(e).map((e) => e.id)), [r] = function(e) {
				let t = /* @__PURE__ */ new Set();
				for (let n of Q(e.entities)) n.platform === "jolt" && n.device_id && t.add(n.device_id);
				let n = /jetson|dgx|orin|nano|\bnx\b|agx|thor|spark|nvidia/i;
				return Q(e.devices).filter((e) => t.has(e.id) || n.test(e.name ?? "") || n.test(e.model ?? ""));
			}(e).filter((e) => !n.has(e.id));
			r !== void 0 && (t.device = r.id);
		}
		return t;
	}
	_resolved() {
		return this._hass === void 0 || this._config.device === void 0 ? null : ac(this._hass, this._config.device, this._registry.registry);
	}
	_offline(e) {
		return e.online === !1;
	}
	_call(e, t, n) {
		this._hass?.callService(e, t, n);
	}
	_onPowerModeChange(e) {
		let t = this._resolved();
		if (t?.powerMode === void 0) return;
		let n = e.target;
		this._call("select", "select_option", {
			entity_id: t.powerMode.entity_id,
			option: n.value
		});
	}
	_onGpuClockChange(e) {
		let t = this._resolved();
		if (t?.gpuClockSelect === void 0) return;
		let n = e.target;
		this._call("select", "select_option", {
			entity_id: t.gpuClockSelect.entity_id,
			option: n.value
		});
	}
	_onFanPresetChange(e) {
		let t = this._resolved();
		if (t?.fan === void 0) return;
		let n = e.target;
		this._call("fan", "set_preset_mode", {
			entity_id: t.fan.entity_id,
			preset_mode: n.value
		});
	}
	_onSwitchToggle(e, t) {
		let n = t.target.checked;
		this._call("switch", n ? "turn_on" : "turn_off", { entity_id: e.entity_id });
	}
	_press(e) {
		e !== void 0 && this._call("button", "press", { entity_id: e });
	}
	_heroAvailable(e) {
		return [
			e.cpu === void 0 ? null : "cpu",
			e.gpu === void 0 ? null : "gpu",
			e.memory === void 0 ? null : "memory",
			e.power === void 0 ? null : "power",
			e.fanSpeed !== void 0 || e.fan !== void 0 ? "fan" : null,
			e.gpuTemperature === void 0 ? null : "gpu_temp",
			e.cpuTemperature === void 0 ? null : "cpu_temp",
			$(e.inferenceServers, "prefill") === null ? null : "prefill",
			$(e.inferenceServers, "decode") === null ? null : "decode"
		].filter((e) => e !== null);
	}
	_tempTitle(e, t, n = !1) {
		let r = t === null ? "the 100 °C fallback (no thermal limit reported)" : `this device's ${t} °C thermal limit`;
		return `${n ? Z.socTemp : e} — scaled to ${r}`;
	}
	_fanHero(e) {
		let t = e.fan, n = e.fanSpeed === void 0 ? R(t?.attributes ?? {}, "rpm") : this._finite(e.fanSpeed), r = e.fanSpeed === void 0 ? R(t?.attributes ?? {}, "percentage") : R(e.fanSpeed.attributes, "pwm_percent");
		return {
			rpm: n,
			label: r === null ? n === null ? "—" : `${Math.round(n)} RPM` : V(r),
			fraction: r === null ? null : r / 100
		};
	}
	_powerEnvelope(e) {
		let t = e.power === void 0 ? null : R(e.power.attributes, "max_power_w");
		return t !== null && t > 0 ? t : 60;
	}
	_label(e, t) {
		let n = e.attributes.friendly_name, r = t.device?.name_by_user || t.device?.name;
		if (typeof n == "string" && n !== "") {
			if (typeof r == "string" && n.startsWith(r)) {
				let e = n.slice(r.length).trim();
				if (e !== "") return e;
			}
			return n;
		}
		return e.entity_id.split(".")[1] ?? e.entity_id;
	}
	_menu(e) {
		if (!this._menuOpen) return M;
		let t = (e) => () => this._press(e);
		return as([
			[{
				icon: J.devices,
				label: "Device Page",
				action: () => this._devicePage(e.deviceId)
			}],
			e.dropCache === void 0 ? [] : [{
				icon: J.cache,
				label: "Clear Cache",
				action: t(e.dropCache?.entity_id)
			}],
			[
				e.shutdown === void 0 ? null : {
					icon: J.power,
					label: "Shutdown",
					action: t(e.shutdown?.entity_id)
				},
				e.suspend === void 0 ? null : {
					icon: J.powerSleep,
					label: "Suspend",
					action: t(e.suspend?.entity_id)
				},
				e.restart === void 0 ? null : {
					icon: J.restart,
					label: "Restart",
					action: t(e.restart?.entity_id)
				}
			].filter((e) => e !== null)
		], () => {
			this._menuOpen = !1;
		});
	}
	_status(e) {
		let t = e.online === !0 ? "live" : e.online === !1 ? "alert" : "idle", n = e.online === !0 ? "online" : e.online === !1 ? "offline" : "unknown", r = function(e) {
			if (e === null || !Number.isFinite(e)) return null;
			let t = Math.max(0, Math.floor(e)), n = Math.floor(t / 86400), r = Math.floor(t % 86400 / 3600), i = Math.floor(t % 3600 / 60), a = t % 60;
			return n > 0 ? `${n}d${r > 0 ? ` ${r}h` : ""}` : r > 0 ? `${r}h${i > 0 ? ` ${i}m` : ""}` : i > 0 ? `${i}m${a > 0 ? ` ${a}s` : ""}` : `${a}s`;
		}(this._finite(e.uptime));
		return A`<div class="status">
      <span class="sr-only" role="status">${`${n}${r === null ? "" : ` · uptime ${r}`}`}</span>
      ${e.agentConnected === void 0 ? A`<span class="dot ${t}" aria-hidden="true"></span>${n}` : A`<button
            type="button"
            class="status-activate"
            data-entity-id=${e.agentConnected.entity_id}
            aria-label=${`Agent connection status: ${n} — open details`}
            @click=${() => this._moreInfo(e.agentConnected?.entity_id)}
          >
            <span class="dot ${t}" aria-hidden="true"></span>${n}
          </button>`}
      ${r === null ? M : A`<span class="sep" aria-hidden="true">·</span>
            ${e.uptime === void 0 ? A`<span class="mono">uptime ${r}</span>` : A`<button
                  type="button"
                  class="status-activate mono"
                  data-entity-id=${e.uptime.entity_id}
                  aria-label=${`Uptime ${r} — open details`}
                  @click=${() => this._moreInfo(e.uptime?.entity_id)}
                >
                  uptime ${r}
                </button>`}`}
    </div>`;
	}
	_cpuPercent(e) {
		let t = `${e.deviceId}:cpu`;
		return e.cpu === void 0 ? (function(e) {
			ef.delete(e);
		}(t), null) : tf(t, this._finite(e.cpu), cr);
	}
	_memoryFraction(e) {
		if (e.memory === void 0) return null;
		let t = R(e.memory.attributes, "percent");
		if (t !== null) return t / 100;
		let n = this._finite(e.memory), r = R(e.memory.attributes, "total_gib");
		return n === null || r === null || r <= 0 ? null : n / r;
	}
	_gauge(e, t, n) {
		switch (e) {
			case "cpu": {
				let n = t.cpu;
				if (n === void 0) return;
				let r = this._cpuPercent(t);
				return {
					key: e,
					label: "CPU",
					value: V(r),
					fraction: r === null ? null : r / 100,
					title: Z.cpu,
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "gpu": {
				let n = t.gpu;
				if (n === void 0) return;
				let r = this._finite(n);
				return {
					key: e,
					label: "GPU",
					value: V(r),
					fraction: r === null ? null : r / 100,
					title: Z.gpu,
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "memory": {
				let r = t.memory;
				if (r === void 0) return;
				let i = this._memoryFraction(t);
				return {
					key: e,
					label: "MEMORY",
					value: n === "bars" ? ni(this._finite(r), R(r.attributes, "total_gib")) : V(n === "chips" ? R(r.attributes, "percent") : i === null ? null : i * 100),
					fraction: i,
					title: Z.memory,
					entityId: r.entity_id,
					onClick: () => this._moreInfo(r.entity_id)
				};
			}
			case "fan": {
				let n = t.fanSpeed ?? t.fan;
				if (n === void 0) return;
				let { label: r, fraction: i } = this._fanHero(t);
				return {
					key: e,
					label: "FAN",
					value: r,
					fraction: i,
					title: Z.fanRpm,
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "gpu_temp": {
				let n = t.gpuTemperature;
				if (n === void 0) return;
				let r = this._finite(n), i = t.temperatureScaleC ?? 100;
				return {
					key: e,
					label: "GPU TEMP",
					value: U(r),
					fraction: r === null ? null : Math.max(0, Math.min(1, r / i)),
					title: this._tempTitle(Z.gpuTemp, t.temperatureScaleC),
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "cpu_temp": {
				let n = t.cpuTemperature;
				if (n === void 0) return;
				let r = this._finite(n), i = t.temperatureScaleC ?? 100, a = t.cpuTemperatureSource === "soc";
				return {
					key: e,
					label: a ? "CPU/SoC TEMP" : "CPU TEMP",
					value: U(r),
					fraction: r === null ? null : Math.max(0, Math.min(1, r / i)),
					title: this._tempTitle(Z.cpuTemp, t.temperatureScaleC, a),
					entityId: n.entity_id,
					onClick: () => this._moreInfo(n.entity_id)
				};
			}
			case "prefill":
			case "decode": {
				let n = $(t.inferenceServers, e);
				return n === null ? void 0 : {
					key: e,
					label: e === "prefill" ? "PREFILL" : "DECODE",
					value: `${n.toFixed(1)} tok/s`,
					fraction: null,
					title: e === "prefill" ? Z.prefill : Z.decode
				};
			}
			default: {
				let e = t.power;
				if (e === void 0) return;
				let n = this._finite(e);
				return {
					key: "power",
					label: "PWR",
					value: H(n),
					fraction: n === null ? null : n / this._powerEnvelope(t),
					title: Z.power,
					entityId: e.entity_id,
					onClick: () => this._moreInfo(e.entity_id)
				};
			}
		}
	}
	_heroBody(e, t) {
		return ts(ua(this._config.gauges, lr, this._heroAvailable(e)).map((n) => this._gauge(n, e, t)).filter((e) => e !== void 0), t);
	}
	_chartFor(e, t) {
		if (this._hass === void 0) return;
		let n = aa(this._config.charts?.[e]);
		if (n === null || !n.enabled) return;
		let r = this._config.charts?.[e], i = oi(e, n.entity ?? !0, t, (e) => function(e, t) {
			if (e === void 0 || t === void 0) return;
			let n = e.entities;
			return Array.isArray(n) ? n.find((e) => e.entity_id === t)?.device_id ?? void 0 : n?.[t]?.device_id ?? void 0;
		}(this._hass, e) === this._config.device, (t) => {
			let n = `${e}:${String(r)}`;
			this._chartWarned.has(n) || (this._chartWarned.add(n), console.warn(t));
		});
		if (i.entityId === null) return;
		let a = i.entityId, o = `${a}|${n.hours}`, s = this._chartCache.get(o);
		!(s !== void 0 && Date.now() - s.at < 3e5) && !this._chartInFlight.has(o) && (this._chartInFlight.add(o), oa(this._hass, a, n.hours).then((e) => {
			this._chartInFlight.delete(o), this._chartCache.set(o, {
				points: e ?? [],
				at: Date.now()
			}), this.requestUpdate();
		}));
		let c = s?.points ?? [];
		if (s === void 0) return;
		let l = this._hass.states[a]?.attributes?.unit_of_measurement, u = typeof l == "string" && l.trim() !== "" ? l.trim() : void 0, d = e === "costs" ? this._currencyCode(u) : void 0;
		return ns(e, c, `jolt-chart-${this._uid}-${e}`, ta[ia(this._config.chart_density)], {
			entityId: a,
			title: `Section history for ${a} — opens this entity`,
			ariaLabel: `Open ${e} chart entity details: ${a}`,
			onClick: () => this._moreInfo(a)
		}, {
			unit: u,
			currency: d
		});
	}
	_median(e) {
		if (e.length === 0) return null;
		let t = [...e].sort((e, t) => e - t), n = Math.floor(t.length / 2);
		return t.length % 2 == 1 ? t[n] ?? null : ((t[n - 1] ?? 0) + (t[n] ?? 0)) / 2;
	}
	_cpuFreq(e) {
		let t = e.cpuFrequency === void 0 ? null : this._finite(e.cpuFrequency);
		if (t !== null) return t;
		let n = e.cpuGovernor?.attributes.frequencies;
		if (n === void 0 || typeof n != "object") return null;
		let r = Object.values(n).map(z).filter((e) => e !== null);
		return r.length === 0 ? null : Math.max(...r) / 1e3;
	}
	_currencyCode(e) {
		let t = /\b(EUR|USD|GBP|JPY|PLN|SEK|DKK|NOK|HUF|CZK|RUB|TRY|KRW|ILS|CNY|INR|CHF|AUD|CAD|BRL)\b/.exec(e ?? "")?.[1];
		return this._hass?.config?.currency ?? t;
	}
	_inferenceFooter(e) {
		let t = (e) => this._finite(e), n = t(e.joulesPerToken), r = t(e.tokenCostLocal), i = t(e.tokenCostCloud), a = t(e.tokenSavingsTotal), o = (e.tokenCostLocal ?? e.tokenCostCloud)?.attributes?.unit_of_measurement, s = this._currencyCode(typeof o == "string" ? o : void 0), c = (e, t, n, r, i, a, o) => {
			let s = A`<span class="cicon" aria-hidden="true"
          >${I(t)}</span
        ><span class="clabel">${n}</span
        ><span class="cval mono ${a ? "none" : ""}">${r}</span>`;
			return o === void 0 ? A`<span class="chip" data-chip=${e} title=${i}>
          ${s}
        </span>` : A`<button
        type="button"
        class="chip"
        data-chip=${e}
        data-entity-id=${o.entity_id}
        title=${i}
        @click=${() => this._moreInfo(o.entity_id)}
      >
        ${s}
      </button>`;
		};
		return A`<div class="inf-footer" data-inference-footer>
      ${c("joules", J.bolt, "J/t", n === null ? "–" : G(n, 3), "Energy per token: instant onboard power draw ÷ token throughput", n === null, e.joulesPerToken)}
      ${c("local", J.coins, "local", r === null ? "–" : W(G(r, 3), s), "Marginal energy cost per 1M tokens from your Energy-panel tariff (excludes the idle baseline)", r === null, e.tokenCostLocal)}
      ${c("cloud", J.cloud, "cloud", i === null ? "–" : W(G(i, 3), s), "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)", i === null, e.tokenCostCloud)}
      ${c("saved", J.savings, "saved", a === null ? "–" : W(G(a, 2), s), "cloud − local, accrued over served tokens in token_savings_total", a === null, e.tokenSavingsTotal)}
    </div>`;
	}
	_inference(e) {
		if (e.inferenceServers.length === 0 || !K("inference", this._config)) return M;
		let t = this._panelState("inference"), n = e.inferenceServers.map((e) => {
			let t = to(e), n = t.subText === null ? M : A`<span class="sub">
              ${t.subText}${t.priced ? A`<span class="priced" title="pricing known">
                    \u00b7\u00a0priced
                  </span>` : M}
            </span>`;
			return A`<button
        type="button"
        class="row inf-row"
        data-server="${e.kind}:${e.port}"
        data-entity-id=${e.state.entity_id}
        @click=${() => this._moreInfo(e.state.entity_id)}
      >
        <span class="rlabel">
          <span class="dot ${t.dot}" aria-hidden="true"></span>
          <span class="panel-icon">${I(eo(e.kind))}</span>
          ${e.kind} · ${e.port}
        </span>
        <span class="rval mono">${t.live ? t.valueText : "—"}</span>
        ${n}
      </button>`;
		});
		return Y("inference", J.server, "Inference", `${e.inferenceServers.length} server${e.inferenceServers.length === 1 ? "" : "s"}`, A`${n}${this._inferenceFooter(e)}`, this._chartFor("inference", e), t.open, t.onToggle);
	}
	_costs(e) {
		if (!K("costs", this._config)) return M;
		let t = (e) => this._finite(e), n = e.tokenSavingsTotal, r = (e.tokenCostLocal ?? e.tokenCostCloud)?.attributes?.unit_of_measurement, i = this._currencyCode(typeof r == "string" ? r : void 0), a = (e, t, n, r, i) => A`<button
      type="button"
      class="row cost-row"
      data-cost-row=${e}
      data-entity-id=${i.entity_id}
      @click=${() => this._moreInfo(i.entity_id)}
    >
      <span class="rlabel" title=${n}>${t}</span
      ><span class="rval mono">${r}</span>
    </button>`, o = [], s = (e, n, r, i, s) => {
			i !== void 0 && o.push(a(e, n, r, s(t(i)), i));
		};
		s("local", "local", "Marginal energy cost per 1M tokens from your Energy-panel price", e.tokenCostLocal, (e) => e === null ? "—" : W(G(e, 3), i)), s("cloud", "cloud", "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)", e.tokenCostCloud, (e) => e === null ? "—" : W(G(e, 3), i)), s("saved rate", "saved rate", "cloud minus local per 1M tokens — the instantaneous savings rate", e.tokenSavingsRate, (e) => e === null ? "—" : W(G(e, 3), i)), s("saved total", "saved total", "cloud minus local accrued over served tokens; restored across restarts", e.tokenSavingsTotal, (e) => e === null ? "—" : W(G(e, 2), i)), s("spent", "spent", "Energy money spent while serving tokens", e.tokenSpendTotal, (e) => e === null ? "—" : W(G(e, 2), i)), s("energy", "energy", "Onboard module/GPU energy integrated from the power draw (not wall power), in kWh", e.energy, (e) => e === null ? "—" : `${G(e, 3)} kWh`);
		let c = (t, n, r, i) => {
			let s = e.energy;
			if (s === void 0) return;
			let c = s.attributes?.[i], l = typeof c == "number" && Number.isFinite(c) ? c : null;
			o.push(a(t, n, r, l === null ? "—" : `${G(l, 3)} kWh`, s));
		};
		c("inference energy", "inference energy", "Onboard energy integrated while tokens were flowing — the raw inference share (scrape-window granularity)", "inference_kwh"), c("idle energy", "idle energy", "Onboard energy integrated while no token flow was attributed — the raw idle share", "idle_kwh"), s("energy cost", "energy cost", "Full energy cost at the current tariff, including idle — not the token-marginal local cost", e.totalEnergyCost, (e) => e === null ? "—" : W(G(e, 2), i)), s("total usage", "total usage", "External energy meter total usage in kWh (source entity in the state attributes)", e.externalEnergy, (e) => e === null ? "—" : `${G(e, 3)} kWh`);
		let l = n?.attributes?.per_model, u = (typeof l == "object" && l ? Object.entries(l) : []).map(([e, t]) => ({
			name: e,
			label: ti(e, t.display_name),
			saved: typeof t.saved_total == "number" && Number.isFinite(t.saved_total) ? t.saved_total : null,
			tokens: typeof t.tokens == "number" && Number.isFinite(t.tokens) ? t.tokens : null
		})).sort((e, t) => e.saved === null && t.saved === null ? e.name.localeCompare(t.name) : e.saved === null ? 1 : t.saved === null ? -1 : t.saved - e.saved || e.name.localeCompare(t.name)), d = u.length === 0 ? M : A`<div class="model-ledger" data-model-ledger>
            <div class="ledger-head"><span>model</span><span>tokens</span><span>saved</span></div>
            ${u.slice(0, 12).map((e) => A`<button
                type="button"
                class="ledger-row"
                data-entity-id=${n?.entity_id ?? M}
                title="Per-model savings from the token_savings_total per_model attribute — opens the token_savings_total entity"
                aria-label=${`Open token_savings_total details for ${e.label}`}
                @click=${() => this._moreInfo(n?.entity_id)}
              >
                <span>${B(e.label, 28)}</span
                ><span class="ledger-num"
                  >${e.tokens === null ? "—" : ri(e.tokens)}</span
                ><span class="ledger-num"
                  >${e.saved === null ? "—" : W(G(e.saved, 2), i)}</span
                >
              </button>`)}
            ${u.length > 12 ? A`<div class="ledger-more">+${u.length - 12} more</div>` : M}
          </div>`;
		if (![
			e.tokenCostLocal,
			e.tokenCostCloud,
			e.tokenSavingsRate,
			e.tokenSavingsTotal,
			e.tokenSpendTotal,
			e.energy,
			e.totalEnergyCost,
			e.externalEnergy
		].some((e) => e !== void 0)) return M;
		let f = e.tokenSavingsTotal, p = f === void 0 ? "—" : `Saved ${t(f) === null ? "—" : W(G(t(f), 2), i)}`, m = f === void 0 ? void 0 : {
			entityId: f.entity_id,
			title: "Cloud minus local accrued over served tokens; restored across restarts — opens the token_savings_total entity",
			ariaLabel: `Open token savings total details: ${p}`,
			onClick: () => this._moreInfo(f.entity_id)
		};
		return Y("costs", J.receipt, "Costs", p, A`${o}${d}`, this._chartFor("costs", e), this._panelState("costs").open, this._panelState("costs").onToggle, m);
	}
	_sectionOrder() {
		return Array.isArray(this._config.sections) ? [...new Set(this._config.sections)].filter((e) => ir.includes(e)) : [...ir];
	}
	_sections(e) {
		let t = (e) => K(e, this._config), n = this._offline(e), r = /* @__PURE__ */ new Map();
		if (e.temperatures.length > 0 && t("temperature")) {
			let t = e.temperatures.map((e) => this._finite(e)).filter((e) => e !== null), n = U(this._median(t)), i = e.temperatures.map((t) => X(function(e, t) {
				let n = e.toLowerCase();
				return n.startsWith("temperature ") && n.length > 12 ? e.slice(12) : e;
			}(this._label(t, e), "temperature"), U(this._finite(t)), () => this._moreInfo(t.entity_id), void 0, Z.temp, t.entity_id));
			r.set("temperature", Y("temperature", J.thermometer, "Temperature", n, A`${i}`, this._chartFor("temperature", e), this._panelState("temperature").open, this._panelState("temperature").onToggle));
		}
		let i = this._cpuFreq(e), a = e.gpuFrequency === void 0 ? null : this._finite(e.gpuFrequency), o = [];
		if (i !== null) {
			let t = e.cpuFrequency === void 0, n = e.cpuFrequency ?? e.cpuGovernor;
			if (n !== void 0) {
				let e = t ? "Fastest CPU core frequency from the legacy governor attribute — opens the CPU governor entity" : "Fastest CPU core frequency — opens the CPU frequency entity", r = t ? "CPU frequency (legacy governor attribute) — opens the CPU governor entity" : "CPU frequency sensor — opens the CPU frequency entity";
				o.push(X("CPU freq", `${Math.round(i)} MHz`, () => this._moreInfo(n.entity_id), void 0, e, n.entity_id, r));
			}
		}
		if (a !== null && e.gpuFrequency !== void 0) {
			let t = e.gpuFrequency;
			o.push(X("GPU freq", `${Math.round(a)} MHz`, () => this._moreInfo(t.entity_id), void 0, "GPU frequency as reported by the clock subsystem — opens the GPU frequency entity", t.entity_id));
		}
		if (e.jetsonClocksSwitch !== void 0) {
			let t = e.jetsonClocksSwitch, r = t.state === "on", i = this._label(t, e);
			o.push(A`<div class="row" title=${Z.jetson}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${t.entity_id}
          aria-label=${`Open details for ${i}`}
          @click=${() => this._moreInfo(t.entity_id)}
        >${i}</button>
        <input
          class="toggle"
          type="checkbox"
          role="switch"
          aria-label=${i}
          .checked=${r}
          ?disabled=${n}
          @change=${(e) => this._onSwitchToggle(t, e)}
        />
      </div>`);
		}
		if (e.gpuClockSelect !== void 0) {
			let t = e.gpuClockSelect, r = t.attributes.options ?? [];
			o.push(A`<div class="row" title=${Z.gpuClock}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${t.entity_id}
          aria-label="Open GPU clock limit details"
          @click=${() => this._moreInfo(t.entity_id)}
        >GPU clock limit</button>
        <select
          class="inline-select"
          aria-label="GPU clock limit"
          ?disabled=${n}
          @change=${(e) => this._onGpuClockChange(e)}
        >
          ${r.map((e) => A`<option
                value=${e}
                ?selected=${e === t.state}
              >
                ${B(ss(e), 24)}
              </option>`)}
        </select>
      </div>`);
		}
		let s = i !== null || a !== null || e.jetsonClocksSwitch !== void 0 || e.gpuClockSelect !== void 0, c = i === null ? a === null ? "—" : `${Math.round(a)} MHz` : `${Math.round(i)} MHz`, l = e.cpuFrequency ?? e.cpuGovernor, u = i !== null && l !== void 0 ? l : a !== null && e.gpuFrequency !== void 0 ? e.gpuFrequency : void 0, d = i !== null && l !== void 0, f = e.cpuFrequency === void 0;
		if (s && t("clocks")) {
			let t = u === void 0 ? void 0 : {
				entityId: u.entity_id,
				title: d ? f ? "CPU frequency (legacy governor attribute) — opens the CPU governor entity" : "CPU frequency sensor — opens the CPU frequency entity" : "GPU frequency as reported by the clock subsystem — opens the GPU frequency entity",
				ariaLabel: d ? f ? `Open legacy CPU governor frequency details: ${c}` : `Open CPU frequency details: ${c}` : `Open GPU frequency details: ${c}`,
				onClick: () => this._moreInfo(u.entity_id)
			};
			r.set("clocks", Y("clocks", J.clock, "CPU & GPU clocks", c, A`${o}`, this._chartFor("clocks", e), this._panelState("clocks").open, this._panelState("clocks").onToggle, t));
		}
		let p = [];
		if (e.power !== void 0) {
			let t = e.power;
			p.push(X("Power total", H(this._finite(t)), () => this._moreInfo(t.entity_id), void 0, Z.power, t.entity_id));
		}
		for (let t of e.powerRails) p.push(X(this._label(t, e), H(this._finite(t)), () => this._moreInfo(t.entity_id), void 0, Z.rail, t.entity_id));
		if (e.powerMode !== void 0) {
			let t = e.powerMode, r = t.attributes.options ?? [], i = this._label(t, e);
			p.push(A`<div class="row" title=${Z.powerMode}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${t.entity_id}
          aria-label=${`Open details for ${i}`}
          @click=${() => this._moreInfo(t.entity_id)}
        >${i}</button>
        <select
          class="inline-select"
          aria-label=${i}
          ?disabled=${n}
          @change=${(e) => this._onPowerModeChange(e)}
        >
          ${r.map((e) => A`<option value=${e} ?selected=${e === t.state}>
                ${B(e, 24)}
              </option>`)}
        </select>
      </div>`);
		}
		let m = e.power !== void 0 || e.powerRails.length > 0 || e.powerMode !== void 0, h = e.powerMode, g = h?.state ?? "—";
		if (m && t("power")) {
			let t = h === void 0 ? void 0 : {
				entityId: h.entity_id,
				title: `${Z.powerMode} — opens the power mode entity`,
				ariaLabel: `Open power mode details: ${g}`,
				onClick: () => this._moreInfo(h.entity_id)
			};
			r.set("power", Y("power", J.power, "Power", g, A`${p}`, this._chartFor("power", e), this._panelState("power").open, this._panelState("power").onToggle, t));
		}
		let _ = e.fans, v = e.fan, y = (() => {
			let t = R(v?.attributes ?? {}, "percentage");
			return t === null ? R(e.fanSpeed?.attributes ?? {}, "pwm_percent") : t;
		})(), b = v !== void 0 && R(v.attributes, "percentage") !== null ? v : e.fanSpeed, ee = e.fanSpeed === void 0 ? R(v?.attributes ?? {}, "rpm") : this._finite(e.fanSpeed), te = v?.attributes.preset_modes ?? [], x = v?.attributes.preset_mode;
		if ((e.fan !== void 0 || e.fanSpeed !== void 0) && t("fan")) {
			let t = [];
			if (e.fanSpeed !== void 0) {
				if (y !== null && b !== void 0) {
					let n = b;
					t.push(X(this._label(n, e), `${Math.round(y)}%`, () => this._moreInfo(n.entity_id), void 0, Z.fanPercent, n.entity_id));
				}
				if (ee !== null) {
					let n = e.fanSpeed;
					t.push(X(this._label(n, e), Number.isFinite(ee) ? `${Math.round(ee)} RPM` : "—", () => this._moreInfo(n.entity_id), void 0, Z.fanRpm, n.entity_id));
				}
			} else for (let n of _) {
				let r = R(n.attributes ?? {}, "percentage");
				r !== null && t.push(X(this._label(n, e), `${Math.round(r)}%`, () => this._moreInfo(n.entity_id), void 0, Z.fanPercent, n.entity_id));
				let i = R(n.attributes ?? {}, "rpm");
				i !== null && t.push(X(`${this._label(n, e)} speed`, Number.isFinite(i) ? `${Math.round(i)} RPM` : "—", () => this._moreInfo(n.entity_id), void 0, Z.fanRpm, n.entity_id));
			}
			if (v !== void 0 && te.length > 0) {
				let e = v;
				t.push(A`<div class="row" title=${Z.fanPreset}>
          <button
            type="button"
            class="rlabel"
            data-entity-id=${e.entity_id}
            aria-label="Open fan details"
            @click=${() => this._moreInfo(e.entity_id)}
          >Preset</button>
          <select
            class="inline-select"
            aria-label="Fan preset"
            ?disabled=${n}
            @change=${(e) => this._onFanPresetChange(e)}
          >
            ${te.map((e) => A`<option value=${e} ?selected=${e === x}>
                  ${B(e, 24)}
                </option>`)}
          </select>
        </div>`);
			}
			let i = typeof x == "string" && x ? x : null, a = i ?? (y === null ? "—" : V(y)), o = i === null ? y === null ? void 0 : b : v, s = o === void 0 ? void 0 : {
				entityId: o.entity_id,
				title: i === null ? `${Z.fanPercent} — opens the fan entity reporting it` : `${Z.fanPreset} — opens the fan entity`,
				ariaLabel: i === null ? `Open fan duty details: ${a}` : `Open fan preset details: ${a}`,
				onClick: () => this._moreInfo(o.entity_id)
			};
			r.set("fan", Y("fan", J.fan, "Fan & Cooling", a, A`${t}`, this._chartFor("fan", e), this._panelState("fan").open, this._panelState("fan").onToggle, s));
		}
		let ne = this._inference(e);
		ne !== M && r.set("inference", ne);
		let re = this._costs(e);
		re !== M && r.set("costs", re);
		let S = [];
		if (e.hostname !== void 0) {
			let t = e.hostname;
			S.push(X(this._label(t, e), t.state, () => this._moreInfo(t.entity_id), void 0, Z.hostname, t.entity_id));
		}
		if (e.ip !== void 0) {
			let t = e.ip;
			S.push(X(this._label(t, e), t.state, () => this._moreInfo(t.entity_id), void 0, Z.ip, t.entity_id));
		}
		e.device?.via_device_id && S.push(X("ConnectX-7", "Yes", void 0, void 0, Z.connect));
		let C = e.hostname, ie = C?.state ?? "—";
		if (S.length > 0 && t("network")) {
			let e = C === void 0 ? void 0 : {
				entityId: C.entity_id,
				title: `${Z.hostname} — opens the hostname entity`,
				ariaLabel: `Open hostname details: ${ie}`,
				onClick: () => this._moreInfo(C.entity_id)
			};
			r.set("network", Y("network", J.globe, "Network", ie, A`${S}`, void 0, this._panelState("network").open, this._panelState("network").onToggle, e));
		}
		let w = [];
		for (let t of [
			e.system,
			e.jetpack,
			e.l4t
		]) if (t !== void 0) {
			let n = t === e.system ? Z.system : t === e.jetpack ? Z.jetpack : Z.l4t;
			w.push(X(this._label(t, e), t.state, () => this._moreInfo(t.entity_id), void 0, n, t.entity_id));
		}
		if (e.throttleActive !== void 0) {
			let t = e.throttleActive;
			w.push(X(this._label(t, e), t.state, () => this._moreInfo(t.entity_id), void 0, Z.throttle, t.entity_id));
		}
		if (e.ocCounters.length > 0) {
			let t = e.ocCounters.map((t, n) => {
				let r = this._label(t, e).replace(/^oc\s+/, "").replace(/\s+events$/, ""), i = z(t.state);
				return A`${n > 0 ? " · " : M}<button
          type="button"
          class="oc-seg"
          data-entity-id=${t.entity_id}
          @click=${() => this._moreInfo(t.entity_id)}
        >
          ${r} ${i === null ? t.state.trim() === "" ? "—" : t.state : ri(i)}
        </button>`;
			});
			w.push(X("oc events", A`${t}`, void 0, void 0, Z.ocEvents));
		}
		let T = e.jetpack, ae = T === void 0 ? "—" : `Jetpack ${T.state}`;
		if (w.length > 0 && t("diagnostics")) {
			let e = T === void 0 ? void 0 : {
				entityId: T.entity_id,
				title: `${Z.jetpack} — opens the Jetpack entity`,
				ariaLabel: `Open Jetpack details: ${ae}`,
				onClick: () => this._moreInfo(T.entity_id)
			};
			r.set("diagnostics", Y("diagnostics", J.activity, "Diagnostics", ae, A`${w}`, void 0, this._panelState("diagnostics").open, this._panelState("diagnostics").onToggle, e));
		}
		let E = [], D = 0;
		for (let t of e.engines) {
			let n = z(t.state);
			if (n === null) continue;
			D++;
			let r = this._label(t, e).replace(/^engine\s+/, "").replace(/\s+load$/, "").toUpperCase();
			E.push(X(r, `${n.toFixed(1)} %`, () => this._moreInfo(t.entity_id), void 0, Z.engine, t.entity_id));
		}
		for (let t of e.codecUtilization) {
			let n = z(t.state);
			n !== null && E.push(X(this._label(t, e), `${n.toFixed(1)} %`, () => this._moreInfo(t.entity_id), void 0, Z.codec, t.entity_id));
		}
		if (E.length > 0 && t("engines")) {
			let t = e.codecUtilization.find((e) => e.entity_id.endsWith("_encoder_utilization")), n = t === void 0 ? null : z(t.state), i = n === null ? `${D} engines` : `encoder ${n.toFixed(0)} %`, a = t !== void 0 && n !== null ? {
				entityId: t.entity_id,
				title: `${Z.codec} — opens the encoder utilization entity`,
				ariaLabel: `Open encoder utilization details: ${i}`,
				onClick: () => this._moreInfo(t.entity_id)
			} : void 0;
			r.set("engines", Y("engines", J.chip, "Engines", i, A`${E}`, this._chartFor("engines", e), this._panelState("engines").open, this._panelState("engines").onToggle, a));
		}
		let O = this._sectionOrder().map((e) => r.get(e)).filter((e) => e !== void 0);
		return O.length > 0 ? A`${O}` : M;
	}
	_hero(e, t) {
		let n = this._heroStyle, r = this._config.name ?? e.title, i = e.deviceId, a = (e) => this._devicePage(e), o = ro(i, r, B(r), a), s = is(() => this._toggleMenu(), this._menuOpen), c = this._config.image_plate === !0, l = uc(e.device?.name, e.device?.model, this._config.name), u = no(i, r, l ? ao(l, t === "chip", !c) : io(J.devices, t === "chip", !c), a), d = A`<div class="meta">
      ${o}
      ${this._status(e)}
    </div>`;
		if (q(this._config) === "center") {
			let t = n === "chips" ? this._heroBody(e, "chips") : M;
			return A`<div class="hero-col" data-hero-media>${u}</div>
        ${ro(i, r, B(r), a, !0)}
        <div data-hero-meta>${this._status(e)}</div>
        ${t}
        ${s}
        ${this._menu(e)}`;
		}
		return t === "chip" ? A`${u}
        ${d}
        ${n === "chips" ? this._heroBody(e, "chips") : M}
        ${s}
        ${this._menu(e)}` : A`${u} ${d} ${s} ${this._menu(e)}`;
	}
	render() {
		let e = this._variant;
		if (this._config.device === void 0 || this._config.device === "") return A`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Configure the Jetson device card: pick a device in the editor.
        </div>
      </ha-card>`;
		let t = this._resolved();
		if (t === null) return A`<ha-card class=${`card ${e}`}>
        <div class="placeholder">
          Device “${B(this._config.device)}” not found.
        </div>
      </ha-card>`;
		let n = q(this._config) === "center" ? "head center" : "head", r = t.online === !0 ? "is-on" : t.online === !1 ? "is-offline" : "", i = this._config.accent === void 0 || this._config.accent === "" ? M : `--jolt-accent: ${this._config.accent}`;
		return A`<ha-card
      class=${`card ${e} ${r}${this._menuOpen ? " menu-open" : ""}`}
      data-variant=${e}
      data-stats-style=${this._heroStyle}
      data-header=${q(this._config)}
      style=${i === M ? "" : i}
    >
      <div class=${n}>${this._hero(t, e)}</div>
      ${this._heroStyle === "bars" ? this._heroBody(t, "bars") : M}
      ${this._heroStyle === "circles" ? this._heroBody(t, "circles") : M}
      ${this._sections(t)}
    </ha-card>`;
	}
};
if (customElements.define(sn, nf), typeof window < "u") {
	let e = [{
		type: sn,
		name: "Jolt Device Card",
		description: "Per-host dashboard for the Jolt integration",
		preview: !0
	}];
	window.customCards = window.customCards ?? [];
	for (let t of e) window.customCards.some((e) => e.type === t.type) || window.customCards.push(t);
}
