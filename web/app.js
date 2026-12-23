"use strict";
/* 页面只用文字节点拼内容，任何来自模型或使用者的文字都不会当成网页代码执行。 */
const $ = s => document.querySelector(s);
function h(tag, props, ...kids) {
  const [name, ...cls] = tag.split("."), el = document.createElement(name);
  if (cls.length) el.className = cls.join(" ");
  if (props && (typeof props !== "object" || props instanceof Node || Array.isArray(props))) { kids.unshift(props); props = null; }
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.style.cssText = v;
    else if (k === "value" || k === "checked" || k === "disabled") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(9).filter(x => x != null && x !== false).map(x => x instanceof Node ? x : String(x)));
  return el;
}
const fill = (el, ...kids) => { el.replaceChildren(...kids.flat(9).filter(Boolean)); return el; };
const fmt = (x, n = 1) => x == null ? "—" : Number(x).toFixed(n);
const short = id => id.split("/").pop();
const MARK = { ok: "✓", warn: "!", bad: "✕" };
const tag = (level, text) => h("span.tag" + (level ? "." + level : ""), MARK[level] ? h("span", { "aria-hidden": "true" }, MARK[level]) : null, text);
const btn = (text, fn, cls = "") => h("button" + (cls ? "." + cls : ""), { type: "button", onclick: fn }, text);
const field = (label, input, hint) => h("label.field", h("span", label), input, hint ? h("small", hint) : null);
const check = (label, on, hint) => { const i = h("input", { type: "checkbox", checked: !!on }); const l = h("label.check", i, h("span", label, hint ? h("small", { style: "display:block" }, hint) : null)); l.box = i; return l; };
const num = (v, extra) => h("input", Object.assign({ type: "number", value: v, step: "any", min: 0 }, extra));

let key = "", S = null, page = "machine", seq = 0, live = null, watching = new Map(), chat = [];
const admin = () => S && S.role === "admin";

/* ---- 接口 ---- */
async function call(path, body) {
  const r = await fetch(path, { method: body ? "POST" : "GET", headers: Object.assign({ "X-Access-Key": key }, body ? { "Content-Type": "application/json" } : {}), body: body && JSON.stringify(body) });
  if (r.status === 401) { login("访问密钥不对，或已被停用"); throw new Error("请重新登录"); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || "请求失败（" + r.status + "）");
  return d;
}
function toast(text) { const t = h("div.toast", text); $("#toasts").append(t); setTimeout(() => t.remove(), text.length > 12 ? 6000 : 2500); }
const attempt = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };
async function save(blob, name) { const a = h("a", { href: URL.createObjectURL(blob), download: name }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000); }

/* ---- 登录 ---- */
function login(error) {
  S = null; clearInterval(live);
  document.querySelectorAll("dialog").forEach(d => d.remove());
  const input = h("input", { type: "password", autocomplete: "off", "aria-label": "访问密钥" });
  fill($("#app"), h("div.login", h("form.card", { onsubmit: e => { e.preventDefault(); enter(input.value.trim()); } },
    h("h1", "大模型分析部署平台"), h("p", "请输入访问密钥。没有密钥，请找平台管理员要。"), input,
    error ? h("p.err", { role: "alert" }, error) : null, h("button.main", { type: "submit" }, "进入"))));
  input.focus();
}
async function enter(k) {
  if (!/^[\w-]{8,200}$/.test(k)) return login(k ? "密钥格式不对，请检查有没有复制完整" : "");
  key = k;
  try { S = await call("/api/state"); } catch (e) { if (key) login(e.message); return; }
  sessionStorage.setItem("key", k);
  frame(); go(location.hash.slice(2) || "machine"); poll();
}

