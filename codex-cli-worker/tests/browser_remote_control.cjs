// Remote-control status warnings against a disposable worker fixture, never a relay.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const path = require('node:path');

async function checkFullRelease(browser) {
  const port = 9139;
  const url = `http://127.0.0.1:${port}/preview/`;
  const fixture = spawn(process.env.PYTHON || 'python', [path.join(__dirname, 'web_fixture.py')], {
    stdio: 'ignore',
    env: {...process.env, ADDON_VERSION: '0.6.0', CODEX_FIXTURE_PORT: String(port)},
  });
  let failure;
  fixture.on('error', error => { failure = error; });
  fixture.on('exit', code => { failure ||= new Error(`Full-release fixture exited with ${code}`); });
  const page = await browser.newPage({viewport:{width:390,height:844}});
  try {
    let ready = false;
    for (let attempt = 0; attempt < 120; attempt++) {
      if (failure) throw failure;
      ready = await fetch(url).then(response => response.ok, () => false);
      if (ready) break;
      await new Promise(done => setTimeout(done, 250));
    }
    assert.ok(ready, 'Full-release fixture is ready');
    const requests = [];
    page.on('request', request => {
      if (new URL(request.url()).pathname.endsWith('/remote-control')) requests.push(request.url());
    });
    await page.goto(url);
    await page.getByRole('button', {name:'Open conversations', exact:true}).click();
    assert.equal(await page.locator('#remote-status-row').isVisible(), false);
    await page.getByRole('button', {name:'Open settings', exact:true}).click();
    const accounts = page.locator('#accounts-section > h3 .settings-toggle');
    if (await accounts.getAttribute('aria-expanded') !== 'true') await accounts.click();
    assert.equal(await page.locator('#app-pairing-section').isVisible(), false);
    assert.equal(await page.getByRole('button', {name:'Manage remote connection'}).count(), 0);
    assert.equal(await page.locator('#connection-dialog').isVisible(), false);
    await page.keyboard.press('Escape');
    await page.locator('#message').fill('/');
    const commands = page.locator('#slash-popover');
    await commands.waitFor({state:'visible'});
    assert.equal(await commands.getByRole('option', {name:/remote|pairing/i}).count(), 0);
    assert.deepEqual(requests, []);
  } finally {
    fixture.kill('SIGINT');
    await page.close();
  }
}

// The sentence that takes the place of the raw active-writer error, and the one a host that does not stop in time.
const PHONE_HAS_CHAT = 'Your phone has this chat.';
const PHONE_NOT_STOPPED = 'Codex did not stop in time. Your phone may still be working in this chat. Your message is kept.';

