// Runs the JS served by the ordinary app, not a copy of its matching logic.
// Real loopback HTTP, controlled DOM/focus; not browser visual acceptance.
'use strict';
const assert=require('node:assert/strict'),vm=require('node:vm');
const [port,targetId,twinId,followId]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port,endpoint='/api/assistant';
(async()=>{
 const html=await (await fetch(origin+'/assistant')).text();
 const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
 new vm.Script(script); // Also catches syntax errors outside the exercised slice.
 const slice=(a,b)=>{const start=script.indexOf(a),end=script.indexOf(b,start);assert(start>=0&&end>start);return script.slice(start,end)};
 const openerStatement="if(plan)row.append(btn('查看提醒计划',e=>openAlertRecord(r,plan,'reminder',epoch,generation,e.currentTarget)));";
 assert(script.includes(openerStatement));
 const product=[
  slice('const isTaskId=', '\n'),
  slice('function btn(', '\n'),
  slice('function tag(', 'let memoryLookupVersion'),
  slice('const idOf=', '\n'),slice('const decision=', '\n'),slice('const stateNames=', '\n'),
  slice('let reminderCards=', 'let alertCards='),
  slice('function sameFollowup(', '\n}\n')+'\n}',
  slice('let reviewGeneration=0;', 'function keepCreatedReviews'),
  slice('let alertCards=', 'function hasAlertSource('),
  slice('function alertFollowup(', 'function drawAlerts('),
  'function makeReminderOpener(row,r,plan,epoch,generation){'+openerStatement+'}',
 ].join('\n');
 const snapshot=await (await fetch(origin+endpoint)).json();
 const notice=snapshot.alerts.find(x=>x.reminder_id===targetId);
 const plan=snapshot.reminders.find(x=>x.id===targetId);
 const twin=snapshot.reminders.find(x=>x.id===twinId);
 const linked=snapshot.alerts.find(x=>x.reminder_id===followId);
 assert(notice&&plan&&twin&&linked&&plan.text===twin.text&&plan.due_at===twin.due_at);
 const doc=new EventTarget(),editor=new EventTarget();
 const panel={open:false},alertPanel={open:true},notes=[],wire=[];let changed=null,intercept=null;
 // Render real served reminder cards. The old string adjacency test failed
 // when the product added an ID for its accessible follow-up link.
 class Element {
  constructor(name){this.tagName=name.toUpperCase();this.dataset={};this.children=[]}
  append(...nodes){for(const node of nodes){node.remove();node.parent=this;this.children.push(node)}}
  replaceChildren(...nodes){for(const child of this.children)child.parent=null;this.children=[];this.append(...nodes)}
  remove(){if(this.parent){this.parent.children.splice(this.parent.children.indexOf(this),1);this.parent=null}}
  insertBefore(node,before){node.remove();const i=before?this.children.indexOf(before):this.children.length;assert(i>=0);node.parent=this;this.children.splice(i,0,node)}
  get isConnected(){return this.root===true||!!this.parent?.isConnected}
  querySelector(q){return this.children.find(child=>q.startsWith('.')&&child.className===q.slice(1))||null}
  setAttribute(key,value){(this.attributes??={})[key]=value}
  click(){return this.onclick({currentTarget:this})}
  get childElementCount(){return this.children.length}
  contains(node){return this.children.some(child=>child===node||child.contains(node))}
  querySelectorAll(q){return this.children.filter(child=>q==='[data-reminder-id="'+child.dataset.reminderId+'"]')}
  focus(){doc.activeElement=this;doc.dispatchEvent(new Event('focusin'))}
  scrollIntoView(){this.scrolled=true}
 }
 doc.createElement=name=>new Element(name);
 const targetList=new Element('ul'),storage=new Element('p'),alertList=new Element('ul');
 targetList.root=alertList.root=true;
 const $=id=>({prompt:editor,reminderPanel:panel,reminders:targetList,reminderCancelStorageStatus:storage,alertPanel,alerts:alertList}[id]);
 const host={state:snapshot,document:doc,$,say:s=>notes.push(s),AbortController,setTimeout,clearTimeout,
  paintReminderOverview(){},paintFollowupPlanStatuses(){},reminderCancelStartProblem:()=>'',
  reminderPointer:null,pendingFollowupPlan:()=>false,linkedPlanCompletionStatus:()=>null,
  reminderGeneration:0,reminderCancelChecks:new Map(),reminderRowClock:s=>s,
  pending:new Set(),base:endpoint,sending:false,threadBusy:false,historyVersion:1,active:'untouched',
  fetch:async(path,opts)=>{
   wire.push([path,opts?.method??'GET']);assert.equal(path,endpoint);assert.equal(opts?.method,undefined);
   const raw=await fetch(origin+path,opts);assert(raw.ok);const data=await raw.json();
   if(changed)changed(data);
   if(intercept)await intercept();
   return {json:async()=>data,ok:true};
  }};
 vm.createContext(host);vm.runInContext(product,host);
 host.drawReminders(snapshot.reminders);
 assert.equal(targetList.childElementCount,snapshot.reminders.length);
 for(const [i,row] of snapshot.reminders.entries()){
  const shown=targetList.children[i];
  assert.equal(shown.tagName,'LI');assert.equal(shown.dataset.reminderId,row.id);
  assert.equal(shown.id,'reminder-record-'+row.id);assert.equal(shown.tabIndex,-1);
 }
 // Exercise the actual served opener, including its event target. The
 // origin is a live node in the fixture list, not a guessed notice ID.
 host.makeReminderOpener(alertList,notice,plan,snapshot.memory_create_epoch,0);
 const [starter]=alertList.children;
 assert(starter?.isConnected&&starter.textContent==='查看提醒计划');
 const card=targetList.children.find(n=>n.dataset.reminderId===targetId);
 assert(card);assert.notEqual(card,targetList.children.find(n=>n.dataset.reminderId===twinId));
 const select=(obj=notice,snap=snapshot)=>host.alertReminderPlan(obj,snap.reminders,snap.followups);
 assert.equal(select().id,targetId);
 assert.equal(select(linked),null);
 for(const field of ['thread_id','task_id','message_id','rule_id','kind'])assert.equal(select({...notice,[field]:null}),null);
 assert.equal(select({...notice,state:'dismissed'}),null);
 assert.equal(select(notice,{...snapshot,reminders:[twin]}),null);
 assert.equal(select(notice,{...snapshot,reminders:[plan,plan]}),null);
 assert.equal(select(notice,{...snapshot,followups:undefined}),null);
 for(const altered of [{state:'scheduled'},{due_at:'another time'},{text:'different'}])
  assert.equal(select(notice,{...snapshot,reminders:[{...plan,...altered}]}),null);
 const reset=()=>{doc.activeElement=starter;panel.open=false;card.scrolled=false;editor.value='未发送内容';notes.length=0};
 reset();await starter.click();
 assert(panel.open&&card.scrolled);assert.equal(doc.activeElement,card);assert.equal(editor.value,'未发送内容');assert.match(notes.at(-1),/仍未读/);
 const back=card.children.find(n=>Object.hasOwn(n.dataset,'alertReturn'));
 assert(back?.isConnected&&back.textContent==='返回原通知');
 const count=wire.length;
 back.click();
 assert.equal(doc.activeElement,starter);assert.equal(back.isConnected,false);assert.equal(wire.length,count);
 assert.equal(editor.value,'未发送内容');
 for(const mutate of [
  d=>{d.memory_create_epoch='f'.repeat(32)},
  d=>{delete d.memory_create_epoch},
  d=>{d.alerts=d.alerts.filter(x=>x.id!==notice.id)},
  d=>{d.alerts.push({...notice})},
  d=>{d.reminders=d.reminders.filter(x=>x.id!==targetId)},
  d=>{d.reminders.push({...plan})},
  d=>{d.alerts.find(x=>x.id===notice.id).reminder_id=twinId},
  d=>{d.followups.push({reminder_id:targetId})},
 ]){
  reset();changed=mutate;await starter.click();
  assert.equal(panel.open,false);assert.equal(doc.activeElement,starter);assert.match(notes.at(-1),/未打开/);
 }
 changed=null;const duplicate=new Element('li');duplicate.dataset.reminderId=targetId;
 targetList.append(duplicate);reset();await starter.click();
 assert.equal(panel.open,false);assert.equal(doc.activeElement,starter);assert.equal(targetList.children.pop(),duplicate);
 let resume,started;const arrived=new Promise(r=>{started=r});
 reset();intercept=()=>new Promise(r=>{resume=r;started()});
 const delayed=starter.click();await arrived;
 doc.activeElement=editor;doc.dispatchEvent(new Event('focusin'));editor.value='继续写';editor.dispatchEvent(new Event('input'));
 resume();await delayed;assert.equal(doc.activeElement,editor);assert.equal(panel.open,false);
 assert.equal(editor.value,'继续写');assert.deepEqual(notes,[]);assert.equal(wire.length,count+10);
 console.log('Exact plan and unread/draft preserved; stale, mixed, duplicate and delayed reads refused.');
})().catch(e=>{console.error(e);process.exitCode=1});
