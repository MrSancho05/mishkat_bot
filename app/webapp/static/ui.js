"use strict";
/* Small building blocks: requests, screens, forms, messages. Text always goes
   in as text nodes, so a name can never become markup. */

const tg = window.Telegram && window.Telegram.WebApp;
const me = { texts: {} };

function t(text, values) {
  const shown = me.texts[text] || text;
  return values ? shown.replace(/\{(\w+)\}/g, (all, key) => (key in values ? values[key] : all)) : shown;
}

function h(tag, props, ...children) {
  const [name, ...classes] = tag.split(".");
  const el = document.createElement(name || "div");
  if (classes.length) el.className = classes.join(" ");
  if (props instanceof Node || Array.isArray(props) || typeof props !== "object" || props === null) children.unshift(props);
  else for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "style") Object.assign(el.style, value);
    else if (key in el) el[key] = value;
    else if (value !== undefined) el.setAttribute(key, value);
  }
  el.append(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false && c !== "").map((c) => (c instanceof Node ? c : String(c))));
  return el;
}

const digits = (value) => String(value ?? "").replace(/\D/g, "");
const spaced = (value) => digits(value).replace(/\B(?=(\d{3})+$)/g, "\u00a0");
const money = (value) => `${value < 0 ? "−" : ""}${spaced(Math.abs(value))}\u00a0${t("so‘m")}`;
const dmy = (iso) => (iso ? iso.split("-").reverse().join(".") : "");
const WEEK = () => [t("Dush"), t("Sesh"), t("Chor"), t("Pay"), t("Jum"), t("Shan"), t("Yak")];
const buzz = (kind) => { try { tg.HapticFeedback[kind === "tap" ? "selectionChanged" : "notificationOccurred"](kind); } catch { /* old Telegram */ } };

/* ---------------------------------------------------------------- requests */

class Problem extends Error {
  constructor(status, data) { super((data && data.error) || t("Internetga ulanib bo‘lmadi. Qayta urinib ko‘ring.")); this.status = status; this.data = data || {}; }
}
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

