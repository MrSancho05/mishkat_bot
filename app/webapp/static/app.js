"use strict";
/* The screens. Every number comes from the server; nothing is computed here. */

/* =========================================================== 📋 Bugun */

function syncBadge(sync) {
  const looks = { synced: ["good", t("Sinxronlandi"), "✓"], pending: ["warn", t("Navbatda: {n}", { n: sync.pending }), "⏳"], failed: ["bad", t("Xato: {n}", { n: sync.failed }), "⚠️"] };
  const key = sync.failed ? "failed" : sync.pending ? "pending" : "synced";
  if (sync.state === "off") return null;
  const [color, text, mark] = looks[key];
  return h("div.row", h(`span.badge.${color}`, `${mark} ${text}`), h("span.soft.grow", sync.last),
    key === "failed" && button(`🔄 ${t("Qayta urinish")}`, async () => { await send("POST", "/sync/retry", {}); toast(t("Qayta yuborilmoqda.")); refresh(); }));
}

const kpi = (icon, value, label, onclick, color = "") => h("button.kpi", { onclick }, h("span", icon), h(`b${color ? `.${color}` : ""}`, value), h("small", label));

async function home() {
  const data = await get("/dashboard");
  const found = area(async () => {
    if (!home.q || home.q.length < 2) return [];
    const r = await get(`/search${query({ q: home.q })}`);
    if (!r.students.length && !r.groups.length) return h("p.soft", t("Hech narsa topilmadi."));
    return list([
      r.students.map((s) => item({ icon: s.reserve ? "📦" : "👤", title: s.name, note: `${s.reserve ? t("Zaxira") : s.group} · ${s.id}`, end: s.debt ? h("span.sum.bad", money(s.debt)) : null, onclick: () => openStudent(s.id, s.name) })),
      r.groups.map((g) => item({ icon: "👥", title: g, note: t("Guruh"), onclick: () => go(t("Guruhlar"), () => groupsScreen(g)) })),
    ]);
  });
  found.reload();
  const done = data.lessons.filter((l) => l.marked).length;
  return [
    searchBox(t("Talaba, telefon yoki guruh"), home.q || "", (q) => { home.q = q; found.reload(); }), found,
    h("div.grid",
      kpi("🧾", data.receipts, t("Kutilayotgan cheklar"), () => go(t("Cheklar"), receiptsScreen), data.receipts ? "warn" : ""),
      kpi("🆕", data.requests, t("Yangi so‘rovlar"), () => go(t("So‘rovlar"), requestsScreen), data.requests ? "warn" : ""),
      kpi("⚠️", data.debtors, t("Qarzdorlar"), () => go(t("Qarzdorlar"), debtorsScreen)),
      kpi("📚", `${done}/${data.lessons.length}`, t("Bugungi yo‘qlama"), () => go(t("Yo‘qlama"), attendanceScreen))),
    h("div.card.row", h("span.grow", t("Umumiy qarz")), h("span.big", money(data.debt_total))),
    h("h2", t("Bugungi darslar")),
    data.lessons.length ? list(data.lessons.map((l) => item({
      icon: l.marked ? "✅" : "⏳", title: l.group, note: l.time, end: h("span.soft", l.marked ? t("Qilingan") : t("Belgilash")),
      onclick: () => go(l.group, () => markScreen(l.group, me.today, l.session)),
    }))) : h("p.card.soft", t("Bugun dars yo‘q.")),
    syncBadge(data.sync),
  ];
}

/* =========================================================== 💳 To'lovlar */

async function moneyTab() {
  const data = await get("/dashboard");
  return list([
    item({ icon: "🧾", title: t("Cheklar"), note: t("Tasdiqlash yoki rad etish"), count: data.receipts, onclick: () => go(t("Cheklar"), receiptsScreen) }),
    item({ icon: "⚠️", title: t("Qarzdorlar"), note: `${t("{n} ta talaba", { n: data.debtors })} · ${money(data.debt_total)}`, onclick: () => go(t("Qarzdorlar"), debtorsScreen) }),
    item({ icon: "💵", title: t("To‘lov kiritish"), note: t("Naqd yoki kartadan olingan pul"), onclick: () => go(t("To‘lov kiritish"), pickPayer) }),
    item({ icon: "📜", title: t("To‘lovlar tarixi"), note: t("Qidirish va bekor qilish"), onclick: () => go(t("To‘lovlar tarixi"), historyScreen) }),
  ]);
}

async function receiptPage(id, page) {
  const response = await request("GET", `/receipts/${id}/file?page=${page}`);
  if (!response.ok) await read(response);
  return { pages: Number(response.headers.get("X-Pages") || 1), url: URL.createObjectURL(await response.blob()) };
}

function receiptCard(r, canDecide) {
  const photo = r.file ? h("img.receipt-img", { alt: t("Chek"), hidden: true }) : null;
  const note = r.file ? h("p.soft", t("Chek yuklanmoqda…")) : h("p.soft", t("Chek fayli yo‘q."));
  if (r.file) receiptPage(r.id, 0).then(({ pages, url }) => {
    photo.src = url; photo.hidden = false; note.textContent = t("Kattalashtirish uchun rasmni bosing");
    photo.onclick = () => viewer(async (n) => (n ? (await receiptPage(r.id, n)).url : url), pages);
  }, (error) => { note.textContent = `⚠️ ${error.message}`; });
  const decide = (yes, path, title, text, kind) => button(yes, async () => {
    if (!(await ask(title, text, yes, kind))) return;
    toast((await send("POST", `/receipts/${r.id}/${path}`, {})).message);
    refresh();
  }, kind);
  const names = r.children.map((c) => c.name).join(", ");
  return h("div.card", photo, note,
    h("div.row", h("span.grow", h("small.soft", r.corrected ? t("Summa (o‘zgartirilgan)") : r.assumed ? t("Summa (chekdan o‘qilmadi)") : t("Chekdagi summa"))), h("span.big", money(r.amount))),
    r.assumed && h("p.warn", `⚠️ ${t("Summani chekdan o‘zingiz tekshiring.")}`),
    r.old_date && h("p.warn", `⚠️ ${t("Chek sanasi eski: {d}", { d: r.date })}`),
    r.children.map((c) => h("div.person",
      h("div.row", h("b.grow", c.name), h("span.sum", money(c.amount))), h("p.soft", c.group),
      c.months.length > 0 && h("p", `📅 ${t("Yopiladi")}: ${c.months.join(", ")}`),
      h("p", `${t("Qarzi")}: ${money(c.debt)} → `, h(`b.${c.after ? "bad" : "good"}`, c.after ? money(c.after) : t("qarz qolmaydi"))),
      c.surplus > 0 && h("p.good", `${t("Ortiqcha, keyingi oyga o‘tadi")}: ${money(c.surplus)}`))),
    h("p.soft", [r.sender && `👤 ${r.sender}`, r.created, r.code].filter(Boolean).join(" · ")),
    canDecide && [
      h("div.btns", decide(`✅ ${t("Pul tushdi")}`, "confirm", t("Pul kartaga tushdimi?"), `${names}\n${money(r.amount)}`, "ok"),
        decide(`❌ ${t("Rad etish")}`, "reject", t("Chek rad etilsinmi?"), `${names}\n${money(r.amount)}\n${t("Yuborgan odamga xabar boradi.")}`, "no")),
      button(`✏️ ${t("Summani o‘zgartirish")}`, () => formSheet(t("Summani o‘zgartirish"), [{ key: "amount", type: "money", label: t("Haqiqiy tushgan summa"), value: r.amount }], t("Saqlash"), async (v) => {
        toast((await send("PUT", `/receipts/${r.id}/amount`, v)).message); refresh();
      })),
    ]);
}

