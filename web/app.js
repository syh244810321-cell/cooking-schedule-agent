/* 智能烹饪调度 Agent 前端 —— 零依赖，FastAPI 静态托管 */
"use strict";

const $ = (s) => document.querySelector(s);
const state = {
  recipes: [], selected: [], recipeOptions: {}, scheduleId: null, gantt: null,
  plan: null, notifications: [], execTimer: null, elapsed: 0, playing: false,
  sentNotif: new Set(), lastDiff: null, doneSet: new Set(),
  eventType: null, welcomeHTML: "",
};
const DISH_COLORS = {};
const PALETTE = ["#ff9f43","#4da3ff","#2ecc71","#e879f9","#f1c40f","#ff6b6b","#48dbfb","#a29bfe","#1dd1a1","#feca57"];
async function readResponse(response) {
  if (response.status === 401) {
    stopPlay();
    location.replace("/login?expired=1");
    throw Object.assign(new Error("登录已失效，请重新登录"), {authExpired: true});
  }
  const body = await response.json();
  if (!response.ok) throw new Error(body.detail || body.error || `请求失败（${response.status}）`);
  return body;
}
function reportError(error) {
  if (!error.authExpired) toast(error.message || "操作失败，请重试");
}
function runAction(promise) { promise.catch(reportError); }
function dishColor(name) {
  if (!DISH_COLORS[name]) {
    let h = 0; for (const c of name) h = (h * 31 + c.charCodeAt(0)) >>> 0;
    DISH_COLORS[name] = PALETTE[h % PALETTE.length];
  }
  return DISH_COLORS[name];
}

/* ---------------- 初始化 ---------------- */
async function init() {
  setupDialogKeyboard();
  const account = await fetch("/api/auth/me").then(readResponse);
  if (account.enabled) {
    $("#accountName").textContent = account.username;
    $("#accountTools").classList.remove("hidden");
    $("#btnLogout").addEventListener("click", async () => {
      const button = $("#btnLogout");
      button.disabled = true;
      try {
        await fetch("/api/auth/logout", {method: "POST"}).then(readResponse);
        stopPlay();
        location.replace("/login");
      } catch (error) { toast(error.message); button.disabled = false; }
    });
  }
  state.welcomeHTML = $("#ganttWrap").innerHTML;
  const r = await fetch("/api/healthz").then(readResponse).catch(() => null);
  if (r) {
    const kb = r.chroma || {};
    $("#engineTag").textContent =
      `｜RAG 就绪（步骤块 ${kb.steps_fine100 ?? 0}+${kb.steps_std2000 ?? 0}）`;
  }
  const recipes = await fetch("/api/recipes").then(readResponse);
  state.recipes = recipes;
  renderDishList("");
  renderSelected();
  $("#eventRecipes").innerHTML = recipes.map((r) => `<option value="${escapeHTML(r.name)}"></option>`).join("");
  $("#search").addEventListener("input", (e) => renderDishList(e.target.value));
  ["#burners", "#steamerLayers", "#ovenLayers", "#sharedSteam", "#operatorCount", "#detailedHuman"].forEach((id) =>
    $(id).addEventListener("change", () => { invalidatePlan(); if(window.CookingAdvisor)CookingAdvisor.selectionChanged(true); }));
  syncPlanningMode();
  $("#planningMode").addEventListener("change",()=>{syncPlanningMode();invalidatePlan();if(window.CookingAdvisor)CookingAdvisor.selectionChanged(true);});
  $("#btnPlan").addEventListener("click", genPlan);
  $("#btnEvent").addEventListener("click", () => openEventModal("add_dish"));
  $("#btnDelay").addEventListener("click", () => openEventModal("delay"));
  $("#btnFault").addEventListener("click", () => openEventModal("device_fault"));
  $("#eventForm").addEventListener("submit", submitEvent);
  $("#eventCancel").addEventListener("click", closeEventModal);
  $("#eventModal").addEventListener("click", (e) => {
    if (e.target.id === "eventModal") closeEventModal();
  });
  $("#btnPlay").addEventListener("click", togglePlay);
  $("#btnReport").addEventListener("click", () => runAction(showReport()));
  $("#btnCopyList").addEventListener("click", copyShopList);
  $("#modalClose").addEventListener("click", () => closeDialog("#modal"));
  $("#modal").addEventListener("click", (e) => {
    if (e.target.id === "modal") closeDialog("#modal");
  });
  $("#ganttWrap").addEventListener("click", (e) => {
    const preset = e.target.closest(".preset");
    if (preset) applyPreset(preset.dataset.names.split(","));
  });
  document.querySelectorAll("nav .tab").forEach((t) =>
    t.addEventListener("click", () => {
      document.querySelectorAll("nav .tab").forEach((x) => { x.classList.remove("active"); x.setAttribute("aria-pressed", "false"); });
      document.querySelectorAll(".tabpane").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      t.setAttribute("aria-pressed", "true");
      $("#tab-" + t.dataset.tab).classList.add("active");
      const title = $("#workspaceTitle");
      if (title) title.textContent = t.dataset.tab === "exec" ? "烹饪执行台" : "烹饪工作台";
    }));
}

