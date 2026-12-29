// The person stays the reviewer on the page, against web_fixture.py: a new chat in which nobody picked a mode sends Ask for
// approval, and its request waits until the person answers. That Codex keeps to it is proved in test_live_proofs_more.py.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const base = 'http://127.0.0.1:9137/preview/';
(async()=>{
 const browser = await chromium.launch({headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try {
  for (const [width,button,status] of [[1280,'Allow once','allowed'],[390,'Deny','denied']]) {
   const context = await browser.newContext({viewport:{width,height:900}});
   const page = await context.newPage();
   const errors=[]; page.on('pageerror',e=>errors.push(e.message));
   await page.goto(base);
   await page.locator('.chat-row').first().waitFor();
   await page.waitForFunction(()=>!document.getElementById('new-chat').disabled);
   await page.evaluate(()=>document.getElementById('new-chat').click());
   await page.waitForFunction(()=>state.id===null && !document.getElementById('picker-button').disabled);
   const first = page.waitForRequest(request=>request.method()==='POST' && /\/tasks$/.test(new URL(request.url()).pathname));
   await page.locator('#message').fill('Request permission to read sensor history');
   await page.waitForFunction(()=>!document.getElementById('send').disabled);
   await page.locator('#send').click();
   assert.equal((await first).postDataJSON().permission_mode,'default','a chat without a picked mode names Ask for approval');
   const answer = page.getByRole('button',{name:button,exact:true});
   await answer.waitFor();
   const id = await page.evaluate(()=>state.id);
   const saved = () => page.evaluate(async chat => (await api(`tasks/${encodeURIComponent(chat)}`)).task, id);
   // Longer than the page needs to read the chat again: nothing but the person may answer in that time.
   await page.waitForTimeout(3000);
   const waiting = await saved();
   assert.equal(waiting.permission_mode,'default');
   assert.deepEqual(waiting.approvals.map(item=>item.status),['pending'],'the request waits for the person');
   await answer.click();
   await page.waitForFunction(()=>state.task?.status==='completed' && !state.active, null, {timeout:20000});
   assert.deepEqual((await saved()).approvals.map(item=>item.status),[status],'the answer is the one the person gave');
   assert.deepEqual(errors,[]);
   await context.close();
  }
  console.log('PASS: a new chat without a picked mode sends Ask for approval, and its request waits for the person, who allows or denies it; desktop and mobile');
 } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exit(1);});