async function receiptsScreen() {
  const data = await get("/receipts");
  return [
    !data.can_decide && h("p.card.warn", data.card_owner ? t("Cheklarni faqat karta egasi tasdiqlaydi: {name}", { name: data.card_owner }) : t("Karta egasi sozlanmagan. Chekni tasdiqlab bo‘lmaydi.")),
    data.items.length ? data.items.map((r) => receiptCard(r, data.can_decide)) : empty("✅", t("Kutilayotgan chek yo‘q.")),
  ];
}

async function remind(ids, title) {
  if (!(await ask(t("Eslatma yuborilsinmi?"), title, t("Yuborish")))) return;
  const result = await send("POST", "/debtors/remind", { students: ids });
  toast(result.message, { bad: !result.sent });
  if (result.failed.length) showFailed(result.failed);
}

async function debtorsScreen(page) {
  const data = await get("/debtors");
  if (!data.count) return empty("🎉", t("Qarzdor yo‘q."));
  const chosen = data.groups.some((g) => g.key === page.group) ? page.group : "";
  const pdf = (key, name) => button(`📄 ${name}`, async () => toast((await send("POST", "/debtors/pdf", { group: key })).message));
  return [
    chips([["", `${t("Hammasi")} (${data.count})`], ...data.groups.map((g) => [g.key, `${g.name} (${g.count})`])], chosen, (key) => { page.group = key; refresh(); }),
    h("div.card", h("div.row", h("span.grow", t("Umumiy qarz")), h("span.big", money(data.total))), pdf("", t("Hammasini PDF qilib olish"))),
    data.groups.filter((g) => !chosen || g.key === chosen).map((g) => h("details.card", { open: Boolean(chosen) || data.groups.length === 1 },
      h("summary", h("span.grow", { className: "grow", style: { flex: "1" } }, h("b", g.name), h("div.soft", t("{n} ta talaba", { n: g.count }))), h("span.sum", money(g.total))),
      h("div",
        g.people.map((p) => h("div.person",
          h("div.row", h("b.grow", p.name), h("span.sum.bad", money(p.amount))),
          h("p.soft", p.months), p.paid > 0 && h("p.soft", `${t("Qisman to‘lagan")}: ${money(p.paid)}`), h("div", phones(p.phone)),
          h("div.btns", button(`🔔 ${t("Eslatma yuborish")}`, () => remind([p.id], p.name)), button(`💵 ${t("To‘lov kiritish")}`, () => go(t("To‘lov kiritish"), () => payScreen(p.id)))))),
        h("div.btns", pdf(g.key, t("Shu guruh PDF")), button(`🔔 ${t("Guruhga eslatma")}`, () => remind(g.people.map((p) => p.id), `${g.name}: ${t("{n} ta talaba", { n: g.count })}`)))))),
  ];
}

async function pickPayer(page) {
  const found = area(async () => {
    const data = await get(`/students${query({ q: page.q })}`);
    const shown = (page.q ? data.items : data.items.filter((s) => s.debt)).slice(0, 60);
    return shown.length ? list(shown.map((s) => item({ icon: "👤", title: s.name, note: s.group, end: h(`span.sum${s.debt ? ".bad" : ".good"}`, s.debt ? money(s.debt) : t("Qarzi yo‘q")), onclick: () => go(t("To‘lov kiritish"), () => payScreen(s.id)) })))
      : empty("🔍", page.q ? t("Hech narsa topilmadi.") : t("Qarzdor yo‘q."));
  });
  await found.reload();
  return [searchBox(t("Talaba ismi yoki telefoni"), page.q || "", (q) => { page.q = q; found.reload(); }), found];
}

async function payScreen(id) {
  const data = await get(`/payments/form${query({ student: id })}`);
  if (!data.total) return [empty("✅", t("{name}: qarzi yo‘q.", { name: data.name })), data.advance > 0 && h("p.card", `${t("Oldindan to‘langan")}: ${money(data.advance)}`)];
  return [
    h("div.card", h("h3", data.name), h("p.soft", data.group),
      data.items.map((i) => h("div.row", h("span.grow", i.label), h("span.sum", money(i.due)))),
      h("div.row", h("b.grow", t("Jami qarz")), h("span.big.bad", money(data.total)))),
    form([{ key: "amount", type: "money", label: t("Olingan summa"), value: data.total, hint: t("Pul avval eng eski oyga yoziladi.") }], `✅ ${t("To‘lovni saqlash")}`, async ({ amount }) => {
      if (!(await ask(t("To‘lov saqlansinmi?"), `${data.name}\n${money(amount)}`, t("Saqlash"), "ok"))) return;
      const result = await send("POST", "/payments", { student: id, amount });
      setDirty(false); toast(result.message, { undo: result.undo }); stack.pop(); render();
    }, "ok"),
  ];
}

async function historyScreen(page) {
  const rows = area(async () => {
    const data = await get(`/payments/history${query({ q: page.q })}`);
    const items = data.items, box = h("div.card.list"), more = h("div");
    const add = (part) => part.forEach((p) => box.append(item({ icon: p.amount < 0 ? "↩️" : "💵", title: p.name, note: [p.group, p.months, p.when, p.by].filter(Boolean).join(" · "), end: h(`span.sum${p.amount < 0 ? ".bad" : ".good"}`, money(p.amount)), onclick: () => openStudent(p.student, p.name) })));
    add(items);
    let loaded = items.length;
    const next = () => more.replaceChildren(...(loaded < data.total ? [button(t("Yana ko‘rsatish"), async () => { const part = (await get(`/payments/history${query({ q: page.q, offset: loaded })}`)).items; loaded += part.length; add(part); next(); })] : []));
    next();
    return [
      data.undo.map((u) => h("div.card.row", h("span.grow", u.target), button(`↩️ ${t("Bekor qilish")}`, async () => { toast((await send("POST", "/undo", { token: u.token })).message); refresh(); }))),
      items.length ? box : empty("📜", t("To‘lov topilmadi.")), h("div", { style: { marginTop: "12px" } }, more),
    ];
  });
  await rows.reload();
  return [searchBox(t("Ism, guruh yoki ID"), page.q || "", (q) => { page.q = q; rows.reload(); }), rows];
}

/* =========================================================== 📚 O'quv */

