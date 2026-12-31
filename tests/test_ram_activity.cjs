const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const src=fs.readFileSync(path.join(__dirname,'..','app','ui','core.js'),'utf8');
const trim=src.slice(src.indexOf('const FEED_LIMIT ='),src.indexOf('function isGroupableRead('));
const upsert=src.slice(src.indexOf('function upsert('),src.indexOf('function scrollFeed('));
const badge={textContent:'',classList:{add(){}}};
const S={calls:new Map(),msgs:new Map(),open:new Set(),openGroups:new Set(),tab:'swarm',chatUnseen:0};
let domCalls=0;const ctx={S,document:{hidden:false},$:selector=>{if(selector==='#feed')domCalls++;return badge;},passes:()=>true};
vm.createContext(ctx);vm.runInContext(trim+upsert,ctx);
const start=performance.now();
const queued={id:1,from:'user',status:'queued',time:0};
S.msgs.set(1,queued);ctx.upsert({m:queued,k:'m1',t:0});
for(let i=2;i<=2500;i++){const m={id:i,from:'agent',status:'delivered',time:i};S.msgs.set(i,m);ctx.upsert({m,k:'m'+i,t:i});}
ctx.upsert({m:S.msgs.get(2500),k:'m2500',t:2500},false);
assert.equal(domCalls,0);assert.ok(S.feedDirty);assert.equal(S.msgs.size,1500);assert.equal(S.msgs.get(1),queued);
assert.equal(S.chatUnseen,2500);
console.log('activity PASS',JSON.stringify({events:2501,retained:S.msgs.size,queued:true,hiddenFeedDOMCalls:domCalls,ms:Math.round(performance.now()-start)}));
