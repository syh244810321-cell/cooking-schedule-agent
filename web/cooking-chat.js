/* Cooking conversation shared by the board and setup drawer; kept in memory only. */
"use strict";
window.AdvisorChat=(()=>{
  let context={names:[],preference:"原味",operatorCount:1,recipeOptions:{}},key="",turns=[],draft="",busy=false,controller=null,ticket=0,notice="";
  const surfaces=()=>[...document.querySelectorAll('.advisor-chat')];
  function node(tag,cls,text){const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;}
  function setContext(next){
    const nextKey=JSON.stringify(next);
    if(nextKey===key)return;
    const had=turns.length>0;controller?.abort();++ticket;busy=false;turns=[];
    context=JSON.parse(nextKey);key=nextKey;notice=had?"菜单或偏好变了，已开始新对话。你正在输入的问题还在。":"";
    renderAll();
  }
  function build(){
    const box=node('section','advisor-chat');
    box.innerHTML=`<div class="chat-heading"><div><h3>直接问我怎么做</h3><p>缺什么材料、做到哪一步、想换个口味，都可以接着聊。</p></div><button type="button" class="ws-button" data-chat-clear>新对话</button></div><p class="chat-context"></p><div class="chat-prompts"><button type="button" data-chat-prompt>没有香菜，可以换什么？</button><button type="button" data-chat-prompt>这桌菜想做清淡些，怎么调味？</button><button type="button" data-chat-prompt>我已经腌好鱼了，接下来先做什么？</button></div><div class="chat-messages" role="log" aria-label="与烹饪顾问的对话" aria-live="polite" aria-relevant="additions text"></div><form class="chat-composer"><label>你的做饭问题<textarea rows="3" maxlength="1200" placeholder="比如：黄油什么时候抹？没有蒸箱还能做吗？"></textarea></label><div class="chat-compose-actions"><small>Enter 发送 · Shift+Enter 换行</small><span><button type="button" class="ws-button" data-chat-stop hidden>停止</button><button type="submit" class="ws-button primary" data-chat-send>发送</button></span></div></form><p class="chat-status" role="status"></p>`;
    const input=box.querySelector('textarea');input.setAttribute('aria-label','向烹饪顾问提问');
    input.addEventListener('input',()=>{draft=input.value;surfaces().forEach(other=>{if(other!==box)other.querySelector('textarea').value=draft;});updateControls();});
    input.addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing&&event.keyCode!==229){event.preventDefault();if(!busy)send();}});
    box.querySelector('form').addEventListener('submit',event=>{event.preventDefault();if(!busy)send();});
    box.querySelectorAll('[data-chat-prompt]').forEach(button=>button.addEventListener('click',()=>{draft=button.textContent;surfaces().forEach(s=>s.querySelector('textarea').value=draft);input.focus({preventScroll:true});updateControls();}));
    box.querySelector('[data-chat-clear]').addEventListener('click',()=>{controller?.abort();++ticket;busy=false;turns=[];draft="";notice="已开始新对话。";renderAll();input.focus({preventScroll:true});});
    box.querySelector('[data-chat-stop]').addEventListener('click',()=>{controller?.abort();++ticket;busy=false;const last=turns.at(-1);if(last&&last.status==='pending'){last.status='stopped';last.reply='已停止回答，可以重试。';}renderAll();});
    return box;
  }
  function updateControls(){surfaces().forEach(box=>{box.querySelector('[data-chat-send]').disabled=busy||!draft.trim();box.querySelector('[data-chat-send]').textContent=busy?'回答中…':'发送';box.querySelector('[data-chat-stop]').hidden=!busy;box.querySelector('.chat-messages').setAttribute('aria-busy',String(busy));});}
  function renderSurface(box){
    box.querySelector('.chat-context').textContent=context.names.length?'正在聊：'+context.names.join('、'):'还没选菜也可以问。选菜后，我会结合菜谱回答。';
    const messages=box.querySelector('.chat-messages');messages.replaceChildren();
    for(const turn of turns){
      const q=node('article','chat-bubble chat-user');q.append(node('b','chat-role','你'),node('p','',turn.question));messages.append(q);
      const a=node('article','chat-bubble chat-assistant');a.append(node('b','chat-role','烹饪顾问'),node('p','chat-reply',turn.status==='pending'?'正在想怎么说更清楚…':turn.reply));
      if(turn.refs?.length){const details=node('details','chat-refs');details.append(node('summary','','对应菜谱步骤'));for(const ref of turn.refs)details.append(node('p','',ref.dish+' · 第'+ref.step+'步：'+ref.quote));a.append(details);}
      if(['failed','unavailable','busy','stopped'].includes(turn.status)){const retry=node('button','ws-button','重试');retry.type='button';retry.dataset.chatRetry='';retry.disabled=busy;retry.addEventListener('click',()=>send(turn));a.append(retry);}
      messages.append(a);
    }
    messages.hidden=!turns.length;box.querySelector('.chat-prompts').hidden=!!turns.length;
    const input=box.querySelector('textarea');if(input.value!==draft)input.value=draft;
    box.querySelector('.chat-status').textContent=busy?'正在回答，可以停止。':notice;
    messages.scrollTop=messages.scrollHeight;
  }
  function renderAll(){surfaces().forEach(renderSurface);updateControls();}
  function attach(host,previous){const box=previous||build();host.querySelector('.advice-status').insertAdjacentElement('afterend',box);renderSurface(box);updateControls();}
  function historyBefore(turn){
    let pairs=turns.slice(0,turns.indexOf(turn)).filter(t=>t.status==='ready').slice(-4).map(t=>[{role:'user',content:t.question},{role:'assistant',content:t.reply}]);
    while(pairs.length&&pairs.flat().reduce((sum,t)=>sum+t.content.length,0)>12000)pairs.shift();
    return pairs.flat();
  }
  async function send(retry){
    if(busy)return;let turn=retry;
    if(!turn){const question=draft.trim();if(!question)return;turn={question,reply:'',refs:[],status:'pending'};turns.push(turn);if(turns.length>12)turns.shift();draft='';}
    else {const index=turns.indexOf(turn);if(index<0)return;turns=turns.slice(0,index+1);turn.status='pending';turn.reply='';}
    busy=true;notice='';const own=++ticket;controller=new AbortController();const ownController=controller;
    renderAll();const timeout=setTimeout(()=>ownController.abort(),32000);
    try{
      const result=await fetch('/api/ui/cooking-advice/chat',{method:'POST',signal:ownController.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({...context,message:turn.question,history:historyBefore(turn)})}).then(readResponse);
      if(own!==ticket)return;
      turn.reply=result.reply;turn.refs=result.refs||[];turn.status=result.aiStatus;
    }catch(error){if(own!==ticket)return;turn.status='failed';turn.reply=error.name==='AbortError'?'这次回答等得有点久，问题还在，可以重试。':error.message||'连接没成功，可以重试。';}
    finally{clearTimeout(timeout);if(own===ticket){busy=false;renderAll();}}
  }
  return {attach,setContext};
})();