const studyTab = () => list([
  item({ icon: "✅", title: t("Yo‘qlama"), note: t("Hamma talaba bitta sahifada"), onclick: () => go(t("Yo‘qlama"), attendanceScreen) }),
  item({ icon: "👤", title: t("Talabalar va Zaxira"), note: t("Qidirish, qo‘shish, ko‘chirish"), onclick: () => go(t("Talabalar"), studentsScreen) }),
  item({ icon: "👥", title: t("Guruhlar"), note: t("Jadval, ustoz, narx"), onclick: () => go(t("Guruhlar"), () => groupsScreen()) }),
  item({ icon: "🎓", title: t("Kurslar"), note: t("Mehmonlar ko‘radigan ro‘yxat"), onclick: () => go(t("Kurslar"), coursesScreen) }),
  item({ icon: "👨‍🏫", title: t("Ustozlar"), note: t("Guruh biriktirish, taklif"), onclick: () => go(t("Ustozlar"), teachersScreen) }),
  item({ icon: "📝", title: t("Uyga vazifa"), note: t("Yozish va o‘chirish"), onclick: () => go(t("Uyga vazifa"), homeworkScreen) }),
]);

async function attendanceScreen(page) {
  const { items } = await get("/groups");
  const running = items.filter((g) => !g.frozen);
  if (!running.length) return empty("👥", t("Guruh yo‘q."));
  if (!running.some((g) => g.name === page.group)) return list(running.map((g) => item({ icon: "👥", title: g.name, note: `${g.days_text} · ${g.time_text}`, end: t("{n} ta", { n: g.students }), onclick: () => { page.group = g.name; render(); } })));
  const { items: lessons } = await get(`/lessons${query({ group: page.group })}`);
  return [
    chips(running.map((g) => [g.name, g.name]), page.group, (g) => { page.group = g; refresh(); }),
    lessons.length ? list(lessons.map((l) => item({
      icon: l.marked ? "✅" : "⏳", title: `${dmy(l.date)}${l.session ? ` · ${t("{n}-dars", { n: l.session })}` : ""}`, note: `${l.weekday}${l.date === me.today ? ` · ${t("Bugun")}` : ""}`,
      end: h("span.soft", l.marked ? t("Qilingan") : t("Belgilash")), onclick: () => go(page.group, () => markScreen(page.group, l.date, l.session)),
    }))) : h("p.card.soft", t("Hali o‘tgan dars yo‘q.")),
    button(`📅 ${t("Boshqa sana")}`, () => formSheet(t("Boshqa sana"), [{ key: "date", type: "date", label: t("Dars sanasi"), value: me.today }], t("Ochish"), async (v) => { setDirty(false); go(page.group, () => markScreen(page.group, v.date, 0)); })),
  ];
}

async function markScreen(group, date, session) {
  const data = await get(`/attendance${query({ group, date, session: session || 0 })}`);
  if (!data.students.length) return empty("👤", t("Guruhda talaba yo‘q."));
  const marks = Object.fromEntries(data.students.map((s) => [s.id, s.mark])), rows = {};
  const counter = h("p.soft"), kinds = [["present", "✅", t("Keldi")], ["absent", "❌", t("Kelmadi")], ["excused", "⏱", t("Sababli")]];
  const count = () => { const left = Object.values(marks).filter((m) => !m).length; counter.textContent = left ? t("Belgilanmagan: {n} ta", { n: left }) : t("Hammasi belgilandi"); };
  const paint = (id) => { for (const b of rows[id].children) b.classList.toggle("on", b.dataset.mark === marks[id]); count(); };
  const set = (id, mark) => { marks[id] = mark; setDirty(true); paint(id); };
  const people = data.students.map((s) => {
    rows[s.id] = h("div.marks", kinds.map(([mark, icon, name]) => { const b = h(`button.${mark}`, { type: "button", onclick: () => { buzz("tap"); set(s.id, mark); } }, icon, h("br"), name); b.dataset.mark = mark; return b; }));
    return h("div.card", h("b", s.name), rows[s.id]);
  });
  Object.keys(rows).forEach(paint);
  const save = async (extra) => {
    const missing = Object.keys(marks).find((id) => !marks[id]);
    if (missing) { rows[missing].scrollIntoView({ block: "center", behavior: "smooth" }); throw new Problem(-1, { error: t("Hamma talabani belgilang.") }); }
    try {
      const done = (r) => toast(r.message, { undo: r.undo });
      const result = await send("POST", "/attendance", { group, date, session: session || 0, marks, extra }, (last) => last.undo && done(last));
      setDirty(false); done(result);
      if (stack.length > 1) { stack.pop(); render(); }
    } catch (error) {
      if (error.data && error.data.reason === "needs_extra" && await ask(t("Qo‘shimcha dars ochilsinmi?"), error.message, t("Ochish va saqlash"))) return save(true);
      if (!(error.data && error.data.reason === "needs_extra")) throw error;
    }
  };
  return [
    h("div.card", h("b", `📅 ${dmy(date)}${session ? ` · ${t("{n}-dars", { n: session })}` : ""}`), counter,
      button(`✅ ${t("Hammasi keldi")}`, () => Object.keys(marks).forEach((id) => set(id, "present")))),
    people, h("div.sticky", button(`💾 ${t("Saqlash")}`, () => save(false), "main")),
  ];
}

async function studentsScreen(page) {
  const counts = h("div");
  const rows = area(async () => {
    const data = await get(`/students${query({ tab: page.tab, q: page.q })}`);
    counts.replaceChildren(chips([["", `${t("Faol")} (${data.active})`], ["reserve", `${t("Zaxira")} (${data.reserve})`]], page.tab || "", (tab) => { page.tab = tab; rows.reload(); }));
    return data.items.length ? list(data.items.map((s) => item({ icon: s.reserve ? "📦" : "👤", title: s.name, note: `${s.group} · ${s.id}`, end: s.debt ? h("span.sum.bad", money(s.debt)) : null, onclick: () => openStudent(s.id, s.name) })))
      : empty("🔍", t("Hech kim topilmadi."));
  });
  await rows.reload();
  return [searchBox(t("Ism, telefon yoki ID"), page.q || "", (q) => { page.q = q; rows.reload(); }), counts, button(`➕ ${t("Yangi talaba")}`, () => go(t("Yangi talaba"), () => addStudent()), "main"), rows];
}

const openStudent = (id, name) => go(name, () => studentScreen(id));
const groupOptions = async (first) => [...(first ? [["", first]] : []), ...(await get("/groups")).items.map((g) => [g.name, g.name])];

/* Asked only when the group already had lessons this month. null = cancelled. */
async function askStart(group) {
  const info = await get(`/groups/start-info${query({ group })}`);
  if (!info.ask) return "";
  const s = sheet(h("h3", t("Qachondan hisoblansin?")), h("p", t("Bu guruhda shu oyda {n} ta dars o‘tgan.", { n: info.held })),
    h("button.btn.main", { onclick: () => s.close("full") }, t("Oy boshidan (to‘liq to‘lov)")), h("button.btn", { onclick: () => s.close("new") }, t("Bugundan (qolgan darslar uchun)")));
  return s.promise;
}

