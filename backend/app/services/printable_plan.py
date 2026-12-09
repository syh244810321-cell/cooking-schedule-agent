"""Human-readable, self-contained A4 cooking documents from saved plan snapshots."""
from html import escape
from urllib.parse import urlencode


def safe(value):
    return escape(str(value if value is not None else ""), quote=True)


def minute(value):
    try:
        number = float(value)
        return str(int(number)) if number.is_integer() else f"{number:g}"
    except (TypeError, ValueError):
        return "—"


def clock(start, offset):
    try:
        hour, minute_ = map(int, start.split(":"))
        total = hour * 60 + minute_ + int(offset)
        days, rem = divmod(total, 1440)
        h, m = divmod(rem, 60)
        return (f"次日 " if days == 1 else f"第{days+1}天 " if days else "") + f"{h:02d}:{m:02d}"
    except (ValueError, TypeError, AttributeError):
        return ""


def table(headers, rows, cls=""):
    return f'<div class="table-wrap"><table class="{cls}"><thead><tr>' + "".join(f"<th>{safe(h)}</th>" for h in headers) + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows) + "</tbody></table></div>"


def render_print_plan(sid, revision, payload, *, active, done_ids=(), elapsed=0, download=False):
    plan = payload.get("plan") or {}
    gantt = payload.get("gantt") or {}
    metrics = payload.get("metrics") or {}
    cfg = metrics.get("device_cfg") or {}
    overview = plan.get("overview") or {}
    recipes = plan.get("recipeDetail") or []
    tasks = gantt.get("tasks") or (payload.get("result") or {}).get("tasks") or []
    if not tasks:
        tasks = [{"id":b.get("id"),"dish":b.get("dish"),"action":b.get("action"),"start":b.get("start",0),"end":b.get("end",0),"text":b.get("text"),"resource":b.get("resource") or lane,"temperature_c":b.get("temp"),"device_mode":b.get("mode"),"needs_human":b.get("needsHuman"),"duration":b.get("duration")} for lane,bars in (gantt.get("lanes") or {}).items() for b in bars]
    start = payload.get("startClock") or ""
    number = revision.number
    qs = urlencode({"revisionId":revision.id})
    base = f"/api/schedules/{sid}"
    links = '' if download else f'<a href="{base}/print?{qs}&amp;download=true">下载阅读版 HTML</a><a href="{base}/export?{qs}" download="烹饪计划-{sid}-V{number}.json">下载 JSON 数据</a>'
    controls = '<div class="document-toolbar"><div><b>烹饪计划</b><span>适合阅读与 A4 打印</span></div><nav aria-label="文档操作"><button type="button" id="printDocument">打印 / 保存为 PDF</button>' + links + '</nav></div>'
    menu = "、".join(safe(r.get("name")) for r in recipes) or "、".join(safe(r.get("name")) for r in payload.get("request",[]))
    mode = "扩展试验" if cfg.get("planning_mode") == "extension" else "原题流程"
    cards = [("计划总耗时", minute(gantt.get("makespan",overview.get("timeSpent")))+" 分钟"),("同出锅差",minute(gantt.get("spread",metrics.get("spread")))+" 分钟"),("下厨人数",str(gantt.get("operatorCount",cfg.get("operator_count",1)))+" 人"),("预计完成",clock(start,gantt.get("makespan",0)) or overview.get("finishTime","—"))]
    body = f'<header><p class="eyebrow">{safe(mode)} · 计划 {sid} · V{number} {"当前方案" if active else "历史版本"}</p><h1>烹饪计划</h1><p class="menu">{menu}</p><p class="sub">{safe(revision.title)}' + (f' · 计划开始 {safe(start)}' if start else '') + '</p></header>'
    body += '<div class="summary">'+''.join(f'<div><span>{safe(label)}</span><strong>{safe(value)}</strong></div>' for label,value in cards)+'</div>'
    if not active:
        body += '<p class="note">这是历史版本的排程。当前执行进度未附在本页，实际执行请以工作台当前生效方案为准。</p>'
    elif done_ids:
        body += f'<p class="note">已确认完成 {sum(t.get("id") in set(done_ids) for t in tasks)}/{len(tasks)} 步。完成状态来自人工确认；本页是导出时的记录。</p>'
    if gantt.get("humanDetail"):
        body += '<p class="note">本方案计入取放与中途照看。标为估计的操作位置与用时需按现场核对；加热时长与包含取放的任务占用分别列出。</p>'
    profiles=cfg.get("recipe_options") or {}
    changed=[]
    for name,p in profiles.items():
        if p.get("quantity_scale",1)!=1 or p.get("thickness","unchanged")!="unchanged" or p.get("capacity_units",1)!=1 or p.get("step_durations"):
            thickness={"thicker":"较厚","thinner":"较薄","unchanged":"按原菜谱"}.get(p.get("thickness"),"按原菜谱")
            changed.append(f'{safe(name)}：{safe(p.get("quantity_scale",1))}倍份量，厚度{safe(thickness)}，蒸烤占用{safe(p.get("capacity_units",1))}层。')
    if changed:body+='<section><h2>本次份量调整</h2><ul>'+''.join('<li>'+p+'</li>' for p in changed)+'</ul><p class="muted">以下用量和时长取自此版本已确认的方案。</p></section>'
    prep=gantt.get("advancePreparation") or []
    if prep:
        body+='<section><h2>开始计时前，先完成准备</h2><p>这些长时准备不含在上面的正式计划总耗时中，开始制作前请确认已经完成。</p><ul class="prep-list">'+''.join(f'<li><strong>{safe(p.get("dish"))}</strong>　{safe(p.get("text"))} <span class="muted">约{minute(p.get("duration"))}分钟</span></li>' for p in prep)+'</ul></section>'
    checks=gantt.get("preparationNotes") or []
    if checks:body+='<aside class="note"><strong>准备时请核对</strong><ul>'+''.join(f'<li>{safe(p.get("dish"))}：{safe(p.get("message"))}</li>' for p in checks)+'</ul></aside>'
    ingredient_rows=[]
    for group in plan.get("ingredientsSummary") or []:
        for item in group.get("list") or []:
            ingredient_rows.append([safe(group.get("type")),safe(item.get("name")),safe(item.get("unit") or "适量"),'<span class="paper-check" aria-label="采购确认空格"></span>'])
    if ingredient_rows:
        headings=["分类","食材","合计用量","备齐"]
        if len(ingredient_rows)>12:
            split=(len(ingredient_rows)+1)//2
            ingredients='<div class="ingredient-columns">'+table(headings,ingredient_rows[:split],'ingredients')+table(headings,ingredient_rows[split:],'ingredients')+'</div>'
        else:ingredients=table(headings,ingredient_rows,'ingredients')
        body+='<section><h2>采购清单</h2>'+ingredients+'</section>'
    dish_ingredients=[]
    for r in recipes:
        parts=[f'{safe(i.get("name"))} {safe(i.get("unit") or "适量")}' for i in (r.get("majorIngredients") or [])+(r.get("minorIngredients") or [])]
        if parts:dish_ingredients.append(f'<div class="dish-amounts"><h3>{safe(r.get("name"))}</h3><p>'+"；".join(parts)+'</p></div>')
    if dish_ingredients:body+='<section><h2>分菜用量</h2>'+''.join(dish_ingredients)+'</section>'
    parsed_steps={(r.get("name"),step.get("index")):step for r in payload.get("parsedSnapshot",[]) for step in r.get("steps",[])}
    timeline=[]
    done=set(done_ids) if active else set()
    for task in sorted(tasks,key=lambda t:(t.get("start",0),t.get("end",0),str(t.get("id","")))):
        begin,end=task.get("start",0),task.get("end",0)
        time_text=f'<strong>{minute(begin)}–{minute(end)} 分</strong>'
        if start:time_text+=f'<small>{safe(clock(start,begin))}–{safe(clock(start,end))}</small>'
        dish=safe(task.get("dish"));action=safe(task.get("action"))
        params=[]
        if task.get("device_mode"):params.append(str(task['device_mode']))
        if task.get("temperature_c"):params.append(str(task['temperature_c'])+'℃')
        if task.get("fire_level"):params.append('火力'+str(task['fire_level'])+'档')
        process=task.get("process_duration")
        if process is not None and process!=task.get("duration"):params.append('原处理时长'+minute(process)+'分，任务占用'+minute(task.get('duration'))+'分')
        else:params.append('占用'+minute(task.get('duration',end-begin))+'分')
        resource=safe(task.get("resource") or task.get("device_type") or "—")
        if task.get("operator_id"):resource+=f'<small>操作者{safe(task["operator_id"])}</small>'
        elif task.get("needs_human"):resource+='<small>需人工值守</small>'
        raw_text=task.get("text") or (action+'，请按菜谱设置设备')
        source_step=parsed_steps.get((task.get("dish"),task.get("seq")),{})
        if "屏幕提示" in raw_text:
            params=['按设备屏幕操作；时间栏为预留安排，不是实际加热要求']
        elif source_step.get("source") in ("prior","backfill") and source_step.get("confidence",1)<.7:
            params[-1]+='（预计）'
        description=safe(raw_text)
        phases=[]
        for phase in task.get("human_segments") or []:
            a=begin+phase.get("offset",0);b=a+phase.get("duration",0)
            phases.append(f'{minute(a)}–{minute(b)}分 {safe(phase.get("label"))}'+('（估计）' if phase.get('estimated') else ''))
        phase_text=('<small class="phase">人工：'+'；'.join(phases)+'</small>') if phases else ''
        timeline.append([time_text,f'<strong>{dish} · {action}</strong><p>{description}</p><small>{safe("，".join(params))}</small>'+phase_text,resource,'已确认' if task.get('id') in done else '<span class="paper-check" aria-label="步骤确认空格"></span>'])
    if timeline:body+='<section><h2>按时间执行</h2><p class="muted">时间为计划开始后的相对分钟；同一时间的不同任务可按设备与人员安排并行。</p>'+table(["时间","菜品与具体操作","设备 / 人员","完成"],timeline,'timeline')+'</section>'
    else:body+='<section><h2>菜谱步骤</h2>'+''.join('<h3>'+safe(r.get('name'))+'</h3><ol>'+''.join('<li>'+safe(s.get('describe'))+'</li>' for s in r.get('cookingSteps') or [])+'</ol>' for r in recipes)+'</section>'
    notifications=payload.get("notifications") or []
    if notifications:
        rows=[]
        # The task table carries action starts. Keep warnings and finishing reminders here.
        for n in notifications:
            if n.get('level')!='warn' and n.get('title') not in ('预计菜品完成','计划时间已到'):continue
            offset=n.get('offset_min',n.get('offsetMin',0))
            rows.append([f'第{minute(offset)}分',safe(n.get('title')),safe(n.get('message'))])
        if rows:body+='<section><h2>关键提醒</h2>'+table(["时点","提醒","内容"],rows)+'</section>'
    body+='<footer><p>本页记录已保存的计划，打印后不会随网站重排自动更新。临时加菜、延迟或设备变化后，请重新导出当前方案。</p><p>计划时间用于协调操作，请按菜谱与实际食材、设备核对完成情况。</p></footer>'
    css='''*{box-sizing:border-box}body{margin:0;background:#eef1f4;color:#1b2735;font-family:"Microsoft YaHei","Noto Sans CJK SC",Arial,sans-serif;font-size:14px;line-height:1.65}.document-toolbar{max-width:1100px;margin:20px auto;display:flex;justify-content:space-between;align-items:center;gap:18px;padding:0 20px}.document-toolbar b{display:block;font-size:18px}.document-toolbar span{display:block;color:#58697a;font-size:12px}.document-toolbar nav{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.document-toolbar button,.document-toolbar a{font:inherit;font-size:13px;min-height:42px;padding:9px 13px;border:1px solid #b5bfca;border-radius:6px;background:#fff;color:#163e63;text-decoration:none;cursor:pointer}.document-toolbar button{background:#173e63;color:#fff;border-color:#173e63}main{max-width:1060px;margin:0 auto 30px;background:#fff;padding:42px 48px;box-shadow:0 2px 12px #23344715}.eyebrow{font-size:12px;color:#58697a;margin:0 0 8px}h1{font-size:30px;margin:0 0 10px}h2{font-size:20px;color:#173e63;margin:28px 0 12px;border-bottom:1px solid #b5bfca;padding-bottom:7px}h3{font-size:15px;margin:14px 0 5px}p{margin:5px 0}.menu{font-size:17px}.sub,.muted,small{color:#58697a}.summary{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;border-top:2px solid #173e63;border-bottom:1px solid #ccd3db;padding:15px 0;margin:22px 0}.summary span{display:block;font-size:12px}.summary strong{font-size:21px;display:block;margin-top:4px}.note{background:#f2f5f8;border-left:3px solid #7d91a5;padding:12px 16px;margin:16px 0}.note ul{margin:4px 0}.ingredient-columns{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:13px}th{background:#eef2f6;text-align:left;font-weight:600}th,td{padding:9px 10px;border:1px solid #cad2dc;vertical-align:top;overflow-wrap:anywhere}td small{display:block;margin-top:3px;font-size:11px}.ingredients th:first-child{width:18%}.ingredients th:nth-child(3){width:25%}.ingredients th:last-child{width:14%}.timeline th:first-child{width:17%}.timeline th:nth-child(3){width:16%}.timeline th:last-child{width:9%}.timeline td p{margin:5px 0}.paper-check{display:inline-block;width:14px;height:14px;border:1px solid #7d8995;border-radius:1px;vertical-align:middle}.phase{border-top:1px dotted #cad2dc;padding-top:4px}.dish-amounts p{font-size:13px}ul,ol{padding-left:24px}.prep-list li{margin:8px 0}footer{font-size:11px;color:#58697a;border-top:1px solid #cad2dc;padding-top:12px;margin-top:26px}@media(max-width:600px){.ingredient-columns{grid-template-columns:minmax(0,1fr)}main{padding:24px 16px}.document-toolbar{align-items:start;flex-direction:column;padding:0 16px}.document-toolbar nav{gap:7px}.summary{grid-template-columns:repeat(2,minmax(0,1fr))}table{font-size:12px}th,td{padding:7px 6px}h1{font-size:26px}}@page{size:A4;margin:14mm 12mm 15mm}@media print{body{background:#fff;color:#111;font-size:10pt;line-height:1.45}.document-toolbar{display:none!important}main{max-width:none;margin:0;padding:0;box-shadow:none}h1{font-size:22pt}h2{font-size:14pt;margin:18pt 0 8pt;break-after:avoid}h3{font-size:11pt;break-after:avoid}.menu{font-size:12pt}.summary{grid-template-columns:repeat(4,minmax(0,1fr));margin:14pt 0;padding:10pt 0;break-inside:avoid}.summary strong{font-size:15pt}.summary span,.eyebrow{font-size:9pt}table{font-size:9pt}thead{display:table-header-group}tr{break-inside:avoid}th,td{padding:6pt 7pt;line-height:1.4}td small{font-size:8pt}.ingredient-columns{grid-template-columns:repeat(2,minmax(0,1fr));gap:10pt}.ingredients td,.ingredients th{padding:4pt 6pt}.table-wrap{overflow:visible}.note,.dish-amounts{break-inside:avoid}.note{background:#fff;border:1px solid #a5afb8;padding:8pt}.dish-amounts p{font-size:9pt}small,.muted,.sub,footer{color:#444}footer{font-size:8pt}.paper-check{width:10pt;height:10pt}a{color:inherit;text-decoration:none}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}'''
    css += '@page{@bottom-left{content:"烹饪计划 '+str(sid)+' / V'+str(number)+'";font-family:"Microsoft YaHei",sans-serif;font-size:8pt;color:#58697a}@bottom-right{content:counter(page) " / " counter(pages);font-family:Arial,sans-serif;font-size:8pt;color:#58697a}}'
    # Register before the toolbar is rendered, including on slow connections.
    print_handler = ('<script>document.addEventListener("click", function(event) {'
                     'if (event.target.id === "printDocument") window.print();'
                     '});</script>')
    return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>烹饪计划-'+str(sid)+'-V'+str(number)+'</title><style>'+css+'</style>'+print_handler+'</head><body>'+controls+'<main>'+body+'</main></body></html>'