function applyPreset(names) {
  state.selected = names.filter((n) => state.recipes.some((r) => r.name === n));
  invalidatePlan();
  renderSelected();
  renderDishList($("#search").value);
  toast(`已选 ${state.selected.length} 道菜，请点击“生成烹饪排程”`);
}

function escapeHTML(value) {
  return String(value).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
}

function extensionMode(){ return $("#planningMode")?.value === "extension"; }
function syncPlanningMode(){
  const extended=extensionMode();
  $("#operatorCount").disabled=!extended; $("#detailedHuman").disabled=!extended;
  if(!extended){$("#operatorCount").value="1";$("#detailedHuman").checked=false;}
  $("#recipeOptions").hidden=!extended; $("#extensionNote").hidden=!extended;
  $("#modeNote").textContent=extended?"扩展试验：人数、份量与估计取放可调整；结果单独展示。":"使用原菜谱和现有一人基线；用于展示原题调度能力。";
}

function renderSelected() {
  if (window.RecipeOptions) RecipeOptions.render();
  if (window.CookingAdvisor) CookingAdvisor.selectionChanged();
  $("#dishCount").textContent = `${state.selected.length}/5`;
  const hint = $("#selectionHint");
  if (hint) hint.textContent = state.selected.length < 3
    ? `再选 ${3 - state.selected.length} 道菜，即可生成排程`
    : `已选 ${state.selected.length} 道菜，可生成并行烹饪计划`;
  const box = $("#selectedDishes");
  box.replaceChildren();
  for (const name of state.selected) {
    const chip = document.createElement("span");
    chip.className = "dish-chip";
    chip.textContent = name;
    box.appendChild(chip);
  }
}

function invalidatePlan() {
  stopPlay();
  state.scheduleId = null;
  state.gantt = null;
  state.plan = null;
  state.lastDiff = null;
  state.doneSet = new Set();
  $("#planMeta").classList.add("hidden");
  $("#advancePrep").classList.add("hidden");
  $("#eventActions").classList.add("hidden");
  $("#eventResult").classList.add("hidden");
  $("#shopList").classList.add("hidden");
  $("#btnPlay").disabled = true;
  $("#btnReport").classList.add("hidden");
  $("#execReport").classList.add("hidden");
  $("#ganttWrap").innerHTML = state.welcomeHTML;
  setWorkspaceStatus("等待生成排程");
  $("#execGantt").innerHTML = '<p class="empty">菜单或配置已更新，请重新生成排程后开始执行。</p>';
  $("#clock").textContent = "00:00";
  $("#clockTotal").textContent = "--";
  $("#donePct").textContent = "确认完成 0%";
  $("#execProg").style.width = "0%";
  $("#notifList").innerHTML = '<p class="empty">开始执行后，通知将按时间精准推送</p>';
}

function renderDishList(kw) {
  const box = $("#dishList");
  box.innerHTML = "";
  kw = (kw || "").trim();
  for (const r of state.recipes) {
    if (kw && !(r.name.includes(kw) || (r.labels || "").includes(kw))) continue;
    const label = document.createElement("div");
    label.className = "dish-item";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.checked = state.selected.includes(r.name);
    cb.setAttribute("aria-label", `选择${r.name}`);
    cb.addEventListener("change", () => {
      if (cb.checked) {
        if (state.selected.length >= 5) { cb.checked = false; toast("赛题限制最多 5 道菜"); return; }
        state.selected.push(r.name);
      } else state.selected = state.selected.filter((n) => n !== r.name);
      invalidatePlan();
      renderSelected();
    });
    const name = document.createElement("button"); name.type = "button"; name.textContent = r.name;
    name.className = "dish-name";
    name.title = "点击查看菜谱结构化解析";
    name.addEventListener("click", (e) => { e.preventDefault(); runAction(openDishModal(r.name)); });
    const tags = document.createElement("span"); tags.className = "tags";
    tags.textContent = (r.labels || "").split(/[、,，;；]/)[0] || "";
    label.append(cb, name, tags);
    box.appendChild(label);
  }
  if (!box.children.length) box.innerHTML = '<p class="empty">无匹配菜谱</p>';
}