async function request(method, path, body) {
  let response;
  try {
    response = await fetch(`/api/admin${path}`, {
      method, headers: { "X-Telegram-Init-Data": (tg && tg.initData) || "", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body && JSON.stringify(body), cache: "no-store",
    });
  } catch { throw new Problem(0); }
  return response;
}

async function read(response) {
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Problem(response.status, data);
  return data;
}

async function get(path) {
  try { return await read(await request("GET", path)); }
  catch (error) {
    if (error.status) throw error;
    await wait(700);
    return read(await request("GET", path));
  }
}
const query = (values) => `?${new URLSearchParams(Object.entries(values).filter(([, v]) => v !== "" && v !== undefined && v !== null))}`;

/* One tap = one operation_id. A lost connection asks again with the same id, so
   the change is never made twice. `later` gets the final answer when the server
   saved first and is still sending messages. */
async function send(method, path, body, later) {
  const id = crypto.randomUUID();
  let data;
  for (let attempt = 0; ; attempt++) {
    try { data = await read(await request(method, path, { ...body, operation_id: id })); break; }
    catch (error) {
      if (![0, 502, 503, 504].includes(error.status) || error.data.error || attempt >= 3) throw error;
      await wait(1000 * (attempt + 1));
    }
  }
  if (!data.pending) return data;
  if (data.ok) { finish(id).then((done) => later && later(done), () => {}); return data; }
  return finish(id);
}

async function finish(id) {
  for (let i = 0; i < 60; i++) {
    await wait(1500);
    let data;
    try { data = await get(`/op/${id}`); }
    catch (error) { if (error.status) throw error; continue; }
    if (!data.pending) return data;
  }
  throw new Problem(-1, { error: t("Natija hali noma’lum. Qayta bosishdan oldin holatni tekshiring.") });
}

/* ---------------------------------------------------------------- messages */

function toast(text, { bad = false, undo = null, onUndo = null } = {}) {
  const box = document.getElementById("toasts");
  const el = h(`div.toast${bad ? ".bad" : ""}`, h("span", { className: "grow" }, `${bad ? "❌" : "✅"} ${String(text).replace(/^[✅❌]\s*/u, "")}`));
  el.firstChild.onclick = () => el.remove();
  if (undo) el.append(h("button", { onclick: async () => {
    el.remove();
    try { toast((await send("POST", "/undo", { token: undo })).message); (onUndo || refresh)(); }
    catch (error) { failed(error); }
  } }, `↩️ ${t("Bekor qilish")}`));
  while (box.children.length > 1) box.firstChild.remove();
  box.append(el);
  buzz(bad ? "error" : "success");
  setTimeout(() => el.remove(), undo ? 15000 : bad ? 8000 : 4500);
}
const failed = (error) => { if (!(error instanceof Problem)) console.error(error); toast(error instanceof Problem ? error.message : t("Xato yuz berdi."), { bad: true }); };

/* A button that cannot be pressed twice while it works. */
function button(text, action, kind = "") {
  const el = h(`button.btn${kind ? `.${kind}` : ""}`, { type: "button" }, text);
  el.onclick = async () => {
    if (el.disabled) return;
    el.disabled = true; el.classList.add("busy");
    try { await action(el); } catch (error) { failed(error); }
    finally { el.disabled = false; el.classList.remove("busy"); }
  };
  return el;
}

const sheets = [];
function sheet(...content) {
  let done;
  const promise = new Promise((resolve) => { done = resolve; });
  const el = h("div.sheet", { role: "dialog", onclick: (e) => { if (e.target === el) close(null); } }, h("div", content));
  const close = (value) => { const i = sheets.indexOf(close); if (i < 0) return; sheets.splice(i, 1); el.remove(); backButton(); done(value); };
  sheets.push(close);
  document.body.append(el);
  backButton();
  return { close, promise, body: el.firstChild };
}

function ask(title, text, yes, kind = "main") {
  const s = sheet(h("h3", title), text && h("p", text), h("div.btns",
    h("button.btn", { onclick: () => s.close(false) }, t("Bekor qilish")),
    h(`button.btn.${kind}`, { onclick: () => s.close(true) }, yes)));
  return s.promise;
}

/* ---------------------------------------------------------------- screens */

const tabs = [];
let stack = [], shown = 0, dirty = false;

function setDirty(value) {
  dirty = value;
  try { value ? tg.enableClosingConfirmation() : tg.disableClosingConfirmation(); } catch { /* old Telegram */ }
}

function backButton() {
  const need = stack.length > 1 || sheets.length > 0;
  try { need ? tg.BackButton.show() : tg.BackButton.hide(); } catch { /* old Telegram */ }
}

async function leaving() {
  if (dirty && !(await ask(t("Saqlanmagan o‘zgarish bor"), t("Chiqsangiz, u saqlanmaydi."), t("Chiqish"), "danger"))) return false;
  setDirty(false);
  return true;
}

async function back() {
  if (sheets.length) { sheets[sheets.length - 1](null); return; }
  if (stack.length > 1 && await leaving()) { stack.pop(); render(); }
}

async function go(title, screen) {
  if (!(await leaving())) return;
  stack.push({ title, screen, scroll: 0 });
  render();
}

async function openTab(index) {
  if (!(await leaving())) return;
  buzz("tap");
  stack = [{ ...tabs[index], tab: index, scroll: 0 }];
  render();
}

function empty(icon, text) { return h("div.empty", h("b", icon), text); }

/* Draws the top screen. An answer that comes after the Admin moved on is dropped. */
async function render(quiet = false) {
  const mine = ++shown, view = document.getElementById("view"), page = stack[stack.length - 1];
  setDirty(false);
  document.body.classList.remove("typing");
  document.getElementById("top").replaceChildren(
    ...(stack.length > 1 && !(tg && tg.platform && tg.platform !== "unknown") ? [h("button.back", { onclick: back, "aria-label": t("Orqaga") }, "←")] : []),
    h("h1", page.title));
  document.getElementById("tabs").replaceChildren(...tabs.map((tab, i) => h(`button${stack[0].tab === i ? ".on" : ""}`, { onclick: () => openTab(i) }, h("span", tab.icon), tab.title)));
  backButton();
  if (!quiet) { view.replaceChildren(h("div.skeleton"), h("div.skeleton"), h("div.skeleton")); window.scrollTo(0, 0); }
  try {
    const nodes = await page.screen(page);
    if (mine !== shown) return;
    view.replaceChildren(...[nodes].flat(3).filter(Boolean));
    window.scrollTo(0, page.scroll);
  } catch (error) {
    if (mine !== shown) return;
    if (!(error instanceof Problem)) console.error(error);
    view.replaceChildren(empty("⚠️", error instanceof Problem ? error.message : t("Xato yuz berdi.")), button(t("Qayta urinish"), () => render(), "main"));
  }
}
const refresh = () => render(true);
window.addEventListener("scroll", () => { if (stack.length) stack[stack.length - 1].scroll = window.scrollY; }, { passive: true });

/* ---------------------------------------------------------------- pieces */

const list = (items) => h("div.card.list", items);
function item({ icon, title, note, end, count, onclick }) {
  return h(onclick ? "button.item" : "div.item", onclick ? { onclick } : {}, icon && h("span.ico", icon),
    h("span.grow", title, note && h("small", note)), end && h("span.end", end), count ? h("span.count", count) : null);
}
function phones(text) {
  return (String(text || "").match(/\+?\d[\d\s()-]{7,}\d/g) || []).map((p) => h("a.tel", { href: `tel:${p.replace(/[^\d+]/g, "")}` }, `📞 ${p.trim()}`, " "));
}
function chips(options, value, onpick, wrap) {
  return h(`div.chips${wrap ? ".wrap" : ""}`, options.map(([key, name]) => h(`button.chip${key === value ? ".on" : ""}`, { type: "button", onclick: () => { buzz("tap"); onpick(key); } }, name)));
}
function searchBox(placeholder, value, onsearch) {
  let timer;
  return h("input.search", { type: "search", placeholder, value, "aria-label": placeholder, enterKeyHint: "search", autocomplete: "off",
    oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => onsearch(e.target.value.trim()), 250); } });
}
/* A part of the page that reloads by itself (search results, filtered lists). */
function area(load) {
  const el = h("div"); let turn = 0;
  el.reload = async () => {
    const mine = ++turn;
    try { const nodes = await load(); if (mine === turn) el.replaceChildren(...[nodes].flat(3).filter(Boolean)); }
    catch (error) { if (mine === turn) el.replaceChildren(empty("⚠️", error.message)); }
  };
  return el;
}
async function share(link) {
  const s = sheet(h("h3", t("Taklif havolasi")), h("p", link), h("div.btns",
    button(t("Nusxa olish"), async () => { await navigator.clipboard.writeText(link); s.close(); toast(t("Nusxa olindi.")); }),
    button(t("Yuborish"), async () => { s.close(); tg.openTelegramLink(`https://t.me/share/url?url=${encodeURIComponent(link)}`); }, "main")));
}

