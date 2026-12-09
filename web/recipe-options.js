/* Per-recipe portion review. Changes never infer cooking time from weight. */
"use strict";
window.RecipeOptions=(()=>{
  const steps=new Map(),pending=new Set(),E=escapeHTML;
  const empty=()=>({quantity_scale:1,thickness:"unchanged",capacity_units:1,step_durations:{},confirmed:false});
  const current=name=>state.recipeOptions[name]||(state.recipeOptions[name]=empty());
  const changed=p=>p.quantity_scale!==1||p.thickness!=="unchanged"||p.capacity_units!==1||Object.keys(p.step_durations||{}).length;
  function selected(){return Object.fromEntries(state.selected.map(n=>[n,JSON.parse(JSON.stringify(Object.fromEntries(Object.entries(current(n)).filter(([k])=>k!=="error"))))]));}
  function render(){
    const box=document.querySelector('#recipeOptions');if(!box)return;
    const opened=new Set([...box.querySelectorAll('details[open]')].map(e=>e.dataset.profilePanel));
    box.innerHTML=state.selected.map(name=>{
      const p=current(name),known=steps.get(name),altered=changed(p);
      return `<details class="recipe-profile" data-profile-panel="${E(name)}" ${opened.has(name)?"open":""}><summary><b>${E(name)}</b><span>${p.quantity_scale}倍份量${altered&&!p.confirmed?'，待核对':''}</span></summary><div class="profile-grid"><label>份量倍数<select data-profile-name="${E(name)}" data-profile-field="quantity_scale">${[.5,1,1.5,2,3].map(v=>`<option value="${v}" ${v===p.quantity_scale?'selected':''}>${v}倍菜谱份量</option>`).join('')}</select></label><label>食材厚度<select data-profile-name="${E(name)}" data-profile-field="thickness">${[['unchanged','按原菜谱'],['thicker','比原菜谱更厚'],['thinner','比原菜谱更薄']].map(([v,t])=>`<option value="${v}" ${v===p.thickness?'selected':''}>${t}</option>`).join('')}</select></label><label>蒸烤占用层位<select data-profile-name="${E(name)}" data-profile-field="capacity_units">${[1,2,3,4,5,6,7,8].map(v=>`<option ${v===p.capacity_units?'selected':''}>${v}</option>`).join('')}</select></label></div><p class="hint">份量仅缩放可识别的食材用量；“适量”等保持原文。加热时长不按倍数外推，层位须与实际摆放一致。</p><button type="button" class="ws-button" data-profile-review="${E(name)}" ${pending.has(name)?'disabled':''}>${pending.has(name)?'读取中…':'核对加热时长'}</button>${known?`<div class="profile-steps">${known.length?known.map(s=>`<label>第${s.index+1}步 ${E(s.action)}（原解析 ${s.duration_min}分钟）<input type="number" min="1" max="720" step="1" data-profile-name="${E(name)}" data-profile-step="${s.index}" value="${p.step_durations[String(s.index)]??s.duration_min}"></label>`).join(''):'<p class="hint">该菜没有已识别的加热步骤，请核对原文中的正式制作过程。</p>'}</div><label class="profile-confirm"><input type="checkbox" data-profile-name="${E(name)}" data-profile-field="confirmed" ${p.confirmed?'checked':''}>我已按实际份量、厚度、设备核对当前时长与层位</label>`:''}${p.error?`<p class="form-error" role="alert">${E(p.error)}</p>`:''}</details>`;
    }).join('');
  }
  function updated(){invalidatePlan();if(window.CookingAdvisor)CookingAdvisor.selectionChanged(true);}
  document.addEventListener('change',event=>{
    const el=event.target,name=el.dataset.profileName;if(!name)return;
    const p=current(name);delete p.error;
    if(el.dataset.profileStep!==undefined){p.step_durations[el.dataset.profileStep]=Number(el.value);p.confirmed=false;}
    else if(el.dataset.profileField==='confirmed'){
      p.confirmed=el.checked;
      if(el.checked)document.querySelectorAll('[data-profile-step]').forEach(input=>{if(input.dataset.profileName===name)p.step_durations[input.dataset.profileStep]=Number(input.value);});
    }else{p[el.dataset.profileField]=['quantity_scale','capacity_units'].includes(el.dataset.profileField)?Number(el.value):el.value;p.confirmed=false;}
    const panel=el.closest('details');if(panel){const cb=panel.querySelector('[data-profile-field="confirmed"]');if(cb)cb.checked=p.confirmed;const summary=panel.querySelector('summary span');if(summary)summary.textContent=`${p.quantity_scale}倍份量${changed(p)&&!p.confirmed?'，待核对':''}`;}
    updated();
  });
  document.addEventListener('click',event=>{const button=event.target.closest('[data-profile-review]');if(!button)return;const name=button.dataset.profileReview;pending.add(name);render();
    fetch('/api/recipes/'+encodeURIComponent(name)+'/structured').then(readResponse).then(data=>{
      if(!Array.isArray(data.steps))throw new Error('菜谱步骤暂时无法读取');
      const hot=data.steps.filter(s=>['灶具','蒸箱','烤箱'].includes(s.device_type)&&['蒸制','烤制','炒制','煎炸','炖煮','焯水'].includes(s.action));
      steps.set(name,hot);
    }).catch(e=>{current(name).error=e.message;}).finally(()=>{pending.delete(name);render();});
  });
  function restore(values={}){state.recipeOptions=JSON.parse(JSON.stringify(values));render();}
  return {selected,render,restore};
})();
