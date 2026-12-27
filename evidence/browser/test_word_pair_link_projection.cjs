// Actual served linked-task script, simulated stale snapshot, real loopback reads.
'use strict';
const assert=require('node:assert/strict');
const vm=require('node:vm');
const [port,thread,other,task,staleJson]=process.argv.slice(2);
const stale=JSON.parse(staleJson);
assert.deepEqual(stale,[{task_id:task,state:'running',inline:true}]);
const origin='http://127.0.0.1:'+port;
const path=id=>'/api/assistant/threads/'+id+'/task-links';
async function json(url){
 const response=await fetch(origin+url);
 assert.equal(response.status,200);
 return response.json();
}
(async()=>{
 const html=await (await fetch(origin+'/assistant')).text();
 const whole=html.match(/<script>([\s\S]*?)<\/script>/)[1];
 const start=whole.indexOf('function drawLinkedTasks(){'),end=whole.indexOf('function moveChatComposer(',start);
 assert(start>=0&&end>start);
 // The extracted production renderer now preserves an exact focused href.
 // This projection-only fixture has no focused node, like a fresh document.
 const list={children:[],replaceChildren(){this.children=[]},append(x){this.children.push(x)},
  contains(node){return node!==null&&nodes(this).includes(node)}};
 const tray={};
 function tag(type,text){
  return {type,text,dataset:{},children:[],append(...items){this.children.push(...items)},setAttribute(){}};
 }
 const nodes=x=>[x,...x.children.flatMap(nodes)];
 const outputs=()=>nodes(list).filter(x=>x.type==='a'&&typeof x.download==='string').map(x=>x.href);
 const expected=[1,2].map(i=>'/api/assistant/threads/'+thread+'/tasks/'+task+'/word-results/'+i+'.docx');
 let timer=null,first=true,hideTerminalMarker=false;
 const reads=[],details=[];
 const states=Object.fromEntries(['collecting','queued','running','complete','failed'].map(x=>[x,x]));
 const host={active:thread,linkedTaskRevision:0,linkedTaskTimer:null,linkedTaskRows:[],AbortController,
  // No manual attach POST/receipt occurred in this real inline-task test.
  confirmedAttachReceipt:null,document:{activeElement:null},
  linkedTaskState:states,state:{inline_attachments_enabled:true},CHAT_FILES_MAX:8,
  isTaskId:id=>typeof id==='string'&&/^[a-f0-9]{32}$/.test(id),
  validChatFileName:()=>true,linkedTasksPath:path,renderChatResume(){},reconcileChatResume(){return false},
  $:id=>id==='linkedTaskList'?list:tray,tag,
  fetch(url,options){assert.equal(url,'/api/tasks/'+task);details.push(url);return fetch(origin+url,options)},
  async api(url){
   reads.push(url);
   const actual=await json(url);
   if(url!==path(thread))return actual;
   assert.deepEqual(actual.tasks,[{task_id:task,state:'complete',inline:true,word_pair:true}]);
   if(first){first=false;return {tasks:stale}};
   return hideTerminalMarker?{tasks:[{task_id:task,state:'complete',inline:true}]}:actual;
  },
  setTimeout(fn,delay){if(delay===8000)return setTimeout(fn,delay);assert.equal(delay,850);assert.equal(timer,null);timer=fn;return fn},
  clearTimeout(id){if(id===timer)timer=null;else clearTimeout(id)},
 };
 vm.createContext(host);vm.runInContext(whole.slice(start,end),host);
 await host.loadLinkedTasks(thread);
 // Detail from the later read is genuinely complete; the earlier link read
 // has no authority to offer file downloads until its projection catches up.
 assert(host.linkedTaskRows.some(row=>row.state==='complete'));
 assert.deepEqual(outputs(),[]);
 assert.equal(typeof timer,'function','terminal detail must not end polling while link projection is stale');
 const next=timer;next();
 for(let i=0;i<100&&!outputs().length;i++)await new Promise(r=>setTimeout(r,5));
 assert.deepEqual(outputs(),expected);
 assert.deepEqual(reads,[path(thread),path(thread)]);
 assert.equal(details.length,1,'the terminal detail can be reused');
 assert.equal(timer,null,'matching terminal projection stops polling');
 // Even a terminal task without a pair marker cannot be assumed to be a pair.
 hideTerminalMarker=true;await host.loadLinkedTasks(thread);
 assert.deepEqual(outputs(),[]);assert.equal(timer,null);
 // A stale callback after switching conversations must not fetch or re-render.
 host.resetLinkedTasks();host.active=other;const count=reads.length;next();
 await host.loadLinkedTasks(other);
 assert.equal(reads.length,count+1);assert.equal(reads.at(-1),path(other));
 assert.deepEqual(outputs(),[]);assert.equal(timer,null);
 console.log('terminal projection race checked');
})().catch(error=>{console.error(error.message);process.exitCode=1});
