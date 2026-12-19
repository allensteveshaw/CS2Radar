// Read-only smoke test of the bundled React app against the local server.
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { setTimeout as wait } from 'node:timers/promises';
const base = 'http://127.0.0.1:8765';
const html = readFileSync('dist/index.html','utf8');
const dom = new JSDOM(html,{url:base+'/holdings', pretendToBeVisual:true});
const win = dom.window;
// jsdom does not render charts or perform layout. Only check content and routing.
globalThis.ResizeObserver=class {observe(){} unobserve(){} disconnect(){}};
win.HTMLCanvasElement.prototype.getContext=function(){
  const stub={canvas:this,measureText:text=>({width:String(text).length*8})};
  return new Proxy(stub,{get:(obj,key)=>key in obj?obj[key]:(()=>{})});
};
for (const key of ['window','document','localStorage','location','history','HTMLElement','MutationObserver','Node','Element','Event','MouseEvent','HTMLInputElement']) {
  globalThis[key] = win[key];
}
const request=globalThis.fetch;
globalThis.fetch=(path,opts={})=>{
  const u=new URL(path,base);
  assert.equal(u.origin,base);
  assert.equal(opts.method ?? 'GET','GET');
  return request(u,opts);
};
const until=async check=>{
  for(let i=0;i<200;i++){
    if(check()) return;
    await wait(50);
  }
  throw new Error('Timed out: '+check);
};
try {
  const data=await (await fetch('/api/holdings')).json();
  const catalog=await (await fetch('/api/item-display')).json();
  assert.ok(!data.demo && data.total);
  const script=document.querySelector('script[type=module]').getAttribute('src');
  await import(pathToFileURL('dist'+script));
  const all=s=>[...document.querySelectorAll(s)];
  const cards=()=>all('.inventory-card');
  await until(()=>cards().length===data.total && !!all('.inventory-card img').length);
  assert.equal(all('.inventory-card img').length,data.total);
  assert.equal(cards().filter(el=>/[一-龥]/.test(el.querySelector('.item-caption').textContent)).length,data.total);
  console.log('cards + localized names + images',cards().length);
  const button=name=>all('button').find(b=>b.textContent===name);
  const local=data.items.filter(i=>i.local_only && i.notes?.startsWith('[BUFF待匹配]'));
  if(local.length){
    button('仅看 BUFF 补录').click();
    await until(()=>cards().length===local.length);
    console.log('BUFF supplement',cards().length);
    button('仅看 BUFF 补录').click();
    await until(()=>cards().length===data.total);
  }
  const input=document.querySelector('input[aria-label="搜索持仓"]');
  const enter=value=>{
    Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype,'value').set.call(input,value);
    input.dispatchEvent(new Event('input',{bubbles:true}));
  };
  const selected=local[0]||data.items[0];
  const name=selected.market_hash_name;
  const expected=data.items.filter(i=>i.market_hash_name===name).length;
  for(const term of [catalog[name].zh,name]){
    enter(term);
    await until(()=>cards().length===expected && cards()[0].querySelector('.item-label').title===name);
    await wait(300);
    assert.equal(cards().length,expected);
  }
  button('切换列表').click();
  await until(()=>all('table.data tbody tr').length===expected);
  console.log('name search and list',expected);
  button('切换图鉴').click();
  await until(()=>cards().length===expected);
  cards()[0].dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,button:0}));
  await until(()=>document.querySelector('h1 .detail img'));
  assert.ok(document.querySelector('h1').textContent.includes(catalog[name].zh));
  console.log('detail passed');
  await wait(100);
} finally {
  win.close();
}
process.exit(process.exitCode ?? 0);