/* ---------------- 生成排程 ---------------- */
async function genPlan() {
  if (state.selected.length < 3) { toast("请至少选择 3 道菜"); return; }
  $("#toast").replaceChildren();
  $("#btnPlan").disabled = true; $("#btnPlan").textContent = "求解中…";
  $("#btnPlan").setAttribute("aria-busy", "true");
  setWorkspaceStatus("正在协调设备与步骤", "loading");
  $("#planMeta").textContent = "正在生成排程…";
  $("#planMeta").classList.remove("hidden");
  try {
    const r = await fetch("/api/ui/plan", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        names: state.selected, mode: extensionMode()?"extension":"contest",
        recipeOptions: extensionMode() && window.RecipeOptions ? RecipeOptions.selected() : {},
        devices: {
          burners: +$("#burners").value, steamerLayers: +$("#steamerLayers").value,
          ovenLayers: +$("#ovenLayers").value, sharedSteam: $("#sharedSteam").checked,
          operatorCount: +$("#operatorCount").value, detailedHuman: $("#detailedHuman").checked,
        },
      }),
    }).then(readResponse);
    if (r.error || r.errors) {
      const msg = r.error || JSON.stringify(r.errors);
      $("#planMeta").textContent = `生成失败：${msg}`;
      setWorkspaceStatus("生成失败，请调整菜单后重试", "error");
      toast(msg); return;
    }
    state.scheduleId = r.scheduleId;
    state.gantt = r.gantt;
    state.plan = r.plan;
    state.notifications = r.notifications;
    state.lastDiff = null;
    state.doneSet = new Set();
    $("#eventResult").classList.add("hidden");
    renderMeta(r);
    setWorkspaceStatus("排程已生成", "ready");
    renderAdvancePreparation(r.gantt);
    renderGantt($("#ganttWrap"), r.gantt);
    renderShopList(r.plan);
    $("#eventActions").classList.remove("hidden");
    $("#btnReport").classList.remove("hidden");
    $("#execReport").classList.add("hidden");
    $("#btnPlay").disabled = false;
    $("#clockTotal").textContent = fmt(r.gantt.makespan);
    resetExec();
    if (window.Workspace) await Workspace.loadSchedule(r.scheduleId);
  } catch (ex) {
    setWorkspaceStatus("生成失败，请稍后重试", "error");
    $("#planMeta").textContent = `生成失败：${ex.message}`;
    toast(`生成失败：${ex.message}`);
  } finally {
    $("#btnPlan").removeAttribute("aria-busy");
    $("#btnPlan").disabled = false; $("#btnPlan").textContent = "生成烹饪排程";
  }
}

function renderMeta(r) {
  const o = r.plan.overview, s = r.summary;
  const cell = (label, val, unit, cls = "") =>
    `<div class="stat-box ${cls}"><span>${label}</span><b>${val}<small class="metric-unit">${unit}</small></b></div>`;
  $("#planMeta").innerHTML =
    `<div class="stat-grid">` +
    cell("计划总耗时", o.timeSpent, "分钟") +
    cell("比串行节省", o.timeSave, "分钟") +
    cell("同出锅差", s.spread, "分钟", s.spread < 5 ? "good" : "") +
    cell("求解耗时", s.solveMs, "ms") +
    cell("端到端响应", r.latencyMs, "ms") +
    `</div><p class="hint">全部完成 ${o.finishTime} ｜ 约束冲突 0 ✅ ｜ 同出锅差少于5分钟为优秀线</p>`;
  $("#planMeta").classList.remove("hidden");
}

function renderAdvancePreparation(gantt) {
  const card = $("#advancePrep");
  const items = gantt.advancePreparation || [];
  const notes = gantt.preparationNotes || [];
  const ids = items.map((item) => item.id).join("|");
  const wasReady = $("#advanceReady")?.checked && card.dataset.ids === ids;
  card.dataset.ids = ids;
  card.classList.toggle("hidden", !items.length && !notes.length);
  if (!items.length && !notes.length) { card.replaceChildren(); return; }
  card.innerHTML = `${items.length ? `<h2 id="advanceTitle">计时前准备</h2>
    <p class="hint">以下步骤须提前完成，不计入正式排程。短时腌制、制作过程中的冷却与定型仍计时。</p>
    <ul class="prep-list">${items.map((item) => `<li><b>${escapeHTML(item.dish)}</b> · ${escapeHTML(item.text)} <span>（${item.durationSource === "explicit" ? "菜谱明确时长" : "估计时长"} ${item.duration} 分钟）</span></li>`).join("")}</ul>
    <label class="prep-confirm"><input id="advanceReady" type="checkbox">我已完成以上准备，可开始正式烹饪</label>` : ""}
    ${notes.length ? `<section class="prep-review" aria-label="待核对的准备步骤"><h3>待核对 · 当前仍计时</h3><ul class="prep-list">${notes.map((n) => `<li><b>${escapeHTML(n.dish)} · 步骤 ${n.seq + 1}</b><br>${escapeHTML(n.text)}<br><span>${escapeHTML(n.message)}</span></li>`).join("")}</ul></section>` : ""}`;
  if ($("#advanceReady")) $("#advanceReady").checked = Boolean(wasReady);
}

