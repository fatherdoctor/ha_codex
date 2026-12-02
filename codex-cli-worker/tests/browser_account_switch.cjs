// All account metadata in this test is synthetic.
// A change of sign-in drops the plan and quota of the account before it at once and reads them again,
// rather than leaving them on the page until the next 60-second usage read.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1100,height:844}});
    const errors=[]; page.on('pageerror', error=>errors.push(error.message));
    let signedIn=true, plan='pro', weekly=41, holdStatus=null;
    await page.route('**/status', async route => {
      if (new URL(route.request().url()).pathname.endsWith('/auth/status')) {
        return route.fulfill({json:{ok:true,auth:{pending:false,status:signedIn?'ok':'idle',
          codex_login:{status_ok:signedIn,has_auth_file:signedIn,message:'Logged in using ChatGPT'}}}});
      }
      if (holdStatus) await holdStatus;
      const response=await route.fetch();
      const data=await response.json();
      data.account_access={state:'unconfirmed',needs_sign_in:false,plan_type:plan,message:'Synthetic access line.'};
      data.codex_usage={...(data.codex_usage||{}),weekly_percent:weekly};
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
    assert.deepEqual(errors,[]);
    console.log('PASS: a sign-in change drops the old plan and quota at once and reads the new ones');
    await page.close();
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exit(1);});