/* fields: {key, label, type, value, options, hint, max}; the values keep their
   types: money/number -> number, days -> [0..6], toggle -> boolean. */
function form(fields, submitText, onsubmit, kind = "main") {
  const values = {}, el = h("div.card");
  const touched = () => { setDirty(true); if (el.whenChanged) el.whenChanged(values); };
  for (const f of fields.filter(Boolean)) {
    const type = f.type || "text";
    values[f.key] = f.value ?? (type === "toggle" ? false : type === "days" ? [] : type === "money" ? 0 : "");
    let input;
    if (type === "toggle") {
      input = h("button.toggle", { type: "button", role: "switch", "aria-checked": String(values[f.key]), onclick: () => {
        values[f.key] = !values[f.key]; input.setAttribute("aria-checked", String(values[f.key])); buzz("tap"); touched();
      } }, h("i"), h("span", f.label));
      el.append(input);
      continue;
    }
    if (type === "days") {
      const box = h("div.chips.wrap", WEEK().map((name, day) => h(`button.chip${values[f.key].includes(day) ? ".on" : ""}`, { type: "button", onclick: (e) => {
        const on = values[f.key].includes(day);
        values[f.key] = on ? values[f.key].filter((d) => d !== day) : [...values[f.key], day].sort();
        e.currentTarget.classList.toggle("on", !on); buzz("tap"); touched();
      } }, name)));
      el.append(h("div.field", h("span", f.label), box));
      continue;
    }
    if (type === "select") input = h("select", { onchange: () => { values[f.key] = input.value; touched(); } }, f.options.map(([key, name]) => h("option", { value: key, selected: String(key) === String(values[f.key]) }, name)));
    else if (type === "area") input = h("textarea", { value: values[f.key], maxLength: f.max || 3500, oninput: () => { values[f.key] = input.value; touched(); } });
    else if (type === "money") input = h("input", { value: values[f.key] ? spaced(values[f.key]) : "", inputMode: "numeric", maxLength: 13, oninput: () => { values[f.key] = Number(digits(input.value)); input.value = spaced(input.value); touched(); } });
    else input = h("input", { type, value: values[f.key], maxLength: f.max || 200, inputMode: type === "tel" ? "tel" : f.mode || "", placeholder: f.placeholder || "", autocomplete: "off", oninput: () => { values[f.key] = input.value; touched(); } });
    el.append(h("label.field", h("span", f.label), input, f.hint && h("small", f.hint)));
  }
  el.values = values;
  if (submitText) el.append(button(submitText, () => onsubmit(values), kind));
  return el;
}

