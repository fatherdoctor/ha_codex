// Remote-control status warnings against a disposable worker fixture, never a relay.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const path = require('node:path');

// The sentence that takes the place of the raw active-writer error, and the one a host that does not stop in time.
const PHONE_HAS_CHAT = 'Remote Control has this chat.';
const PHONE_NOT_STOPPED = 'Codex did not stop in time. Remote Control may still be working in this chat. Your message is kept.';

async function checkPhoneHolds(browser) {
  const port = 9140;
  const url = `http://127.0.0.1:${port}/preview/`;
  const fixture = spawn(process.env.PYTHON || 'python', [path.join(__dirname, 'web_fixture.py')], {
    stdio: 'ignore',
    env: {...process.env, ADDON_VERSION: '0.6.0-beta.1', CODEX_FIXTURE_PORT: String(port)},
  });
  let failure;
  fixture.on('error', error => { failure = error; });
  fixture.on('exit', code => { failure ||= new Error(`Phone-holds fixture exited with ${code}`); });
  // From here on the fixture is ended whatever happens: one that stays keeps this test, and its job, from ending.
  try {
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
    // The worker's own route runs, against a stand-in host that notes its steps.
    const open = async slowStop => (await fetch(`${url}fixture/phone-holds`, {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({slow_stop:slowStop})})).json();
    /** Wait until the host has this state, with the saved choice still on; return the steps that led there. */
    const stepsUntil = async state => {
      let found;
      for (let attempt = 0; attempt < 40; attempt++) {
        found = await (await fetch(`${url}fixture/phone-holds`)).json();
        if (found.state === state) break;
        await new Promise(done => setTimeout(done, 250));
      }
      assert.equal(found.state, state, 'the state of the host');
      assert.equal(found.enabled, true, 'the saved choice is still on');
      return found.steps;
    };
    const opened = await open(false);
    assert.ok(opened.ok);
    await page.goto(url);
    await page.evaluate(id => selectChat(id), opened.task_id);
    // 1. The sentence with the kept message, in place of the raw error, with the price beside the button.
    const note = page.locator('.phone-holds');
    await note.waitFor({state:'visible'});
    assert.equal(await note.locator('.phone-holds-sentence').textContent(), PHONE_HAS_CHAT);
    assert.match(await note.locator('.phone-holds-price').textContent(), /^Remote Control is cut off until the host is back/);
    const messages = await page.locator('#messages').textContent();
    assert.ok(messages.includes(opened.message), 'the kept message stands in the chat');
    assert.ok(!messages.includes('active writer'), 'the raw error is nowhere');
    // 2. The button when the phone is idle: the message is answered, the host is back, the choice is still on.
    await note.getByRole('button', {name:'Take back', exact:true}).click();
    await page.locator('#messages .answer').filter({hasText:`Preview response: ${opened.message}`}).waitFor();
    assert.equal(await note.count(), 0, 'the note is gone');
    assert.equal(await page.locator('#messages .message.user').count(), 1, 'the kept message stands in the chat once');
    assert.deepEqual(await stepsUntil('ready'), ['stop', 'answer', 'start'], 'stop, then the message, then the host again');
    // 3. A host that does not stop in time: the page says so and keeps the message. The worker sends nothing and does
    // not start the host by itself, since that host may still run (test_remote_paused.py has the same rule).
    const second = await open(true);
    await page.evaluate(id => selectChat(id), second.task_id);
    const secondNote = page.locator('.phone-holds');
    await secondNote.waitFor({state:'visible'});
    await secondNote.getByRole('button', {name:'Take back', exact:true}).click();
    await page.locator('#error').filter({hasText:PHONE_NOT_STOPPED}).waitFor();
    await page.waitForTimeout(1000); // A step that came after the refusal would show by now.
    assert.deepEqual(await stepsUntil('error'), ['slow stop'],
      'no message is sent and no host is started while Remote Control may still work');
    assert.ok((await page.locator('#messages').textContent()).includes(second.message), 'the message is kept');
    assert.equal(await secondNote.isVisible(), true, 'the note stays while the message is kept');
    assert.deepEqual(errors, []);
    await page.close();
    console.log('PASS: the phone-held sentence with the kept message, Take back in order with the choice still on, '
      + 'and a host that does not stop in time.');
  } finally {
    fixture.kill('SIGINT');
  }
}

/**
 * Text typed while the reply to Save name is held stays, stays unsaved, and is saved before Turn on starts the host.
 * With REMOTE_CONTROL_SHOTS set to a folder, the window after the reply is saved there as a picture.
 */
