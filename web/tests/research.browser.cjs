// Integration test against a seeded local server. No paid or write requests.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:900},locale:'zh-CN'});
  const errors=[];
  page.on('pageerror',e=>errors.push(String(e)));
  await page.route('**/*',route=>{
    const r=route.request();
    if(!r.url().startsWith('http://127.0.0.1:8765/'))return route.abort();
    if(r.method()!=='GET') {errors.push('unexpected write '+r.url());return route.abort()}
    return route.continue()
  });
  const click=t=>page.getByRole('button',{name:t,exact:true}).click({timeout:4000});
  const noOverflow=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  await page.goto('http://127.0.0.1:8765/market');
  await page.waitForSelector('.research-chart canvas',{timeout:7000});
  const read=()=>page.locator('.research-chart strong').first().evaluate(el=>el.parentElement.textContent);
  const chart=page.locator('.research-chart canvas').first();
  await click('周线');
  await page.waitForFunction(()=>document.body.innerText.includes('根周线'));
  console.log('weekly',await read());
  await chart.scrollIntoViewIfNeeded();
  const box=await chart.boundingBox();
  const start=await read();
  await page.mouse.move(box.x+box.width/2,box.y+120);
  await page.mouse.wheel(0,-260);
  await page.waitForTimeout(500);
  const zoom=await read();assert.notEqual(start,zoom);
  await page.mouse.down();await page.mouse.move(box.x+box.width*.7,box.y+120,{steps:12});await page.mouse.up();
  await page.waitForTimeout(500);
  assert.notEqual(zoom,await read());console.log('zoom & pan',await read());
  await click('重置缩放');await page.waitForTimeout(300);assert.equal(start,await read());
  await click('日线');await click('1年');await click('箱线图');
  await page.waitForFunction(()=>document.body.innerText.includes('按月统计'));
  console.log('boxplot',await read());
  await click('走势');await click('30日');await page.waitForTimeout(300);console.log('line',await read());
  await page.setViewportSize({width:390,height:844});await page.waitForTimeout(400);await noOverflow();
  await page.locator('a[href="/research"]:visible').first().click();
  await page.waitForSelector('.advice');
  await noOverflow();
  await page.getByLabel('搜索饰品').fill('红线 久经');
  await page.waitForSelector('.search-list button');
  assert.ok((await page.locator('.search-list').innerText()).includes('AK-47 | Redline (Field-Tested)'));
  await noOverflow();
  await page.goto('http://127.0.0.1:8765/research?name='+encodeURIComponent('AK-47 | Redline (Field-Tested)'));
  await page.waitForSelector('table.data tbody tr',{timeout:6000});
  await noOverflow();
  console.log('mobile',await page.locator('.research-hit.current').innerText(),await page.locator('.advice strong').first().innerText());
  await page.setViewportSize({width:1440,height:900});await page.waitForTimeout(300);await noOverflow();
  assert.deepEqual(errors,[]);console.log('OK');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