async function addStudent() {
  return form([
    { key: "name", label: t("Ism va familiya") }, { key: "group", type: "select", label: t("Guruh"), options: await groupOptions(t("Tanlang")) },
    { key: "phone", type: "tel", label: t("Talaba telefoni"), placeholder: "+998" }, { key: "parent_phone", type: "tel", label: t("Ota-ona telefoni"), placeholder: "+998" },
    { key: "old_debt", type: "money", label: t("Eski qarzi (bo‘lsa)") },
  ], t("Qo‘shish"), async (v) => {
    if (!v.group) throw new Problem(-1, { error: t("Guruhni tanlang.") });
    const mode = await askStart(v.group);
    if (mode === null) return;
    let result;
    try { result = await send("POST", "/students", { ...v, mode }); }
    catch (error) {
      if (error.data.reason !== "twin") throw error;
      if (!(await ask(t("Baribir qo‘shilsinmi?"), error.message, t("Qo‘shish")))) return;
      result = await send("POST", "/students", { ...v, mode, twin: true });
    }
    setDirty(false); await ask(t("Talaba qo‘shildi"), result.message, t("Tayyor")); stack.pop(); render();
  });
}

async function moveStudent(s, restore) {
  const groups = (await groupOptions(t("Tanlang"))).filter(([g]) => restore || g !== s.group);
  formSheet(restore ? t("Guruhga qaytarish") : t("Boshqa guruhga o‘tkazish"), [
    { key: "group", type: "select", label: t("Yangi guruh"), options: groups },
    !restore && { key: "keep", type: "toggle", label: t("Eski guruhda ham qolsin") },
  ], t("O‘tkazish"), async (v) => {
    if (!v.group) throw new Problem(-1, { error: t("Guruhni tanlang.") });
    const mode = await askStart(v.group);
    if (mode === null) throw new Problem(-1, { error: t("Bekor qilindi.") });
    toast((await send("POST", `/students/${s.id}/${restore ? "restore" : "transfer"}`, { ...v, mode })).message); refresh();
  });
}

function startSheet(s) {
  const preview = h("div.card"), dates = s.start.dates;
  let chosen = s.start.start;
  const show = async () => {
    preview.replaceChildren(h("p.soft", t("Hisoblanmoqda…")));
    try {
      const p = await get(`/students/${s.id}/start${query({ date: chosen })}`);
      preview.replaceChildren(
        h("div.row", h("span.grow", `${t("Hozir")}: ${dmy(p.before.start)}`), h("span.sum", money(p.before.amount))),
        h("div.row", h("b.grow", `${t("Yangi")}: ${dmy(p.after.start)}`), h("span.big", money(p.after.amount))),
        h("p.soft", t("{n} ta dars uchun", { n: p.after.lessons })));
    } catch (error) { preview.replaceChildren(h("p.bad", error.message)); }
  };
  const save = async (body) => { toast((await send("POST", `/students/${s.id}/start`, body)).message); box.close(); refresh(); };
  const pick = h("select", { onchange: () => { chosen = pick.value; show(); } }, dates.map((d) => h("option", { value: d, selected: d === chosen }, dmy(d))));
  const box = sheet(h("h3", t("Boshlanish sanasi")), h("label.field", h("span", t("Qaysi darsdan boshlagan?")), pick), preview,
    button(t("Saqlash"), () => save({ date: chosen }), "main"), button(t("Sikl boshidan hisoblash"), () => save({})));
  show();
}

function linkSheet(s) {
  let relation = "";
  const found = area(async () => {
    const data = await get(`/links${query({ q: linkSheet.q })}`);
    const kinds = h("div");
    const drawKinds = () => kinds.replaceChildren(chips(data.relations.map((r) => [r.key, r.name]), relation, (key) => { relation = key; drawKinds(); }, true));
    drawKinds();
    return [h("p", { style: { fontWeight: "600" } }, t("Talabaga kim bo‘ladi?")), kinds, h("div", { style: { height: "12px" } }), data.items.length ? list(data.items.map((p) => item({ icon: "👤", title: p.name, note: p.phone || p.chat_id, onclick: async () => {
      if (!relation) { toast(t("Avval kim ekanini tanlang."), { bad: true }); return; }
      try { toast((await send("POST", `/students/${s.id}/links`, { target: p.chat_id, relation })).message); box.close(); refresh(); } catch (error) { failed(error); }
    } }))) : linkSheet.q ? h("p.soft", t("Hech kim topilmadi. Odam avval botga kirgan bo‘lishi kerak.")) : null];
  });
  linkSheet.q = "";
  const box = sheet(h("h3", t("Ota-ona yoki qarindosh ulash")), searchBox(t("Ism yoki telefon"), "", (q) => { linkSheet.q = q; found.reload(); }), found);
  found.reload();
}

async function studentScreen(id) {
  const s = await get(`/students/${id}`), f = s.fields;
  const remove = async () => {
    if (!(await ask(t("Talaba butunlay o‘chirilsinmi?"), `${s.name}\n${t("Buni qaytarib bo‘lmaydi. Vaqtincha ketgan bo‘lsa, Zaxiraga o‘tkazing.")}`, t("O‘chirish"), "danger"))) return;
    toast((await send("DELETE", `/students/${id}`, {})).message); stack.pop(); render();
  };
  return [
    h("div.card", h("p.soft", `${s.reserve ? `📦 ${t("Zaxira")} · ` : ""}${s.group} · ${s.id}`),
      h("div.row", h("span.grow", t("Qarzi")), h(`span.big.${s.debt ? "bad" : "good"}`, s.debt ? money(s.debt) : t("Yo‘q"))),
      s.debt_months && h("p.soft", s.debt_months), s.advance > 0 && h("p.good", `${t("Oldindan to‘langan")}: ${money(s.advance)}`),
      h("div", phones(f.phone)), s.debt > 0 && button(`💵 ${t("To‘lov kiritish")}`, () => go(t("To‘lov kiritish"), () => payScreen(id)), "main")),
    h("div.card", h("h3", t("Davomat (shu oy)")), h("div.row", h("span.grow", `✅ ${t("Keldi")}: ${s.attendance.attended}`), h("span.grow", `❌ ${t("Kelmadi")}: ${s.attendance.missed}`), h("span", `${t("Dars")}: ${s.attendance.held}`))),
    s.start && h("div.card", h("h3", t("Boshlanish sanasi")), h("div.row", h("span.grow", dmy(s.start.start)), h("span.sum", money(s.start.amount))),
      s.start.paid ? h("p.soft", t("Bu oy to‘langan.")) : button(`📅 ${t("Boshlanish sanasini o‘zgartirish")}`, () => startSheet(s))),
    h("div.card", h("h3", t("Ota-onasi")),
      s.parents.map((p) => h("div.person", h("b", `${p.who}: ${p.name || "—"}`), h("p.soft", p.chat_id ? `✅ ${t("Botga ulangan")}` : t("Botga ulanmagan")), h("div", phones(p.phone)))),
      s.links.map((l) => h("div.person", h("div.row", h("span.grow", h("b", l.name), h("div.soft", l.relation)), button(t("Uzish"), async () => {
        if (await ask(t("Bog‘lanish uzilsinmi?"), l.name, t("Uzish"), "danger")) { toast((await send("DELETE", `/links/${l.id}`, {})).message); refresh(); }
      }, "no")))),
      !s.parents.length && !s.links.length && h("p.soft", t("Hali kiritilmagan.")),
      h("div.btns", button(`🔗 ${t("Odam ulash")}`, () => linkSheet(s)), button(`📨 ${t("Taklif havolasi")}`, async () => {
        const kind = sheet(h("h3", t("Kim uchun?")), h("button.btn", { onclick: () => kind.close("student") }, t("Talaba uchun")), h("button.btn", { onclick: () => kind.close("parent") }, t("Ota-ona uchun")));
        const who = await kind.promise;
        if (who) share(s.invite[who]);
      }))),
    h("details.card", h("summary", h("b", { style: { flex: "1" } }, `📜 ${t("To‘lovlar tarixi")} (${s.payments.length})`)),
      h("div", s.payments.length ? s.payments.map((p) => h("div.person.row", h("span.grow", p.months, h("div.soft", p.when)), h(`span.sum.${p.amount < 0 ? "bad" : "good"}`, money(p.amount)))) : h("p.soft", t("To‘lov yo‘q.")))),
    h("details.card", h("summary", h("b", { style: { flex: "1" } }, `✏️ ${t("Ma’lumotlarini tahrirlash")}`)), h("div", form([
      { key: "name", label: t("Ism va familiya"), value: f.name }, { key: "phone", type: "tel", label: t("Telefon"), value: f.phone },
      { key: "telegram", label: "Telegram", value: f.telegram, placeholder: "@username" },
      { key: "father_name", label: t("Otasining ismi"), value: f.father_name }, { key: "father_phone", type: "tel", label: t("Otasining telefoni"), value: f.father_phone },
      { key: "mother_name", label: t("Onasining ismi"), value: f.mother_name }, { key: "mother_phone", type: "tel", label: t("Onasining telefoni"), value: f.mother_phone },
    ], t("Saqlash"), async (v) => { toast((await send("PUT", `/students/${id}`, v)).message); setDirty(false); stack[stack.length - 1].title = v.name; refresh(); }))),
    h("div.btns",
      s.reserve ? button(`↩️ ${t("Guruhga qaytarish")}`, () => moveStudent(s, true), "main") : [
        button(`🔄 ${t("Boshqa guruhga o‘tkazish")}`, () => moveStudent(s, false)),
        button(`📦 ${t("Zaxiraga o‘tkazish")}`, async () => {
          if (!(await ask(t("Zaxiraga o‘tkazilsinmi?"), `${s.name}\n${t("Ma’lumotlari saqlanadi.")}`, t("O‘tkazish")))) return;
          const r = await send("POST", `/students/${id}/reserve`, {}); toast(r.message, { undo: r.undo }); refresh();
        })],
      button(`🗑 ${t("O‘chirish")}`, remove, "no")),
  ];
}

