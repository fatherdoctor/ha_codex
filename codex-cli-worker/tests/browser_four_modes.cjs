// The four permission modes against web_fixture.py: the button offers them with Full access last, and Approve for me is saved and sent.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const base = 'http://127.0.0.1:9137/preview/';
(async()=>{
 const browser = await chromium.launch({headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try {
  for (const width of [1280,390]) {
   const context = await browser.newContext({viewport:{width,height:900}});
   const page = await context.newPage();
   const errors=[]; page.on('pageerror',e=>errors.push(e.message));
   await page.goto(base);
   await page.locator('.chat-row').first().waitFor();
   await page.evaluate(()=>document.querySelector('.chat-row .row-main').click());
   await page.locator('.message').first().waitFor();
   await page.locator('#permission-button').click();
   const modes = await page.locator('#permissions-dialog [data-mode]').evaluateAll(list=>list.map(item=>item.dataset.mode));
   assert.deepEqual(modes,['default','auto-review','read-only','full-access'],'the four modes, in order');
   assert.equal(await page.locator('[data-mode="auto-review"]').isDisabled(),false,'Approve for me can be chosen');
   await page.locator('[data-mode="auto-review"]').click();
   await page.waitForFunction(()=>document.getElementById('permission-button').getAttribute('aria-label')==='Approve for me');
   const chat = await page.evaluate(()=>state.id);
   const saved = await page.evaluate(async id => (await api(`tasks/${encodeURIComponent(id)}`)).task, chat);
   assert.equal(saved.permission_mode,'auto-review','the chat saves Approve for me');
   const sent = page.waitForRequest(request=>request.method()==='POST' && /\/continue$/.test(new URL(request.url()).pathname));
   await page.locator('#message').fill('Next message');
   await page.waitForFunction(()=>!document.getElementById('send').disabled);
   await page.locator('#send').click();
   assert.equal((await sent).postDataJSON().permission_mode,'auto-review','the next message sends Auto-review');
   await page.waitForFunction(()=>state.task?.status==='completed' && state.task.turns.at(-1).message==='Next message' && !state.active, null, {timeout:20000});
   // A new chat starts on the mode picked last, in this tab and after a reload, and its first message sends it.
   await page.waitForFunction(()=>!document.getElementById('new-chat').disabled);
   await page.evaluate(()=>document.getElementById('new-chat').click());
   await page.waitForFunction(()=>state.id===null);
   assert.equal(await page.locator('#permission-button').getAttribute('aria-label'),'Approve for me','a new chat shows the mode picked last');
   await page.reload();
   await page.waitForFunction(()=>state.id===null && !document.getElementById('picker-button').disabled);
   assert.equal(await page.locator('#permission-button').getAttribute('aria-label'),'Approve for me','the worker keeps the mode');
   const first = page.waitForRequest(request=>request.method()==='POST' && /\/tasks$/.test(new URL(request.url()).pathname));
   await page.locator('#message').fill('First message');
   await page.waitForFunction(()=>!document.getElementById('send').disabled);
   await page.locator('#send').click();
   assert.equal((await first).postDataJSON().permission_mode,'auto-review','the first message sends the mode picked last');
   await page.waitForFunction(()=>state.id!==null && !document.getElementById('permission-button').disabled, null, {timeout:15000});
   // The checks that run after this one find Ask for approval for new chats.
   await page.locator('#permission-button').click();
   await page.locator('[data-mode="default"]').click();
   await page.waitForFunction(()=>document.getElementById('permission-button').getAttribute('aria-label')==='Ask for approval' && state.catalog.new_chat_permission_mode==='default');
   assert.deepEqual(errors,[]);
   await context.close();
  }
  console.log('PASS: the Permissions button offers Ask for approval, Approve for me, Read only and Full access in that order; Approve for me is saved on the chat and sent with the next message, and a new chat starts on it; desktop and mobile');
 } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exit(1);});
