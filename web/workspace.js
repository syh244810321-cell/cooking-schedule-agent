/* Cooking workspace: version navigation, constrained timeline and team administration. */
"use strict";
const Workspace = (() => {
  const E = escapeHTML;
  const view = {account:null,current:null,chosen:null,task:null,page:"planning",tab:"board",
    range:0,cursor:0,resource:"",dish:"",drag:null,candidate:null,historyPage:1,auditPage:1,clockBusy:false};
  const labels = {initial:"初始方案",migrated:"迁移记录",manual:"手动调整",compare:"对照方案",add_dish:"加菜",delay:"延迟",device_fault:"故障"};
  const request = (url, method="GET", body) => fetch(url,{method,headers:body===undefined?{}:{"Content-Type":"application/json"},
    ...(body===undefined?{}:{body:JSON.stringify(body)})}).then(readResponse);
  const action = promise => promise.catch(reportError);
  const command = (name,text,cls="quiet",extra="") => `<button type="button" class="ws-button ${cls}" data-command="${name}" ${extra}>${text}</button>`;
  const when = date => new Date(date).toLocaleString("zh-CN",{hour12:false});
  const taskList = g => g.tasks || Object.values(g.lanes || {}).flat().map(b=>({...b,device_type:b.device,resource:b.resource,needs_human:b.needsHuman,human_minutes:b.humanMinutes||0}));
  const payload = () => view.chosen?.payload || (view.current?{gantt:state.gantt,result:{tasks:taskList(state.gantt)},metrics:view.current.metrics,plan:state.plan}:null);
  const readonly = () => !view.current || view.current.readOnly || !!(view.chosen && view.chosen.id!==view.current.activeRevision);

  async function boot() {
    view.account = await request("/api/auth/me");
    const header=document.querySelector("body>header");
    const alignHeader=()=>document.documentElement.style.setProperty("--app-header-height",header.getBoundingClientRect().height+"px");
    new ResizeObserver(alignHeader).observe(header);alignHeader();
    document.body.insertAdjacentHTML("beforeend",`<aside class="app-navigation" aria-label="主导航"><div class="nav-context"><span class="nav-dot"></span><div><b>智能烹饪</b><small>智能烹饪工作区</small></div></div><p class="nav-group">工作区</p>${nav("planning","▦","烹饪规划")}${nav("execution","▷","执行与复盘")}${nav("history","◷","计划历史")}<div class="admin-navigation ${view.account.role==="admin"?"":"hidden"}"><p class="nav-group">系统管理</p>${nav("accounts","♙","账号管理")}${nav("settings","⚙","厨房与规则")}${nav("status","◉","模型与运行")}${nav("audit","≡","操作记录")}</div><div class="navigation-foot"><span>多菜协同</span><small>多菜并行 · 约束优化</small></div></aside>
      <div id="plannerModal" class="modal hidden"><div class="modal-card setup-drawer" role="dialog" aria-modal="true" aria-labelledby="plannerTitle"><div class="ws-section-head"><div><p class="ws-eyebrow">NEW COOKING PLAN</p><h2 id="plannerTitle">安排一桌好菜</h2></div>${command("close-planner","关闭")}</div><div id="plannerBody"></div></div></div>
      <div id="workspaceModal" class="modal hidden"><div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="workspaceModalTitle"><div id="workspaceModalBody"></div><p id="workspaceError" class="form-error" role="alert"></p><div id="workspaceModalActions" class="dialog-actions"></div></div></div>`);
    $("#plannerBody").appendChild($("#sidebar"));
    $("main").insertAdjacentHTML("beforeend",'<section id="secondaryContent" class="hidden" aria-live="polite"></section>');
    $(".workspace-heading").insertAdjacentHTML("beforeend",`<div class="workspace-actions">${command("new-plan","＋ 新建排程","primary")}<button id="advisorToolbar" type="button" class="ws-button hidden" data-advisor-open aria-controls="advisorModal" aria-expanded="false">烹饪顾问</button>${command("export","导出 / 打印","quiet","id=\"exportPlan\" disabled")}</div>`);
    $("#ganttWrap").insertAdjacentHTML("beforebegin",`<div class="ws-plan-tabs" role="group" aria-label="计划视图">${["board","steps","compare","versions"].map((t,i)=>`<button type="button" data-plan-tab="${t}" class="${i?"":"active"}">${["甘特看板","步骤清单","方案比较","历史版本"][i]}</button>`).join("")}</div><div id="planningBoard" class="planning-board is-empty"><aside id="revisionRail" class="revision-rail"></aside><div id="timelineCenter"></div><aside id="taskInspector" class="task-inspector"></aside></div><div id="planTable" class="card hidden"></div>`);
    $("#timelineCenter").appendChild($("#ganttWrap"));
    $("#planMeta").insertAdjacentHTML("afterend",'<div id="workspaceNotice" class="workspace-notice hidden" role="status"></div>');
    $("#eventActions").classList.add("workspace-event-actions");
    $("#planMeta").insertAdjacentElement("beforebegin",$("#eventActions"));
    $("#btnReport").textContent="烹饪报告";
    $("#accountTools").insertAdjacentHTML("beforeend",command("password","修改密码","quiet","id=\"changePassword\""));
    if(!view.account.enabled) $("#changePassword").classList.add("hidden");
    document.addEventListener("click",handleClick);
    document.addEventListener("change",handleChange);
    $("#workspaceModal").addEventListener("click",e=>{if(e.target.id==="workspaceModal")closeModal();});
    $("#plannerModal").addEventListener("click",e=>{if(e.target.id==="plannerModal")closePlanner();});
    document.querySelectorAll("nav .tab").forEach(button=>button.addEventListener("click",()=>{
      view.page=button.dataset.tab==="exec"?"execution":"planning";$("#content").classList.remove("hidden");$("#secondaryContent").classList.add("hidden");markNavigation();
    }));
    for(const id of ["burners","steamerLayers","ovenLayers","sharedSteam"]){$("#"+id).addEventListener("change",()=>{if(!state.scheduleId)renderBoard();});}
    $("#dishList").addEventListener("change",()=>{if(!state.scheduleId)renderBoard();});
    $("#ganttWrap").addEventListener("click",e=>{if(e.target.closest(".preset")){renderBoard();openPlanner(false);}});
    const defaults=await request("/api/workspace/defaults");
    setDevices(defaults.values);
    view.defaults=defaults;
    markNavigation();
    const saved = sessionStorage.getItem("cooking.current");
    if(saved){try{await loadSchedule(Number(saved));}catch(error){sessionStorage.removeItem("cooking.current");}}
    const hash=location.hash.slice(1);
    if(["history","accounts","settings","status","audit"].includes(hash)) await showPage(hash);
    else renderBoard();
  }
  function nav(page,icon,title){return `<button class="app-nav-item" data-page="${page}"><span aria-hidden="true">${icon}</span>${title}</button>`;}
  function markNavigation(){document.querySelectorAll(".app-nav-item").forEach(el=>{el.classList.toggle("active",el.dataset.page===view.page);el.setAttribute("aria-current",el.dataset.page===view.page?"page":"false");});}
  async function showPage(page){
    const ticket=(view.navTicket||0)+1;view.navTicket=ticket;
    if(view.page==="execution") {stopPlay();await saveClock();}
    if(ticket!==view.navTicket)return;
    if(["accounts","settings","status","audit"].includes(page)&&view.account.role!=="admin")throw new Error("此页面仅管理员可用");
    view.page=page;markNavigation();location.hash=page;
    if(page==="planning"||page==="execution"){$("#content").classList.remove("hidden");$("#secondaryContent").classList.add("hidden");document.querySelector(`nav .tab[data-tab="${page==="execution"?"exec":"plan"}"]`).click();return;}
    $("#content").classList.add("hidden");$("#secondaryContent").classList.remove("hidden");
    $("#secondaryContent").innerHTML='<div class="card empty">正在读取…</div>';
    if(page==="history")await renderHistory();if(page==="accounts")await renderAccounts();if(page==="settings")await renderSettings();if(page==="status")await renderStatus();if(page==="audit")await renderAudit();
  }
  function setDevices(values={}) {for(const [id,key]of [["burners","burners"],["steamerLayers","steamer_layers"],["ovenLayers","oven_layers"],["operatorCount","operator_count"]]){
    if(values[key]!==undefined){const select=$("#"+id);if(![...select.options].some(o=>o.value===String(values[key])))select.add(new Option(values[key],values[key]));select.value=String(values[key]);}}
    if(values.shared_steam!==undefined)$("#sharedSteam").checked=values.shared_steam;
    $("#planningMode").value=values.planning_mode||"contest";
    $("#operatorCount").value=String(values.operator_count||1);
    $("#detailedHuman").checked=!!values.human_detail;
    syncPlanningMode();
    if(window.RecipeOptions)RecipeOptions.restore(values.recipe_options||{});
    if(window.CookingAdvisor)CookingAdvisor.selectionChanged(true);
  }
  async function loadSchedule(id){
    const data=await request(`/api/schedules/${id}`);
    stopPlay();view.current=data;view.chosen=null;view.task=null;view.cursor=0;view.tab="board";
    document.querySelectorAll("[data-plan-tab]").forEach(t=>t.classList.toggle("active",t.dataset.planTab==="board"));
    state.scheduleId=id;state.gantt=data.gantt;state.plan=data.plan;state.selected=data.request.map(r=>r.name);
    state.doneSet=new Set(data.progress.done);state.notifications=data.notifications;state.elapsed=data.elapsed;
    state.sentNotif.clear();state.lastDiff=null;renderSelected();renderDishList($("#search").value);
    setDevices(data.metrics.device_cfg);renderAdvancePreparation(data.gantt);
    if($("#advanceReady"))$("#advanceReady").checked=data.advanceReady;
    renderShopList(data.plan);$("#eventActions").classList.toggle("hidden",data.readOnly);
    $("#btnPlay").disabled=data.readOnly;$("#btnReport").classList.remove("hidden");$("#clockTotal").textContent=fmt(data.gantt.makespan);
    $("#clock").textContent=fmt(state.elapsed);$("#donePct").textContent=`确认完成 ${data.progress.percent}%`;
    $("#execProg").style.width=(state.elapsed/data.gantt.makespan*100)+"%";
    $("#notifList").innerHTML='<p class="empty">按已保存时钟恢复通知；执行演示以暂停状态恢复</p>';
    $("#exportPlan").disabled=false;
    for(const name of state.selected)if(!DISH_COLORS[name]){const taken=new Set(Object.values(DISH_COLORS));DISH_COLORS[name]=PALETTE.find(c=>!taken.has(c))||PALETTE[state.selected.indexOf(name)];}
    renderMetrics();renderBoard();drawTimeline($("#execGantt"),state.gantt,state.elapsed);
    setWorkspaceStatus(data.readOnly?"管理员只读查看":"排程已生成","ready");
    sessionStorage.setItem("cooking.current",id);if(!$("#plannerModal").classList.contains("hidden"))closeDialog("#plannerModal");
    // Switch synchronously before waiting for notification I/O so a later user
    // navigation cannot be overwritten by the completion of this load.
    location.hash="planning";document.querySelector('nav .tab[data-tab="plan"]').click();
    await refreshExecNotifications();
  }
  const humanParts=t=>t.human_segments?.length?t.human_segments.map(s=>({start:t.start+s.offset,end:t.start+s.offset+s.duration,label:s.label,estimated:s.estimated})):(t.needs_human||t.human_minutes?[{start:t.start,end:t.start+(t.needs_human?t.duration:t.human_minutes),label:t.action}]:[]);
  function renderMetrics(){const p=payload();if(!p)return;const m=p.metrics, o=p.plan.overview;
    const people=new Map();for(const t of taskList(p.gantt)){const k=t.operator_id||1;if(!people.has(k))people.set(k,[]);people.get(k).push(...humanParts(t));}
    let human=0;for(const parts of people.values()){const merged=[];for(const part of parts.sort((a,b)=>a.start-b.start)){if(merged.length&&part.start<=merged.at(-1)[1])merged.at(-1)[1]=Math.max(part.end,merged.at(-1)[1]);else merged.push([part.start,part.end]);}human=Math.max(human,0,...merged.map(([a,b])=>b-a));}
    $("#planMeta").classList.remove("hidden");$("#planMeta").innerHTML='<div class="stat-grid">'+[
      ["计划总耗时",m.makespan,"分钟"],["同出锅差",m.spread,"分钟"],["最长连续人工",human,"分钟"],["约束冲突",(m.violations||[]).length,"项"],["求解耗时",m.solve_ms,"ms"]
    ].map(([label,value,unit])=>`<div class="stat-box ${label==="同出锅差"&&value<5?"good":""}"><span>${label}</span><b>${E(value)}<small class="metric-unit">${unit}</small></b></div>`).join("")+`</div><p class="hint">比串行节省 ${E(o.timeSave)} 分钟 · 响应 ${E(m.latency_ms)} ms · ${p.result?.optimal_proven||p.gantt.optimalProven?"本次模型已证明最优":"本次可行方案；未声明全局最优"} · 配置版本 ${E(m.device_cfg?.config_version??"旧版")} · ${m.device_cfg?.planning_mode==="extension"?"扩展试验":"原题流程"} · ${E(p.gantt.operatorCount||1)}人下厨 · ${p.gantt.humanDetail?"取放已计入，位置与用时为估计":"原计时配置"}</p>`;
  }
  function renderBoard(){
    const active=!!state.scheduleId;$("#advisorToolbar").classList.toggle("hidden",!active);$("#planningBoard").classList.toggle("is-empty",!active);
    $(".ws-plan-tabs").classList.toggle("hidden",!active);
    $("#planTable").classList.toggle("hidden",!active||view.tab==="board");$("#planningBoard").classList.toggle("hidden",active&&view.tab!=="board");
    if(!active)return;
    $("#revisionRail").innerHTML=`<div class="ws-section-head"><h3>方案与版本</h3>${command("compare","＋ 对照")}</div>`+view.current.revisions.map(r=>`<button class="revision-card ${(view.chosen?.id||view.current.activeRevision)===r.id?"selected":""}" data-revision="${r.id}"><span class="revision-top"><b>${E(r.title)}</b><small>${r.active?"当前":"V"+r.number}</small></span><span>${E(r.metrics.makespan)}分钟 · 出锅差 ${E(r.metrics.spread)}分钟</span><small>${E(labels[r.source]||r.source)} · ${E(when(r.createdAt))}</small></button>`).join("")+`<p class="section-note">共 ${view.current.revisions.length} 个真实版本<br>对照允许总耗时最多增加5分钟</p>`;
    const notice=$("#workspaceNotice");notice.classList.toggle("hidden",!view.chosen&&!view.current.readOnly);
    notice.textContent=view.current.readOnly?"正在只读查看其他成员的计划。":view.chosen?`正在查看 V${view.chosen.number}；执行页仍对应当前生效版本。`:"";
    drawTimeline($("#ganttWrap"),payload().gantt);renderInspector();
    if(view.tab!=="board")renderPlanTable();
  }
  function renderInspector(){const p=payload();if(!p)return;const t=view.task;const inspector=$("#taskInspector");
    if(!t){inspector.innerHTML=`<div class="ws-section-head"><h3>当前方案</h3><span class="badge">${view.chosen?"版本查看":"已生效"}</span></div><h2 class="inspector-dish">${E(view.chosen?.title||"并行烹饪计划")}</h2><p class="section-note">${state.selected.map(E).join(" · ")}</p><dl class="inspector-list"><dt>总耗时</dt><dd>${E(p.gantt.makespan)} 分钟</dd><dt>同出锅差</dt><dd>${E(p.gantt.spread)} 分钟</dd><dt>步骤数</dt><dd>${taskList(p.gantt).length}</dd><dt>执行状态</dt><dd>${state.doneSet.size} 步已确认</dd></dl><p class="inspector-help">点击任务条查看步骤、设备与依赖。<br>未开始的步骤可拖动或填写时间调整。</p>${view.chosen&&view.chosen.parentId===view.current.activeRevision&&!view.current.readOnly?command("apply-chosen","应用此方案","primary"):""}`;return;}
    const deps=(t.deps||[]).map(id=>taskList(p.gantt).find(x=>x.id===id)).filter(Boolean);
    inspector.innerHTML=`<div class="ws-section-head"><h3>步骤详情</h3>${command("clear-task","关闭")}</div><span class="dish-label" style="--dish-color:${dishColor(t.dish)}">${E(t.dish)}</span><h2 class="inspector-dish">${E(t.action)}</h2><dl class="inspector-list">${[["设备",t.resource],["时间",`${t.start}–${t.end} 分钟`],["时长",`${t.duration} 分钟`],["温度",t.temperature_c?`${t.temperature_c}℃`:"—"],["模式",t.device_mode||"—"],["火力",t.fire_level?`${t.fire_level}档`:"—"],["操作者",t.operator_id?`操作者${t.operator_id}`:"无需持续人工"],["人工",humanParts(t).map(p=>`${p.start}–${p.end} ${p.label}`).join("；")||"无"],["原文处理时长",`${t.process_duration||t.duration} 分钟`],["计划占用时长",`${t.duration} 分钟（含已计入的取放）`],["状态",state.doneSet.has(t.id)?"已确认完成":t.start<state.elapsed?"计划执行中":"未开始"]].map(([k,v])=>`<dt>${k}</dt><dd>${E(v)}</dd>`).join("")}</dl><h3>前置步骤</h3><p class="inspector-help">${deps.length?deps.map(d=>E(d.dish+" · "+d.action)).join("<br>"):"无"}</p><h3>菜谱原文</h3><p class="inspector-source">${E(t.text||"原文见结构化解析")}</p><div class="inspector-actions">${!readonly()&&!state.doneSet.has(t.id)&&t.start>=state.elapsed&&t.kind!=="preheat"?command("edit-task","调整时间与设备","primary"):""}${command("parse-task","查看结构化解析")}</div>`;
  }
  function drawTimeline(el,g,nowMin){
    const isExec=el.id==="execGantt";const chosen=isExec?state.gantt:g;if(!chosen)return;
    const width=view.range||chosen.makespan||1,start=Math.min(view.cursor,Math.max(0,chosen.makespan-width)),end=start+width;
    const cacheKey=JSON.stringify([view.current?.activeRevision,view.chosen?.id,view.range,start,view.resource,view.dish,view.task?.id,[...state.doneSet]]);
    if(isExec&&el.dataset.key===cacheKey){el.querySelectorAll(".now-line").forEach(n=>{n.style.left=((nowMin-start)/width*100)+"%";n.hidden=nowMin<start||nowMin>end;});return;}
    el.dataset.key=cacheKey;
    const tasks=taskList(chosen), groups=new Map();
    const personOf=t=>`操作者${t.operator_id||1}`;
    const laneOf=t=>t.device_type==="人工"&&t.kind==="wait"?"等待与静置":t.device_type==="人工"||["prep","finish"].includes(t.kind)?personOf(t):t.resource;
    for(const t of tasks){if(view.dish&&t.dish!==view.dish)continue;const lane=laneOf(t);
      if(!view.resource||lane===view.resource){if(!groups.has(lane))groups.set(lane,[]);groups.get(lane).push({...t,projection:false});}
      if(lane!==personOf(t)&&(!view.resource||view.resource===personOf(t))){
        for(const p of humanParts(t)){if(!groups.has(personOf(t)))groups.set(personOf(t),[]);groups.get(personOf(t)).push({...t,start:p.start,end:p.end,duration:p.end-p.start,action:p.label,projection:true});}}
    }
    const resources=[...new Set([...tasks.map(laneOf),...tasks.filter(t=>humanParts(t).length).map(personOf)])];
    const step=width<=30?5:width<=60?10:width<=120?15:30;
    const ticks=[];for(let n=0;n<width;n+=step)ticks.push(`<span style="left:${n/width*100}%">${start+n}′</span>`);
    const rows=[];
    for(const lane of [...groups.keys()].sort((a,b)=>laneOrder({[a]:[],[b]:[]})[0]===a?-1:1)){
      const items=groups.get(lane).sort((a,b)=>a.start-b.start||a.id.localeCompare(b.id)),tracks=[];
      const bars=items.map(t=>{let slot=tracks.findIndex(end=>end<=t.start);if(slot<0)slot=tracks.length;tracks[slot]=t.end;
        const a=Math.max(start,t.start),b=Math.min(end,t.end);if(b<=a)return"";
        const draggable=!isExec&&!readonly()&&!t.projection&&t.kind!=="preheat"&&!state.doneSet.has(t.id)&&t.start>=state.elapsed;
        return `<button type="button" class="bar cooking-bar ${t.kind==="preheat"?"preheat":""} ${t.projection?"human-projection":""} ${state.doneSet.has(t.id)?"done":""} ${view.task?.id===t.id?"selected":""}" data-task="${E(t.id)}" data-exec="${isExec}" draggable="${draggable}" style="left:${(a-start)/width*100}%;width:${(b-a)/width*100}%;top:${slot*34+9}px;background:${dishColor(t.dish)}" title="${E(t.dish+"｜"+t.action+"｜"+t.start+"–"+t.end+"分钟"+(t.projection?"｜关联人工占用":""))}" aria-label="${E(t.dish+" "+t.action+" "+t.start+"至"+t.end+"分钟")}"><span>${t.kind==="preheat"?"预热":E(t.action+" "+t.duration+"′")}</span></button>`;}).join("");
      const faults=(view.current?.metrics.device_cfg?.faults||[]).filter(f=>f.device===lane||f.device==="灶具"&&lane.startsWith("灶眼"));
      rows.push(`<div class="cooking-row"><div class="resource-label">${E(lane)}${tracks.length>1?'<small>并行位 · 展示</small>':""}</div><div class="cooking-track" data-lane="${E(lane)}" style="height:${Math.max(1,tracks.length)*34+18}px;--tick-step:${step/width*100}%">${faults.filter(f=>f.end>start&&f.start<end).map(f=>`<span class="fault-band" style="left:${(Math.max(start,f.start)-start)/width*100}%;width:${(Math.min(end,f.end)-Math.max(start,f.start))/width*100}%" title="设备故障区间"></span>`).join("")}${bars}${isExec?`<span class="now-line" style="left:${(nowMin-start)/width*100}%" ${nowMin<start||nowMin>end?"hidden":""}></span>`:""}</div></div>`);
    }
    const options=resources.map(r=>`<option ${r===view.resource?"selected":""}>${E(r)}</option>`).join("");
    el.innerHTML=`<div class="timeline-top"><div><h2>${isExec?"执行时间线":"资源与烹饪时间线"}</h2><p>${isExec?"点击任务确认完成；关联人工条用于查看详情":"拖动未开始步骤，或点击后填写调整；应用前校验约束"}</p></div><div class="timeline-controls">${command("period-prev","←","quiet",start<=0?"disabled":"") }<span>${start}–${Math.min(end,chosen.makespan)}′</span>${command("period-next","→","quiet",end>=chosen.makespan?"disabled":"")}<select data-timeline="resource" aria-label="筛选设备"><option value="">全部设备</option>${options}</select><select data-timeline="dish" aria-label="筛选菜品"><option value="">全部菜品</option>${Object.keys(chosen.dishEnd||{}).map(d=>`<option ${d===view.dish?"selected":""}>${E(d)}</option>`).join("")}</select><select data-timeline="range" aria-label="显示时间范围">${[[0,"全程"],[30,"30分钟"],[60,"60分钟"],[120,"120分钟"]].map(([n,s])=>`<option value="${n}" ${n===view.range?"selected":""}>${s}</option>`).join("")}</select></div></div><div class="timeline-scroll"><div class="resource-timeline"><div class="cooking-axis"><div>资源 / 分钟</div><div class="time-ticks">${ticks.join("")}</div></div>${rows.length?rows.join(""):'<p class="empty">当前筛选下没有步骤</p>'}<div class="cooking-row finish-row"><div class="resource-label">出锅时刻</div><div class="cooking-track" style="height:44px">${Object.entries(chosen.dishEnd||{}).filter(([,n])=>n>=start&&n<=end).map(([d,n])=>`<span class="finish-tick" style="left:${Math.min(99.7,(n-start)/width*100)}%;background:${dishColor(d)}" title="${E(d)} ${n}分钟完成"></span>`).join("")}</div></div></div></div><div class="legend">${Object.keys(chosen.dishEnd||{}).map(d=>`<span><i style="background:${dishColor(d)}"></i>${E(d)}</span>`).join("")}<span>▧ 预热</span><span>低亮度 已完成</span><span>虚线 关联人工</span></div>`;
    el.querySelectorAll("[data-task]").forEach(button=>{
      button.addEventListener("dragstart",event=>{view.drag=tasks.find(t=>t.id===button.dataset.task);event.dataTransfer.setData("text/plain",view.drag.id);event.dataTransfer.effectAllowed="move";});
      button.addEventListener("dragend",()=>{view.drag=null;});
    });
    el.querySelectorAll(".cooking-track[data-lane]").forEach(track=>{
      track.addEventListener("dragover",event=>{if(view.drag){event.preventDefault();event.dataTransfer.dropEffect="move";}});
      track.addEventListener("drop",event=>{event.preventDefault();if(!view.drag)return;const task=view.drag;view.drag=null;const rect=track.getBoundingClientRect();const at=Math.round(start+Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width))*width);action(previewChange("manual",{taskId:task.id,start:at,resource:(["人工操作","等待与静置"].includes(track.dataset.lane)||track.dataset.lane.startsWith("操作者"))?"人工":track.dataset.lane}));});
    });
  }
  function renderPlanTable(){const p=payload();if(!p)return;const revisions=view.current.revisions;
    if(view.tab==="steps"){$("#planTable").innerHTML=`<h2>烹饪步骤清单</h2><div class="table-scroll"><table class="ws-table"><thead><tr><th>菜品 / 步骤</th><th>设备</th><th>开始</th><th>结束</th><th>时长</th><th>操作</th></tr></thead><tbody>${taskList(p.gantt).sort((a,b)=>a.start-b.start).map(t=>`<tr><td>${E(t.dish)}<small>${E(t.action)}</small></td><td>${E(t.resource)}</td><td>${t.start}′</td><td>${t.end}′</td><td>${t.duration}′</td><td>${command("show-task","详情","quiet",`data-task-id="${E(t.id)}"`)}</td></tr>`).join("")}</tbody></table></div>`;return;}
    $("#planTable").innerHTML=`<div class="ws-section-head"><h2>${view.tab==="compare"?"真实方案比较":"完整版本记录"}</h2>${command("compare","生成同出锅优先对照")}</div><p class="section-note">比较基于同一菜单与配置；人工连续时长按相接的占用区间合并计算。</p><div class="table-scroll"><table class="ws-table"><thead><tr><th>版本</th><th>总耗时</th><th>同出锅差</th><th>最长连续人工</th><th>来源</th><th>生成时间</th><th>查看</th></tr></thead><tbody>${revisions.map(r=>`<tr><td>V${r.number} · ${E(r.title)}${r.active?' <span class="badge">当前</span>':""}</td><td>${r.metrics.makespan}′</td><td>${r.metrics.spread}′</td><td>${r.longestHuman}′</td><td>${E(labels[r.source]||r.source)}</td><td>${E(when(r.createdAt))}</td><td>${command("view-revision","打开","quiet",`data-id="${r.id}"`)}</td></tr>`).join("")}</tbody></table></div>`;
  }
  async function selectRevision(id){if(id===view.current.activeRevision)view.chosen=null;else view.chosen=await request(`/api/schedules/${state.scheduleId}/revisions/${id}`);view.task=null;renderMetrics();renderBoard();}
  function modal(title,body,actions){$("#workspaceModalBody").innerHTML=`<h2 id="workspaceModalTitle">${E(title)}</h2>${body}`;$("#workspaceError").textContent="";$("#workspaceModalActions").innerHTML=actions||command("close-modal","关闭");openDialog("#workspaceModal");}
  function closeModal(){closeDialog("#workspaceModal");view.candidate=null;}
  function openPlanner(reset=true){if(state.playing)stopPlay();if(reset&&view.defaults)setDevices(view.defaults.values);openDialog("#plannerModal");}
  function closePlanner(){closeDialog("#plannerModal");if(view.current&&!state.scheduleId)action(loadSchedule(view.current.id));}
  async function saveClock(){
    if(!view.current||view.current.readOnly||!state.scheduleId)return;
    if(view.clockFlight){await view.clockFlight;return saveClock();}
    const ready=$("#advanceReady")?.checked||false;
    if(state.elapsed===view.current.elapsed&&ready===view.current.advanceReady)return;
    view.clockFlight=request(`/api/schedules/${state.scheduleId}/execution`,"PUT",{baseRevision:view.current.activeRevision,progressVersion:view.current.progressVersion,elapsed:state.elapsed,advanceReady:ready}).then(r=>Object.assign(view.current,r));
    try{await view.clockFlight;}finally{view.clockFlight=null;}
  }
  async function previewChange(kind,data={}){
    if(!view.current||view.current.readOnly)throw new Error("当前计划不可调整");stopPlay();await saveClock();
    const c=await request(`/api/schedules/${state.scheduleId}/preview`,"POST",{kind,data,baseRevision:view.current.activeRevision,progressVersion:view.current.progressVersion});
    if(!view.current.revisions.some(r=>r.id===c.id))view.current.revisions.unshift(c);renderBoard();
    const m=c.payload.metrics,old=view.current.metrics,d=c.diff;view.candidate=c;
    modal("应用前核对调整",`<p class="section-note">${E(c.title)} · 已通过求解与独立约束校验</p><div class="preview-metrics"><div><span>总耗时</span><b>${old.makespan} → ${m.makespan}′</b></div><div><span>同出锅差</span><b>${old.spread} → ${m.spread}′</b></div><div><span>移动 / 新增步骤</span><b>${d.moved.length} / ${d.added.length}</b></div></div><p class="hint">${d.moved.length===0&&d.added.length===0&&old.makespan===m.makespan?"本次结果与原方案时间安排相同。":"当前方案仍然有效，确认后才切换。已完成与进行中步骤保持固定。"}</p>`,command("close-modal","保留当前方案")+command("apply-candidate","应用新方案","primary"));
    view.candidate=c;
  }
  async function applyCandidate(id){await request(`/api/schedules/${state.scheduleId}/apply`,"POST",{revisionId:id});await loadSchedule(state.scheduleId);closeModal();toast("新方案已应用，原版本已保留");}
  async function previewEvent(event){event.preventDefault();const error=$("#eventError");error.classList.add("hidden");const type=state.eventType;
    const data={now:Number($("#eventNow").value),minutes:Number($("#eventMinutes").value),device:$("#eventDevice").value,name:$("#eventName").value.trim(),advance_prepared:$("#eventAdvanceReady").checked};
    $("#eventSubmit").disabled=true;try{closeEventModal();await previewChange(type,data);}catch(e){toast(e.message);}finally{$("#eventSubmit").disabled=false;}}
  function editTask(){const t=view.task;if(!t||readonly())return;const resources=t.device_type==="灶具"?Array.from({length:view.current.metrics.device_cfg.burners||2},(_,i)=>`灶眼-${i+1}`):[t.resource];
    modal("调整步骤",`<p class="section-note">${E(t.dish)} · ${E(t.action)} · 时长固定为 ${t.duration}分钟</p><form id="manualForm" class="ws-form"><label>开始于第几分钟<input id="manualStart" type="number" required min="${Math.ceil(state.elapsed)}" max="10080" step="1" value="${t.start}"></label><label>目标设备<select id="manualResource">${resources.map(r=>`<option ${r===t.resource?"selected":""}>${E(r)}</option>`).join("")}</select></label></form>`,command("close-modal","取消")+command("manual-preview","校验并预览","primary"));
  }
  async function renderHistory(){const host=$("#secondaryContent"),oldQ=$("#historyQuery")?.value||"",oldOwner=$("#historyOwner")?.value||"",since=$("#historySince")?.value||"",until=$("#historyUntil")?.value||"";
    const params=new URLSearchParams({q:oldQ,owner:oldOwner,page:view.historyPage,...(since?{since}:{}),...(until?{until}:{})});const data=await request("/api/schedules?"+params);if(view.page!=="history")return;
    host.innerHTML=pageHead("计划历史","重新登录或更换浏览器，仍可找回账号下的烹饪计划。")+`<section class="card"><form id="historyFilter" class="filter-row"><input id="historyQuery" placeholder="搜索菜品" aria-label="搜索菜品" value="${E(oldQ)}">${view.account.role==="admin"?`<input id="historyOwner" aria-label="按账号筛选" placeholder="账号（留空查看团队）" value="${E(oldOwner)}">`:""}<label>起始日期<input id="historySince" type="date" value="${E(since)}"></label><label>截止日期<input id="historyUntil" type="date" value="${E(until)}"></label><button class="ws-button" type="submit">查询</button></form><div class="table-scroll"><table class="ws-table"><thead><tr><th>计划</th><th>归属</th><th>总耗时</th><th>同出锅差</th><th>创建时间</th><th>打开</th></tr></thead><tbody>${data.items.map(r=>`<tr><td><b>#${r.id}</b><small>${r.names.map(E).join(" · ")}</small></td><td>${E(r.owner)}</td><td>${r.metrics.makespan}′</td><td>${r.metrics.spread}′</td><td>${E(when(r.createdAt))}</td><td>${command("open-history",r.readOnly?"只读查看":"继续计划","quiet",`data-id="${r.id}"`)}</td></tr>`).join("")||'<tr><td colspan="6" class="empty">没有匹配的计划</td></tr>'}</tbody></table></div><div class="pagination"><span>共 ${data.total} 条 · 第 ${data.page} 页</span>${command("history-prev","上一页","quiet",data.page<=1?"disabled":"")}${command("history-next","下一页","quiet",data.page*20>=data.total?"disabled":"")}</div></section>`;
    $("#historyFilter").onsubmit=e=>{e.preventDefault();view.historyPage=1;action(renderHistory());};
  }
  function pageHead(title,description){return `<div class="page-heading"><p class="workspace-kicker">智能烹饪工作区</p><h2>${title}</h2><p>${description}</p></div>`;}
  async function renderAccounts(){view.users=await request("/api/admin/users");if(view.page!=="accounts")return;$("#secondaryContent").innerHTML=pageHead("账号管理","管理员维护账号与权限；普通成员的计划相互独立。")+`<section class="card"><div class="ws-section-head"><h2>团队账号</h2>${command("create-user","＋ 新增账号","primary")}</div><div class="table-scroll"><table class="ws-table"><thead><tr><th>姓名</th><th>账号</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>${view.users.map(u=>`<tr><td>${E(u.name)}${u.id===view.account.id?' <span class="badge">本人</span>':""}</td><td>${E(u.username)}</td><td>${u.role==="admin"?"管理员":"普通成员"}</td><td>${u.disabled?"已停用":"启用"}</td><td>${u.id===view.account.id?"从右上角修改本人密码":command("edit-user","编辑与重置","quiet",`data-id="${u.id}"`)+command("toggle-user",u.disabled?"启用":"停用","quiet",`data-id="${u.id}"`)}</td></tr>`).join("")}</tbody></table></div></section>`;}
  function userModal(id){const u=view.users?.find(u=>u.id===id);view.editUser=u;
    modal(u?"编辑账号":"创建账号",`<form id="userForm" class="ws-form">${u?"":'<label>用户名<input name="username" required minlength="3" maxlength="100" pattern="[A-Za-z0-9._-]+" autocomplete="off"></label>'}<label>显示姓名<input name="name" required maxlength="100" value="${E(u?.name||"")}"></label><label>角色<select name="role"><option value="member" ${u?.role!=="admin"?"selected":""}>普通成员</option><option value="admin" ${u?.role==="admin"?"selected":""}>管理员</option></select></label><label>${u?"重置密码（留空保留）":"初始密码，至少12位"}<input name="password" type="password" ${u?"":"required"} minlength="12" maxlength="256" autocomplete="new-password"></label></form><p class="hint">角色、密码或启停状态变更后，该账号的旧登录会话失效。</p>`,command("close-modal","取消")+command("save-user","保存账号","primary"));
  }
  async function renderSettings(){view.settings=await request("/api/admin/config");if(view.page!=="settings")return;const v=view.settings.values;
    const fields=[["burners","灶眼数量",1,4],["steamer_layers","蒸箱并行容量",1,8],["oven_layers","烤箱并行容量",1,8],["fridge","冰箱容量",1,20],["oven_preheat_min","烤箱预热 / 分钟",1,60],["solver_time_limit_s","求解时限 / 秒",.1,5],["phase2_slack_min","同出锅宽限 / 分钟",0,5],["operator_count","下厨人数",1,4]];
    $("#secondaryContent").innerHTML=pageHead("厨房与排程规则","配置发布后作用于新建网页计划；已有版本保留其设备与规则快照。")+`<section class="card"><div class="ws-section-head"><h2>网页默认配置</h2><span class="badge">版本 ${view.settings.version}</span></div><form id="settingsForm" class="ws-form settings-grid">${fields.map(([key,title,min,max])=>`<label>${title}<input name="${key}" type="number" required min="${min}" max="${max}" step="${key==="solver_time_limit_s"?.1:1}" value="${v[key]}"></label>`).join("")}<label class="ws-checkbox"><input type="checkbox" name="human_detail" ${v.human_detail?"checked":""}>计入取放和中途照看</label><label class="ws-checkbox"><input type="checkbox" name="shared_steam" ${v.shared_steam?"checked":""}>同温允许共享腔体</label><label class="full-row">变更说明<input name="note" required maxlength="300" placeholder="说明本次调整的原因"></label><button class="ws-button primary" type="submit">发布配置</button></form><p class="hint">${E(view.settings.officialPolicy)}。长时提前准备计时规则按原题答疑保留。</p></section><section class="card"><h2>配置版本</h2><div class="table-scroll"><table class="ws-table"><thead><tr><th>版本</th><th>说明</th><th>发布者</th><th>时间</th><th>恢复</th></tr></thead><tbody>${view.settings.history.map(r=>`<tr><td>V${r.id}</td><td>${E(r.note)}</td><td>${E(r.actor)}</td><td>${E(when(r.createdAt))}</td><td>${r.id===view.settings.version?"当前":command("restore-config","填入旧配置","quiet",`data-id="${r.id}"`)}</td></tr>`).join("")}</tbody></table></div></section>`;
    $("#settingsForm").onsubmit=e=>{e.preventDefault();action(publishSettings());};
  }
  async function publishSettings(){const form=$("#settingsForm");if(!form.reportValidity())return;const f=new FormData(form),values={};for(const key of Object.keys(view.settings.values))values[key]=["shared_steam","human_detail"].includes(key)?f.has(key):Number(f.get(key));
    await request("/api/admin/config","POST",{baseVersion:view.settings.version,values,note:String(f.get("note"))});view.defaults=await request("/api/workspace/defaults");await renderSettings();toast("配置已发布；已有计划保持原快照");}
  async function renderStatus(){const r=await request("/api/admin/status"),llm=r.llm;if(view.page!=="status")return;$("#secondaryContent").innerHTML=pageHead("模型与运行状态","显示当前实际选择与调用统计，配置存在不等于模型正在完成调用。")+`<div class="status-grid"><section class="card"><h2>DeepSeek / 云端模型</h2><b class="status-value">${llm.backend==="cloud"?E(llm.model):"当前未选用"}</b><p>实际后端：${E(llm.backend)}</p><p class="hint">云端调用凭据保留在服务器配置中</p></section><section class="card"><h2>本地 Qwen</h2><b class="status-value">${llm.localAvailable?"Ollama 模型可用":"当前探测不可用"}</b><p>qwen2.5:3b-instruct</p><p class="hint">本地后端独立保留，是否使用以实际选择为准</p></section><section class="card"><h2>规则与约束求解</h2><b class="status-value">规则解析 · CP-SAT</b><p>${E(r.rules.timing)}</p></section><section class="card"><h2>数据库 / 检索库</h2><b class="status-value">${E(r.database.status)} / ${E(r.rag.status)}</b><p>${Object.entries(r.rag.collections||{}).map(([k,v])=>E(k)+"："+E(v)).join("<br>")}</p></section></div><section class="card"><h2>模型调用与后台增温</h2><div class="preview-metrics"><div><span>成功调用</span><b>${llm.usage.calls}</b></div><div><span>失败次数</span><b>${llm.usage.failures}</b></div><div><span>增温完成</span><b>${llm.warmup.done} / ${llm.warmup.total}</b></div></div><p class="hint">${E(llm.policy)}</p>${command("refresh-status","重新检测")}</section>`;}
  async function renderAudit(){const q=$("#auditQuery")?.value||"",type=$("#auditAction")?.value||"";const r=await request("/api/admin/audit?"+new URLSearchParams({q,action:type,page:view.auditPage}));if(view.page!=="audit")return;$("#secondaryContent").innerHTML=pageHead("操作记录","记录账户、配置、规划与执行操作；不记录密码、密钥或会话令牌。")+`<section class="card"><form id="auditFilter" class="filter-row"><input id="auditQuery" aria-label="按操作者筛选" placeholder="操作者" value="${E(q)}"><input id="auditAction" aria-label="按操作类型筛选" placeholder="例如 plan / user / auth" value="${E(type)}"><button type="submit" class="ws-button">查询</button></form><div class="table-scroll"><table class="ws-table"><thead><tr><th>时间</th><th>操作者</th><th>操作</th><th>对象</th><th>说明</th></tr></thead><tbody>${r.items.map(i=>`<tr><td>${E(when(i.createdAt))}</td><td>${E(i.actor)}</td><td>${E(i.action)}</td><td>${E(i.target)}</td><td>${E(JSON.stringify(i.detail))}</td></tr>`).join("")||'<tr><td colspan="5" class="empty">暂无记录</td></tr>'}</tbody></table></div><div class="pagination">${command("audit-prev","上一页","quiet",r.page<=1?"disabled":"")}<span>第 ${r.page} 页</span>${command("audit-next","下一页","quiet",r.hasMore?"":"disabled")}</div></section>`;$("#auditFilter").onsubmit=e=>{e.preventDefault();view.auditPage=1;action(renderAudit());};}
  async function handleChange(event){if(event.target.dataset.timeline){view[event.target.dataset.timeline]=event.target.dataset.timeline==="range"?Number(event.target.value):event.target.value;view.cursor=0;renderBoard();drawTimeline($("#execGantt"),state.gantt,state.elapsed);}}
  async function handleClick(event){
    const page=event.target.closest("[data-page]");if(page){action(showPage(page.dataset.page));return;}
    const tab=event.target.closest("[data-plan-tab]");if(tab){view.tab=tab.dataset.planTab;document.querySelectorAll("[data-plan-tab]").forEach(t=>t.classList.toggle("active",t===tab));renderBoard();return;}
    const revision=event.target.closest("[data-revision]");if(revision){action(selectRevision(Number(revision.dataset.revision)));return;}
    const bar=event.target.closest("[data-task]");if(bar){if(bar.dataset.exec==="true")view.chosen=null;const g=bar.dataset.exec==="true"?state.gantt:payload().gantt;view.task=taskList(g).find(t=>t.id===bar.dataset.task);renderInspector();
      if(bar.dataset.exec==="true"&&!bar.classList.contains("human-projection")&&!view.current.readOnly){action((async()=>{const resume=state.playing;stopPlay();await saveClock();await toggleDone(bar.dataset.task);const fresh=await request(`/api/schedules/${state.scheduleId}`);view.current.progressVersion=fresh.progressVersion;renderBoard();if(resume&&fresh.progress.percent<100)startPlay();})());}else if(innerWidth<1100){modal("步骤详情",$("#taskInspector").innerHTML,command("close-modal","关闭"));}else renderBoard();return;}
    const button=event.target.closest("[data-command]");if(!button||button.disabled)return;
    const name=button.dataset.command;
    const work=async()=>{
      if(name==="new-plan")openPlanner();if(name==="close-planner")closePlanner();if(name==="close-modal")closeModal();
      if(name==="export"){const revisionId=view.chosen?.id||view.current?.activeRevision;if(!state.scheduleId||!revisionId)throw new Error("请先打开一份已保存的计划");const link=document.createElement("a");link.href=`/api/schedules/${state.scheduleId}/print?revisionId=${encodeURIComponent(revisionId)}`;link.target="_blank";link.rel="noopener";document.body.appendChild(link);link.click();link.remove();}
      if(name==="compare")await previewChange("compare");
      if(name==="period-prev"||name==="period-next"){view.cursor=Math.max(0,view.cursor+(name==="period-prev"?-1:1)*(view.range||state.gantt.makespan));renderBoard();drawTimeline($("#execGantt"),state.gantt,state.elapsed);}
      if(name==="clear-task"){view.task=null;renderBoard();}
      if(name==="parse-task"&&view.task){if(!$("#workspaceModal").classList.contains("hidden"))closeModal();await openDishModal(view.task.dish);}
      if(name==="edit-task")editTask();
      if(name==="manual-preview"){if(!$("#manualForm").reportValidity())return;const data={taskId:view.task.id,start:Number($("#manualStart").value),resource:$("#manualResource").value};closeModal();await previewChange("manual",data);}
      if(name==="apply-candidate"&&view.candidate)await applyCandidate(view.candidate.id);
      if(name==="apply-chosen"&&view.chosen)await applyCandidate(view.chosen.id);
      if(name==="show-task"){view.task=taskList(payload().gantt).find(t=>t.id===button.dataset.taskId);modal("步骤详情",(renderInspector(),$("#taskInspector").innerHTML),command("close-modal","关闭"));}
      if(name==="view-revision"){view.tab="board";await selectRevision(Number(button.dataset.id));}
      if(name==="open-history")await loadSchedule(Number(button.dataset.id));
      if(name.startsWith("history-")){view.historyPage+=name.endsWith("prev")?-1:1;await renderHistory();}
      if(name==="create-user")userModal();if(name==="edit-user")userModal(button.dataset.id);
      if(name==="save-user"){const form=$("#userForm");if(!form.reportValidity())return;const values=Object.fromEntries(new FormData(form));if(!values.password)delete values.password;await request(view.editUser?`/api/admin/users/${view.editUser.id}`:"/api/admin/users",view.editUser?"PATCH":"POST",values);closeModal();await renderAccounts();toast("账号已保存");}
      if(name==="toggle-user"){view.toggleUser=view.users.find(u=>u.id===button.dataset.id);modal(view.toggleUser.disabled?"启用账号":"停用账号",`<p>确认${view.toggleUser.disabled?"启用":"停用"}「${E(view.toggleUser.name)}」？停用将立即撤销其登录。</p>`,command("close-modal","取消")+command("confirm-toggle","确认","primary"));}
      if(name==="confirm-toggle"){await request(`/api/admin/users/${view.toggleUser.id}`,"PATCH",{disabled:!view.toggleUser.disabled});closeModal();await renderAccounts();}
      if(name==="restore-config"){const r=view.settings.history.find(r=>r.id===Number(button.dataset.id));for(const[k,v]of Object.entries(r.values)){const input=$("#settingsForm").elements[k];if(input.type==="checkbox")input.checked=v;else input.value=v;}$("#settingsForm").elements.note.value=`恢复配置 V${r.id}`;$("#settingsForm").scrollIntoView({block:"center"});toast("已填入旧配置，核对后发布为新版本");}
      if(name==="refresh-status")await renderStatus();if(name.startsWith("audit-")){view.auditPage+=name.endsWith("prev")?-1:1;await renderAudit();}
      if(name==="password")modal("修改本人密码",'<form id="passwordForm" class="ws-form"><label>当前密码<input name="current" type="password" required autocomplete="current-password"></label><label>新密码，至少12位<input name="password" type="password" required minlength="12" maxlength="256" autocomplete="new-password"></label></form>',command("close-modal","取消")+command("save-password","更新并重新登录","primary"));
      if(name==="save-password"){if(!$("#passwordForm").reportValidity())return;await request("/api/auth/password","POST",Object.fromEntries(new FormData($("#passwordForm"))));location.replace("/login");}
    };
    button.disabled=true;try{await work();}catch(error){if(!$("#workspaceModal").classList.contains("hidden"))$("#workspaceError").textContent=error.message;else reportError(error);}finally{if(button.isConnected)button.disabled=false;}
  }
  // Save execution state periodically; a reload always resumes paused.
  setInterval(()=>{if(state.playing)action(saveClock());},2000);
  document.addEventListener("visibilitychange",()=>{if(document.hidden&&view.current){stopPlay();action(saveClock());}});
  return {boot,drawTimeline,loadSchedule,previewEvent,closeModal,closePlanner,saveClock,renderBoard};
})();
window.Workspace=Workspace;
init().then(Workspace.boot).catch(reportError);