/* ---- Guruhlar */

async function groupsScreen(only) {
  const { items } = await get("/groups");
  const shown = only ? items.filter((g) => g.name === only) : items;
  return [
    !only && button(`➕ ${t("Yangi guruh")}`, () => go(t("Yangi guruh"), () => groupForm(null)), "main"),
    shown.length ? shown.map((g) => h("div.card", h("div.row", h("h3.grow", g.name), g.frozen && h("span.badge", `❄️ ${t("To‘xtatilgan")}`)),
      h("p", `📅 ${g.days_text || "—"} · 🕒 ${g.time_text || "—"}${g.daily > 1 ? ` · ${t("kuniga {n} ta dars", { n: g.daily })}` : ""}`),
      h("p", `👨‍🏫 ${g.teacher || t("Ustoz biriktirilmagan")}`), h("p", `💰 ${money(g.fee)} · 👤 ${t("{n} ta talaba", { n: g.students })}`),
      h("p.soft", `${g.start ? `${t("Boshlangan")}: ${g.start} · ` : ""}${t("Dars")}: ${g.held}/${g.lessons}`),
      h("div.btns", button(`✏️ ${t("Tahrirlash")}`, () => go(g.name, () => groupForm(g))), button(`👤 ${t("Talabalar")}`, () => go(g.name, () => groupStudents(g.name))))))
      : empty("👥", t("Guruh yo‘q.")),
  ];
}

async function groupStudents(group) {
  const { items } = await get(`/students${query({ group })}`);
  return items.length ? list(items.map((s) => item({ icon: "👤", title: s.name, note: s.phone || s.id, end: s.debt ? h("span.sum.bad", money(s.debt)) : null, onclick: () => openStudent(s.id, s.name) }))) : empty("👤", t("Guruhda talaba yo‘q."));
}

async function groupForm(g) {
  const teachers = (await get("/teachers")).items;
  const start = g && g.start ? g.start.split(".").reverse().join("-") : "";
  const old = g ? { name: g.name, days: g.days, time: g.time, daily: String(g.daily), lessons: String(g.lessons), fee: g.fee, teacher: g.teacher_id, start, chat_id: g.chat_id } : {};
  const main = form([
    { key: "name", label: t("Guruh nomi"), value: old.name }, { key: "days", type: "days", label: t("Dars kunlari"), value: old.days },
    { key: "time", label: t("Dars vaqti"), value: old.time, placeholder: "14:00", hint: t("Kunlari har xil bo‘lsa: Dush 14:00, Chor 15:30. Kuniga 2 dars bo‘lsa: 10:00 / 11:30") },
    { key: "daily", type: "select", label: t("Kuniga nechta dars"), value: old.daily || "1", options: [["1", "1"], ["2", "2"]] },
    { key: "lessons", type: "select", label: t("Oyiga nechta dars"), value: old.lessons || "12", options: [["8", "8"], ["12", "12"]] },
    { key: "fee", type: "money", label: t("Oylik to‘lov"), value: old.fee || 425000 },
    { key: "teacher", type: "select", label: t("Ustoz"), value: old.teacher, options: [["", t("Tanlanmagan")], ...teachers.map((x) => [x.id, x.name])] },
    { key: "start", type: "date", label: t("Sikl boshlanish sanasi"), value: start },
    g && { key: "chat_id", label: t("Telegram guruh raqami"), value: old.chat_id, placeholder: "-100…" },
    g && { key: "announce", type: "toggle", label: t("Guruhga 1 ta umumiy xabar yuborilsinmi?"), value: true },
  ], g ? t("Saqlash") : t("Guruh ochish"), async (v) => {
    if (!g) {
      const result = await send("POST", "/groups", v);
      setDirty(false); await ask(t("Guruh ochildi"), result.message, t("Tayyor")); stack.pop(); render(); return;
    }
    const changed = Object.fromEntries(Object.entries(v).filter(([key, value]) => key in old && JSON.stringify(value) !== JSON.stringify(old[key])));
    const result = await send("PUT", "/groups", { ...changed, group: g.name, announce: v.announce });
    toast(result.message); setDirty(false); stack.pop(); render();
  });
  if (!g) return main;
  return [main, h("div.btns",
    button(g.frozen ? `▶️ ${t("Davom ettirish")}` : `❄️ ${t("Vaqtincha to‘xtatish")}`, async () => {
      if (!(await ask(g.frozen ? t("Guruh davom etsinmi?") : t("Guruh to‘xtatilsinmi?"), g.name, t("Ha")))) return;
      toast((await send("POST", "/groups/freeze", { group: g.name, freeze: !g.frozen })).message); stack.pop(); render();
    }),
    button(`🗑 ${t("Guruhni o‘chirish")}`, () => formSheet(t("Guruhni o‘chirish"), [{ key: "confirm", label: t("Tasdiqlash uchun guruh nomini yozing: {name}", { name: g.name }), hint: t("Talabalari Zaxiraga o‘tadi.") }], t("O‘chirish"), async (v) => {
      toast((await send("DELETE", "/groups", { group: g.name, confirm: v.confirm })).message); stack.pop(); render();
    }, "danger"), "no"))];
}

