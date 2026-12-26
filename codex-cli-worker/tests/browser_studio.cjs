// Quiet Studio against web_fixture.py. All pairing data is deliberately invalid.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const base = 'http://127.0.0.1:9137/preview/';
const phase = process.env.CX_UI_PHASE || 'after';
const output = process.env.CODEX_CHAT_QA_DIR || require('node:path').join(require('node:os').tmpdir(), 'codex-studio-qa');
fs.mkdirSync(output,{recursive:true});
(async()=>{
 const browser = await chromium.launch({headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try {
  for (const width of [1024,390,1440]) for (const theme of ['light','dark']) {
   const context = await browser.newContext({viewport:{width,height:width===390?844:1000},colorScheme:theme,acceptDownloads:true});
   const page = await context.newPage();
   const errors=[]; page.on('pageerror',e=>errors.push(e.message));
   let remote = {enabled:true,available:true,state:'ready',configured_name:'Home Assistant',machine_name:'Home Assistant',message:'Connected',log:[]};
   await page.route('**/remote-control',r=>r.fulfill({json:{ok:true,remote_control:remote}}));
   await page.route('**/remote-control/pair', async r=>{
    const url='https://chatgpt.com/codex/pair?pairing_code=SAMPLE-NOT-VALID';
    remote={...remote,pairing_code:'DEMO-ONLY',pairing_url:url};
    // QR bytes come from the actual production encoder in a synthetic fixture.
    const result=await page.request.post(base+'fixture/studio-pairing');
    if(result.ok()) remote.pairing_qr=(await result.json()).qr;
    return r.fulfill({json:{ok:true,remote_control:remote}});
   });
   await page.goto(base);
   await page.locator('.chat-row').first().waitFor();
   if(phase==='before') {
    await page.screenshot({path:`${output}/before-${theme}-${width}.png`});
    assert.deepEqual(errors,[]);await context.close();continue;
   }
   await page.locator('#remote-status-summary').filter({hasText:/^Ready$/}).waitFor();
   assert.match(await page.locator('#remote-status-row').getAttribute('title'),/^Remote · Ready as /);
   // The side bar's foot holds the status rows; on a phone they are inside the chats drawer.
   for (const id of ['#codex-status-row','#github-status-row','#remote-status-row','#settings-button']) {
    const box=await page.locator(id).boundingBox();
    assert.equal(box.x>=0 && box.x+box.width<=width, width>700, `${id} in view at ${width}`);
   }
   if(width===1024) {
    const before=await page.locator('#sidebar').boundingBox();
    await page.locator('#divider').focus();
    await page.locator('#divider').press('ArrowRight');
    const after=await page.locator('#sidebar').boundingBox();
    assert.ok(after.width>before.width,'Tablet sidebar resize must move the visible edge');
    await page.locator('#divider').press('ArrowLeft');
   }

   assert.equal(await page.locator('#greeting').isVisible(),true);
   assert.equal(await page.locator('#permission-button').getAttribute('aria-label'),'Ask for approval');
   const compose=await page.locator('#composer').boundingBox();
   assert.ok(compose.y+compose.height<=page.viewportSize().height && compose.y>page.viewportSize().height/2);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
   if(width===390) assert.equal(await page.locator('.chat-header #menu').isVisible(),false);
   await page.screenshot({path:`${output}/after-${theme}-${width}.png`});
   await page.locator('#permission-button').click();
   // Only Full access, while its switch is off; Auto-review can be chosen.
   assert.equal(await page.locator('.permission-option:disabled').count(),1);
   await page.locator('[data-mode="read-only"]').click();
   assert.equal(await page.locator('#permission-label').textContent(),'Read only');
   await page.locator('#permission-button').click();
   await page.locator('[data-mode="default"]').click();
   await page.locator('#attach').click();
   assert.equal(await page.locator('#upload-document').isVisible(),true);
   assert.equal(await page.getByRole('menuitem',{name:'Camera',exact:true}).count(),0);
   await page.locator('#document-input').setInputFiles({name:'sample.md',mimeType:'text/markdown',buffer:Buffer.from('Synthetic attachment\n')});
   await page.locator('.pending-name').filter({hasText:'sample.md'}).waitFor();
   await page.locator('#message').fill('Review the attached synthetic document');
   const sent=page.waitForRequest(r=>r.url()===base+'tasks'&&r.method()==='POST');
   await page.locator('#send').click();
   const payload=(await sent).postDataJSON();
   assert.equal(payload.permission_mode,'default');assert.equal(payload.attachments[0].kind,'file');
   await page.locator('.document-attachment').waitFor();
   assert.equal(await page.locator('.document-attachment').textContent(),'sample.md · 1 KB ↓');
   // The fixture never invokes Codex; its synthetic worker completes this turn.
   await page.waitForFunction(()=>!document.getElementById('permission-button').disabled);
   // The conversation header has no menu; a chat's menu opens from its row in the chat list.
   assert.equal(await page.locator('#thread-actions, #phone-thread-actions').count(),0);
   const openRowMenu = async id => {
    if(width===390 && !(await page.evaluate(()=>document.body.classList.contains('sidebar-open')))) await page.locator('#phone-history').click();
    await page.locator(`.row-main[data-task-id="${id}"]`).click({button:'right'});
    await page.locator('#chat-menu').waitFor();
   };
   const taskId = await page.evaluate(()=>state.id);
   await page.route('**/tasks/*/settings', async route=>{await new Promise(resolve=>setTimeout(resolve,250));await route.continue();});
   await page.locator('#permission-button').click();
   await page.locator('[data-mode="read-only"]').click();
   await page.waitForFunction(()=>state.settingsBusy);
   assert.equal(await page.locator('#new-chat').isDisabled(),true);
   assert.equal(await page.locator('[data-mode="default"]').isDisabled(),true);
   await page.waitForFunction(()=>!document.getElementById('permissions-dialog').open);
   assert.equal((await (await page.request.get(base+'tasks/'+taskId)).json()).task.permission_mode,'read-only');
   await page.locator('#permission-button').click();
   await page.locator('[data-mode="default"]').click();
   await page.waitForFunction(()=>!document.getElementById('permissions-dialog').open);

   await openRowMenu(taskId);
   await page.locator('[data-action="archive"]').click();
   await page.waitForFunction(()=>state.id===null);
   assert.equal((await (await page.request.get(base+'tasks/'+taskId)).json()).task.archived,true);
   if(width===390) await page.locator('#phone-history').click();
   await page.locator('#archive-list').click();
   await page.locator(`.row-main[data-task-id="${taskId}"]`).click();
   await page.waitForFunction(expected=>state.id===expected&&!state.loading,taskId);
   const reloadArchived = width===1024 && theme==='light';
   if(reloadArchived) {
    await page.reload();
    await page.waitForFunction(expected=>state.id===expected&&!state.loading,taskId);
    // A reload lists recent chats again; the archived chat's row is in the archived list.
    await page.locator('#archive-list').click();
   }

   await openRowMenu(taskId);
   await page.getByRole('menuitem',{name:'Restore chat',exact:true}).click();
   await page.waitForFunction(()=>state.id===null);
   const restored=(await (await page.request.get(base+'tasks/'+taskId)).json()).task;
   assert.equal(restored.archived,false);
   assert.equal(restored.turns[0].prompt_attachments[0].name,'sample.md');
   if(width===390) await page.locator('#phone-history').click();
   await page.locator('#archive-list').click();
   if(width===390) await page.locator('#close-sidebar').click();

   // On a phone the foot rows are reached through the chats drawer.
   // The Remote row opens Settings at its part; Manage remote connection there opens the connection window.
   const openRemote = async () => {
    await footRow('#remote-status-row');
    await page.locator('#remote-connection-open').click();
   };
   const footRow = async id => {
    if(width===390 && !(await page.evaluate(()=>document.body.classList.contains('sidebar-open')))) await page.locator('#phone-history').click();
    await page.locator(id).click();
   };
   await footRow('#settings-button');
   assert.equal(await page.locator('#agents').isVisible(),false);
   await page.locator('#workspace-section .settings-toggle').click();
   await page.locator('#workspace-open').click();
   await page.waitForFunction(()=>!document.getElementById('agents').disabled);
   // The built-in layer: the text the worker sends, shown read-only above the editor, never in the saved text.
   const builtin=(await (await page.request.get(base+'agents')).json()).builtin;
   assert.ok(builtin.includes("The owner's AGENTS.md takes priority"));
   assert.equal(await page.locator('#builtin-text').textContent(),builtin);
   assert.equal(await page.locator('#builtin-text').evaluate(e=>getComputedStyle(e).fontStyle),'italic');
   const above=await page.evaluate(()=>document.getElementById('builtin-text').getBoundingClientRect().bottom<=document.getElementById('agents').getBoundingClientRect().top);
   assert.ok(above);
   // Load starter fills the editor, asks only before it replaces other text, and saves nothing.
   const savedBefore=(await (await page.request.get(base+'agents')).json()).content;
   const starter=(await (await page.request.get(base+'agents/starter')).json()).content;
   for (const [text,answer,expected] of [['',null,starter],['Other rules.',false,'Other rules.'],['Other rules.',true,starter]]) {
    let asked=0;
    const reply=dialog=>{asked++;return answer?dialog.accept():dialog.dismiss();};
    page.on('dialog',reply);
    await page.locator('#agents').fill(text);
    await page.locator('#load-starter').click();
    await page.waitForFunction(()=>!document.getElementById('load-starter').disabled);
    page.off('dialog',reply);
    assert.equal(await page.locator('#agents').inputValue(),expected);
    assert.equal(asked,answer===null?0:1);
   }
   assert.equal((await (await page.request.get(base+'agents')).json()).content,savedBefore);
   // An answer for a closed editor must not change a later session.
   let releaseStarter, starterArrived;
   const heldStarter=new Promise(resolve=>{releaseStarter=resolve;});
   const starterRequested=new Promise(resolve=>{starterArrived=resolve;});
   const holdRoute=async route=>{starterArrived();await heldStarter;await route.fulfill({json:{ok:true,content:starter}});};
   await page.route('**/agents/starter',holdRoute);
   await page.locator('#agents').fill('');
   await page.locator('#load-starter').click();
   await starterRequested;
   await page.locator('[data-close="workspace-dialog"]').first().click();
   await footRow('#settings-button');
   await page.locator('#workspace-open').click();
   await page.waitForFunction(()=>!document.getElementById('agents').disabled);
   await page.locator('#agents').fill('');
   const oldAnswer=page.waitForResponse(r=>r.url().endsWith('/agents/starter'));
   releaseStarter();
   await oldAnswer;
   await page.waitForTimeout(100);
   assert.equal(await page.locator('#agents').inputValue(),'');
   await page.unroute('**/agents/starter',holdRoute);
   const saved=page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/agents'));
   await page.locator('#agents').fill('Synthetic workspace rules.');
   await page.locator('#save-agents').click();
   assert.deepEqual((await saved).postDataJSON(),{content:'Synthetic workspace rules.'});
   await page.locator('#workspace-result').filter({hasText:'saved'}).waitFor();
   await page.locator('[data-close="workspace-dialog"]').first().click();
   // Five real state shapes, all from a synthetic intercepted status response.
   for (const state of ['off','starting','ready','reconnecting','error']) {
    remote={...remote,enabled:state!=='off',state,message:state==='error'?'Synthetic connection error':'Connected',pairing_code:'',pairing_url:''};
    await openRemote();
    await page.waitForFunction(expected=>document.body.dataset.connection===expected,state);
    await page.screenshot({path:`${output}/connection-${state}-${theme}-${width}.png`});
    await page.locator('[data-close="connection-dialog"]').click();
   }
   remote={...remote,enabled:true,state:'ready',message:'Connected'};
   await page.evaluate(()=>pollConnection());
   await openRemote();
   await page.locator('#remote-control-pair').click();
   await page.locator('.pairing-continue').waitFor();
   assert.equal(await page.locator('.pairing-continue').getAttribute('href'),'https://chatgpt.com/codex/pair?pairing_code=SAMPLE-NOT-VALID');
   await page.locator('#copy-pairing-code').click();
   await page.waitForFunction(()=>/Copied|Code selected/.test(document.getElementById('copy-pairing-code').textContent));
   assert.match(await page.locator('#copy-pairing-code').textContent(), /Copied|Code selected/);
   await page.locator('.pairing-qr').waitFor();
   assert.ok((await page.locator('.pairing-qr').boundingBox()).width>150);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
   await page.screenshot({path:`${output}/pairing-${theme}-${width}.png`});
   await page.locator('.pairing-qr').screenshot({path:`${output}/qr-${theme}-${width}.png`});
   assert.deepEqual(errors,[]);
   console.log(`PASS ${phase} ${theme}/${width}: greeting, pinned composer, permission modes, file delivery, status, separate rules editor, five connection states, app URL and QR`);
   await context.close();
  }
  const hostContext = await browser.newContext({viewport:{width:1024,height:900}});
  const hostPage = await hostContext.newPage();
  await hostPage.route(base+'theme-host', route=>route.fulfill({contentType:'text/html',body:`<!doctype html><home-assistant style="--primary-color:#6344ff;--primary-background-color:#18212a;--card-background-color:#223344;--primary-text-color:#ddeeff"></home-assistant><script>document.querySelector('home-assistant').hass={themes:{darkMode:true}};<\/script><iframe src="${base}" style="width:100%;height:850px"></iframe>`}));
  await hostPage.goto(base+'theme-host');
  const frame=hostPage.frames().find(f=>f.url()===base);
  await frame.waitForFunction(()=>document.documentElement.dataset.theme==='dark');
  assert.equal(await frame.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(24, 33, 42)');
  assert.equal(await frame.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--primary-color').trim()),'#6344ff');
  await hostPage.evaluate(()=>{const h=document.querySelector('home-assistant');h.hass.themes.darkMode=false;h.style.setProperty('--primary-background-color','#edf2f7');});
  await frame.waitForFunction(()=>document.documentElement.dataset.theme==='light');
  assert.equal(await frame.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(237, 242, 247)');
  // White text needs 4.5 to 1 on both filled colors: the light theme darkens one that fails, and its text is white.
  // Each case changes the color, so the page sees a style change every time.
  for (const [dark,color,fill,text] of [
   [false,'#009ac7','#00708f','#ffffff'],
   [false,'#6344ff','#6344ff','#212121'],
   [false,'#03a9f4','rgb(2, 118, 171)','#ffffff'],
   [false,'not-a-color','not-a-color','#212121'],
   [true,'#009ac7','#009ac7','#212121'],
  ]) {
   await hostPage.evaluate(([dark,color])=>{
    const h=document.querySelector('home-assistant');h.hass.themes.darkMode=dark;
    for(const name of ['--text-light-primary-color','--ha-color-on-primary-loud']) h.style.setProperty(name,'#212121');
    for(const name of ['--primary-color','--ha-color-fill-primary-loud-resting']) h.style.setProperty(name,color);
   },[dark,color]);
   await frame.waitForFunction(theme=>document.documentElement.dataset.theme===theme,dark?'dark':'light');
   assert.deepEqual(await frame.evaluate(()=>['--primary-color','--text-light-primary-color','--ha-color-fill-primary-loud-resting','--ha-color-on-primary-loud']
    .map(name=>getComputedStyle(document.documentElement).getPropertyValue(name).trim())),[fill,text,fill,text],`${color} in the ${dark?'dark':'light'} theme`);
  }
  console.log('PASS same-origin HA theme tokens and dark-mode changes cross the iframe boundary; the light theme darkens a color that white text cannot be read on');
  await hostContext.close();
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
