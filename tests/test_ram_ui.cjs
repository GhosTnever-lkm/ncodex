const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const base = require('node:path').join(__dirname, '..');
const code = fs.readFileSync(require('node:path').join(base,'app','ui','core.js'),'utf8');
let start = code.indexOf('const scrVisible ='), end=code.indexOf('// ввод, когда управление у пользователя',start);
let made=0, revoked=[], listeners={}, nextResult;
const img={src:'',onerror:null,onload:null,classList:{add(){},remove(){}}, removeAttribute(){this.src='';}};
const S={tab:'screen',st:{screen:{running:true}}}, SCR={timer:null,winTimer:null,fid:'',url:null,ctl:false};
const ctx={S,SCR,document:{visibilityState:'visible',addEventListener(k,f){listeners[k]=f}},
  $:()=>img,scrSt:()=>S.st.screen,scrInfo(){},clearTimeout(){},clearInterval(){},setInterval:()=>1,setTimeout:()=>1,
  AbortController,URL:{createObjectURL:()=>String(++made),revokeObjectURL:u=>revoked.push(u)},
  fetch:()=>nextResult, encodeURIComponent};
vm.createContext(ctx); vm.runInContext(code.slice(start,end),ctx);
const response={status:200,headers:{get:()=> 'frame'},blob:async()=>({})};
(async()=>{
 nextResult=Promise.resolve(response); await ctx.scrFrame(); assert.equal(made,1);
 nextResult=Promise.resolve(response); await ctx.scrFrame(); assert.deepEqual(revoked,['1']);
 img.onerror(); assert.deepEqual(revoked,['1','2']); assert.equal(SCR.fid,'');
 nextResult=Promise.resolve(response); await ctx.scrFrame();
 S.tab='chat'; ctx.scrLoop(); assert.deepEqual(revoked,['1','2','3']);
 S.tab='screen'; let resolve; nextResult=new Promise(r=>resolve=r);
 const pending=ctx.scrFrame(); S.tab='chat'; ctx.scrLoop(); resolve(response); await pending;
 assert.equal(made,3,'hidden request must not allocate a blob URL');
 console.log('screen URL lifecycle PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