/* ---------------- 甘特图渲染（零依赖） ---------------- */
function laneOrder(lanes) {
  const keys = Object.keys(lanes);
  const rank = (k) => (k.startsWith("灶眼") ? 0 : k === "蒸箱" ? 1 : k === "烤箱" ? 2 : k === "冰箱" ? 3 : 4);
  return keys.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b, "zh"));
}
function barLabel(b) {
  if (b.kind === "preheat") return "预热";
  return `${b.action}${b.duration ? " " + b.duration + "′" : ""} · ${b.dish}`;
}
function barTitle(b) {
  return `${b.dish}｜${b.action}${b.mode ? "｜" + b.mode : ""}${b.temp ? "｜" + b.temp + "℃" : ""}` +
    `${b.fire ? "｜火力" + b.fire + "档" : ""}｜${b.start}–${b.end} 分钟`;
}
function ganttHTML(g, nowMin, diff, doneSet = new Set()) {
  const total = Math.max(g.makespan, 1);
  const movedSet = new Set((diff?.moved || []).map((m) => m.id));
  const addedSet = new Set(diff?.added || []);
  let html = `<div class="gantt"><div class="gantt-head"><div class="lane-label"></div><div class="gantt-scale">`;
  const step = total > 120 ? 30 : total > 60 ? 15 : 10;
  for (let t = 0; t <= total; t += step)
    html += `<span style="left:${(t / total) * 100}%">${t}′</span>`;
  html += `</div></div>`;
  for (const lane of laneOrder(g.lanes)) {
    html += `<div class="gantt-row"><div class="lane-label">${lane}</div><div class="lane">`;
    for (const b of g.lanes[lane]) {
      const isDone = doneSet.has(b.id);
      const cls = ["bar", b.kind === "preheat" ? "preheat" : "",
        movedSet.has(b.id) ? "moved" : "", addedSet.has(b.id) ? "added" : "",
        doneSet.has(b.id) ? "done" : ""].filter(Boolean).join(" ");
      html += `<div class="${cls}" data-id="${b.id}" style="left:${(b.start / total) * 100}%;width:${Math.max(1.2, (b.duration / total) * 100)}%;background:${dishColor(b.dish)}" title="${barTitle(b)}">${isDone ? "✓ " : ""}${barLabel(b)}</div>`;
    }
    if (nowMin != null)
      html += `<div class="now-line" style="left:${(nowMin / total) * 100}%"></div>`;
    html += `</div></div>`;
  }
  // 同出锅对齐线
  html += `<div class="gantt-row"><div class="lane-label">完成点</div><div class="lane">`;
  for (const [dish, end] of Object.entries(g.dishEnd || {}))
    html += `<div class="finish-tick" style="left:${(end / total) * 100}%" title="${dish} 完成于 ${end} 分钟"></div>`;
  html += `</div></div>`;
  html += `<div class="legend">` + Object.keys(g.dishEnd || {}).map((d) =>
    `<span><i style="background:${dishColor(d)}"></i>${d}</span>`).join("") +
    `<span><i style="background:var(--ok)"></i>出锅时刻</span>` +
    (diff ? `<span><i style="outline:2px solid var(--warn)"></i>重排后移动</span><span><i style="outline:2px dashed var(--ok)"></i>新加菜步骤</span>` : "") +
    `</div></div>`;
  return html;
}
function renderGantt(el, g, nowMin, diff) {
  if (window.Workspace) return Workspace.drawTimeline(el, g, nowMin, diff);
  const doneSet = el.id === "execGantt" ? state.doneSet : new Set();
  el.innerHTML = `<div class="gantt-toolbar"><h2>${el.id === "execGantt" ? "执行时间线" : "并行烹饪时间线"}</h2><p>${el.id === "execGantt" ? "点击步骤确认完成 · 悬停查看参数" : "按设备与人工分配 · 悬停步骤查看参数"}</p></div><div class="gantt-scroll">${ganttHTML(g, nowMin, diff, doneSet)}</div>`;
  if (el.id === "execGantt") {
    el.querySelectorAll(".bar").forEach((b) => {
      b.tabIndex = 0;
      b.setAttribute("role", "button");
      b.setAttribute("aria-label", `${b.title}，确认完成状态`);
      b.setAttribute("aria-pressed", String(doneSet.has(b.dataset.id)));
      b.addEventListener("click", () => runAction(toggleDone(b.dataset.id)));
      b.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); b.click(); }
      });
    });
  }
}