/* ---- Kurslar, ustozlar, vazifa */

function courseSheet(c) {
  formSheet(c ? c.name : t("Yangi kurs"), [
    { key: "name", label: t("Kurs nomi"), value: c && c.name }, { key: "description", type: "area", label: t("Tavsifi"), value: (c && c.description) || "" },
    { key: "price", type: "money", label: t("Oylik narxi"), value: c && Number(digits(c.price)) }, { key: "duration", label: t("Davomiyligi"), value: c && c.duration },
    { key: "schedule", label: t("Jadvali"), value: c && c.schedule }, c && { key: "active", type: "toggle", label: t("Mehmonlarga ko‘rinsin"), value: Boolean(c.is_active ?? 1) },
  ], t("Saqlash"), async (v) => { toast((await send(c ? "PUT" : "POST", c ? `/courses/${c.id}` : "/courses", v)).message); refresh(); });
}
async function coursesScreen() {
  const { items } = await get("/courses");
  return [button(`➕ ${t("Yangi kurs")}`, () => courseSheet(null), "main"), items.map((c) => h("div.card", h("h3", c.name), c.is_active === 0 && h("p.soft", t("Yashirilgan")), h("p.soft", c.description),
    h("p", [Number(digits(c.price)) ? money(Number(digits(c.price))) : "", c.duration, c.schedule].filter(Boolean).join(" · ")),
    h("div.btns", button(`✏️ ${t("Tahrirlash")}`, () => courseSheet(c)), button(`🗑 ${t("O‘chirish")}`, async () => {
      if (await ask(t("Kurs o‘chirilsinmi?"), c.name, t("O‘chirish"), "danger")) { toast((await send("DELETE", `/courses/${c.id}`, {})).message); refresh(); }
    }, "no"))))];
}

async function teachersScreen() {
  const [{ items }, groups] = await Promise.all([get("/teachers"), groupOptions(t("Tanlang"))]);
  return [
    button(`📨 ${t("Yangi ustozni taklif qilish")}`, () => formSheet(t("Ustozni taklif qilish"), [{ key: "group", type: "select", label: t("Guruh (ixtiyoriy)"), options: [["", t("Guruhsiz")], ...groups.slice(1)] }], t("Havola olish"), async (v) => { share((await send("POST", "/teachers/invite", v)).link); }), "main"),
    items.length ? items.map((x) => h("div.card", h("h3", x.name || x.id), h("p", `👥 ${x.groups.join(", ") || t("Guruhi yo‘q")}`), h("div", phones(x.phone), userLink(x.username)),
      h("div.btns",
        button(`👥 ${t("Guruh biriktirish")}`, () => formSheet(x.name, [{ key: "group", type: "select", label: t("Guruh"), options: groups }], t("Biriktirish"), async (v) => { toast((await send("POST", `/teachers/${x.id}/assign`, v)).message); refresh(); })),
        button(`✏️ ${t("Tahrirlash")}`, () => formSheet(x.name, [{ key: "name", label: t("Ism va familiya"), value: x.name }, { key: "phone", type: "tel", label: t("Telefon"), value: x.phone }], t("Saqlash"), async (v) => { toast((await send("PUT", `/teachers/${x.id}`, v)).message); refresh(); })),
        button(`🗑 ${t("O‘chirish")}`, async () => {
          if (await ask(t("Ustoz o‘chirilsinmi?"), `${x.name}\n${x.groups.join(", ")}`, t("O‘chirish"), "danger")) { toast((await send("DELETE", `/teachers/${x.id}`, {})).message); refresh(); }
        }, "no")))) : empty("👨‍🏫", t("Ustoz yo‘q.")),
  ];
}

async function homeworkScreen(page) {
  const groups = await groupOptions(t("Hammasi"));
  const { items } = await get(`/homework${query({ group: page.group })}`);
  return [
    button(`➕ ${t("Yangi vazifa")}`, () => formSheet(t("Yangi vazifa"), [
      { key: "group", type: "select", label: t("Guruh"), value: page.group, options: [["", t("Tanlang")], ...groups.slice(1)] }, { key: "date", type: "date", label: t("Qaysi darsga"), value: me.today },
      { key: "text", type: "area", label: t("Vazifa"), max: 3000 }, { key: "send", type: "toggle", label: t("Talaba va ota-onalarga yuborilsin"), value: true },
    ], t("Saqlash"), async (v) => { const r = await send("POST", "/homework", v); toast(r.message); refresh(); if (r.failed && r.failed.length) showFailed(r.failed); }), "main"),
    chips(groups, page.group || "", (g) => { page.group = g; refresh(); }),
    items.length ? items.map((x) => h("div.card", h("div.row", h("b.grow", x.group), h("span.soft", x.date)), h("p", x.text), button(`🗑 ${t("O‘chirish")}`, async () => {
      if (await ask(t("Vazifa o‘chirilsinmi?"), x.text.slice(0, 200), t("O‘chirish"), "danger")) { toast((await send("DELETE", `/homework/${x.id}`, {})).message); refresh(); }
    }, "no"))) : empty("📝", t("Vazifa yo‘q.")),
  ];
}

/* =========================================================== ⚙️ Boshqaruv */

async function manageTab() {
  const data = await get("/dashboard");
  return list([
    item({ icon: "📢", title: t("E’lonlar"), note: t("Hammaga yoki tanlangan guruhlarga"), onclick: () => go(t("E’lonlar"), announceScreen) }),
    item({ icon: "🆕", title: t("So‘rovlar"), note: t("Qo‘shilmoqchi bo‘lganlar"), count: data.requests, onclick: () => go(t("So‘rovlar"), requestsScreen) }),
    item({ icon: "👥", title: t("Odamlar va ruxsatlar"), note: t("Adminlar, kuzatuvchilar, bloklaganlar"), onclick: () => go(t("Odamlar"), peopleScreen) }),
    item({ icon: "📊", title: t("Hisobotlar"), note: t("Tushum, reja, PDF va CSV"), onclick: () => go(t("Hisobotlar"), reportsScreen) }),
    item({ icon: "⚙️", title: t("Sozlamalar"), note: t("Til, sinxronizatsiya, yil almashuvi"), onclick: () => go(t("Sozlamalar"), settingsScreen) }),
  ]);
}

const userLink = (name) => (name ? h("a.tel", { href: `https://t.me/${name}`, onclick: (e) => { if (tg && tg.openTelegramLink) { e.preventDefault(); tg.openTelegramLink(`https://t.me/${name}`); } } }, `@${name}`) : null);