async function checkPhoneHolds(browser) {
  const port = 9140;
  const url = `http://127.0.0.1:${port}/preview/`;
  const fixture = spawn(process.env.PYTHON || 'python', [path.join(__dirname, 'web_fixture.py')], {
    stdio: 'ignore',
    env: {...process.env, ADDON_VERSION: '0.6.0', CODEX_FIXTURE_PORT: String(port)},
  });
  let failure;
  fixture.on('error', error => { failure = error; });
  fixture.on('exit', code => { failure ||= new Error(`Phone-holds fixture exited with ${code}`); });
  let ready = false;
  for (let attempt = 0; attempt < 120; attempt++) {
    if (failure) throw failure;
    ready = await fetch(url).then(response => response.ok, () => false);
    if (ready) break;
    await new Promise(done => setTimeout(done, 250));
  }
  assert.ok(ready, 'Phone-holds fixture is ready');
  const page = await browser.newPage({viewport:{width:390,height:844}});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    // The worker answers the stop; a host that stops in good order keeps the saved choice on.
    let stopsInTime = true;
    const posts = [];
    const sent = [];
    await page.route('**/tasks/*/take-back', route => {
      posts.push('take-back');
      return route.fulfill({json:{ok:true, stopped_in_time:stopsInTime, message:stopsInTime?'':PHONE_NOT_STOPPED,
        remote_control:{enabled:true, state:'ready', message:''}}});
    });
    // The kept message goes to the fixture itself, which answers it; the order of the three posts is what matters.
    await page.route('**/tasks/*/continue', async route => {
      posts.push('continue');
      sent.push(route.request().postDataJSON().message);
      await route.continue();
    });
    await page.route('**/remote-control/start', route => {
      posts.push('start');
      return route.fulfill({json:{ok:true, remote_control:{enabled:true, state:'ready', message:''}}});
    });
    const opened = await (await fetch(`${url}fixture/phone-holds`, {method:'POST'})).json();
    assert.ok(opened.ok);
    await page.goto(url);
    await page.evaluate(id => selectChat(id), opened.task_id);
    // 1. The sentence with the kept message, in place of the raw error, with the price beside the button.
    const note = page.locator('.phone-holds');
    await note.waitFor({state:'visible'});
    assert.equal(await note.locator('.phone-holds-sentence').textContent(), PHONE_HAS_CHAT);
    assert.match(await note.locator('.phone-holds-price').textContent(), /cut off .* until the host is back/);
    const messages = await page.locator('#messages').textContent();
    assert.ok(messages.includes(opened.message), 'the kept message stands in the chat');
    assert.ok(!messages.includes('active writer'), 'the raw error is nowhere');
    // 2. The button when the phone is idle: the message is answered, the host is back, the choice is still on.
    await note.getByRole('button', {name:'Take back', exact:true}).click();
    await page.waitForFunction(() => !document.querySelector('.phone-holds'));
    assert.deepEqual(posts, ['take-back', 'continue', 'start'], 'stop, then the message, then the host again');
    assert.deepEqual(sent, [opened.message], 'the kept message is the one sent');
    assert.ok((await page.locator('#messages').textContent()).includes(`Preview response: ${opened.message}`),
      'the message is answered');
    // 3. A host that does not stop in time: the page says so, keeps the message and starts the host again.
    stopsInTime = false;
    posts.length = 0;
    const second = await (await fetch(`${url}fixture/phone-holds`, {method:'POST'})).json();
    await page.evaluate(id => selectChat(id), second.task_id);
    const secondNote = page.locator('.phone-holds');
    await secondNote.waitFor({state:'visible'});
    await secondNote.getByRole('button', {name:'Take back', exact:true}).click();
    await page.waitForFunction(() => !document.querySelector('#error')?.hidden);
    assert.equal(await page.locator('#error').textContent(), PHONE_NOT_STOPPED);
    assert.deepEqual(posts, ['take-back', 'start'], 'no message is sent while the phone may still work');
    assert.ok((await page.locator('#messages').textContent()).includes(second.message), 'the message is kept');
    assert.equal(await secondNote.isVisible(), true, 'the note stays while the message is kept');
    assert.deepEqual(errors, []);
    console.log('PASS: the phone-held sentence with the kept message, Take back in order with the choice still on, '
      + 'and a host that does not stop in time.');
  } finally {
    fixture.kill('SIGINT');
    await page.close();
  }
}
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_EXECUTABLE});
  try {
    await checkFullRelease(browser);
    await checkPhoneHolds(browser);
    const page = await browser.newPage({viewport:{width:390,height:844}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let state = {
      enabled:true, available:true, machine_name:'', configured_name:'Home Assistant',
      message:'Connecting without a custom machine name…',
      name_warning:'Machine-name namespace unavailable; starting without a custom machine name.',
      policy_warning:'Codex reported that a request was downgraded to read-only by the managed policy.',
      log:['Managed policy: a relay request may fall back to read-only.'],
    };
    await page.route('**/remote-control', route => route.fulfill({json:{ok:true,remote_control:state}}));
    await page.goto('http://127.0.0.1:9137/preview/');
    await page.getByRole('button',{name:'Open conversations',exact:true}).click();
    await page.getByRole('button',{name:'Open settings',exact:true}).click();
    if(await page.locator('#accounts-section > h3 .settings-toggle').getAttribute('aria-expanded')!=='true')await page.locator('#accounts-section > h3 .settings-toggle').click();if(await page.locator('#app-pairing-section .settings-toggle').getAttribute('aria-expanded')!=='true')await page.locator('#app-pairing-section .settings-toggle').click();await page.getByRole('button',{name:'Manage remote connection',exact:true}).click();
    await page.locator('#remote-control-name-warning').waitFor({state:'visible'});
    assert.match(await page.locator('#remote-control-name-warning').textContent(),/without a custom/);
    assert.match(await page.locator('#remote-control-policy-warning').textContent(),/was downgraded to read-only/);
    assert.match(await page.locator('#remote-control-note').textContent(),/Not every relay/);
    assert.match(await page.locator('#remote-control-note').textContent(),/adds no check of its own/);
    // The config watch is gone (0.3.6): no findings box and no Mark reviewed button.
    assert.equal(await page.locator('#remote-control-findings').count(),0);
    assert.equal(await page.locator('#remote-control-review').count(),0);
    assert.equal(await page.locator('#remote-control-start').isVisible(),false);
    state = {...state,name_warning:'<img src=x onerror=alert(1)>',policy_warning:''};
    await page.getByRole('button',{name:'Close remote connection',exact:true}).click();
    await page.getByRole('button',{name:'Open conversations',exact:true}).click();
    await page.getByRole('button',{name:'Open settings',exact:true}).click();
    if(await page.locator('#accounts-section > h3 .settings-toggle').getAttribute('aria-expanded')!=='true')await page.locator('#accounts-section > h3 .settings-toggle').click();if(await page.locator('#app-pairing-section .settings-toggle').getAttribute('aria-expanded')!=='true')await page.locator('#app-pairing-section .settings-toggle').click();await page.getByRole('button',{name:'Manage remote connection',exact:true}).click();
    await page.waitForFunction(() => document.querySelector('#remote-control-name-warning').textContent.startsWith('<img'));
    assert.equal(await page.locator('#remote-control-name-warning img').count(),0);
    assert.equal(await page.locator('#remote-control-policy-warning').isVisible(),false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);

    // A stop that fails: the worker answers 409 and keeps the state "error" with the choice off.
    const stopMessage = 'The host did not stop.';
    const posts = [];
    let stops = false;
    await page.route('**/remote-control/stop', route => {
      posts.push('stop');
      state = {...state,enabled:false,state:stops?'off':'error',message:stops?'Remote Control is off.':stopMessage};
      return route.fulfill(stops ? {json:{ok:true,remote_control:state}}
        : {status:409,json:{ok:false,error:stopMessage,remote_control:state}});
    });
    await page.route('**/remote-control/start', route => {
      posts.push('start');
      state = {...state,enabled:true,state:'starting',message:'Starting…'};
      return route.fulfill({json:{ok:true,remote_control:state}});
    });
    const turnOff = page.locator('#remote-control-stop');
    const status = page.locator('#remote-control-status');
    await turnOff.click();
    await status.filter({hasText:stopMessage}).waitFor();
    assert.equal(await turnOff.isVisible(),true,'Turn off stays after a failed stop');
    assert.equal(await page.locator('#app-pairing-off').evaluate(button => button.hidden),false);
    assert.equal(await page.locator('#app-pairing-status').textContent(),stopMessage);
    assert.equal(await page.evaluate(() => document.body.dataset.connection),'error');
    for (const place of ['#remote-status-summary','#connection-title','#app-pairing-section .settings-status'])
      assert.doesNotMatch(await page.locator(place).textContent(),/\boff\b/i,`${place} does not say off`);
    // A stop that works then shows Off and hides the button.
    stops = true;
    await turnOff.click();
    await status.filter({hasText:/^Off\./}).waitFor();
    assert.equal(await turnOff.isVisible(),false);
    assert.deepEqual(posts,['stop','stop']);

    // Retry connection sends only the start.
    posts.length = 0;
    state = {...state,enabled:true,state:'error',message:'No connection.'};
    await page.evaluate(() => pollConnection());
    await page.getByRole('button',{name:'Retry connection',exact:true}).click();
    await status.filter({hasText:'Starting…'}).waitFor();
    assert.deepEqual(posts,['start']);
    assert.deepEqual(errors,[]);
    console.log('PASS: remote-control name failure, observed downgrade, honest fallback note, no config-watch findings, safe narrow-screen rendering, a failed stop that keeps Turn off, and a retry that only starts.');
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1;});