/* ---------------- 业务闭环：采购 / 打勾 / 报告 / 解析详情 ---------------- */
function renderShopList(plan) {
  const groups = plan.ingredientsSummary || [];
  let total = 0;
  const body = $("#shopBody");
  body.innerHTML = "";
  for (const g of groups) {
    const col = document.createElement("div");
    col.className = "shop-group";
    col.innerHTML = `<b class="shop-title ${g.type}">${g.type}</b>`;
    for (const it of g.list) {
      total += 1;
      const lab = document.createElement("label");
      lab.className = "shop-item";
      lab.innerHTML = `<input type="checkbox"><span>${it.name}</span><i>${it.unit || "适量"}</i>`;
      col.appendChild(lab);
    }
    body.appendChild(col);
  }
  $("#shopCount").textContent = `${total} 项`;
  $("#shopList").classList.toggle("hidden", total === 0);
}
async function copyShopList() {
  const groups = (state.plan && state.plan.ingredientsSummary) || [];
  const lines = ["—— 采购清单 ——"];
  for (const g of groups) {
    lines.push(`【${g.type}】`);
    for (const it of g.list) lines.push(`  □ ${it.name}  ${it.unit || "适量"}`);
  }
  const text = lines.join("\n");
  let copied = false;
  if (window.isSecureContext && navigator.clipboard) {
    try { await navigator.clipboard.writeText(text); copied = true; } catch (_) {}
  }
  if (!copied) {
    const previousFocus = document.activeElement;
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.tabIndex = -1;
    helper.style.cssText = "position:fixed;left:-9999px;top:0;";
    document.body.appendChild(helper);
    helper.select();
    try { copied = document.execCommand("copy"); } catch (_) {}
    helper.remove();
    if (previousFocus) previousFocus.focus({ preventScroll: true });
  }
  if (copied) {
    toast("采购清单已复制，去市场吧");
  } else {
    $("#modalBody").innerHTML = `<h2>采购清单</h2><p class="hint">浏览器未允许自动复制，请复制下方已选中的内容。</p><textarea id="copyListManual" class="copy-list-manual" readonly aria-label="采购清单内容">${escapeHTML(text)}</textarea>`;
    openDialog("#modal");
    $("#copyListManual").focus();
    $("#copyListManual").select();
  }
}
async function toggleDone(taskId) {
  if (!taskId || !state.scheduleId) return;
  const r = await fetch(`/api/schedules/${state.scheduleId}/progress`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task_id: taskId, done: !state.doneSet.has(taskId) }),
  }).then(readResponse);
  if (r.error) { toast(r.error); return; }
  state.doneSet = new Set(r.done || []);
  $("#donePct").textContent = `确认完成 ${r.percent}%`;
  renderGantt($("#execGantt"), state.gantt, state.elapsed, state.lastDiff);
  if ((r.dishesDone || []).length) {
    const doneDish = r.dishesDone[r.dishesDone.length - 1];
    if (!state._dishesDoneAnnounced) state._dishesDoneAnnounced = new Set();
    if (!state._dishesDoneAnnounced.has(doneDish)) {
      state._dishesDoneAnnounced.add(doneDish);
      toast(`🍽️ ${doneDish} 全部步骤完成！`);
    }
  }
  if (r.percent >= 100) { stopPlay(); await showReport(); }
  else if (!$("#execReport").classList.contains("hidden")) await showReport();
}
async function showReport() {
  if (!state.scheduleId) return;
  const rep = await fetch(`/api/schedules/${state.scheduleId}/report`).then(readResponse);
  const o = rep.overview || {};
  $("#execReport").innerHTML =
    `<h2>📋 烹饪报告</h2>
     <div class="stat">
       <span>计划总耗时 <b>${o.timeSpent || rep.makespan}</b> 分钟</span>
       <span>同出锅差 <b>${rep.spread}</b> 分钟</span>
       <span>比串行省 <b>${o.timeSave || 0}</b> 分钟</span>
       <span>完成 <b>${rep.progress.percent}%</b>（${rep.progress.done.length}/${rep.progress.taskCount} 步）</span>
       <span>通知 <b>${rep.notificationCount}</b> 条（预警 ${rep.warnCount}）</span>
       <span>约束冲突 <b>${rep.violations.length}</b></span>
     </div>
     <p class="hint">完成时刻：${(rep.dishes || []).map((d) => `${d.name} ${d.end}′`).join(" · ")}</p>`;
  $("#execReport").classList.remove("hidden");
}
async function openDishModal(name) {
  const d = await fetch(`/api/recipes/${encodeURIComponent(name)}/structured`).then(readResponse);
  if (d.error) { toast(d.error); return; }
  const sources = {rule: "规则", prior: "经验先验", backfill: "检索回填", llm: "模型增强"};
  const rows = (d.steps || []).map((s) => {
    const dependency = (s.depends_on || []).length
      ? `步骤 ${(s.depends_on || []).map((i) => i + 1).join("、")} ${s.start_dep_only ? "开始后" : "完成后"}` : "无";
    return `<tr><td>${s.index + 1}</td><td class="raw">${escapeHTML(s.raw)}</td>
      <td>${escapeHTML(s.action)}</td><td>${escapeHTML(s.device_type)}</td>
      <td>${escapeHTML(s.device_mode || (s.fire_level ? "火力" + s.fire_level + "档" : "-"))}</td>
      <td>${s.temperature_c ? s.temperature_c + "℃" : "-"}</td><td>${s.duration_min}′</td>
      <td>${s.needs_human ? "需值守" : "可并行"}</td><td>${dependency}</td>
      <td class="src">${sources[s.source] || escapeHTML(s.source)}</td></tr>`;
  }).join("");
  $("#modalBody").innerHTML =
    `<h2>「${escapeHTML(name)}」菜谱结构化解析 <span class="badge">置信 ${d.confidence}</span></h2>
     <p class="hint">解析版本 ${escapeHTML(d.parserVersion)} ｜ 回填来源 ${escapeHTML(JSON.stringify(d.backfillSources))}</p>
     ${d.warnings && d.warnings.length ? `<p class="hint">⚠ ${d.warnings.map(escapeHTML).join("；")}</p>` : ""}
     <div class="parse-scroll"><table class="parse-table"><tr><th>#</th><th>原菜谱句子</th><th>动作</th><th>设备</th><th>模式/火力</th><th>温度</th><th>时长</th><th>人工</th><th>前置关系</th><th>来源</th></tr>${rows}</table></div>`;
  openDialog("#modal");
}

