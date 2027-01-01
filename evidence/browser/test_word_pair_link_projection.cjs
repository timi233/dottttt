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
 const renderer=whole.indexOf('function drawLinkedTasks(){');
 const start=whole.lastIndexOf('const linkedCompleteCardProof=new WeakMap();',renderer);
 const end=whole.indexOf('function moveChatComposer(',renderer);
 // Inline receipt metadata uses the same actual page digest predicate,
 // declared outside this isolated linked-task renderer slice.
 const digestHelper=whole.match(/^const validDigest=[^\n]+;$/m);
 const buttonHelper=whole.match(/^function btn\([^\n]+$/m);
 assert(renderer>=0&&end>renderer&&digestHelper&&buttonHelper);
 // The projection-only fixture has no focused node. Model the actual
 // parent/child relationships and DOM insertBefore moves used by the served
 // renderer; removing a card must also remove its output links from the tree.
 function tag(type,text){
  return {type,text,dataset:{},children:[],parent:null,
   get firstElementChild(){return this.children[0]??null},
   get nextElementSibling(){return this.parent?.children[this.parent.children.indexOf(this)+1]??null},
   append(...items){for(const item of items)this.insertBefore(item,null)},
   insertBefore(item,before){
    assert(before===null||before.parent===this,'reference must be a current child');
    if(item===before)return item;
    item.remove();
    const at=before===null?this.children.length:this.children.indexOf(before);
    this.children.splice(at,0,item);item.parent=this;return item;
   },
   remove(){
    if(!this.parent)return;
    const siblings=this.parent.children;
    siblings.splice(siblings.indexOf(this),1);this.parent=null;
   },
   replaceChildren(...items){for(const child of [...this.children])child.remove();this.append(...items)},
   contains(node){return node!==null&&nodes(this).includes(node)},
   setAttribute(){}
  };
 }
 const nodes=x=>[x,...x.children.flatMap(nodes)];
 const list=tag('ul'),tray={};
 const outputs=()=>nodes(list).filter(x=>x.type==='a'&&typeof x.download==='string').map(x=>x.href);
 const returns=()=>nodes(list).filter(x=>x.type==='button'&&Object.hasOwn(x.dataset,'inlineWordReturn'));
 const expected=[1,2].map(i=>'/api/assistant/threads/'+thread+'/tasks/'+task+'/word-results/'+i+'.docx?name=pair');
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
 vm.createContext(host);vm.runInContext(digestHelper[0]+'\n'+buttonHelper[0]+'\n'+whole.slice(start<0?renderer:start,end),host);
 await host.loadLinkedTasks(thread);
 // Detail from the later read is genuinely complete; the earlier link read
 // has no authority to offer file downloads until its projection catches up.
 assert(host.linkedTaskRows.some(row=>row.state==='complete'));
 assert.deepEqual(outputs(),[]);assert.equal(returns().length,0);
 assert.equal(typeof timer,'function','terminal detail must not end polling while link projection is stale');
 const next=timer;next();
 for(let i=0;i<100&&!outputs().length;i++)await new Promise(r=>setTimeout(r,5));
 assert.deepEqual(outputs(),expected);assert.equal(returns().length,1);
 assert.deepEqual(reads,[path(thread),path(thread)]);
 assert.equal(details.length,1,'the terminal detail can be reused');
 assert.equal(timer,null,'matching terminal projection stops polling');
 // Even a terminal task without a pair marker cannot be assumed to be a pair.
 hideTerminalMarker=true;await host.loadLinkedTasks(thread);
 assert.deepEqual(outputs(),[]);assert.equal(returns().length,0);assert.equal(timer,null);
 // A stale callback after switching conversations must not fetch or re-render.
 host.resetLinkedTasks();host.active=other;const count=reads.length;next();
 await host.loadLinkedTasks(other);
 assert.equal(reads.length,count+1);assert.equal(reads.at(-1),path(other));
 assert.deepEqual(outputs(),[]);assert.equal(returns().length,0);assert.equal(timer,null);
 console.log('terminal projection race checked');
})().catch(error=>{console.error(error.message);process.exitCode=1});
