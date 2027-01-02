// Synthetic schedule editor (opened from a chat's menu and from Settings) against the disposable web fixture.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
// The page's clock stands at Wednesday noon in Chicago, the home's zone in this test, four days before the clocks
// change there. In the browser's own zone it is Thursday already, so a time worked out in the wrong zone shows.
const NOW = Date.parse('2027-03-10T12:00:00-06:00');
const seconds = (text) => Date.parse(text) / 1000;
const TODAY_7 = seconds('2027-03-10T07:00:00-06:00'), TOMORROW_7 = seconds('2027-03-11T07:00:00-06:00');
(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    for (const width of [390, 1100]) {
      const page = await browser.newPage({viewport:{width,height:844},timezoneId:'Asia/Tokyo'});
      await page.clock.setFixedTime(new Date(NOW));
      const errors=[]; page.on('pageerror', e=>errors.push(e.message));
      let schedules=[], runs=[], created, edits=0, refusal='', approvedRevision, reads=0, newer=0;
      const stamp=()=>`revision-${++newer}`;
      await page.route('**/schedules**', async route => {
        const req=route.request(), path=new URL(req.url()).pathname.replace('/preview/','');
        if (path.startsWith('assets/')) return route.continue();
        const data=req.postDataJSON();
        if (req.method()==='GET') { reads++; return route.fulfill({json:{ok:true,timezone:'America/Chicago',schedules,runs}}); }
        if (refusal) return route.fulfill({status:400,json:{ok:false,error:refusal}});
        // The worker checks the revision a change carries against the saved row, and refuses an older one.
        const stale=()=>data.revision!==undefined&&data.revision!==schedules[0].revision&&route.fulfill(
          {status:409,json:{ok:false,error:'This schedule changed since you opened it. Open the changed schedule again before changing it.'}});
        if (path==='schedules') { created=data; schedules=[{...data,id:'sample',approved:true,enabled:true,revision:'revision-one',next_due:TOMORROW_7}]; if(data.spec.kind==='once') schedules[0].spec={kind:'once',at:seconds(data.spec.at+'-06:00')}; }
        else if(req.method()==='PATCH') { if(stale()) return; edits++; schedules=[{...schedules[0],...data,revision:stamp(),approved:true,enabled:true}]; }
        else if(path.endsWith('/pause')) { if(stale()) return; schedules[0].enabled=false; schedules[0].revision=stamp(); }
        else if(path.endsWith('/resume')) { if(stale()) return; schedules[0].enabled=true; schedules[0].revision=stamp(); }
        else if(path.endsWith('/approve')) { approvedRevision=data.revision; schedules[0].approved=true; schedules[0].enabled=true; }
        else if(path.endsWith('/delete')) { if(stale()) return; schedules=[]; }
        return route.fulfill({json:{ok:true}});
      });
      /** On a phone the chat list slides over the chat; open it unless it is open already. */
      async function openList() {
        const conversations=page.getByRole('button',{name:'Open conversations',exact:true});
        const listOpen=await page.evaluate(()=>document.body.classList.contains('sidebar-open'));
        if(await conversations.isVisible() && !listOpen) await conversations.click();
      }
      async function openSettings() {
        if(await page.evaluate(()=>document.querySelector('#settings').open)) await page.locator('#close-settings').click();
        await openList();
        await page.getByRole('button',{name:'Open settings',exact:true}).click();
        // Settings sections start collapsed; a section stays open once opened.
        const toggle=page.locator('#scheduled-work .settings-toggle');
        if(await toggle.getAttribute('aria-expanded')==='false') await toggle.click();
      }
      await page.goto('http://127.0.0.1:9137/preview/');
      await page.waitForFunction(() => typeof state !== 'undefined' && document.querySelector('.chat-row'));
      await page.evaluate(() => {
        state.task = {task_id:'synthetic-source',status:'completed',task_source:'lead',turns:[
          {turn_id:'first',message:'Lead request',task_source:'lead'},
          {turn_id:'second',message:'Human continuation'},
          {turn_id:'third',message:'Scheduled request',task_source:'schedule'}]}; renderTask(true);
      });
      // A chat the removed lead channel started shows no lead label; the scheduled run keeps its label.
      assert.deepEqual(await page.locator('.task-source').allTextContents(), ['Scheduled run']);
      // The schedule editor names no lead runs, and nothing on the page names the lead agent.
      assert.doesNotMatch(await page.locator('#schedule-advanced').textContent(), /lead/i);
      assert.doesNotMatch(await page.locator('body').innerText(), /started by lead|lead agent/i);

      const chatId=await page.locator('.chat-row [data-menu-for]').first().getAttribute('data-menu-for');
      const editor=page.locator('#schedule-dialog');
      const save=page.locator('#schedule-save');
      const more=page.locator('#schedule-advanced');
      const titleMenu=page.locator('.title-menu:visible');
      const chosen=()=>page.evaluate(()=>document.querySelector('[name="schedule-when"]:checked')?.value||'');
      const choice=(name)=>editor.getByRole('radio',{name,exact:true});
      async function openMore() { if(!(await more.evaluate(d=>d.open))) await more.locator('summary').click(); }
      async function closeEditor() {
        await editor.getByRole('button',{name:'Close schedule',exact:true}).click();
        await editor.waitFor({state:'hidden'});
      }
      /** Save from a chat: the editor stays open and confirms the save in place of the form, until Close. */
      async function done() {
        await save.click();
        const close=editor.getByRole('button',{name:'Close',exact:true});
        await close.waitFor({state:'visible'});
        assert.equal(await page.locator('#schedule-form').isVisible(),false);
        await close.click();
        await editor.waitFor({state:'hidden'});
      }
      async function openChat() {
        await page.evaluate(id=>selectChat(id),chatId);
        await page.waitForFunction(id=>state.id===id&&state.task&&!state.loading,chatId);
      }
      /** Schedule in the menu of the open chat's title row. */
      async function openFromTitle() {
        await openChat();
        await titleMenu.click();
        await page.locator('#chat-menu').getByRole('menuitem',{name:'Schedule',exact:true}).click();
        await editor.waitFor({state:'visible'});
      }

      // A new chat has no menu button; an open chat has one, with the menu of the chat list.
      assert.equal(await titleMenu.count(),0);
      await openChat();
      assert.equal(await titleMenu.count(),1);
      await titleMenu.click();
      // A refresh of the list leaves the menu open.
      await page.evaluate(()=>loadList());
      assert.deepEqual(await page.locator('#chat-menu [role=menuitem]:visible').evaluateAll(items=>items.map(i=>i.dataset.action).filter(a=>a!=='close')),
        ['rename','pin','share','schedule','select','archive','delete']);
      // The focus returns to the button after a window of the menu closes.
      await page.locator('#chat-menu [data-action="rename"]').click();
      await page.locator('#rename-cancel').click();
      await page.waitForFunction(()=>document.activeElement.classList.contains('title-menu'));

      // The menu of the chat list opens the same editor.
      await openList();
      await page.locator(`.chat-row:has([data-menu-for="${chatId}"])`).hover();
      await page.locator(`[data-menu-for="${chatId}"]`).click();
      await page.locator('#chat-menu').getByRole('menuitem',{name:'Schedule',exact:true}).click();
      await editor.waitFor({state:'visible'});
      assert.equal(await more.evaluate(d=>d.open),false);
      assert.equal(await page.locator('#schedule-name').isVisible(),false);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await closeEditor();

      // What a new schedule sends for each choice, and the next run it names in the home's zone.
      const pick=async(name,time)=>{ await choice(name).check(); await page.locator('#schedule-time').fill(time); };
      for (const [label,press,spec,next] of [
        ['as it opens',async()=>{},{kind:'cron',expression:'0 7 * * *'},'tomorrow at 7:00 AM'],
        ['Weekdays',()=>pick('Weekdays','22:30'),{kind:'cron',expression:'30 22 * * 1-5'},'today at 10:30 PM'],
        ['Every week',async()=>{ await pick('Every week','09:00'); await page.locator('#schedule-weekday').selectOption({label:'Sunday'}); },
          {kind:'cron',expression:'0 9 * * 0'},'Sun, Mar 14 at 9:00 AM'],
        ['Once',async()=>{ await pick('Once','09:00'); await page.locator('#schedule-date').fill('2027-03-12'); },
          {kind:'once',at:'2027-03-12T09:00:00'},'Fri, Mar 12 at 9:00 AM'],
        // The offered number of minutes, saved untouched, is an interval that stays inside the day's 24 runs.
        ['every N minutes, as offered',async()=>{ await openMore(); await page.locator('#schedule-kind').selectOption('minutes'); },
          {kind:'interval',seconds:3600},''],
        ['every N hours',async()=>{ await openMore(); await page.locator('#schedule-kind').selectOption('hours'); await page.locator('#schedule-value').fill('2'); },
          {kind:'interval',seconds:7200},''],
        ['a cron line',async()=>{ await openMore(); await page.locator('#schedule-kind').selectOption('cron'); await page.locator('#schedule-value').fill('0 */4 * * *'); },
          {kind:'cron',expression:'0 */4 * * *'},''],
        ['back to a choice',async()=>{ await openMore(); await page.locator('#schedule-kind').selectOption('cron'); await choice('Every day').check(); },
          {kind:'cron',expression:'0 7 * * *'},'tomorrow at 7:00 AM'],
      ]) {
        schedules=[]; created=undefined;
        await openFromTitle();
        const [title,first]=await page.evaluate(()=>[state.task.title,state.task.turns[0].message]);
        await press();
        assert.equal(await page.locator('#schedule-next').textContent(),next&&`Next run: ${next}`,label);
        await done();
        assert.deepEqual(created,{name:title.slice(0,80),prompt:first,mode:'default',spec,model:null,chat_id:chatId},label);
      }

      // What a saved timing shows, and that a save with no change gives it back as it was.
      const base={id:'sample',name:'Sample schedule',prompt:'Inspect sample.',mode:'default',model:null,chat_id:chatId,approved:true,enabled:true,revision:'one',next_due:TOMORROW_7};
      for (const [spec,when,open] of [
        [{kind:'cron',expression:'5 7 * * *'},'daily',false],
        [{kind:'cron',expression:'0 9 * * 1-5'},'weekdays',false],
        [{kind:'cron',expression:'0 9 * * 7'},'weekly',false],
        [{kind:'once',at:seconds('2027-03-12T09:00:30-06:00')},'once',false],
        [{kind:'cron',expression:'*/20 * * * *'},'',true],
        [{kind:'cron',expression:'0 9 * * 1,3'},'',true],
        [{kind:'interval',seconds:3600},'',true],
        [{kind:'interval',seconds:90},'',true],
      ]) {
        const label=JSON.stringify(spec);
        schedules=[{...base,spec}]; edits=0;
        await openFromTitle();
        assert.equal(await chosen(),when,label);
        assert.equal(await more.evaluate(d=>d.open),open,label);
        assert.equal(await page.locator('#schedule-value').isVisible(),open,label);
        await done();
        assert.equal(edits,1,label); assert.deepEqual(schedules[0].spec,spec,label);
      }

      // More options: the name, the model, the permissions and a new chat for each run go with the save.
      await openFromTitle();
      await openMore();
      await page.locator('#schedule-chat').selectOption('');
      await page.locator('#schedule-model').selectOption({index:1});
      const model=await page.locator('#schedule-model').inputValue();
      await page.locator('#schedule-mode').selectOption('read-only');
      // A refused field opens More options, so the browser can point at it.
      await page.locator('#schedule-name').fill('');
      await more.locator('summary').click();
      await save.click();
      await page.locator('#schedule-name').waitFor({state:'visible'});
      await page.locator('#schedule-name').fill('Another name');
      // A refused save stays in the editor and says why.
      refusal='Sample refusal.';
      await save.click();
      await page.locator('#schedule-error').getByText(refusal,{exact:true}).waitFor();
      refusal='';
      await done();
      const {name,mode,model:savedModel,chat_id}=schedules[0];
      assert.deepEqual({name,mode,model:savedModel,chat_id},{name:'Another name',mode:'read-only',model,chat_id:''});

      // A chat that a schedule started opens that schedule; pause, its runs and delete are under More options.
      runs=[{created:TODAY_7,status:'completed',task_id:chatId,schedule_id:'sample',error:''}];
      await openFromTitle();
      assert.equal(await page.locator('#schedule-chat').inputValue(),'');
      await openMore();
      assert.equal(await page.locator('#schedule-own-runs a').count(),1);
      await page.locator('#schedule-toggle').click();
      await page.locator('#schedule-toggle').getByText('Resume',{exact:true}).waitFor();
      assert.equal(schedules[0].enabled,false);
      await page.locator('#schedule-toggle').click();
      await page.locator('#schedule-toggle').getByText('Pause',{exact:true}).waitFor();
      await page.locator('#schedule-delete').click();
      await editor.waitFor({state:'hidden'});
      assert.deepEqual(schedules,[]);

      // A pinned chat whose run has left the run list (it keeps five for each schedule) still finds the schedule that
      // opened it. A schedule made from the chat comes first, and a deleted schedule gives a new one.
      const logged=runs, oldRunUrl=`**/tasks/${chatId}`;
      const oldRun=await page.evaluate(async id=>(await api(`tasks/${id}`)).task,chatId);
      await page.route(oldRunUrl, route=>route.request().method()==='GET'
        ? route.fulfill({json:{ok:true,task:{...oldRun,pinned:true,task_source:'schedule',schedule_id:'sample'}}}) : route.fallback());
      runs=[1,2,3,4,5].map(day=>({created:TODAY_7-day*86400,status:'completed',task_id:`newer-run-${day}`,schedule_id:'sample',error:''}));
      const origin={...base,chat_id:'',spec:{kind:'cron',expression:'0 7 * * *'}};
      for (const [label,listed,id] of [
        ['its schedule is listed',[origin],'sample'],
        ['another schedule was made from the chat',[origin,{...origin,id:'own',chat_id:chatId}],'own'],
        ['its schedule was deleted',[],''],
        ['its schedule was deleted and another is listed',[{...origin,id:'unrelated'}],''],
      ]) {
        schedules=listed; edits=0; created=undefined;
        await openFromTitle();
        assert.equal(await page.locator('#schedule-id').inputValue(),id,label);
        assert.equal(await page.locator('#schedule-title').textContent(),id?'Edit schedule':'Schedule this chat',label);
        await done();
        assert.deepEqual([edits,created?.chat_id],id?[1,undefined]:[0,chatId],label);
      }
      await page.unroute(oldRunUrl);
      runs=logged;

      // The line under "When?" promises a next run only for a schedule that is on, also right after the button.
      const line=()=>page.locator('#schedule-next').textContent();
      const runsNext=/^Next run/, afterSave=/after you save/i;
      for (const [label,state,first,then,second] of [
        ['on',{approved:true,enabled:true},runsNext,'Resume',afterSave],
        ['paused',{approved:true,enabled:false},afterSave,'Pause',runsNext],
        ['a proposal',{approved:false,enabled:false},afterSave,'Pause',runsNext],
      ]) {
        schedules=[{...base,...state,spec:{kind:'cron',expression:'0 7 * * *'}}];
        await openFromTitle();
        assert.match(await line(),first,label);
        await openMore();
        await page.locator('#schedule-toggle').click();
        await page.locator('#schedule-toggle').getByText(then,{exact:true}).waitFor();
        assert.match(await line(),second,`${label}, after the button`);
        await closeEditor();
      }

      // A half-typed year has no next run and throws nothing; typing on gives one.
      schedules=[];
      await openFromTitle();
      await choice('Once').check();
      for (const [date,next] of [['0002-03-12',false],['2030-03-12',true]]) {
        await page.locator('#schedule-date').fill(date);
        assert.equal(runsNext.test(await line()),next,date);
        assert.deepEqual(errors,[],date);
      }
      await closeEditor();

      // The summary names the destination. With a chat selected, it and More options both say when a run opens a new one.
      await page.route('**/tasks/sample-moved', route=>route.fulfill({json:{ok:true,task:{task_id:'sample-moved',title:'Sample newer chat',turns:[]}}}));
      const fallback=/cannot continue.*new chat/i;
      for (const [label,saved,selected,answers,fallsBack] of [
        ['the current chat',chatId,chatId,'Answers come to this chat',true],
        ['another chat','sample-moved','sample-moved','Answers come to another chat',true],
        ['a new chat per run',chatId,'','Each run opens a new chat',false],
      ]) {
        schedules=[{...base,spec:{kind:'cron',expression:'0 7 * * *'},chat_id:saved}];
        await openFromTitle();
        if (selected!==saved) { await openMore(); await page.locator('#schedule-chat').selectOption(selected); }
        assert.equal(await page.locator('#schedule-answers').innerText(),answers,label);
        const summary=await page.locator('#schedule-answers-note').innerText();
        assert.equal(fallback.test(summary),fallsBack,`${label}: ${summary}`);
        assert.doesNotMatch(summary,/never/i,label);
        await openMore();
        const details=await page.locator('#schedule-chat-note').innerText();
        assert.equal(fallback.test(details),fallsBack,`${label}, More options: ${details}`);
        await closeEditor();
      }

      // A schedule that moved on from the open chat does not promise its answers there, also after a pause.
      schedules=[{...base,spec:{kind:'cron',expression:'0 7 * * *'},chat_id:'sample-moved'}];
      await openFromTitle();
      assert.equal(await page.locator('#schedule-answers').textContent(),'Answers come to another chat');
      await openMore();
      await page.locator('#schedule-toggle').click();
      await page.locator('#schedule-toggle').getByText('Resume',{exact:true}).waitFor();
      assert.equal(await page.locator('#schedule-answers').textContent(),'Answers come to another chat');
      await closeEditor();

      // The list: the timing, the last and the next run in the home's zone, and who set it.
      await page.route('**/tasks/sample-gone', route=>route.fulfill({status:404,json:{ok:false,error:'task not found'}}));
      const daily={kind:'cron',expression:'0 7 * * *'};
      runs=[{created:TODAY_7,status:'completed',task_id:chatId,schedule_id:'own',error:''},
            {created:TODAY_7-86400,status:'stopped_early',task_id:chatId,schedule_id:'fresh',error:''}];
      schedules=[{...base,id:'own',name:'<img src=x onerror=alert(1)> Own',spec:daily},
                 {...base,id:'fresh',name:'Fresh',spec:{kind:'cron',expression:'0 9 * * 1-5'},chat_id:'',enabled:false},
                 {...base,id:'gone',name:'Gone',spec:{kind:'interval',seconds:7200},chat_id:'sample-gone'},
                 {...base,id:'wakeup',name:'Wakeup',spec:{kind:'once',at:TOMORROW_7},author:'codex'}];
      await openSettings();
      const row=(text)=>page.locator('#schedule-list .schedule-row').filter({hasText:text});
      await row('Wakeup').waitFor();
      assert.equal(await page.locator('#schedule-list img').count(),0);
      for (const [text,lines,linked] of [
        ['Own',['Every day at 7:00 AM','Last run: Today, 7:00 AM. Done.','Next run: Tomorrow, 7:00 AM'],true],
        ['Fresh',['Weekdays at 9:00 AM','Last run: Yesterday, 7:00 AM.','Paused'],true],
        ['Gone',['Every 2 hours','No runs yet.','Next run: Tomorrow, 7:00 AM'],false],
        ['Wakeup',['Once: Tomorrow, 7:00 AM','Set by Codex'],true],
      ]) {
        const shown=await row(text).innerText();
        for (const line of lines) assert.ok(shown.includes(line),`${text}: ${line} in ${shown}`);
        assert.equal(await row(text).locator('.schedule-name a').count(),linked?1:0,text);
        assert.equal(await row(text).getByRole('button').count(),3,`${text}: Edit, Pause and Delete`);
      }
      assert.equal((await page.locator('#schedule-list').innerText()).match(/Set by Codex/g).length,1);
      // Edit opens the editor on top of Settings; a schedule whose chat is gone does not promise its answers there.
      await row('Gone').getByRole('button',{name:'Edit',exact:true}).click();
      await editor.waitFor({state:'visible'});
      await page.waitForFunction(()=>document.querySelector('#schedule-chat option').dataset.gone);
      assert.equal(await page.locator('#schedule-chat').inputValue(),'sample-gone');
      assert.notEqual(await page.locator('#schedule-answers').textContent(),'Answers come to this chat');
      await closeEditor();
      // From Settings, "this chat" is the open chat only.
      for (const [open,answers] of [[chatId,'Answers come to this chat'],[null,'Answers come to another chat']]) {
        await page.evaluate(id=>selectChat(id),open);
        await openSettings();
        await row('Own').getByRole('button',{name:'Edit',exact:true}).click();
        await editor.waitFor({state:'visible'});
        assert.equal(await page.locator('#schedule-answers').textContent(),answers);
        await closeEditor();
      }
      // The name closes Settings and opens the chat: the schedule's own, or the last run's.
      for (const text of ['Own','Fresh']) {
        await page.evaluate(()=>selectChat(null));
        await openSettings();
        await row(text).locator('.schedule-name a').click();
        await page.waitForFunction(id=>state.id===id&&!document.querySelector('#settings').open,chatId);
      }

      // The editor keeps the revision it opened with, also after a background refresh: a rename from before a
      // newer change is refused, the draft stays, and a fresh request works. The list sends the revision it shows.
      schedules=[{...base,spec:daily}];
      await openFromTitle();
      await openMore();
      await page.locator('#schedule-name').fill('An older rename');
      // Another window pauses the schedule; a background read brings the newer row, and the editor keeps its own.
      schedules[0].enabled=false; schedules[0].revision='newer-pause';
      const seen=reads;
      await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
      for (let wait=0; wait<100 && reads===seen; wait++) await page.waitForTimeout(20);
      assert.ok(reads>seen,'the background read reached the newer row');
      await save.click();
      await page.locator('#schedule-error').getByText(/changed since you opened it/i).waitFor();
      assert.equal(await page.locator('#schedule-name').inputValue(),'An older rename');
      assert.equal(schedules[0].enabled,false,'the newer pause stays');
      await closeEditor();
      // A fresh request, opened on the changed schedule, works.
      await openFromTitle();
      await openMore();
      await page.locator('#schedule-name').fill('An older rename');
      await done();
      assert.equal(schedules[0].name,'An older rename');
      assert.equal(schedules[0].enabled,true);
      // The list: a delete from before the newer change is refused, the row stays, and a fresh delete works.
      schedules=[{...base,spec:daily}];
      await openSettings();
      schedules[0].revision='newer-prompt';
      await row('Sample schedule').getByRole('button',{name:'Delete',exact:true}).click();
      await page.locator('#schedule-result').getByText(/changed since you opened it/i).waitFor();
      assert.equal(await row('Sample schedule').count(),1,'the row stays');
      await openSettings();  // Closing and opening reads the newer row again, so the buttons carry its revision.
      await row('Sample schedule').getByRole('button',{name:'Delete',exact:true}).click();
      await row('Sample schedule').waitFor({state:'detached'});
      assert.deepEqual(schedules,[]);

      // A masked prompt cannot be edited from Settings or from the chat: only read, paused or deleted.
      runs=[]; schedules=[{...base,spec:daily,prompt:'Use [redacted]',prompt_redacted:true}];
      await openSettings();
      await page.locator('#schedule-list').getByText('Prompt contains masked credentials.',{exact:false}).waitFor();
      assert.equal(await row('Sample schedule').getByRole('button',{name:'Edit',exact:true}).isDisabled(),true);
      await page.locator('#close-settings').click();
      await openFromTitle();
      assert.equal(await page.locator('#schedule-masked').isVisible(),true);
      assert.equal(await page.locator('#schedule-prompt').isDisabled(),true);
      assert.equal(await choice('Weekdays').isDisabled(),true);
      assert.equal(await save.isDisabled(),true);
      await page.locator('#schedule-delete').click();
      await editor.waitFor({state:'hidden'});
      assert.deepEqual(schedules,[]);

      // A proposal with a masked prompt cannot be approved, in the editor or in the list: only deleted.
      schedules=[{...base,spec:daily,prompt:'Use [redacted]',prompt_redacted:true,author:'codex',approved:false,enabled:false}];
      await openFromTitle();
      assert.equal(await page.locator('#schedule-delete').isVisible(),true);
      assert.equal(await page.locator('#schedule-toggle').isVisible(),false);
      await closeEditor();
      await openSettings();
      await row('Needs your approval').waitFor();
      assert.equal(await row('Needs your approval').getByRole('button',{name:'Approve this proposal',exact:true}).count(),0);
      assert.match(await row('Needs your approval').innerText(),/delete it and make a new one/i);
      await row('Needs your approval').getByRole('button',{name:'Delete',exact:true}).click();
      await row('Needs your approval').waitFor({state:'detached'});
      assert.deepEqual(schedules,[]);

      // An agent proposal must visibly require approval, and its revision accompanies the action.
      const proposed='Inspect sample.\n<b>Report</b> what changed.\n'+'Then check the next sample. '.repeat(40)+'Last line.';
      runs=[{created:TODAY_7,status:'waiting_for_approval',task_id:'sample-task',error:''}];
      schedules=[{...base,prompt:proposed,mode:'read-only',spec:daily,author:'codex',approved:false,enabled:false,revision:'current-proposal'}];
      await openSettings();
      await row('Needs your approval').getByRole('button',{name:'Edit',exact:true}).click();
      await editor.waitFor({state:'visible'});
      assert.equal(await editor.getByText('Needs your approval',{exact:true}).isVisible(),true);
      assert.equal(await save.textContent(),'Save and approve');
      await closeEditor();
      // The row shows the whole prompt before the approval, as plain text with its line breaks and nothing cut off.
      const prompt=row('Needs your approval').locator('.schedule-prompt');
      assert.equal(await prompt.isVisible(),true);
      assert.equal(await prompt.innerText(),proposed);
      assert.equal(await prompt.locator('*').count(),0);
      assert.equal(await prompt.evaluate(p=>p.scrollHeight<=p.clientHeight+1&&p.scrollWidth<=p.clientWidth+1),true);
      await page.locator('#schedule-list').getByRole('button',{name:'Approve this proposal',exact:true}).click();
      await page.locator('#schedule-list').getByRole('button',{name:'Pause',exact:true}).waitFor();
      assert.equal(approvedRevision,'current-proposal');
      assert.match(await page.locator('#schedule-runs').textContent(),/waiting for your approval/i);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await page.locator('#close-settings').click();
      assert.deepEqual(errors,[]);
      await page.close();
      console.log(`PASS ${width}px: the menu in the title row, the schedule editor (four choices, other timings, an unchanged save), next runs in the home's zone, the list, a masked prompt, a proposal, and an old change refused with the draft kept.`);
    }
  } finally {await browser.close();}
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