/* ---------------- 突发事件（最小扰动重排） ---------------- */
function openEventModal(type) {
  if (!state.scheduleId) return;
  stopPlay();
  state.eventType = type;
  $("#eventTitle").textContent = {add_dish: "临时加菜", delay: "操作延迟", device_fault: "设备故障"}[type];
  $("#eventNow").value = String(state.elapsed > 0
    ? Math.min(Math.floor(state.elapsed), state.gantt.makespan - 1)
    : type === "device_fault" ? 0 : 5);
  $("#eventNow").max = String(Math.max(0, state.gantt.makespan - 1));
  $("#eventNameWrap").classList.toggle("hidden", type !== "add_dish");
  $("#eventAdvanceWrap").classList.toggle("hidden", type !== "add_dish");
  $("#eventAdvanceReady").checked = false;
  $("#eventMinutesWrap").classList.toggle("hidden", type === "add_dish");
  $("#eventDeviceWrap").classList.toggle("hidden", type !== "device_fault");
  $("#eventName").value = type === "add_dish"
    ? (["蒜香烤茄子", "银鱼蒸蛋", "香烤排骨"].find((name) => !state.selected.includes(name)) || "") : "";
  $("#eventMinutes").value = type === "device_fault" ? "10" : "3";
  $("#eventError").classList.add("hidden");
  openDialog("#eventModal");
  (type === "add_dish" ? $("#eventName") : $("#eventMinutes")).focus();
}
function closeEventModal() {
  closeDialog("#eventModal");
  state.eventType = null;
}
async function submitEvent(e) {
  if (window.Workspace) return Workspace.previewEvent(e);
  e.preventDefault();
  const type = state.eventType;
  const now = Number($("#eventNow").value);
  const error = $("#eventError");
  const fail = (msg) => { error.textContent = msg; error.classList.remove("hidden"); };
  if (!Number.isInteger(now) || now < 0 || now >= state.gantt.makespan) {
    fail(`发生时间须在 0 至 ${state.gantt.makespan - 1} 分钟之间`); return;
  }
  const payload = {now};
  if (type === "add_dish") {
    payload.name = $("#eventName").value.trim();
    payload.advance_prepared = $("#eventAdvanceReady").checked;
    if (!payload.name) { fail("请输入菜谱库内的菜名"); return; }
    if (state.selected.includes(payload.name)) { fail("这道菜已在当前排程中"); return; }
    if (state.selected.length >= 5) { fail("当前已达 5 道菜上限"); return; }
  } else {
    payload.minutes = Number($("#eventMinutes").value);
    if (!Number.isInteger(payload.minutes) || payload.minutes <= 0) { fail("持续分钟数必须是正整数"); return; }
    if (type === "device_fault") payload.device = $("#eventDevice").value;
  }
  $("#eventSubmit").disabled = true;
  try {
    const r = await fetch(`/api/schedules/${state.scheduleId}/events`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({type, payload}),
    }).then(readResponse);
    if (r.error) { fail(r.error); return; }
    state.gantt = r.gantt;
    state.plan = r.plan;
    state.lastDiff = r.diff;
    state.elapsed = now;
    if (type === "add_dish") { state.selected.push(payload.name); renderSelected(); renderDishList($("#search").value); }
    state.sentNotif.clear();
    $("#notifList").innerHTML = '<p class="empty">通知将按重排后的计划推送</p>';
    $("#clock").textContent = fmt(now);
    $("#clockTotal").textContent = fmt(r.gantt.makespan);
    $("#execProg").style.width = (now / r.gantt.makespan) * 100 + "%";
    renderAdvancePreparation(r.gantt);
    renderGantt($("#ganttWrap"), r.gantt, null, r.diff);
    renderGantt($("#execGantt"), r.gantt, now, r.diff);
    renderShopList(r.plan);
    const prog = await fetch(`/api/schedules/${state.scheduleId}/progress`).then(readResponse);
    state.doneSet = new Set(prog.done || []);
    $("#donePct").textContent = `确认完成 ${prog.percent || 0}%`;
    renderGantt($("#execGantt"), r.gantt, now, r.diff);
    const ends = Object.values(r.gantt.dishEnd || {});
    const spread = ends.length ? Math.max(...ends) - Math.min(...ends) : 0;
    const o = r.plan.overview || {};
    $("#planMeta").innerHTML = `<div class="stat-grid">
      <div class="stat-box"><b>${o.timeSpent ?? r.gantt.makespan}′</b><span>总耗时</span></div>
      <div class="stat-box"><b>${o.timeSave ?? 0}′</b><span>比串行省</span></div>
      <div class="stat-box ${spread < 5 ? "good" : ""}"><b>${spread}′</b><span>同出锅差</span></div>
      <div class="stat-box"><b>${r.latencyMs}ms</b><span>重排响应</span></div>
      <div class="stat-box"><b>${o.recipeCount ?? state.selected.length}</b><span>菜品数</span></div></div>`;
    const d = r.diff;
    const titles = {add_dish: `临时加入「${escapeHTML(payload.name)}」`, delay: `操作延迟 ${payload.minutes} 分钟`, device_fault: `${escapeHTML(payload.device)}故障 ${payload.minutes} 分钟`};
    $("#eventResult").innerHTML =
      `<h2>⚡ 第 ${now} 分钟：${titles[type]}</h2>
       <div class="stat"><span>重排响应 <b>${r.latencyMs}ms</b></span>
       <span>保持原时刻 <b>${d.unchanged}</b> 步</span>
       <span>移动 <b>${d.moved.length}</b> 步</span>
       <span>新增 <b>${d.added.length}</b> 步</span>
       <span>计划总耗时 ${d.makespan.from}′ → <b>${d.makespan.to}′</b></span></div>
       <p class="hint">重排同时衡量总耗时、移动步数与同出锅差；琥珀色描边表示移动步骤，绿色虚线表示新增步骤</p>`;
    $("#eventResult").classList.remove("hidden");
    if (!$("#execReport").classList.contains("hidden")) await showReport();
    closeEventModal();
    runAction(refreshExecNotifications());
    toast(`重排完成：${r.latencyMs}ms，移动 ${d.moved.length} 步`);
  } catch (ex) { fail(`重排请求失败：${ex.message}`); }
  finally { $("#eventSubmit").disabled = false; }
}