/* ---- 框架 ---- */
const PAGES = {
  machine: ["检查机器", 1], models: ["选模型", 2], deploy: ["部署", 3], verify: ["验收", 4],
  chat: ["对话"], tune: ["调优对照"], records: ["记录"], settings: ["设置"],
};
function frame() {
  const nav = (ids) => h("nav", ids.map(id => h("button", { type: "button", "data-page": id, onclick: () => go(id) }, PAGES[id][1] ? h("span.num", PAGES[id][1]) : null, PAGES[id][0])));
  fill($("#app"), h("div.shell",
    h("div.side", h("div.brand", "大模型分析部署平台"), h("div.group", "四步完成"), nav(["machine", "models", "deploy", "verify"]),
      h("div.group", "其他"), nav(["chat", "tune", "records"].concat(admin() ? ["settings"] : [])),
      h("div.me", h("small", S.name === "管理员" ? S.name : S.name + "（" + (admin() ? "管理员" : "普通用户") + "）"), btn("退出", () => { sessionStorage.removeItem("key"); key = ""; login(); }, "text"))),
    h("main", S.demo ? h("div.banner", "演示模式：数据由假模型产生，不能用于选型或论文。") : null,
      S.blocked ? h("div.banner", "这台机器在禁止名单里，不能运行任何任务。") : null, h("div.jobs", { id: "jobs" }), h("div.stack", { id: "page" }))));
}
function go(id) {
  if (!PAGES[id] || (id === "settings" && !admin())) id = "machine";
  page = id; history.replaceState(null, "", "#/" + id);
  document.querySelectorAll("[data-page]").forEach(b => b.dataset.page === id ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  refresh(true); window.scrollTo(0, 0);
}
async function refresh(blank) {
  const mine = ++seq, root = $("#page");
  if (!root) return;
  clearInterval(live); $("#tip").hidden = true;
  if (blank) fill(root, h("div.empty", "正在读取…"));
  try { const out = await VIEW[page](); if (mine === seq) fill(root, out); }
  catch (e) { if (mine === seq && S) fill(root, h("div.card.stack.tight", h("p.err", e.message), h("div", btn("重试", () => refresh(true))))); }
}
const head = (title, text, ...tools) => h("div.head", h("div", h("h1", title), text ? h("p", text) : null), h("div.row", tools));

/* ---- 任务条 ---- */
let lastJobs = "", pollTimer = 0;
async function poll() {
  clearTimeout(pollTimer);
  if (!S) return;
  try {
    const fresh = await call("/api/state"), dep = d => d && d.id + d.status + !!d.verify, moved = dep(S.deployment) !== dep(fresh.deployment);
    S = fresh; drawJobs();
    const now = new Set(S.jobs.map(j => j.id)); let ended = false;
    for (const [id] of watching) if (!now.has(id)) { watching.delete(id); ended = true; const j = await call("/api/job?id=" + id); toast(j.title + "：" + j.message); }
    S.jobs.forEach(j => watching.set(j.id, 1));
    if ((ended || moved) && !["chat", "settings"].includes(page) && !document.querySelector("dialog")) refresh();
  } catch (e) { if (S) { lastJobs = ""; fill($("#jobs"), h("div.job.waiting", "连接不上平台，正在重试…")); } }
  if (S) pollTimer = setTimeout(poll, S.jobs.length ? 1200 : 3000);
}
function drawJobs() {
  const text = JSON.stringify(S.jobs); if (text === lastJobs || !$("#jobs")) return; lastJobs = text;
  fill($("#jobs"), S.jobs.map(j => {
    const q = j.question, wait = j.status === "queued";
    return h("div.job" + (q ? ".waiting" : ""),
      h("div.row.between.top", h("div", { style: "flex:1;min-width:200px" }, h("b", j.title), h("div.msg", q ? q.text : j.message)),
        h("div.row", btn("日志", () => showJob(j.id), "text"), admin() ? btn(wait ? "取消" : "停止", attempt(async () => { await call("/api/job/stop", { id: j.id }); toast("正在停止，做过的题会保留"); poll(); })) : null)),
      q && admin() ? h("div.row", { style: "margin-top:10px" }, q.options.map(([k, t], i) => btn(t, attempt(async () => { await call("/api/job/answer", { id: j.id, choice: k }); poll(); }), i ? "" : "main"))) : null,
      !q && j.total ? h("div.meter", { role: "progressbar", "aria-valuenow": j.done, "aria-valuemax": j.total }, h("i", { style: "width:" + Math.min(100, 100 * j.done / j.total) + "%" })) : null);
  }));
}
async function start(kind, params, done) {
  await call("/api/job", { kind, params }); toast("已加入任务"); if (done) done(); poll();
}
const showJob = attempt(async id => {
  const j = await call("/api/job?id=" + id), STATE = { done: ["ok", "完成"], failed: ["bad", "失败"], cancelled: ["", "已停止"], interrupted: ["warn", "被中断"], running: ["", "进行中"], waiting: ["warn", "等你决定"], queued: ["", "排队中"] };
  const again = admin() && ["failed", "cancelled", "interrupted"].includes(j.status);
  dialog(j.title, [h("div.row", tag(...STATE[j.status]), h("span", j.message)), j.question && j.question.detail ? h("pre.key", j.question.detail) : null,
    j.result && j.result.steps ? table(["模型", "处理", "原因"], j.result.steps.map(x => [short(x.model), x.action, x.why])) : null,
    j.result && j.result.table ? table(["模型", "题集", "成绩", "题数"], j.result.table.map(x => [short(x.model), x.set, fmt(x.score), x.n])) : null,
    j.result && (j.result.skipped || []).length ? table(["没有完成", "原因"], j.result.skipped) : null,
    j.log ? h("details", { open: !j.result }, h("summary", "详细日志"), h("pre", j.log)) : null],
    [j.result && j.result.report ? btn("看报告", () => showReport(j.result.report)) : null, again ? btn("重新运行", attempt(async () => { await call("/api/job/again", { id }); closeTop(); toast("已重新排队，做过的题不会重做"); poll(); }), "main") : null], true);
});

/* ---- 小部件 ---- */
function dialog(title, body, foot, wide) {
  const d = h("dialog" + (wide ? ".wide" : ""), { "aria-label": title }, h("div.dh", h("h2", title), btn("关闭", () => d.close())), h("div.db", body), foot && foot.filter(Boolean).length ? h("div.df", foot) : null);
  d.addEventListener("close", () => d.remove()); d.addEventListener("click", e => { if (e.target === d) d.close(); });
  document.body.append(d); d.showModal(); return d;
}
const closeTop = () => { const all = document.querySelectorAll("dialog"); if (all.length) all[all.length - 1].close(); };
/* 弹窗里的确认按钮：出错时把原因写在弹窗里 */
function ask(title, body, label, fn, cls = "main", wide) {
  const err = h("p.err", { role: "alert", hidden: true });
  const ok = btn(label, async () => { ok.disabled = true; err.hidden = true; try { await fn(); d.close(); } catch (e) { err.textContent = e.message; err.hidden = false; err.scrollIntoView({ block: "nearest" }); } ok.disabled = false; }, cls);
  const d = dialog(title, [body, err], [btn("取消", () => d.close()), ok], wide); return d;
}
function table(cols, rows, fold = true) {
  if (!rows.length) return h("div.empty", "还没有记录");
  return h("div.scroll", h("table" + (fold ? ".fold" : ""), h("thead", h("tr", cols.map(c => h("th", c)))),
    h("tbody", rows.map(r => h("tr", r.map((c, i) => h("td" + (i ? "" : ".name"), { "data-l": i ? cols[i] : null }, c == null ? "—" : c)))))));
}
function bars(rows, o) {
  const max = o.unit === "%" ? 100 : Math.max(o.limit ? o.limit * 1.05 : 0, ...rows.map(r => r.value || 0)) || 1;
  return h("div.bars", rows.flatMap(r => [h("span", r.label), h("div.meter", { "data-tip": r.tip, tabindex: 0 }, h("i", { style: "width:" + 100 * (r.value || 0) / max + "%" }),
    o.limit ? h("u", { style: "left:" + 100 * o.limit / max + "%" }) : null), h("span", fmt(r.value, o.digits) + (o.unit || ""))]));
}
function tipAt(e) {
  const t = e.target.closest && e.target.closest("[data-tip]"), box = $("#tip");
  if (!t) { box.hidden = true; return; }
  box.textContent = t.dataset.tip; box.hidden = false;
  const r = t.getBoundingClientRect(), x = e.clientX || r.left + r.width / 2, y = e.clientY || r.top;
  box.style.left = Math.max(8, Math.min(innerWidth - box.offsetWidth - 8, x + 12)) + "px"; box.style.top = Math.max(8, y - box.offsetHeight - 10) + "px";
}
["mousemove", "focusin"].forEach(n => document.addEventListener(n, tipAt)); document.addEventListener("focusout", () => { $("#tip").hidden = true; });
/* 报告里用到的 Markdown 只有标题、表格、列表、引用和加粗 */
function markdown(text) {
  const plain = s => s.replace(/\\([\\`*_{}\[\]<>()#+\-.!|~&])/g, "$1"), inline = s => s.split(/(\*\*.+?\*\*)/).map(x => x.startsWith("**") ? h("strong", plain(x.slice(2, -2))) : plain(x));
  const out = [], lines = text.split("\n"); let i = 0;
  const cells = s => s.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(x => x.trim());
  while (i < lines.length) {
    const l = lines[i];
    if (l.startsWith("|")) { const c = cells(l), rows = []; i += 2; while ((lines[i] || "").startsWith("|")) rows.push(cells(lines[i++]).map(x => h("span", inline(x)))); out.push(table(c, rows)); continue; }
    if (l.startsWith("- ")) { const li = []; while ((lines[i] || "").startsWith("- ")) li.push(h("li", inline(lines[i++].slice(2)))); out.push(h("ul", li)); continue; }
    const m = /^(#{1,3}) (.*)/.exec(l);
    if (m) out.push(h("h" + Math.min(3, m[1].length + 1), inline(m[2]))); else if (l.startsWith("> ")) out.push(h("blockquote", inline(l.slice(2)))); else if (l.trim()) out.push(h("p", inline(l)));
    i++;
  }
  return h("div.md", out);
}
const showReport = attempt(async name => { const r = await call("/api/report?name=" + encodeURIComponent(name)); dialog(name.replace(".md", ""), markdown(r.text), [btn("下载", () => save(new Blob([r.text], { type: "text/markdown" }), name))], true); });

/* ---- 第一步 ---- */
const VIEW = {};
VIEW.machine = async () => {
  const d = await call("/api/hardware"), hw = d.hardware, box = h("div");
  const LV = { bad: "问题", warn: "注意", ok: "正常" }, rank = ["bad", "warn", "ok"], bad = d.findings.filter(f => f.level === "bad").length, warn = d.findings.filter(f => f.level === "warn").length;
  const item = f => h("div.finding", tag(f.level, LV[f.level]), h("strong", f.title), f.detail || f.action ? h("p", f.detail, f.action ? " " + f.action : "") : null);
  const list = l => d.findings.filter(f => l.includes(f.level)).sort((a, b) => rank.indexOf(a.level) - rank.indexOf(b.level)).map(item);
  const draw = gpus => fill(box, gpus.length ? gpus.map(g => h("div.gpu", h("div.row.between", h("strong", g.index + " 号 " + g.name.replace("NVIDIA ", "")), h("span", fmt(g.temp_c, 0) + "°C · " + fmt(g.power_w, 0) + " W · 占用 " + fmt(g.util_pct, 0) + "%")),
    h("div.meter", { "data-tip": "显存 " + fmt(g.used_mib / 1024) + " / " + fmt(g.total_mib / 1024) + " GiB", tabindex: 0 }, h("i", { style: "width:" + 100 * g.used_mib / g.total_mib + "%" })), h("small", "显存 " + fmt(g.used_mib / 1024) + " / " + fmt(g.total_mib / 1024) + " GiB"))) : h("div.empty", "没有读到显卡"));
  draw(hw.gpus); clearInterval(live);
  live = setInterval(async () => { try { draw((await call("/api/live")).gpus); } catch (e) { /* 下次再读 */ } }, 4000);
  const tile = (n, v, t) => h("div.card.tile", h("small", n), h("strong", v), t ? h("small", t) : null);
  return [head("检查机器", bad ? "有 " + bad + " 个问题要先处理。" : warn ? "可以用，有 " + warn + " 处要留意。" : "一切正常。", btn("重新检查", attempt(async () => { await call("/api/hardware?fresh=1"); refresh(); })), btn("下一步：选模型", () => go("models"), "main")),
    h("div.tiles", tile("显卡", hw.class), tile("可用显存", hw.vram_gib + " GiB"), tile("内存", hw.ram_mib ? fmt(hw.ram_mib / 1024, 0) + " GiB" : "读不到"), tile("模型目录剩余", fmt(hw.disk.free_gb, 0) + " GB", hw.disk.path), tile("vLLM", hw.software.vllm || "没找到")),
    h("div.two", h("div.card.stack", h("h2", "检查结果"), h("div", list(["bad", "warn"]).length ? list(["bad", "warn"]) : h("p", "没有发现问题。")), h("details", h("summary", "看正常的项目"), h("div", list(["ok"])))),
      h("div.card.stack", h("h2", "显卡实时状态"), box)),
    h("p.small", hw.cpu + "，" + hw.os)];
};

/* ---- 第二步 ---- */
let suite = "", chosen = new Set();
VIEW.models = async () => {
  const b = await call("/api/board" + (suite ? "?suite=" + encodeURIComponent(suite) : "")), rec = b.recommend, top = Math.max(1, ...b.rows.map(r => r.tps || 0));
  const usable = b.rows.filter(r => r.fit.state !== "no"), byId = Object.fromEntries(b.rows.map(r => [r.id, r]));
  chosen = new Set([...chosen].filter(x => byId[x]));
  const some = () => h("span", chosen.size ? "已选 " + chosen.size + " 个" : ""), count = h("span.small"), tools = h("div.row"), pickBar = () => { fill(count, some()); tools.hidden = !chosen.size; };
  const row = r => {
    const box = h("input", { type: "checkbox", checked: chosen.has(r.id), "aria-label": "选择 " + r.id, onchange: e => { e.target.checked ? chosen.add(r.id) : chosen.delete(r.id); pickBar(); } });
    const q = r.quality, est = r.speed_from === "推算", F = { fit: ["ok", "装得下"], tight: ["warn", "很紧张"], no: ["bad", "装不下"] };
    return h("tr" + (r.fit.state === "no" ? ".off" : ""), admin() ? h("td.tick", r.fit.state === "no" ? null : box) : null,
      h("td.name", h("button.text", { type: "button", style: "padding:0;text-align:left;white-space:normal;font-weight:600", onclick: () => showModel(r, b) }, short(r.id)), h("small", [r.id.split("/")[0], r.model.quant, fmt(r.model.weights_gb, 0) + " GB"].filter(Boolean).join(" · "))),
      h("td", { "data-l": "显存" }, h("span", { "data-tip": r.fit.text, tabindex: 0 }, tag(...F[r.fit.state]))),
      h("td.cellbar", { "data-l": "单人速度" }, r.tps == null ? "没有数据" : h("div", h("span", fmt(r.tps, 0) + " token/秒 "), h("small", r.speed_from), h("div.meter", { tabindex: 0, "data-tip": est ? "推算范围 " + fmt(r.low, 0) + "–" + fmt(r.high, 0) + " token/秒，部署前最好实测" : "来自：" + r.speed_from }, h("i", { style: "width:" + 100 * r.tps / top + "%" + (est ? ";opacity:.45" : "") })))),
      h("td", { "data-l": "答对率" }, q ? h("div", fmt(q.bench) + "%", h("small", { style: "display:block" }, q.n + " 题，" + fmt(q.low, 0) + "–" + fmt(q.high, 0) + "%"), r.old ? h("small", { style: "display:block" }, "改设置前测的") : null) : h("span.small", "没测过")),
      h("td", { "data-l": "综合分" }, r.problems.length ? tag("bad", r.problems.join("、")) : h("strong", r.score == null ? "—" : fmt(r.score))),
      h("td", { "data-l": "" }, !admin() || r.fit.state === "no" ? null : r.downloaded ? btn("部署", () => deployDialog(r.id)) : btn("下载", () => downloadDialog(r))));
  };
  fill(tools, count, btn("测这些", () => testDialog([...chosen])), btn("跑公开题集", () => standardDialog([...chosen], b)), btn("清空", () => { chosen.clear(); refresh(); }, "text")); pickBar();
  const best = rec.pick && byId[rec.pick];
  const card = h("div.card.pick.stack.tight", best ? [h("small", "推荐"), h("h2", rec.pick), h("p", rec.text), rec.close.length ? h("p", short(rec.close[0].id) + (rec.close.length > 1 ? " 等 " + rec.close.length + " 个模型" : "") + "和它差距很小，可能只是碰巧，也可以选。") : null] : [h("h2", "还不能推荐"), h("p", rec.text)],
    admin() ? h("div.row", best ? btn("部署它", () => deployDialog(rec.pick), "main") : null, btn(best ? "重新选型" : "自动选型", () => selectDialog(usable), best ? "" : "main")) : null);
  const sel = h("select", { style: "width:auto;max-width:100%", "aria-label": "题库", onchange: e => { suite = e.target.value; refresh(); } }, S.suites.map(s => h("option", { value: s.id }, s.name + "（" + s.items + " 题）"))); sel.value = b.suite;
  const need = "要求：单人每秒不低于 " + b.need.min_tps + " 个 token，首字不超过 " + b.need.max_ttft_ms + " 毫秒。";
  const list = rows => h("table.fold", h("thead", h("tr", admin() ? h("th", h("span", { "aria-label": "选择" })) : null, ["模型", "显存", "单人速度", "答对率", "综合分", ""].map(x => h("th", x)))), h("tbody", rows.map(row)));
  const rest = b.rows.filter(r => r.fit.state === "no");
  return [head("选模型", need, admin() ? btn("添加模型", addModel) : null), card,
    h("div.card.stack", h("div.row.between", h("div.row", h("h2", "能装下的模型"), tag("", usable.length + " 个")), h("div.row", h("small", "成绩按题库"), sel)), tools, usable.length ? h("div.scroll", list(usable)) : h("div.empty", "这台机器装不下目录里的任何模型，可以添加更小的模型。"),
      rest.length ? h("details", h("summary", "装不下的 " + rest.length + " 个"), h("div.scroll", list(rest))) : null)];
};
function showModel(r, b) {
  const m = r.model, q = r.quality, std = {}; b.standard.filter(x => x.model === r.id).forEach(x => { std[x.name] = x; });
  const names = Object.fromEntries(S.sets.map(s => [s.id, s.name]));
  dialog(r.id, [h("div.row", tag({ fit: "ok", tight: "warn", no: "bad" }[r.fit.state], r.fit.text), tag("", m.quant || "未注明精度"), tag("", "许可 " + m.license)),
    h("p", "参数 " + m.params_b + " B" + (m.active_b < m.params_b ? "，每次激活 " + m.active_b + " B" : "") + "，权重 " + m.weights_gb + " GB" + (m.reasoning_parser ? "，会先思考再回答" : "") + "。" + m.note),
    q ? h("div.stack.tight", h("h3", "各类题的答对率"), bars(Object.entries(q.categories).map(([k, v]) => ({ label: k, value: v.score, tip: k + "：" + v.n + " 题，答对 " + fmt(v.score) + "%" })), { unit: "%", digits: 0 }), h("small", "BLEU " + fmt(q.bleu) + "，困惑度（按字节）" + fmt(q.ppl, 2))) : h("p", "还没有答题成绩。"),
    r.levels ? h("div.stack.tight", h("h3", "同时使用时的速度"), levelTable(r.levels)) : null,
    Object.keys(std).length ? h("div.stack.tight", h("h3", "公开题集"), table(["题集", "成绩", "题数", "指标"], Object.values(std).map(x => [names[x.name] || x.name, fmt(x.value), x.n, x.detail]))) : null],
    [admin() && r.custom ? btn("从目录移除", attempt(async () => { await call("/api/model/forget", { id: r.id }); closeTop(); refresh(); })) : null,
      admin() && r.downloaded && !S.demo ? btn("移走模型文件", () => removeDialog(r.id), "danger") : null], true);
}
const levelTable = rows => table(["同时人数", "总速度", "每人速度", "首字中位", "首字最慢 5%", "功耗", "焦/token", "最高温度"], rows.map(x => [x.level + " 人", fmt(x.tps), fmt(x.stream_tps), fmt(x.ttft_p50, 0) + " 毫秒", fmt(x.ttft_p95, 0) + " 毫秒", fmt(x.watts, 0) + " W", fmt(x.joule, 2), fmt(x.temp, 0) + "°C"]));

/* ---- 发起任务的弹窗 ---- */
const levelsOf = t => t.split(/[,，\s]+/).filter(Boolean).map(Number);
const running = () => S.deployment ? check("测试期间暂停正在运行的服务", false, short(S.deployment.model) + " 会中断，测完自动恢复") : null;
const alone = () => check("无人值守", true, "模型启动失败、中途退出或出错太多时，跳过它接着测下一个。显卡过热等情况仍会停下来等你");
const suiteBox = () => { const s = h("select", S.suites.map(x => h("option", { value: x.id }, x.name + "（" + x.items + " 题）"))); if (suite) s.value = suite; return s; };
function selectDialog(rows) {
  const ready = rows.filter(r => r.downloaded), boxes = rows.map(r => { const c = check(short(r.id), r.downloaded, r.downloaded ? null : "还没下载"); c.box.disabled = !r.downloaded; c.id2 = r.id; return c; });
  const plan = h("select", [["35,105,280", "标准：35 → 105 → 280 题"], ["20,50", "快速：20 → 50 题"], ["70,210,400", "仔细：70 → 210 → 400 题"]].map(([v, t]) => h("option", { value: v }, t)));
  const s = S.settings, tps = num(s.min_tps), ttft = num(s.max_ttft_ms), lv = h("input", { value: "1, 4, 8, 16" }), rounds = num(3, { step: 1, min: 1 }), many = num(8, { step: 1, min: 1 }), un = alone(), pause = running(), set = suiteBox();
  ask("自动选型", [h("p", "先测高、中、低三档摸底，再逐轮淘汰，把题目留给分数接近的模型。"), ready.length ? null : h("p.err", "还没有下载好的模型，请先下载。"), h("div.field", h("span", "候选模型（共 " + rows.length + " 个）"), h("div.picks", boxes)),
    h("div.form", field("题目安排", plan), field("题库", set), field("单人速度不低于", tps, "token/秒"), field("首字时间不超过", ttft, "毫秒")),
    h("details", h("summary", "测速设置"), h("div.form", field("淘汰阶段的同时人数", many), field("最后测速的同时人数", lv, "用逗号隔开"), field("每档测几轮", rounds))), un, pause],
    "开始选型", async () => { const need = {}; if (+tps.value !== s.min_tps) need.min_tps = +tps.value; if (+ttft.value !== s.max_ttft_ms) need.max_ttft_ms = +ttft.value; if (Object.keys(need).length) await call("/api/settings", need); return start("select", { models: boxes.filter(c => c.box.checked).map(c => c.id2), suite: set.value, plan: levelsOf(plan.value), min_tps: +tps.value, max_ttft_ms: +ttft.value, levels: levelsOf(lv.value), rounds: +rounds.value, level: +many.value, unattended: un.box.checked, pause_service: !!pause && pause.box.checked }, () => refresh()); });
}
function testDialog(models) {
  const n = num(140, { step: 1, min: 5 }), lv = h("input", { value: "1, 4, 8, 16" }), rounds = num(3, { step: 1, min: 1 }), un = alone(), pause = running(), set = suiteBox();
  ask("现场测试", [h("p", "会测 " + models.map(short).join("、") + "。做过的题不会重做。"), h("div.form", field("每个模型做几道题", n), field("题库", set), field("同时人数", lv, "用逗号隔开"), field("每档测几轮", rounds)), un, pause],
    "开始测试", () => start("evaluate", { models, suite: set.value, questions: +n.value, levels: levelsOf(lv.value), rounds: +rounds.value, unattended: un.box.checked, pause_service: !!pause && pause.box.checked }));
}
function standardDialog(models) {
  const boxes = S.sets.map(s => { const c = check(s.name, !s.code && ["ceval", "gsm8k"].includes(s.id), (s.total ? "默认 " + s.total + " 题" : "默认做完全部题") + (s.code ? "，需要 Docker" : "")); c.id2 = s.id; return c; });
  const total = h("input", { type: "number", min: 1, step: 1, hidden: true, value: 300, "aria-label": "题数" }), un = alone(), pause = running();
  const how = h("select", { onchange: () => { total.hidden = how.value !== "own"; } }, [["default", "按默认"], ["all", "全部题，时间很长"], ["own", "自己填"]].map(([v, t]) => h("option", { value: v }, t)));
  ask("公开题集", [h("p", "用 EvalScope 测 " + models.map(short).join("、") + "。第一次会联网下载题目。"), h("div.field", h("span", "题集（共 " + boxes.length + " 个，往下滚还有）"), h("div.picks", boxes)), field("每个题集做几道题", h("div.stack.tight", how, total), "题越少，成绩误差越大"), un, pause],
    "开始", () => start("standard", { models, sets: boxes.filter(c => c.box.checked).map(c => c.id2), total: { default: "default", all: null, own: +total.value }[how.value], unattended: un.box.checked, pause_service: !!pause && pause.box.checked }));
}
function downloadDialog(r) { ask("下载模型", h("p", "从魔搭下载 " + r.id + "，大约 " + fmt(r.model.weights_gb, 0) + " GB。许可：" + r.model.license + "。"), "开始下载", () => start("download", { model: r.id })); }
function deployDialog(id) {
  const old = S.deployment, ver = check("上线后自动验收", true, "用新服务重新做 70 道题，再按 1、4、8、16 人同时使用各测 3 轮");
  ask("部署模型", [h("p", "部署 " + id + "。"), old ? h("p", "现在的 " + short(old.model) + " 会被替换，正在使用的人会中断。新模型启动失败时，自动换回来。") : null, ver], "部署", () => start("deploy", { model: id, accept: ver.box.checked }, () => go("deploy")));
}
function removeDialog(id) {
  const t = h("input", { autocomplete: "off", placeholder: id });
  ask("移走模型文件", [h("p", "文件会移到回收目录，可以在设置里恢复，测评成绩不受影响。"), field("输入完整的模型名来确认", t)], "移走", async () => { await call("/api/weights/remove", { id, confirm: t.value.trim() }); document.querySelectorAll("dialog").forEach(d => d.close()); toast("已移到回收目录"); refresh(); }, "danger");
}
function addModel() {
  const f = { id: h("input", { placeholder: "Qwen/Qwen3-8B" }), weights_gb: num(""), params_b: num(""), active_b: num(""), quant: h("input", { placeholder: "FP8" }), license: h("input", { placeholder: "apache-2.0" }), reasoning_parser: h("input", { placeholder: "qwen3" }), extra_args: h("input", { placeholder: "--quantization awq" }) };
  ask("添加模型", h("div.form", field("模型名", f.id, "和魔搭上的名字一样"), field("权重大小（GB）", f.weights_gb, "模型页面上所有权重文件之和"), field("参数量（十亿）", f.params_b), field("激活参数量（十亿）", f.active_b, "只有 MoE 模型要填"), field("精度", f.quant), field("许可", f.license),
    field("思考解析器", f.reasoning_parser, "会先思考的模型才填，名称见 vLLM 文档"), field("额外启动参数", f.extra_args, "一般不用填")), "添加", async () => {
      const v = k => f[k].value.trim();
      await call("/api/model", { id: v("id"), weights_gb: +v("weights_gb"), params_b: +v("params_b"), active_b: v("active_b") ? +v("active_b") : null, quant: v("quant"), license: v("license"), reasoning_parser: v("reasoning_parser") || null, extra_args: v("extra_args") ? v("extra_args").split(/\s+/) : [] });
      toast("已添加"); refresh();
    });
}

/* ---- 第三步 ---- */
VIEW.deploy = async () => {
  const d = S.deployment, rows = (await call("/api/deployments")).rows, ST = { running: ["ok", "运行中"], stopped: ["", "已停止"], failed: ["bad", "失败"] }, url = location.origin + "/v1";
  const code = d && "curl " + url + "/chat/completions \\\n  -H \"Authorization: Bearer 你的访问密钥\" \\\n  -H \"Content-Type: application/json\" \\\n  -d '{\"model\": \"" + d.model + "\", \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}]}'";
  return [head("部署", d ? "服务正在运行，大家可以使用。" : "现在没有正在运行的模型。", btn(d ? "换一个模型" : "去选模型", () => go("models"), d ? "" : "main")),
    d ? h("div.card.pick.stack.tight", h("div.row", tag("ok", "运行中"), h("small", "从 " + d.started + " 开始")), h("h2", d.model), d.message ? h("p", d.message) : null,
      h("p", d.verify ? (d.verify.passed ? "验收通过。" : "验收有没达标的项目。") : "还没有验收。"),
      h("div.row", btn("和它对话", () => go("chat"), "main"), btn("看验收", () => go("verify")), admin() ? btn("停止服务", () => ask("停止服务", h("p", "停止后，大家就不能再用 " + d.model + " 了。"), "停止", () => start("stop", {}), "danger"), "danger") : null)) : null,
    d ? h("div.card.stack.tight", h("h2", "给程序调用"), h("p", "接口和 OpenAI 的格式一样。地址填 " + url + "，密钥填自己的访问密钥。"), h("pre.key", code)) : null,
    h("div.card.stack", h("h2", "部署记录"), table(["模型", "状态", "开始", "结束", "说明"], rows.map(x => [short(x.model), tag(...ST[x.status]), x.started, x.stopped || "—", x.message || ""])))];
};

/* ---- 第四步 ---- */
VIEW.verify = async () => {
  const d = S.deployment, rows = (await call("/api/deployments")).rows, last = d && d.verify ? d : rows.find(x => x.verify), run = admin() && d ? btn(d.verify ? "重新验收" : "开始验收", () => acceptDialog(), "main") : null;
  if (!last) return [head("验收", "部署之后，自动检查速度、答题和稳定性。", run), h("div.card.empty", d ? "这个服务还没有验收。" : "先部署一个模型。")];
  const v = last.verify, q = v.quality;
  return [head("验收", last.model + "，" + v.at, btn("看报告", () => showReport(v.report)), run),
    d && !d.verify ? h("div.banner", "下面是上一次的结果。正在运行的 " + short(d.model) + " 还没有验收。") : null,
    h("div.card.stack", h("div.row", h("h2", v.passed ? "验收通过" : "有没达标的项目"), tag(v.passed ? "ok" : "bad", v.checks.filter(c => c.ok).length + " / " + v.checks.length + " 项达标")), table(["项目", "实测", "要求", "结果"], v.checks.map(c => [c.name, c.value, c.need, tag(c.ok ? "ok" : "bad", c.ok ? "通过" : "未达标")]))),
    h("div.two", h("div.card.stack", h("div", h("h2", "总速度"), h("small", "多人同时使用时，每秒一共输出多少 token")), bars(v.levels.map(x => ({ label: x.level + " 人", value: x.tps, tip: x.rounds + " 轮，最低 " + fmt(x.tps_min) + "，最高 " + fmt(x.tps_max) })), { digits: 0 })),
      h("div.card.stack", h("div", h("h2", "首字时间"), h("small", "最慢的 5% 要等多少毫秒")), bars(v.levels.map(x => ({ label: x.level + " 人", value: x.ttft_p95, tip: "中位 " + fmt(x.ttft_p50, 0) + " 毫秒\n最慢 5%：" + fmt(x.ttft_p95, 0) + " 毫秒" })), { digits: 0 }))),
    h("div.card", h("details", h("summary", "全部测速数据"), levelTable(v.levels))),
    h("div.card.stack", h("div", h("h2", "答题：" + fmt(q.bench) + "%"), h("small", q.n + " 题，真实水平大约在 " + fmt(q.low, 0) + "–" + fmt(q.high, 0) + "% 之间")), bars(Object.entries(q.categories).map(([k, c]) => ({ label: k, value: c.score, tip: c.n + " 题，答对 " + fmt(c.score) + "%" })), { unit: "%", digits: 0 }))];
};
function acceptDialog() {
  const n = num(70, { step: 1, min: 5 }), lv = h("input", { value: "1, 4, 8, 16" }), r = num(3, { step: 1, min: 1 }), set = suiteBox();
  ask("验收", [h("p", "测试时服务不中断，但大家会觉得变慢。如果同时有人在用，速度结果会偏低。"), h("div.form", field("做几道题", n), field("题库", set), field("同时人数", lv, "用逗号隔开"), field("每档测几轮", r))], "开始验收", () => start("accept", { questions: +n.value, suite: set.value, levels: levelsOf(lv.value), rounds: +r.value }));
}

/* ---- 对话 ---- */
VIEW.chat = async () => {
  const d = S.deployment; if (!d) return [head("对话"), h("div.card.empty", "现在没有正在运行的模型。")];
  const log = h("div.log", { "aria-live": "polite" }), box = h("textarea", { placeholder: "输入问题，回车发送，Shift + 回车换行", "aria-label": "问题" }); let ctl = null;
  const draw = () => { fill(log, chat.length ? chat.map(m => h("div.say" + (m.role === "user" ? ".me2" : ""), m.think ? h("details", h("summary", "思考过程"), m.think) : null, m.content || (m.busy ? "正在想…" : "（没有内容）"))) : h("div.empty", "和 " + short(d.model) + " 说点什么。内容只留在这个页面，刷新就没有了。")); log.scrollTop = log.scrollHeight; };
  const send = btn("发送", async () => {
    if (ctl) return ctl.abort();
    const t = box.value.trim(); if (!t) return;
    chat.push({ role: "user", content: t }); const a = { role: "assistant", content: "", think: "", busy: true }; box.value = ""; draw(); chat.push(a); draw(); ctl = new AbortController(); send.textContent = "停止";
    try {
      const r = await fetch("/v1/chat/completions", { method: "POST", signal: ctl.signal, headers: { "X-Access-Key": key, "Content-Type": "application/json" }, body: JSON.stringify({ stream: true, messages: chat.slice(0, -1).filter(m => m.content).map(m => ({ role: m.role, content: m.content })) }) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "模型没有回应");
      const rd = r.body.getReader(), dec = new TextDecoder(); let buf = "", at = 0;
      for (;;) {
        const { done, value } = await rd.read(); if (done) break;
        buf += dec.decode(value, { stream: true }); const parts = buf.split("\n"); buf = parts.pop();
        for (const l of parts) if (l.startsWith("data: {")) { const c = (JSON.parse(l.slice(6)).choices || [])[0]; if (c) { a.content += c.delta.content || ""; a.think += c.delta.reasoning || c.delta.reasoning_content || ""; } }
        if (Date.now() - at > 80) { at = Date.now(); draw(); }
      }
    } catch (e) { if (e.name !== "AbortError") a.content += (a.content ? "\n\n" : "") + "出错了：" + e.message; }
    a.busy = false; ctl = null; send.textContent = "发送"; draw();
  }, "main");
  box.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!ctl) send.click(); } });
  draw(); setTimeout(() => { box.focus(); }, 0);
  return [head("对话", d.model, btn("清空", () => { if (!ctl) { chat = []; draw(); } })), h("div.chat", log, h("div.ask", box, send))];
};

/* ---- 调优对照 ---- */
let pair = {};
VIEW.tune = async () => {
  const runs = (await call("/api/runs")).rows.filter(r => r.kind === "tune" && r.status === "done"), d = S.deployment;
  const opt = k => { const s = h("select", h("option", { value: "" }, "请选择"), runs.map(r => h("option", { value: r.id }, r.label + " · " + short(r.model) + " · " + r.started.slice(5, 16)))); s.value = pair[k] || ""; s.onchange = () => { pair[k] = s.value; show(); }; return s; };
  const out = h("div"), show = attempt(async () => {
    if (!pair.a || !pair.b) return fill(out);
    if (pair.a === pair.b) return fill(out, h("p", "请选两组不同的数据。"));
    const c = await call("/api/compare?a=" + pair.a + "&b=" + pair.b); if (!c.rows.length) return fill(out, h("p", "两组没有相同的同时人数，不能比较。"));
    fill(out, c.rows.map(r => h("div.stack.tight", h("h3", r.p < 0.05 ? "“" + c.b.label + "”比“" + c.a.label + "”" + (r.change > 0 ? "快 " : "慢 ") + fmt(Math.abs(r.change)) + "%" : "看不出明显差别"),
      h("p", r.p < 0.05 ? "这个差距不太可能是碰巧（p = " + fmt(r.p, 3) + "）。" : "差距 " + fmt(r.change) + "%，可能只是碰巧（p = " + fmt(r.p, 3) + "）。" + (Math.min(...r.rounds) < 4 ? "每组至少测 4 轮才可能得出结论。" : "")),
      table(["组", "总速度", "波动", "轮数", "最高温度", "平均功耗"], [[c.a.label, fmt(r.a), "±" + fmt(r.a_sd, 2), r.rounds[0], fmt(r.temp[0], 0) + "°C", fmt(r.watts[0], 0) + " W"], [c.b.label, fmt(r.b), "±" + fmt(r.b_sd, 2), r.rounds[1], fmt(r.temp[1], 0) + "°C", fmt(r.watts[1], 0) + " W"]]))));
  });
  show();
  const test = () => { const l = h("input", { placeholder: "风扇 30%", maxlength: 40 }), n = num(8, { step: 1, min: 1 }), r = num(5, { step: 1, min: 3 }); ask("测一组", [h("p", "先在服务器上改好要对比的条件，等状态稳定，再开始测。平台不会替你改风扇或功耗。"), h("div.form", field("这一组叫什么", l), field("同时人数", n, "两组要填一样的"), field("测几轮", r, "建议不少于 5 轮"))], "开始", () => start("tune", { label: l.value, level: +n.value, rounds: +r.value })); };
  return [head("调优对照", "同一个模型，只改一个条件，前后各测一组，看速度有没有变。", admin() && d ? btn("测一组", test, "main") : null), d ? null : h("div.banner", "要先部署一个模型，才能测新的一组。"),
    h("div.card.stack", h("div.form", field("原来的", opt("a")), field("改过的", opt("b"))), runs.length ? out : h("div.empty", "还没有数据。先测一组原来的，再测一组改过的。"))];
};

/* ---- 记录 ---- */
VIEW.records = async () => {
  const [runs, reps, jobs] = await Promise.all([call("/api/runs"), call("/api/reports"), call("/api/jobs")]), K = { eval: "现场测试", select: "选型", speed: "测速", accept: "验收", tune: "调优对照", standard: "公开题集" }, R = { done: ["ok", "完成"], partial: ["warn", "没做完"], running: ["", "进行中"] }, J = { done: ["ok", "完成"], failed: ["bad", "失败"], cancelled: ["", "已停止"], interrupted: ["warn", "被中断"], running: ["", "进行中"], waiting: ["warn", "等决定"], queued: ["", "排队"] };
  const link = (t, f) => h("button.text", { type: "button", style: "padding:0;white-space:normal;text-align:left", onclick: f }, t);
  return [head("记录", "每次测试都留着，不会被覆盖。", admin() ? btn("导出全部数据", attempt(async () => { const r = await fetch("/api/export", { headers: { "X-Access-Key": key } }); if (!r.ok) throw new Error("导出失败"); save(await r.blob(), "platform-data.zip"); })) : null),
    h("div.card.stack", h("h2", "报告"), table(["报告", "时间"], reps.rows.map(r => [link(r.name.replace(".md", ""), () => showReport(r.name)), r.at]))),
    h("div.card.stack", h("h2", "测试"), table(["模型", "类型", "题数", "单人速度", "机器", "来源", "状态", "时间"], runs.rows.slice(0, 100).map(r => [link(short(r.model), () => showRun(r.id)), K[r.kind] + (r.label ? "：" + r.label : ""), r.items || "—", fmt(r.tps), r.hw_class, r.source, tag(...R[r.status]), r.started]))),
    h("div.card.stack", h("h2", "任务"), table(["任务", "状态", "结果", "谁发起", "时间"], jobs.jobs.map(j => [link(j.title, () => showJob(j.id)), tag(...J[j.status]), j.message, j.who, j.created])))];
};
const showRun = attempt(async id => {
  const d = await call("/api/run?id=" + id), ST = { ok: "答对", wrong: "答错", format_error: "格式不对", truncated: "没写完", runtime_error: "请求出错", refused: "拒答" };
  dialog(d.run.model, [h("p", d.run.hw_class + "，" + d.run.started + (d.run.note ? "，" + d.run.note : "")), d.metrics.length ? table(["指标", "数值", "数量", "说明"], d.metrics.map(m => [m.name, fmt(m.value, 2), m.n, m.detail])) : null,
    d.perf.length ? table(["同时人数", "轮", "总速度", "每人速度", "首字最慢 5%", "失败"], d.perf.map(p => [p.level + " 人", p.round, fmt(p.tps), fmt(p.stream_tps), fmt(p.ttft_p95, 0), p.failed])) : null,
    d.items.length ? h("details", h("summary", "每道题（没答对的排前面，最多 500 道）"), table(["类别", "结果", "用时", "回答"], d.items.map(i => [i.category, ST[i.status] || i.status, fmt(i.e2e_s) + " 秒", h("pre", i.answer || "")]))) : null], null, true);
});

/* ---- 设置 ---- */
VIEW.settings = async () => {
  const s = S.settings, [keys, trash, log] = await Promise.all([call("/api/keys"), call("/api/trash"), call("/api/audit")]), inputs = {};
  const F = (k, label, hint, type) => { const v = s[k], list = Array.isArray(v), i = type === "text" || list || typeof v === "string" ? h("input", { value: list ? v.join(", ") : v }) : num(v); inputs[k] = () => list ? levelsOf(i.value) : typeof v === "number" ? +i.value : i.value.trim(); return field(label, i, hint); };
  const W = (k, names) => { const o = {}; const el = names.map(([n, t]) => { o[n] = num(s[k][n]); return field(t, o[n]); }); inputs[k] = () => Object.fromEntries(names.map(([n]) => [n, +o[n].value])); return el; };
  const group = (t, note, ...x) => h("div.stack.tight", h("h3", t), note ? h("small", note) : null, h("div.form", x));
  const saveAll = btn("保存设置", attempt(async () => { const ch = {}; for (const k in inputs) { const v = inputs[k](); if (JSON.stringify(v) !== JSON.stringify(s[k])) ch[k] = v; } if (!Object.keys(ch).length) return toast("没有改动"); await call("/api/settings", ch); S = await call("/api/state"); toast("已保存"); refresh(); }), "main");
  const newKey = () => { const n = h("input", { maxlength: 40, placeholder: "张同学" }), r = h("select", h("option", { value: "user" }, "普通用户：看结果、对话、调用接口"), h("option", { value: "admin" }, "管理员：还能测试、部署和改设置")); ask("新建密钥", h("div.form", field("给谁用", n), field("权限", r)), "新建", async () => { const k = await call("/api/keys", { name: n.value, role: r.value }); refresh(); setTimeout(() => dialog("密钥已建好", [h("p", "只显示这一次，请现在复制给对方。"), h("div.key", k.key), h("p", "对方打开 " + location.origin + "，输入密钥就能用。")]), 0); }); };
  const newSuite = () => { const n = h("input", { maxlength: 60 }), f = h("input", { type: "file", accept: ".json,.jsonl" }), eg = '{"id": "q1", "category": "校规", "prompt": "……最后一行写“答案：数字”。", "kind": "number", "answer": 3}'; ask("上传题库", [h("p", "用自己的题选出来的模型最合适。每行一道题，至少 10 道："), h("pre.key", eg), h("small", "kind 可以是 number（数字）、choice（选择）、exact（一字不差）、contains（包含）、json。"), field("题库名称", n), field("文件", f)], "上传", async () => { if (!f.files[0]) throw new Error("请选择文件"); await call("/api/suite", { name: n.value, text: await f.files[0].text() }); S = await call("/api/state"); toast("题库已添加"); refresh(); }); };
  return [head("设置", null, saveAll), h("div.card.stack",
    group("位置", "", F("models_root", "模型目录"), F("gpu_indices", "用哪几张显卡", "填编号，用逗号隔开，不填就全用"), F("vllm_cmd", "vLLM 的完整路径", "能自动找到就不用填"), F("modelscope_cmd", "modelscope 的完整路径", "能自动找到就不用填"), F("evalscope_cmd", "EvalScope 的完整路径", "能自动找到就不用填"), F("port_serve", "服务端口"), F("port_eval", "测试端口")),
    group("选型要求", "", F("min_tps", "单人速度不低于", "token/秒"), F("max_ttft_ms", "首字时间不超过", "毫秒")),
    group("综合分的比重", "填多少都行，平台会按比例算。", W("weights", [["quality", "答题"], ["speed", "速度"], ["energy", "能耗"]])),
    group("答题分的比重", "", W("quality_weights", [["bench", "题库"], ["bleu", "BLEU"], ["ppl", "困惑度"]])),
    group("保护", "超过这些线，测试会停下来等你决定。", F("max_temp_c", "显卡温度上限", "°C，最高 90"), F("max_fail_rate", "出错比例上限", "0.2 就是 20%"), F("min_free_gb", "磁盘至少留", "GB")),
    h("details", h("summary", "更多设置"), h("div.stack", group("运行参数", "改了会影响成绩，改之前的成绩不会和改之后的混用。", F("max_model_len", "上下文长度"), F("gpu_memory_utilization", "显存占用比例"), F("max_tokens", "单题最多输出", "普通模型"), F("max_tokens_thinking", "单题最多输出", "会思考的模型"), F("concurrency", "做题时的同时请求数"), F("chat_max_tokens", "对话时最多输出"), F("startup_s", "启动最多等几秒"), F("timeout_s", "单个请求最多等几秒"), F("sample_s", "几秒记录一次显卡")),
      group("电费", "", F("elec_price", "每度电多少元"), F("pue", "机房系数 PUE")), group("通知", "", F("notify_url", "群机器人地址", "飞书、钉钉或企业微信的机器人链接。填了以后，任务结束或需要决定时会把进展发到群里"))))),
    h("div.card.stack", h("div.row.between", h("h2", "访问密钥"), btn("新建密钥", newKey)), table(["名字", "权限", "用了几次", "token", "创建时间", ""], keys.rows.map(k => [k.name, k.role === "admin" ? "管理员" : "普通用户", k.requests, k.tokens, k.created, k.revoked ? tag("", "已停用") : btn("停用", () => ask("停用密钥", h("p", "停用后，“" + k.name + "”马上就不能用了，也不能恢复。"), "停用", async () => { await call("/api/keys/revoke", { id: k.id }); refresh(); }, "danger"), "danger")]))),
    h("div.card.stack", h("div.row.between", h("h2", "题库"), btn("上传题库", newSuite)), table(["名称", "题数"], S.suites.map(x => [x.name + (x.default ? "（默认）" : ""), x.items]))),
    trash.rows.length ? h("div.card.stack", h("h2", "回收目录"), table(["模型", "大小", ""], trash.rows.map(t => [t.model, t.gb + " GB", h("div.row", btn("恢复", attempt(async () => { await call("/api/weights/restore", { name: t.name }); toast("已恢复"); refresh(); })), btn("彻底删除", () => { const c = h("input", { placeholder: t.model }); ask("彻底删除", [h("p", "删除后不能恢复，要用只能重新下载。"), field("输入完整的模型名来确认", c)], "彻底删除", async () => { await call("/api/weights/purge", { name: t.name, confirm: c.value.trim() }); refresh(); }, "danger"); }, "danger"))]))) : null,
    h("div.card", h("details", h("summary", "操作记录"), table(["时间", "谁", "操作", "内容"], log.rows.map(r => [r.ts, r.who, r.action, h("code", r.detail)]))))];
};

/* ---- 启动 ---- */
const given = /^#key=([\w-]+)$/.exec(location.hash);
if (given) { history.replaceState(null, "", location.pathname); enter(given[1]); }
else enter(sessionStorage.getItem("key") || "");