function personCard(p) {
  return h("div.person", h("b", p.name), h("p.soft", [...(p.roles || [p.role]), p.group].filter(Boolean).join(" · ")),
    (p.children || []).map((c) => h("p", `👤 ${c.name}${c.group ? ` · ${c.group}` : ""}`)), p.detail && h("p", p.detail),
    h("div", phones(p.phone), " ", userLink(p.username)),
    h("p.soft", `ID: ${p.chat_id || "—"}`), p.reason && h("p.bad", `⛔️ ${p.reason}`), p.when && h("p.soft", p.when));
}
const showFailed = (people) => sheet(h("h3", t("Yetmagan odamlar: {n} ta", { n: people.length })), h("div.card", people.map(personCard)));

async function announceScreen(page) {
  const { items: groups } = await get("/groups");
  const kind = page.kind || "all";
  const text = h("textarea", { value: page.text || "", maxLength: 3500, oninput: () => { page.text = text.value; setDirty(Boolean(text.value)); } });
  const body = () => ({
    kind: ["student", "parent", "teacher"].includes(kind) ? "role" : kind, role: kind, groups: page.groups || [], group_chats: Boolean(page.chats), text: page.text || "",
  });
  const preview = async () => {
    const p = await send("POST", "/announce/preview", body());
    if (!p.count) { toast(t("Qabul qiluvchi topilmadi."), { bad: true }); return; }
    const box = sheet(h("h3", t("Aynan {n} ta manzilga yuboriladi", { n: p.count })), h("p.soft", t("Odamlar: {a} · Guruh chatlari: {b}", { a: p.people, b: p.chats })), h("div.card", h("p", p.text)),
      p.last && h("p.warn", `⚠️ ${t("Bu e’lon oldin yuborilgan: {d}", { d: p.last })}`),
      button(`📢 ${t("{n} ta manzilga yuborish", { n: p.count })}`, async () => {
        const r = await send("POST", "/announce/send", { ...body(), count: p.count, confirmed: true });
        page.text = ""; setDirty(false); box.close(); toast(t("Yuborildi: {a} / {b}", { a: r.sent, b: r.total })); refresh();
        if (r.failed.length) showFailed(r.failed);
      }, "main"), h("button.btn", { onclick: () => box.close() }, t("Bekor qilish")));
  };
  return [
    h("h2", t("Kimga?")),
    chips([["all", t("Hammaga")], ["student", t("Talabalar")], ["parent", t("Ota-onalar")], ["teacher", t("Ustozlar")], ["groups", t("Guruhlarni tanlash")], ["receipt", `🧾 ${t("Chek haqida e’lon")}`]], kind, (key) => { page.kind = key; refresh(); }, true),
    kind === "groups" && h("div.card", h("div.chips.wrap", groups.map((g) => h(`button.chip${(page.groups || []).includes(g.name) ? ".on" : ""}`, { onclick: (e) => {
      const now = page.groups || [], on = now.includes(g.name);
      page.groups = on ? now.filter((x) => x !== g.name) : [...now, g.name]; e.currentTarget.classList.toggle("on", !on);
    } }, g.name)))),
    kind === "receipt" ? h("p.card", t("Tayyor matn: chekni botga qanday yuborish tushuntiriladi.")) : h("div.card", h("label.field", h("span", t("E’lon matni")), text),
      ["all", "groups"].includes(kind) && h("button.toggle", { role: "switch", "aria-checked": String(Boolean(page.chats)), onclick: (e) => { page.chats = !page.chats; e.currentTarget.setAttribute("aria-checked", String(page.chats)); } }, h("i"), h("span", t("Telegram guruhlariga ham yuborilsin")))),
    button(`👁 ${t("Ko‘rib chiqish")}`, preview, "main"),
  ];
}

async function requestsScreen() {
  const { items } = await get("/requests");
  const decide = (r, text, decision, kind) => button(text, async () => {
    let mode = "";
    if (decision === "approve" && r.ask_start && r.kind === "join") { mode = await askStart(r.group); if (mode === null) return; }
    else if (r.kind !== "lead" && !(await ask(text, r.name, text, kind === "no" ? "danger" : "ok"))) return;
    toast((await send("POST", `/requests/${r.kind}/${r.id}`, { decision, mode })).message); refresh();
  }, kind);
  return items.length ? items.map((r) => h("div.card", h("h3", r.name || r.chat_id), h("p", r.detail), r.group && h("p", `👥 ${r.group}`), h("div", phones(r.phone), userLink(r.username)), h("p.soft", r.when),
    h("div.btns", r.kind === "lead" ? decide(r, `✅ ${t("Bog‘landim")}`, "approve", "ok") : [
      decide(r, `✅ ${r.dual ? t("Ikkala rol qolsin") : t("Tasdiqlash")}`, "approve", "ok"), r.dual && decide(r, `🔄 ${t("Yangi rolga almashtirish")}`, "replace"), decide(r, `❌ ${t("Rad etish")}`, "reject", "no")]))) : empty("✅", t("Yangi so‘rov yo‘q."));
}

async function peopleScreen(page) {
  const tab = page.tab || "users", { items } = await get(`/people${query({ tab })}`);
  const remove = (path, title, name) => button(t("O‘chirish"), async () => {
    if (await ask(title, name, t("O‘chirish"), "danger")) { toast((await send("DELETE", path, {})).message); refresh(); }
  }, "no");
  const invite = (path, text) => button(`📨 ${text}`, async () => share((await send("POST", path, {})).link), "main");
  const status = { active: ["good", t("Faol")], inactive: ["warn", t("7 kundan beri kirmagan")], missing: ["bad", t("Botga ulanmagan")] };
  const rows = area(() => {
    const q = (page.q || "").toLowerCase(), found = items.filter((p) => !q || `${p.name} ${p.detail || ""} ${p.phone || ""} ${p.username || ""} ${p.chat_id || ""}`.toLowerCase().includes(q));
    const shown = found.slice(0, 150);
    return shown.length ? [h("p.soft", `${t("Jami: {n} ta", { n: found.length })}`), h("div.card", shown.map((p) => {
      const card = personCard(p);
      if (tab === "users") { const [color, name] = status[p.status] || ["soft", p.status]; card.append(h(`p.${color}`, name + (p.last ? ` · ${p.last}` : ""))); if (p.student) card.append(button(t("Talaba kartasi"), () => openStudent(p.student, p.name))); }
      if (tab === "admins") card.append(p.main ? h("p.soft", t("Asosiy admin")) : p.fixed || p.me ? h("p.soft", p.me ? t("Bu siz") : t("Doimiy admin")) : remove(`/admins/${p.chat_id}`, t("Admin o‘chirilsinmi?"), p.name));
      if (tab === "observers") card.append(remove(`/observers/${p.chat_id}`, t("Kuzatuvchi o‘chirilsinmi?"), p.name));
      return card;
    }))] : empty("👥", tab === "blocked" ? t("Botni bloklagan odam yo‘q.") : t("Hech kim topilmadi."));
  });
  await rows.reload();
  return [
    chips([["users", t("Foydalanuvchilar")], ["admins", t("Adminlar")], ["observers", t("Kuzatuvchilar")], ["blocked", t("Bloklaganlar")]], tab, (key) => { page.tab = key; page.q = ""; refresh(); }),
    tab === "admins" && invite("/admins/invite", t("Yangi admin taklif qilish")), tab === "observers" && invite("/observers/invite", t("Kuzatuvchi taklif qilish")),
    items.length > 8 && searchBox(t("Ism, telefon yoki ID"), page.q || "", (q) => { page.q = q; rows.reload(); }), rows,
  ];
}