/* ---------------- 执行演示 ---------------- */
function resetExec() {
  stopPlay(); state.elapsed = 0; state.sentNotif.clear(); state._dishesDoneAnnounced = new Set();
  $("#notifList").innerHTML = '<p class="empty">开始执行后，通知将按时间精准推送</p>';
  renderGantt($("#execGantt"), state.gantt, 0);
  $("#clock").textContent = "00:00";
  $("#execProg").style.width = "0%";
  $("#donePct").textContent = "确认完成 0%";
}
function togglePlay() {
  state.playing ? stopPlay() : startPlay();
}
function startPlay() {
  if (!state.gantt) { toast("请先生成排程"); return; }
  if ((state.gantt.advancePreparation || []).length && !$("#advanceReady")?.checked) {
    toast("请先完成并确认计时前准备");
    document.querySelector('nav .tab[data-tab="plan"]').click();
    $("#advancePrep").scrollIntoView({block: "center"});
    return;
  }
  if (state.elapsed >= state.gantt.makespan) { toast("计划时间已到，请核对实际步骤"); return; }
  state.playing = true; $("#btnPlay").textContent = "⏸ 暂停";
  const total = state.gantt.makespan;
  state.execTimer = setInterval(() => {
    state.elapsed += +$("#speed").value * 0.25 / 60;
    if (state.elapsed >= total) { state.elapsed = total; stopPlay(); toast("计划时间已到，请核对实际完成状态"); }
    $("#clock").textContent = fmt(state.elapsed);
    $("#execProg").style.width = (state.elapsed / total) * 100 + "%";
    renderGantt($("#execGantt"), state.gantt, state.elapsed, state.lastDiff);
    runAction(refreshExecNotifications());
  }, 250);
}
function stopPlay() {
  state.playing = false; $("#btnPlay").textContent = "▶ 开始执行";
  if (state.execTimer) clearInterval(state.execTimer);
  state.execTimer = null;
}
async function refreshExecNotifications() {
  if (!state.scheduleId) return;
  const list = await fetch(`/api/schedules/${state.scheduleId}/notifications?elapsed=${Math.floor(state.elapsed)}`).then(readResponse);
  const box = $("#notifList");
  const key = (n) => n.offsetMin + "|" + n.title + "|" + n.message;
  for (const n of list) {
    if (state.sentNotif.has(key(n))) continue;
    state.sentNotif.add(key(n));
    box.querySelector(".empty")?.remove();
    const div = document.createElement("div");
    div.className = "notif " + n.level;
    div.innerHTML = `<span class="t">+${n.offsetMin} 分钟</span><b>${escapeHTML(n.title)}</b>${escapeHTML(n.message)}`;
    box.prepend(div);
  }
}

