// All account metadata in this test is synthetic.
// A change of sign-in drops the plan and quota of the account before it at once and reads them again,
// rather than leaving them on the page until the next 60-second usage read. A usage reply that was asked for
// before the change, and returns after it, never puts the earlier account's plan or quota back.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1100,height:844}});
    const errors=[]; page.on('pageerror', error=>errors.push(error.message));
    let signedIn=true, plan='pro', weekly=41, holdStatus=null, statusHeld=()=>{};
    await page.route('**/preview/auth/status', route => route.fulfill({json:{ok:true,auth:{pending:false,
      status:signedIn?'ok':'idle',
      codex_login:{status_ok:signedIn,has_auth_file:signedIn,message:'Logged in using ChatGPT'}}}}));
    // Only the worker's own status: the terminal has a status address too, and it answers with a page while it is off.
    await page.route('**/preview/status', async route => {
      // The reply carries the account that was signed in when the read was asked for.
      const asked={plan,weekly};
      if (holdStatus) { statusHeld(); await holdStatus; }
      const response=await route.fetch();
      const data=await response.json();
      data.account_access={state:'unconfirmed',needs_sign_in:false,plan_type:asked.plan,message:'Synthetic access line.'};
      data.codex_usage={...(data.codex_usage||{}),weekly_percent:asked.weekly};
      return route.fulfill({response,json:data});
    });
    await page.goto('http://127.0.0.1:9137/preview/');
    const details=page.locator('#chatgpt-details');
    await page.waitForFunction(()=>/Pro/.test(document.querySelector('#chatgpt-details').textContent)
      && /41% left/.test(document.querySelector('#chatgpt-details').textContent));

    // Sign out, then sign in as a second account. The usage read is held, so only the change itself can clear the rows.
    let release; holdStatus=new Promise(resolve=>{release=resolve;});
    signedIn=false; plan='plus'; weekly=87;
    await page.evaluate(()=>loadLogin());
    signedIn=true;
    await page.evaluate(()=>loadLogin());
    const between=await details.textContent();
    assert.doesNotMatch(between,/Pro|41% left/,'No row of the first account shows after the sign-in change');
    release(); holdStatus=null;
    await page.waitForFunction(()=>/Plus/.test(document.querySelector('#chatgpt-details').textContent)
      && /87% left/.test(document.querySelector('#chatgpt-details').textContent),null,{timeout:5000});
    assert.doesNotMatch(await details.textContent(),/Pro|41% left/);
    console.log('PASS: a sign-in change drops the old plan and quota at once and reads the new ones');

    // A read for the second account starts and is held. A third account signs in before its reply returns.
    const shown=()=>page.evaluate(()=>['#chatgpt-details','#usage-weekly','#usage-plan']
      .map(selector=>document.querySelector(selector).textContent).join(' '));
    const held=new Promise(resolve=>{statusHeld=resolve;});
    holdStatus=new Promise(resolve=>{release=resolve;});
    await page.evaluate(()=>{ loadUsage(); });
    await held;
    signedIn=false; plan='team'; weekly=12;
    await page.evaluate(()=>loadLogin());
    signedIn=true;
    await page.evaluate(()=>loadLogin());
    assert.doesNotMatch(await shown(),/Plus|87% left/,'The second account leaves Settings and the side bar at once');
    // Note any moment the second account's plan or quota comes back, then let its old reply return.
    await page.evaluate(()=>{
      window.oldAccountSeen=false;
      const look=()=>{ if (/Plus|87% left/.test(['#chatgpt-details','#usage-weekly','#usage-plan']
        .map(selector=>document.querySelector(selector).textContent).join(' '))) window.oldAccountSeen=true; };
      new MutationObserver(look).observe(document.body,{subtree:true,childList:true,characterData:true});
    });
    holdStatus=null; release();
    await page.waitForFunction(()=>/Team/.test(document.querySelector('#chatgpt-details').textContent)
      && /12% left/.test(document.querySelector('#usage-weekly').textContent),null,{timeout:5000});
    assert.equal(await page.evaluate(()=>window.oldAccountSeen),false,
      'The old reply never shows the second account beside the third sign-in');
    assert.doesNotMatch(await shown(),/Plus|87% left/);
    assert.deepEqual(errors,[]);
    console.log('PASS: a usage reply asked for before a sign-in change is dropped, and the new account is read');
    await page.close();
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exit(1);});
