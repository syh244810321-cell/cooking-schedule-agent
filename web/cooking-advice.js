/* Menu-level cooking advice, fetched independently of the scheduling request. */
"use strict";
window.CookingAdvisor = (() => {
  let ticket = 0, timer = null, controller = null, preference = "原味", fingerprint = "", last = null, loading = false;
  const votes=new Map(),tried=new Set();
  const settings=()=>({operatorCount:Number(document.querySelector("#operatorCount")?.value||1),recipeOptions:extensionMode()&&window.RecipeOptions?RecipeOptions.selected():{}});
  const categories = {flavor:"口味调味", texture:"口感与出锅", workflow:"制作配合", attention:"需要核对"};
  const hosts = () => [document.querySelector("#cookingAdvice")].filter(Boolean);
  const isOpen = () => !document.querySelector("#advisorModal").classList.contains("hidden");
  function open(){
    openDialog("#advisorModal");
    document.querySelectorAll('[data-advisor-open]').forEach(b=>b.setAttribute('aria-expanded','true'));
    if(state.selected.length&&!last&&!loading){clearTimeout(timer);analyze(false);}
  }
  function close(){
    closeDialog("#advisorModal");
    document.querySelectorAll('[data-advisor-open]').forEach(b=>b.setAttribute('aria-expanded','false'));
  }
  const E = escapeHTML;
  function card(tip) {
    const source = tip.source === "ai" ? "AI 建议" : "按菜谱整理";
    return `<article class="advice-tip" data-tip-id="${E(tip.id||"")}"><p class="advice-label">${E(categories[tip.category] || "制作建议")}<span>${source}</span></p><h3>${E(tip.title)}</h3><p>${E(tip.suggestion)}</p><details class="advice-evidence" data-advice-key="${E(tip.source + tip.title)}"><summary>查看对应菜谱步骤</summary>${tip.refs.map(r => `<p><b>${E(r.dish)}，第 ${r.step} 步</b><br>${E(r.quote)}</p>`).join("")}</details>${tip.id?`<div class="advice-feedback"><button type="button" class="ws-button" data-advice-vote="helpful">有帮助</button><button type="button" class="ws-button" data-advice-vote="not_helpful">不适用</button></div><details class="advice-trial"><summary>实际试做后的反馈</summary><label><input type="checkbox" data-advice-tried ${tried.has((last?.adviceId||'')+tip.id)?'checked':''}>我已实际制作并品尝</label><div class="advice-feedback"><button type="button" class="ws-button" data-advice-vote="tasted_good">口感满意</button><button type="button" class="ws-button" data-advice-vote="tasted_poor">仍需改进</button></div></details><p class="advice-feedback-message" role="status">${E(votes.get((last?.adviceId||'')+tip.id)||'')}</p>`:''}</article>`;
  }
  function render(status) {
    const selected = state.selected.length;
    const ai = (last?.tips || []).filter(t => t.source === "ai");
    const rules = (last?.tips || []).filter(t => t.source !== "ai");
    const message = status || (!selected ? "可以直接提问，也可以选好菜后看看下面的做法建议。" : "哪里拿不准，直接问；也可以看看下面这几条建议。");
    hosts().forEach(host => {
      const titleId = host.id + "Title";
      const active = document.activeElement;
      const chat = host.querySelector(".advisor-chat");
      const chatFocus = chat?.contains(active);
      if(chat)chat.remove();
      const focusControl = host.contains(active) && active.matches("[data-advice-preference]");
      const openEvidence = new Set([...host.querySelectorAll(".advice-evidence[open]")].map(e=>e.dataset.adviceKey));
      const rulesOpen = host.querySelector(".advice-rules")?.open;
      host.setAttribute("aria-labelledby", titleId);
      host.removeAttribute("aria-busy");
      host.innerHTML = `<div class="advice-heading"><div><h2 id="${titleId}">菜单烹饪顾问</h2><p>这桌菜，怎样做得更好吃、更顺手。</p></div><div class="advice-controls"><label>口味偏好<select data-advice-preference aria-label="菜单建议口味偏好">${["原味","清淡","浓郁"].map(p => `<option ${p===preference?"selected":""}>${p}</option>`).join("")}</select></label><button type="button" class="ws-button" data-advice-refresh ${!selected||loading?"disabled":""}>${loading?"分析中…":"重新分析"}</button></div></div><p class="advice-status" role="status">${E(message)}</p>${ai.length ? `<p class="advice-model">由 ${E(last.model || "当前模型")} 根据所选菜谱生成；口味调整为可选建议。</p><div class="advice-grid">${ai.map(card).join("")}</div>` : ""}${rules.length ? `<details class="advice-rules" ${ai.length?"":"open"}><summary>按菜谱整理的小提示（${rules.length}）</summary><div class="advice-grid">${rules.map(card).join("")}</div></details>` : ""}<p class="advice-footnote">这里聊做法，不会自动改动你的烹饪计划。</p>`;
      host.querySelector(".advice-status").setAttribute("aria-busy",String(loading));
      if(window.AdvisorChat)AdvisorChat.attach(host,chat);
      if(chatFocus)active.focus({preventScroll:true});
      if (rulesOpen !== undefined && host.querySelector(".advice-rules")) host.querySelector(".advice-rules").open=rulesOpen;
      host.querySelectorAll(".advice-evidence").forEach(e=>{if(openEvidence.has(e.dataset.adviceKey))e.open=true;});
      if (focusControl) host.querySelector("[data-advice-preference]")?.focus({preventScroll:true});
    });
  }
  async function fetchAdvice(names, useAI, signal) {
    return fetch("/api/ui/cooking-advice", {method:"POST", signal, headers:{"Content-Type":"application/json"},
      body:JSON.stringify({names, preference, useAI, ...settings()})}).then(readResponse);
  }
  async function analyze(forceAI = false) {
    const names = [...state.selected], own = ++ticket;
    controller?.abort(); controller = new AbortController();
    if (!names.length) { loading=false; last=null; render(); return; }
    loading = true; last=null; render("正在读取这几道菜的处理与调味步骤…");
    try {
      const basic = await fetchAdvice(names, false, controller.signal);
      if (own !== ticket) return;
      last = basic;
      if (!forceAI && names.length < 3) { loading=false; render("已显示菜谱提示；选满3道会自动分析，也可点击重新分析获取AI建议。"); return; }
      render("正在看看这桌菜有哪些调味和做法值得提醒…");
      const activeController = controller;
      const timeout = setTimeout(() => activeController.abort(), 22000);
      let result;
      try { result = await fetchAdvice(names, true, activeController.signal); } finally { clearTimeout(timeout); }
      if (own !== ticket) return;
      last = result; loading = false;
      const statuses = {ready:"已结合当前菜单生成AI建议，可展开步骤查看依据。", cached:"已读取同一菜单与口味的AI建议。", unavailable:"AI暂时连不上，下面先显示按菜谱整理的小提示；对话里可以重试。", failed:"AI暂未返回有效建议，先显示菜谱提示；可点击重新分析重试。", busy:"当前AI分析较忙，先显示菜谱提示；稍后可重新分析。"};
      render(statuses[result.aiStatus] || "已更新当前菜单建议。");
    } catch (error) {
      if (own !== ticket) return;
      loading=false;
      if (!error.authExpired) render(error.name === "AbortError" ? "这次分析等得有点久，先看菜谱小提示，也可以直接提问。" : "建议暂时读取失败，可重新分析；仍可继续生成排程。");
    }
  }
  function selectionChanged(force = false) {
    const key = JSON.stringify([state.selected, preference, settings()]);
    if (!force && key === fingerprint) return;
    if(window.AdvisorChat)AdvisorChat.setContext({names:[...state.selected],preference,...settings()});
    fingerprint=key; ++ticket; clearTimeout(timer); controller?.abort(); last=null; loading=false;
    render(state.selected.length ? "菜单已更新，正在准备当前菜单的建议…" : undefined);
    if (state.selected.length && isOpen()) timer=setTimeout(() => analyze(false), 900);
  }
  document.addEventListener("click", async event => {
    if(event.target.closest("[data-advisor-open]")){open();return;}
    if(event.target.closest("[data-advisor-close]")||event.target.id==="advisorModal"){close();return;}
    const vote=event.target.closest("[data-advice-vote]");
    if(vote){
      const card=vote.closest('[data-tip-id]'),tipId=card.dataset.tipId,adviceId=last?.adviceId,key=(adviceId||'')+tipId;
      const actualTried=!!card.querySelector('[data-advice-tried]')?.checked;
      const message=card.querySelector('.advice-feedback-message');
      if(vote.dataset.adviceVote.startsWith('tasted_')&&!actualTried){message.textContent='请实际制作并品尝后，再提交口感评价。';return;}
      vote.disabled=true;message.textContent='正在保存反馈…';
      try{
        const result=await fetch('/api/ui/cooking-advice/feedback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({adviceId,tipId,rating:vote.dataset.adviceVote,actualTried})}).then(readResponse);
        votes.set(key,result.actualTried?'试做评价已保存，按用户自报记录。':'有用性评价已保存。');message.textContent=votes.get(key);
      }catch(error){message.textContent=error.message||'反馈未保存，请重试';}finally{vote.disabled=false;}
      return;
    }
    if (event.target.closest("[data-advice-refresh]")) { clearTimeout(timer); analyze(true); }
  });
  document.addEventListener("change", event => {
    if(event.target.matches('[data-advice-tried]')){const key=(last?.adviceId||'')+event.target.closest('[data-tip-id]').dataset.tipId;if(event.target.checked)tried.add(key);else tried.delete(key);}

    if (event.target.matches("[data-advice-preference]")) { preference=event.target.value; selectionChanged(true); }
  });
  return {selectionChanged,open,close};
})();