async function checkHeldNameSave(browser) {
  const shots = process.env.REMOTE_CONTROL_SHOTS;
  const cases = [
    {label:'unchanged', posts:['Lake house','start']},
    {label:'typed-after', later:'Boat house', posts:['Lake house','Boat house','start']},
    {label:'restart-needed', later:'Boat house', restart:true, posts:['Lake house','Boat house','start']},
    {label:'turn-on-while-held', later:'Boat house', turnOnWhileHeld:true, posts:['Lake house','Boat house','start']},
  ];
  for (const viewport of [{width:390,height:844},{width:1280,height:800}]) for (const row of cases) {
    const label = `${row.label}-${viewport.width}`;
    const page = await browser.newPage({viewport});
    try {
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      const posts = [];
      let remote = {enabled:false,available:true,state:'off',configured_name:'Home Assistant',log:[]};
      let release;
      const held = new Promise(done => { release = done; });
      await page.route('**/remote-control', route => route.fulfill({json:{ok:true,remote_control:remote}}));
      await page.route('**/remote-control/name', async route => {
        const {name} = route.request().postDataJSON();
        posts.push(name);
        if (posts.length === 1) await held;
        remote = {...remote,configured_name:name};
        const notice = row.restart ? 'The name is saved. It shows here after the app restarts.' : 'The name is saved.';
        await route.fulfill({json:{ok:true,remote_control:remote,notice}});
      });
      await page.route('**/remote-control/start', route => {
        posts.push('start');
        remote = {...remote,enabled:true,state:'ready'};
        return route.fulfill({json:{ok:true,remote_control:remote}});
      });
      await page.goto('http://127.0.0.1:9137/preview/');
      await page.evaluate(() => openConnection());
      await page.waitForFunction(() => document.querySelector('#remote-control-name').value === 'Home Assistant');
      const input = page.locator('#remote-control-name');
      const save = page.locator('#remote-control-name-save');
      const turnOn = page.locator('#remote-control-start');
      const note = page.locator('#remote-control-name-note');
      const expected = row.later || 'Lake house';

      await input.fill('Lake house');
      const sent = page.waitForRequest('**/remote-control/name');
      await save.click();
      await sent;
      if (row.later) await input.fill(row.later);
      if (row.turnOnWhileHeld) await turnOn.click();
      await page.evaluate(() => pollConnection());
      assert.equal(await input.inputValue(), expected, `${label}: a status poll keeps the text during the save`);
      const saveLocked = await save.isDisabled();
      assert.deepEqual(posts, ['Lake house'], `${label}: nothing else is sent before the reply`);
      release();

      if (!row.turnOnWhileHeld) {
        await note.filter({hasText:/saved/i}).waitFor();
        if (shots) await page.screenshot({path:path.join(shots, `save-name-${label}.png`)});
        assert.equal(await input.inputValue(), expected, `${label}: the reply keeps the text`);
        await page.evaluate(() => pollConnection());
        assert.equal(await input.inputValue(), expected, `${label}: a status poll keeps the text after the reply`);
        const words = await note.textContent();
        assert.equal(/not saved/.test(words), Boolean(row.later), `${label}: the note tells of unsaved text only when there is some`);
        assert.ok(words.includes('Lake house'), `${label}: the note says which name was saved`);
        if (row.restart) assert.match(words, /after the app restarts/, `${label}: the restart instruction stays`);
        assert.equal(await save.isDisabled(), false, `${label}: Save name works again after the reply`);
        await turnOn.click();
      }
      await page.waitForFunction(() => document.querySelector('#remote-control-name').disabled);
      assert.deepEqual(posts, row.posts, `${label}: the text in the field is saved before the start`);
      assert.equal(await input.inputValue(), expected, `${label}: the host starts with the text in the field`);
      assert.equal(saveLocked, true, `${label}: a status poll does not open Save name during the save`);
      assert.deepEqual(errors, []);
    } finally {
      await page.close();
    }
  }
  console.log('PASS: text typed during a held Save name stays unsaved in the field and is saved before Turn on.');
}
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_EXECUTABLE});
  try {
    await checkHeldNameSave(browser);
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

    // Signed out with the choice still on: the window says to sign in, and not that Remote Control is off.
    const signInMessage = "The ChatGPT app can't reach this house since Tuesday. Sign in to Codex again, then turn Remote Control off and on.";
    state = {...state,enabled:true,state:'error',down_reason:'signed_out',message:signInMessage};
    await page.evaluate(() => pollConnection());
    await status.filter({hasText:signInMessage}).waitFor();
    assert.equal(await status.isVisible(),true);
    assert.equal(await turnOff.isVisible(),true,'the choice is still on');
    assert.equal(await page.evaluate(() => document.body.dataset.connection),'error');
    assert.deepEqual(errors,[]);
    console.log('PASS: remote-control name failure, observed downgrade, honest fallback note, no config-watch findings, safe narrow-screen rendering, a failed stop that keeps Turn off, a retry that only starts, and a sign-out that says to sign in.');
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1;});