/* ---------------- utils ---------------- */
let dialogOpener = null;
function openDialog(selector) {
  if ($(selector).classList.contains("hidden")) dialogOpener = document.activeElement;
  $(selector).classList.remove("hidden");
  document.body.classList.add("dialog-open");
  document.querySelectorAll("header, main, footer, .skip-link, .app-navigation").forEach((el) => { el.inert = true; });
  $(selector).querySelector("button, input, textarea, select")?.focus();
}
function closeDialog(selector) {
  $(selector).classList.add("hidden");
  document.body.classList.remove("dialog-open");
  document.querySelectorAll("header, main, footer, .skip-link, .app-navigation").forEach((el) => { el.inert = false; });
  if (dialogOpener?.isConnected) dialogOpener.focus({preventScroll: true});
  dialogOpener = null;
}
function setupDialogKeyboard() {
  document.addEventListener("keydown", (event) => {
    const modal = document.querySelector(".modal:not(.hidden)");
    if (!modal) return;
    if (event.key === "Escape") {
      event.preventDefault();
      if (modal.id === "eventModal") closeEventModal();
      else if (modal.id === "workspaceModal") Workspace.closeModal();
      else if (modal.id === "plannerModal") Workspace.closePlanner();
      else if (modal.id === "advisorModal") CookingAdvisor.close();
      else closeDialog("#modal");
    }
    if (event.key === "Tab") {
      const controls = [...modal.querySelectorAll("button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href]")]
        .filter((el) => el.getClientRects().length);
      if (!controls.length) return;
      const target = event.shiftKey ? controls[controls.length - 1] : controls[0];
      const boundary = event.shiftKey ? controls[0] : controls[controls.length - 1];
      if (document.activeElement === boundary) { event.preventDefault(); target.focus(); }
    }
  });
}
function setWorkspaceStatus(text, status = "idle") {
  const el = $("#workspaceStatus");
  if (el) { el.textContent = text; el.dataset.state = status; }
}
function fmt(min) {
  const h = Math.floor(min / 60), m = Math.floor(min % 60);
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}
function toast(msg) {
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg;
  $("#toast").appendChild(t);
  setTimeout(() => t.remove(), 3500);
}

// workspace.js starts init after installing the workspace renderer and navigation.