/* A form in a bottom sheet; closes after a successful save. */
function formSheet(title, fields, submitText, onsubmit, kind) {
  const s = sheet(h("h3", title), form(fields, submitText, async (values) => { await onsubmit(values); setDirty(false); s.close(true); }, kind));
  s.promise.then(() => setDirty(false));
  return s;
}

/* Pinch, drag, double tap and +/- buttons. */
function viewer(load, pages) {
  let page = 0, scale = 1, x = 0, y = 0, lastTap = 0, gap = 0;
  const points = new Map(), img = h("img", { alt: t("Chek") }), label = h("button", { disabled: true });
  const draw = () => { img.style.transform = `translate(${x}px,${y}px) scale(${scale})`; };
  const zoom = (next, cx = innerWidth / 2, cy = innerHeight / 2) => {
    next = Math.min(6, Math.max(1, next));
    x = next === 1 ? 0 : cx - (cx - x) * (next / scale); y = next === 1 ? 0 : cy - (cy - y) * (next / scale); scale = next; draw();
  };
  const show = async (n) => { page = n; label.textContent = `${n + 1} / ${pages}`; zoom(1); try { img.src = await load(n); } catch (error) { failed(error); } };
  const spread = () => { const [a, b] = [...points.values()]; return [Math.hypot(a.x - b.x, a.y - b.y), (a.x + b.x) / 2, (a.y + b.y) / 2]; };
  img.draggable = false;
  const el = h("div.viewer", {
    onpointerdown: (e) => {
      if (e.target.closest("button")) return;
      points.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (points.size === 2) [gap] = spread();
      else if (points.size === 1) { if (e.timeStamp - lastTap < 300) zoom(scale > 1 ? 1 : 2.5, e.clientX, e.clientY); lastTap = e.timeStamp; }
    },
    onpointermove: (e) => {
      const p = points.get(e.pointerId);
      if (!p) return;
      if (points.size === 1 && scale > 1) { x += e.clientX - p.x; y += e.clientY - p.y; draw(); }
      p.x = e.clientX; p.y = e.clientY;
      if (points.size === 2) { const [now, cx, cy] = spread(); if (gap) zoom(scale * (now / gap), cx, cy); gap = now; }
    },
    onpointerup: (e) => points.delete(e.pointerId), onpointercancel: (e) => points.delete(e.pointerId),
  }, img, h("div.bar",
    h("button", { onclick: () => zoom(scale / 1.6), "aria-label": t("Kichraytirish") }, "−"), h("button", { onclick: () => zoom(scale * 1.6), "aria-label": t("Kattalashtirish") }, "+"),
    pages > 1 && [h("button", { onclick: () => page > 0 && show(page - 1) }, "←"), label, h("button", { onclick: () => page < pages - 1 && show(page + 1) }, "→")],
    h("button", { onclick: () => close(null) }, t("Yopish"))));
  const close = () => { const i = sheets.indexOf(close); if (i >= 0) sheets.splice(i, 1); el.remove(); backButton(); };
  sheets.push(close);
  document.body.append(el);
  backButton();
  show(0);
}

/* ---------------------------------------------------------------- start */

function theme() { document.documentElement.classList.toggle("dark", tg && tg.initData ? tg.colorScheme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches); }
theme();
if (tg) {
  tg.ready(); tg.expand();
  tg.onEvent("themeChanged", theme);
  try { tg.BackButton.onClick(back); tg.disableVerticalSwipes(); tg.setHeaderColor("secondary_bg_color"); } catch { /* old Telegram */ }
}
/* While the keyboard is open the tab bar gives its place to the form. Judged by
   the height that is left: the field keeps its focus when the keyboard is closed. */
let tallest = 0;
function keyboard() {
  const height = window.visualViewport ? visualViewport.height : innerHeight;
  tallest = Math.max(tallest, height);
  document.body.classList.toggle("typing", document.activeElement.matches("input,textarea") && height < tallest * 0.8);
}
(window.visualViewport || window).addEventListener("resize", keyboard);
addEventListener("orientationchange", () => { tallest = 0; });
addEventListener("focusin", keyboard);
addEventListener("focusout", () => document.body.classList.remove("typing"));
