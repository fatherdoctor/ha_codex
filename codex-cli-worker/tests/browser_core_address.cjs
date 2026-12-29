// Read-tools guidance in Remote Control settings on the local fixture, at a phone and a desktop width.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const {unpauseRemote} = require('./remote_unpaused.cjs');
(async()=>{
 const browser=await chromium.launch({headless:true});
 try {
  for (const width of [390,1100]) {
   const page=await browser.newPage({viewport:{width,height:844}});const errors=[];
   page.on('pageerror',error=>errors.push(error.message));
   await page.route('**/remote-control',route=>route.fulfill({json:{ok:true,remote_control:{
    enabled:true,available:true,state:'ready',message:'Connected',configured_name:'Sample relay',
    read_tools:'Read-only entity tools are offered; no Core API token is needed.',log:[]}}}));
   async function settings() {
    const menu=page.getByRole('button',{name:'Open conversations',exact:true});if(await menu.isVisible())await menu.click();
    await page.getByRole('button',{name:'Open settings',exact:true}).click();
    if(await page.locator('#accounts-section > h3 .settings-toggle').getAttribute('aria-expanded')!=='true')await page.locator('#accounts-section > h3 .settings-toggle').click();if(await page.locator('#app-pairing-section .settings-toggle').getAttribute('aria-expanded')!=='true')await page.locator('#app-pairing-section .settings-toggle').click();await page.getByRole('button',{name:'Manage remote connection',exact:true}).click();
   }
   await unpauseRemote(page); await page.goto('http://127.0.0.1:9137/preview/');await settings();
   // The settings draw the guidance once. A line that writes to an element the page no longer has throws inside
   // renderRemoteControl, and every caller hands that error to settingsError, which shows it in the settings
   // result line, so pageerror never sees it: the pairing status is what proves the draw went on past the
   // guidance, since only renderRemoteControl's renderAppPairing replaces its first text.
   await page.waitForFunction(()=>document.querySelector('#remote-read-tools').textContent.length>0);
   assert.ok((await page.locator('#remote-read-tools').textContent()).includes('no Core API token'),
             `${width}px: the read guidance is shown`);
   await page.waitForFunction(()=>document.querySelector('#app-pairing-status').textContent==='Connected',null,{timeout:8000});
   assert.equal(await page.locator('#app-pairing-status').textContent(),'Connected',
                `${width}px: the rest of the remote state was drawn after the guidance`);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,`${width}px: no sideways scroll`);
   assert.deepEqual(errors,[]);await page.close();
   console.log(`PASS ${width}px: token-free read guidance, the rest of the remote state, no sideways scroll and no page error after the settings opened.`);
  }
 }finally{await browser.close();}
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