async function reportsScreen(page) {
  const data = await get(`/reports${query({ month: page.month })}`), top = Math.max(1, ...data.months.map((m) => m.amount));
  const short = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1).replace(".0", "")} ${t("mln")}` : n >= 1e3 ? `${Math.round(n / 1e3)} ${t("ming")}` : n > 0 ? n : "—");
  const step = (by) => { const [y, m] = data.month.split("-").map(Number), n = y * 12 + m - 1 + by; page.month = `${Math.floor(n / 12)}-${String((n % 12) + 1).padStart(2, "0")}`; refresh(); };
  const file = (kind, name) => button(`📄 ${name}`, async () => toast((await send("POST", `/reports/${kind}`, { month: data.month })).message));
  return [
    h("div.card.row", h("button.btn", { style: { width: "56px" }, "aria-label": t("Oldingi oy"), onclick: () => step(-1) }, "←"), h("h3.grow", { style: { textAlign: "center" } }, data.title),
      h("button.btn", { style: { width: "56px" }, "aria-label": t("Keyingi oy"), disabled: data.current, onclick: () => step(1) }, "→")),
    h("div.card", h("p.soft", t("Tushgan pul")), h("div.big", money(data.collected)),
      data.rate !== null ? [h("div.meter", h("i", { style: { width: `${Math.max(0, Math.min(100, data.rate))}%` } })), h("p", t("Rejaning {r} foizi. Reja: {s}", { r: data.rate, s: money(data.plan) }))]
        : h("p.soft", t("Reja faqat joriy oy uchun hisoblanadi: o‘tgan oylardagi talabalar soni saqlanmagan."))),
    h("div.card", h("h3", t("Oxirgi 6 oy")), h("div.columns", data.months.map((m) => h(`button${m.month === data.month ? ".on" : ""}`, { title: `${m.name}: ${money(m.amount)}`, "aria-label": `${m.name}: ${money(m.amount)}`, onclick: () => toast(`${m.name}: ${money(m.amount)}`) },
      short(m.amount), h("i", { style: { height: `${Math.max(0, (m.amount / top) * 150)}px` } })))), h("div.names", data.months.map((m) => h("span", m.name.slice(0, 3))))),
    h("div.card", h("h3", t("Guruhlar bo‘yicha")), data.groups.length ? data.groups.map((g) => h("div.person", h("div.row", h("b.grow", g.name || "—"), h("span.sum", money(g.collected))),
      data.current && g.plan > 0 && [h("div.meter", h("i", { style: { width: `${Math.max(0, Math.min(100, (100 * g.collected) / g.plan))}%` } })), h("p.soft", `${t("Reja")}: ${money(g.plan)} · ${t("{n} ta talaba", { n: g.students })}${g.debt ? ` · ${t("Qarz")}: ${money(g.debt)}` : ""}`)])) : h("p.soft", t("Bu oyda to‘lov yo‘q."))),
    h("div.btns", file("pdf", t("PDF olish")), file("csv", t("CSV olish (Excel)"))),
    data.today && h("details.card", h("summary", h("b", { style: { flex: "1" } }, `📋 ${t("Bugungi hisobot")}`)), h("div", h("p", data.today))),
  ];
}

async function settingsScreen() {
  const data = await get("/settings");
  const roles = { admin: t("Admin"), teacher: t("Ustoz"), student: t("Talaba"), parent: t("Ota-ona"), observer: t("Kuzatuvchi") };
  return [
    h("div.card", h("h3", t("Til")), chips([["latn", "O‘zbekcha"], ["cyrl", "Ўзбекча"]], me.lang, async (lang) => {
      try { await send("PUT", "/settings/lang", { lang }); await load(); openTab(3); } catch (error) { failed(error); }
    })),
    me.roles.length > 0 && h("div.card", h("h3", t("Rolni almashtirish")), h("p.soft", t("Yangi menyu bot chatida ochiladi.")),
      chips(me.roles.map((r) => [r, roles[r] || r]), me.active_role, async (role) => { try { toast((await send("PUT", "/settings/role", { role })).message); await load(); refresh(); } catch (error) { failed(error); } }, true)),
    h("div.card", h("h3", t("Google jadval bilan sinxronizatsiya")), syncBadge(data.sync) || h("p.soft", t("O‘chirilgan")),
      data.sync.conflict && h("p.bad", t("Jadval qo‘lda o‘zgartirilgan va mos kelmayapti. Batafsil: botda /sync")),
      data.sync.state !== "off" && button(`🔄 ${t("Sinxronizatsiyani yangilash")}`, async () => { toast((await send("POST", "/sync/refresh", {})).message); refresh(); })),
    h("div.card", h("h3", t("Umumiy sozlamalar")),
      h("div.row", h("span.grow", t("Standart oylik to‘lov")), h("b", money(data.fee))), h("div.row", h("span.grow", t("Guruhlar soni")), h("b", data.groups)),
      h("div.row", h("span.grow", t("Karta egasi")), h("b", data.card_owner || t("Sozlanmagan"))),
      h("div.row", h("span.grow", t("Cheklar guruhi")), h("b", data.receipt_log ? t("Ulangan") : t("Sozlanmagan"))), h("div.row", h("span.grow", t("AI yordamchi")), h("b", data.ai ? t("Yoqilgan") : t("O‘chirilgan")))),
    h("div.card", h("h3", t("Yil almashuvi")), h("p.soft", t("Hamma guruh uchun {y}-yil varaqlari ochiladi.", { y: data.year })),
      button(`📅 ${t("{y}-yilga o‘tish", { y: data.year })}`, () => formSheet(t("Yil almashuvi"), [{ key: "confirm", mode: "numeric", label: t("Tasdiqlash uchun {y} deb yozing", { y: data.year }) }], t("O‘tkazish"), async (v) => {
        const r = await send("POST", "/settings/rollover", v); toast(r.message); refresh();
      }, "danger"), "no")),
  ];
}

/* =========================================================== start */

async function load() {
  Object.assign(me, await get("/me"));
  document.documentElement.lang = me.lang === "cyrl" ? "uz-Cyrl" : "uz";
  tabs.splice(0, tabs.length,
    { icon: "📋", title: t("Bugun"), screen: home }, { icon: "💳", title: t("To‘lovlar"), screen: moneyTab },
    { icon: "📚", title: t("O‘quv"), screen: studyTab }, { icon: "⚙️", title: t("Boshqaruv"), screen: manageTab });
  document.getElementById("tabs").hidden = false;
}

async function start() {
  const view = document.getElementById("view");
  try { await load(); openTab(0); }
  catch (error) { view.replaceChildren(empty(error.status === 403 ? "🔒" : "⚠️", error.message), ...(error.status === 403 ? [] : [button("Qayta urinish", start, "main")])); }
}
start();
