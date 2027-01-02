"use strict";
/**
 * Schedules, without rendering stored HTML.
 *
 * A schedule is made and edited in one window, the schedule editor, opened by
 * Schedule in a chat's menu: what to do, when, and Done; the rest is under More
 * options. Settings keeps the list of every schedule, where an agent's proposal
 * is approved. Every time shown or entered is Home Assistant's wall time.
 */
(() => {
  const el = (id) => document.getElementById(id);
  const dialog = el("settings");
  const editor = el("schedule-dialog");
  // While scheduled runs are switched off, the page has no schedule markup at all, and nothing here runs.
  if (!editor) return;
  /** The newest answer of the schedules API: every schedule and the recent runs. */
  let latest = { schedules: [], runs: [] };
  let timer;
  let zone = null;
  let refreshing = false;
  function message(error) {
    el("schedule-result").textContent = String(error.message || error);
  }
  /**
   * The words of the last save that stands above the composer: for which chat, and what. null while none stands.
   * The message box draws its own notice line after every read of the chat and then sends chat-view, so the words
   * of a save are written again after each such draw, alongside any notice the composer already shows.
   */
  let savedWords = null;
  function showSavedWords() {
    if (!savedWords || savedWords.chat !== state.id || dialog.open) return;
    const notice = el("notice");
    if (notice.textContent.includes(savedWords.text)) return;
    notice.textContent = [notice.textContent, savedWords.text].filter(Boolean).join(" ");
    el("notice").hidden = false;
  }
  /**
   * Say that the schedule was saved where the person is: in the Scheduled runs part of Settings while it is open,
   * and on the notice line above the composer while it is closed, as it is when a chat's menu opened the editor.
   */
  function savedNote(text) {
    if (dialog.open) { savedWords = null; return message(text); }
    savedWords = { chat: state.id, text };
    // The menu of a list row opens the editor too; on a phone the list then still lies over the chat and its notice.
    if (!el("scrim").hidden) { sidebar(false); el("menu").focus(); }
    showSavedWords();
  }
  document.addEventListener("chat-view", showSavedWords);
  function node(tag, text, className) {
    const value = document.createElement(tag);
    value.textContent = text;
    if (className) value.className = className;
    return value;
  }
  /** A moment as Home Assistant's wall time, "2027-03-12T09:00"; "" while the time zone is unknown. */
  function localParts(seconds) {
    if (!zone) return "";
    const parts = new Intl.DateTimeFormat("en-CA", {timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).formatToParts(new Date(seconds * 1000));
    const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
    return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}`;
  }
  /**
   * The moment of a wall time, in seconds, as the worker works it out: the first of a repeated time, and null
   * for a time that a clock change skips. Null too for a date that Intl cannot read, and before the year 2000.
   */
  function momentOf(wall) {
    const utc = (text) => Date.parse(`${text}:00Z`) / 1000;
    // Not a number: a year of five digits, half typed. Before 2000: a year of four digits, half typed (0002).
    if (!(utc(wall) >= utc("2000-01-01T00:00"))) return null;
    try {
      // The zone's offset a day before and a day after covers a clock change on the day itself.
      const moments = [-86400, 86400]
        .map((shift) => utc(wall) - (utc(localParts(utc(wall) + shift)) - utc(wall) - shift))
        .filter((moment) => localParts(moment) === wall);
      return moments.length ? Math.min(...moments) : null;
    } catch (error) {
      if (error instanceof RangeError) return null; // The last day of the year 9999: the day after has five digits.
      throw error;
    }
  }
  /** "07:05" as a person says it: "7:05 AM". */
  function clock(time) {
    const [hour, minute] = time.split(":");
    return `${Number(hour) % 12 || 12}:${minute} ${Number(hour) < 12 ? "AM" : "PM"}`;
  }
  /** The day and the time of a moment: ["Today", "7:00 AM"], or ["Fri, Mar 12", "7:00 AM"] for a day further away. */
  function spoken(seconds) {
    const [day, time] = localParts(seconds).split("T");
    const today = localParts(Date.now() / 1000).slice(0, 10);
    const away = (Date.parse(day) - Date.parse(today)) / 86400000;
    const near = { "-1": "Yesterday", 0: "Today", 1: "Tomorrow" }[away];
    const year = day.slice(0, 4) === today.slice(0, 4) ? {} : { year: "numeric" };
    return [near || new Intl.DateTimeFormat("en-US", {timeZone: "UTC", weekday: "short", month: "short", day: "numeric", ...year}).format(new Date(day)), clock(time)];
  }
  function when(seconds) {
    return zone ? spoken(seconds).join(", ") : "Home Assistant time zone unavailable";
  }
  function button(label, action) {
    const value = node("button", label, "subtle");
    value.type = "button";
    value.onclick = async () => {
      value.disabled = true;
      try { await action(); await refresh(); }
      catch (error) { message(error); await readChanged(error); }
      finally { value.disabled = false; }
    };
    return value;
  }
  const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  function describe(spec) {
    const shown = triggerOf(spec);
    if (shown.when === "daily") return `Every day at ${clock(shown.time)}`;
    if (shown.when === "weekdays") return `Weekdays at ${clock(shown.time)}`;
    if (shown.when === "weekly") return `Every ${WEEKDAYS[shown.weekday]} at ${clock(shown.time)}`;
    if (shown.when === "once") return `Once: ${when(spec.at)}`;
    if (shown.kind === "cron") return `Cron line: ${spec.expression}`;
    const [count, unit] = spec.seconds % 86400 === 0 ? [spec.seconds / 86400, "day"] : [Number(shown.value), shown.kind.slice(0, -1)];
    return count === 1 ? `Every ${unit}` : `Every ${count} ${unit}s`;
  }
  /** What comes next for a saved schedule: the worker's next run, a wait for the next day, a pause, or your approval. */
  function nextLine(schedule) {
    if (!schedule.approved) return "Needs your approval";
    if (schedule.next_due == null) return "No next run";
    if (!schedule.enabled) return "Paused";
    return schedule.daily_limit ? "Daily limit reached" : `Next run: ${when(schedule.next_due)}`;
  }
  const RUN_WORDS = {
    reserved: "Starting", queued: "Starting", running: "Working", waiting_for_approval: "Waiting for your approval",
    waiting_for_input: "Waiting for your answer", completed: "Done", failed: "Failed", cancelled: "Stopped",
    interrupted: "Interrupted", stopped_early: "Stopped early: it needed a yes", deferred: "Waiting for the running chat",
  };
  const runWords = (run) => RUN_WORDS[run.status] || run.status.replaceAll("_", " ");
  /** A wakeup Codex set runs without the owner's approval, so the list says who set it. */
  function setByCodex(schedule) {
    return schedule.approved && schedule.author === "codex" ? " · Set by Codex" : "";
  }
  /** Read every schedule and the recent runs, and learn Home Assistant's time zone. */
  async function load() {
    latest = await api("schedules");
    zone = latest.timezone || null;
    // A proposal that waits turns the Settings icon yellow; an edit gives it a new revision, so it counts as new.
    noteAttention("proposals", latest.schedules
      .filter((schedule) => !schedule.approved)
      .map((schedule) => `${schedule.id}:${schedule.revision}`));
    return latest;
  }
  /** Read the schedules when Settings is closed and the page is in view, so a proposal shows on the Settings icon. */
  async function readProposals() {
    if (!dialog.open && !document.hidden) await load().catch(() => {});
  }
  /**
   * Read at once when a chat exchange ends or the page comes back into view, and once a minute as the backstop
   * (a proposal made elsewhere, or by a scheduled run).
   */
  async function watchProposals() {
    await readProposals();
    setTimeout(watchProposals, 60000);
  }
  document.addEventListener("chat-exchange-end", readProposals);
  document.addEventListener("visibilitychange", readProposals);
  /** The schedule a chat belongs to: the one made from it, or else the one that started it. */
  function scheduleOfChat(id) {
    const made = latest.schedules.find((schedule) => schedule.chat_id === id);
    if (made) return made;
    const run = latest.runs.find((item) => item.task_id === id && item.schedule_id);
    return run ? latest.schedules.find((schedule) => schedule.id === run.schedule_id) : undefined;
  }
  function editorError(error) {
    el("schedule-error").textContent = error ? String(error.message || error) : "";
    el("schedule-error").hidden = !error;
    readChanged(error);
  }
  /** After a conflict, read the list again, so the schedule opened next is the changed one. The editor keeps its draft. */
  async function readChanged(error) {
    if (error?.status === 409) await refresh();
  }
  /**
   * How the editor shows a saved timing: one of the four choices under "When?" (when), or else a timing of More
   * options (kind and value). Exactly one of when and kind is set.
   */
  function triggerOf(spec) {
    // Once starts from tomorrow, so its default time is still to come.
    const shown = { when: "", weekday: "1", date: localParts(Date.now() / 1000 + 86400).slice(0, 10), time: "07:00", kind: "", value: "" };
    if (spec.kind === "interval") {
      const hours = spec.seconds % 3600 === 0;
      return { ...shown, kind: hours ? "hours" : "minutes", value: String(spec.seconds / (hours ? 3600 : 60)) };
    }
    if (spec.kind === "once") {
      const [date, time = ""] = localParts(spec.at).split("T");
      return { ...shown, when: "once", date, time };
    }
    const fields = /^(\d{1,2}) (\d{1,2}) \* \* (\*|1-5|[0-7])$/.exec(spec.expression);
    if (!fields) return { ...shown, kind: "cron", value: spec.expression };
    const time = `${fields[2].padStart(2, "0")}:${fields[1].padStart(2, "0")}`;
    if (fields[3] === "*") return { ...shown, when: "daily", time };
    if (fields[3] === "1-5") return { ...shown, when: "weekdays", time };
    return { ...shown, when: "weekly", time, weekday: String(Number(fields[3]) % 7) };
  }
  const choices = [...document.getElementsByName("schedule-when")];
  /** The choice under "When?", or "" while a timing of More options is in use. */
  const chosen = () => choices.find((choice) => choice.checked)?.value || "";
  function choose(value) {
    for (const choice of choices) choice.checked = choice.value === value;
  }
  /**
   * The saved timing in the editor and its fields as first shown; spec is null for a new schedule. off is true
   * for a saved schedule that is paused or not approved: it runs only after a save, which turns it on.
   */
  let saved = { spec: null, fields: "", off: false };
  function timingFields() {
    return JSON.stringify([chosen(), ...["weekday", "date", "time", "kind", "value"].map((name) => el(`schedule-${name}`).value)]);
  }
  /** The timing the editor's fields describe, as the schedules API takes it; an untouched one goes back as saved. */
  function specOfForm() {
    if (saved.spec && saved.fields === timingFields()) return saved.spec;
    const choice = chosen(), kind = el("schedule-kind").value, value = el("schedule-value").value.trim();
    if (choice) {
      const time = /^(\d\d):(\d\d)/.exec(el("schedule-time").value);
      if (!time) throw new Error("Choose a time of day.");
      if (choice === "once") {
        if (!el("schedule-date").value) throw new Error("Choose a date.");
        return { kind: "once", at: `${el("schedule-date").value}T${time[0]}:00` };
      }
      const days = { daily: "*", weekdays: "1-5", weekly: el("schedule-weekday").value }[choice];
      return { kind: "cron", expression: `${Number(time[2])} ${Number(time[1])} * * ${days}` };
    }
    if (kind === "cron") return { kind, expression: value };
    if (!Number.isInteger(Number(value)) || Number(value) < 1) throw new Error("Use a positive whole number of minutes or hours.");
    return { kind: "interval", seconds: Number(value) * (kind === "hours" ? 3600 : 60) };
  }
  /** The next moment of the choice under "When?", in seconds; null when there is none. */
  function nextOfForm() {
    const choice = chosen(), time = el("schedule-time").value.slice(0, 5), now = Date.now() / 1000;
    if (choice === "once") {
      const moment = momentOf(`${el("schedule-date").value}T${time}`);
      return moment > now ? moment : null;
    }
    const day = new Date(`${localParts(now).slice(0, 10)}T00:00:00Z`);
    // Two weeks: a clock change can skip the time on one of the days.
    for (let count = 0; count < 15; count++, day.setUTCDate(day.getUTCDate() + 1)) {
      const weekday = day.getUTCDay();
      if (choice === "weekdays" && (weekday === 0 || weekday === 6)) continue;
      if (choice === "weekly" && weekday !== Number(el("schedule-weekday").value)) continue;
      const moment = momentOf(`${day.toISOString().slice(0, 10)}T${time}`);
      if (moment > now) return moment;
    }
    return null;
  }
  /** Say when the choice under "When?" runs next. A timing of More options has no such line before it is saved. */
  function showNext() {
    const complete = el("schedule-time").value && (chosen() !== "once" || el("schedule-date").value);
    let text = "";
    if (zone && chosen() && complete) {
      const next = nextOfForm();
      text = "This time has passed or does not exist.";
      if (next !== null) {
        const [day, time] = spoken(next);
        text = `${saved.off ? "After you save" : "Next run"}: ${/^To/.test(day) ? day.toLowerCase() : day} at ${time}`;
      }
    }
    el("schedule-next").textContent = text;
  }
  /** The note under a timing's field: how its number counts, and for minutes what a shorter one means. */
  function formatNote(kind) {
    if (kind === "cron")
      return `Numeric minute hour day month weekday in ${zone || "Home Assistant time"}. Missing clock-change minutes are skipped; repeated minutes run once, at the first occurrence.`;
    const counted = "Use a whole number, at least 1. It counts from the time you save.";
    return kind === "minutes"
      ? `${counted} On a 24-hour day, every 60 minutes fits within the 24-run limit. With a shorter interval, the schedule pauses after its 24th run and runs again the next day.`
      : counted;
  }
  /** Show only the fields of the timing in use. */
  function showTrigger() {
    const choice = chosen(), kind = el("schedule-kind").value;
    el("schedule-moment").hidden = !choice;
    el("schedule-weekday-field").hidden = choice !== "weekly";
    el("schedule-date-field").hidden = choice !== "once";
    el("schedule-custom").hidden = !kind;
    el("schedule-value-label").textContent = { minutes: "Minutes", hours: "Hours", cron: "Five cron fields" }[kind] || "";
    el("schedule-format-note").textContent = formatNote(kind);
    showNext();
  }
  /** List the add-on's own model and the models the chat page offers; keep a saved model that is no longer offered. */
  function showModels(selected) {
    const list = el("schedule-model");
    list.replaceChildren();
    const models = [{ id: "", label: "Add-on default" }, ...(state.catalog?.models || [])];
    if (selected && !models.some((model) => model.id === selected)) models.push({ id: selected, label: selected });
    for (const model of models) {
      const option = node("option", model.label); option.value = model.id; list.append(option);
    }
    list.value = selected || "";
  }
  /** The chat whose menu opened the editor; "" when Settings opened it. */
  let openedFrom = "";
  /**
   * The revision of the schedule the editor opened with. It is kept also after a background refresh, and goes with
   * every edit and action of the editor, so a change made from before a newer one is refused and the draft stays.
   */
  let openedRevision = null;
  /** Whether a chat is not "this chat": the one whose menu opened the editor, or the open chat behind Settings. */
  const elsewhere = (id) => Boolean(id) && id !== (openedFrom || state.id);
  /**
   * Where the runs go: the chat the schedule belongs to, or a new chat for each run. The chat to offer is the
   * schedule's own, else the chat whose menu opened the editor. A row of the editor says where the answers come,
   * and a line under the choice says what happens when that chat cannot go on.
   */
  function showTarget(selected, offered) {
    const list = el("schedule-chat");
    list.replaceChildren();
    if (offered) {
      const which = elsewhere(offered) ? "Another chat" : "This chat";
      const option = node("option", which); option.value = offered; list.append(option);
      Promise.resolve(chatTitle(offered)).then((title) => {
        if (title === null) {
          option.textContent = `${which} (not found; the next run starts a new chat)`;
          option.dataset.gone = "true";
          // Both notes read the choice as it stands now, so they are right whether this option is still on show.
          showTargetNote(); showModeNote();
        } else if (title) option.textContent = `${which}: ${title}`;
      });
    }
    const fresh = node("option", "A new chat each run"); fresh.value = ""; list.append(fresh);
    list.value = selected;
    showTargetNote();
    showModeNote();
    // The chat list carries no mode, so ask for the one of a chat that this page has not opened.
    if (offered && offered !== state.id && !state.permissionModes.has(offered)) {
      api(`tasks/${encodeURIComponent(offered)}`).then((data) => {
        askedModes.set(offered, data.task.permission_mode || "default");
        showModeNote();
      }, () => {}); // The title of the chat tells when it is gone; without a mode nothing is said.
    }
  }
  /** The saved modes of chats this page has not opened, as the worker last answered them. */
  const askedModes = new Map();
  /**
   * The permission mode the page knows for the chat a run works in: the open chat's own mode, else the mode this
   * page picked for another chat of the list, else the one the worker answered. "default" while the page knows none, and whenever the run opens a new
   * chat: nothing is selected, or the worker no longer has the chat.
   */
  function chatMode() {
    const target = el("schedule-chat").selectedOptions[0];
    if (!target?.value || target.dataset.gone === "true") return "default";
    if (target.value === state.id && state.task) return state.task.permission_mode || "default";
    return state.permissionModes.get(target.value) || askedModes.get(target.value) || "default";
  }
  /**
   * Tell in the editor when the Read only mode of the chat a run goes to narrows a run set to Ask for approval: the
   * run then works read-only and stops at its first change. The words name that chat and not "this chat", because
   * Runs in can offer another chat. Nothing is said when the run was set to another mode, which a Read only chat
   * does not narrow, or when each run opens a new chat, which has no mode of its own.
   */
  function showModeNote() {
    const note = el("schedule-mode-note");
    const mode = el("schedule-mode").value;
    // While Full access is off, a run set to it uses Ask for approval, so Read only narrows it too.
    const asks = mode === "default" || (mode === "full-access" && document.body.dataset.fullAccess !== "on");
    const words = asks && chatMode() === "read-only"
      ? "The chat this schedule runs in is set to Read only, so a run set to Ask for approval runs read-only and stops at its first change."
      : "";
    note.textContent = words;
    note.hidden = !words;
  }
  /** Where a run of a schedule with a chat goes, as the worker decides it; the summary and More options both say it. */
  const CHAT_RULE = "Each run uses the chat while it can continue. If the chat is deleted or archived, or cannot continue, the run opens a new chat.";
  function showTargetNote() {
    const target = el("schedule-chat").selectedOptions[0];
    const [answers, note] = !target.value ? ["Each run opens a new chat", "The chat has the name of the schedule."]
      : target.dataset.gone ? ["The next run opens a new chat", "This chat was not found."]
        : elsewhere(target.value) ? ["Answers come to another chat", `${CHAT_RULE} Runs in, under More options, names the chat.`]
          : ["Answers come to this chat", CHAT_RULE];
    el("schedule-answers").textContent = answers;
    el("schedule-answers-note").textContent = note;
    el("schedule-chat-note").textContent = target.value
      ? `${CHAT_RULE} Later runs then continue in the new chat. While the chat is working, the run waits.`
      : "Each run starts a new chat named for the schedule.";
  }
  /** False for a proposal with a masked prompt: the worker refuses its approval. True for every other schedule. */
  const canApprove = (schedule) => schedule.approved || !schedule.prompt_redacted;
  /** The part of More options a saved schedule has: its state, pause or approval, delete, and its runs. */
  function showSaved(schedule) {
    el("schedule-saved").hidden = !schedule;
    if (!schedule) return;
    const action = schedule.approved ? schedule.enabled ? "pause" : "resume" : "approve";
    el("schedule-state").textContent = `${describe(schedule.spec)} · ${nextLine(schedule)}`;
    el("schedule-toggle").textContent = { pause: "Pause", resume: "Resume", approve: "Approve this proposal" }[action];
    el("schedule-toggle").dataset.action = action;
    el("schedule-toggle").hidden = !canApprove(schedule);
    const runs = el("schedule-own-runs"); runs.replaceChildren();
    for (const run of latest.runs.filter((item) => item.schedule_id === schedule.id).slice(0, 10)) runs.append(runLine(run, editor));
    if (!runs.children.length) runs.append(node("p", "No runs yet.", "muted"));
  }
  /** A link that closes the window it is in, and Settings, and opens a chat. */
  function chatLink(text, id, windowToClose) {
    const link = node("a", text); link.href = "#";
    link.onclick = async (event) => { event.preventDefault(); windowToClose.close(); if (dialog.open) dialog.close(); await selectChat(id); };
    return link;
  }
  /** One line of a run log: when, how it ended, and a link that closes the window and opens the run's chat. */
  function runLine(run, windowToClose) {
    const item = node("p", `${when(run.created)} · ${runWords(run)}${run.error ? ` · ${run.error}` : ""} · `);
    item.append(chatLink("Open chat", run.task_id, windowToClose));
    return item;
  }
  /**
   * Titles of chats that are not in the loaded chat list, asked of the worker once each, because the list
   * refreshes every 15 seconds. A chat the worker no longer has is kept as null; a failed request is not kept.
   */
  const chatTitles = new Map();
  /** The title of a schedule's chat; null when the chat is gone, undefined when the worker could not say. */
  function chatTitle(id) {
    const loaded = chatById(id);
    if (loaded) return loaded.title || "Untitled chat";
    if (!chatTitles.has(id)) {
      chatTitles.set(id, api(`tasks/${encodeURIComponent(id)}`).then(
        (data) => data.task.title || "Untitled chat",
        (error) => { if (error.status === 404) return null; chatTitles.delete(id); return undefined; }));
    }
    return chatTitles.get(id);
  }
  /** The last run of a schedule. The run log is newest first; a run that only waited for its turn gives way. */
  function lastRun(schedule) {
    const own = latest.runs.filter((run) => run.schedule_id === schedule.id);
    return own.find((run) => run.status !== "deferred") || own[0];
  }
  /** The chat a listed name opens: the schedule's own, or the last run's when each run opens a new one. */
  function chatOfSchedule(schedule) {
    return schedule.chat_id || lastRun(schedule)?.task_id || "";
  }
  /** One schedule of the list, without its buttons. title is its chat's title, or null when that chat is gone. */
  function scheduleRow(schedule, title) {
    const item = node("div", "", "schedule-row");
    const name = node("p", "", "schedule-name"), chat = chatOfSchedule(schedule), run = lastRun(schedule);
    name.append(chat && title !== null ? chatLink(schedule.name, chat, dialog) : schedule.name);
    item.append(name, node("p", describe(schedule.spec)));
    item.append(node("p", run ? `Last run: ${when(run.created)}. ${runWords(run)}.` : "No runs yet.", "muted"));
    // Before you approve a proposal, the list also shows its whole prompt, as plain text, and says what it may do.
    if (!schedule.approved) {
      const prompt = node("p", schedule.prompt, "schedule-prompt");
      prompt.style.whiteSpace = "pre-wrap";
      prompt.style.overflowWrap = "anywhere";
      item.append(node("p", "What it will do:", "muted"), prompt);
    }
    const mode = schedule.approved ? "" : ` · ${schedule.mode === "read-only" ? "Read only" : "Ask for approval"}`;
    item.append(node("p", `${nextLine(schedule)}${mode}${setByCodex(schedule)}`, "muted"));
    if (schedule.chat_id && title === null) item.append(node("p", "Its chat was not found. The next run opens a new chat.", "muted"));
    return item;
  }
  /**
   * Open the editor on a saved schedule, or on a new one for a chat.
   * A new schedule starts from the chat's title and its first message, every day at 7:00.
   * start.chat_id is the chat whose menu opened the editor; Runs in offers it.
   */
  function openEditor(schedule, start = {}) {
    const masked = Boolean(schedule?.prompt_redacted);
    // The words of the last save are done with, and the notice line above the composer is the message box's again.
    if (savedWords && el("notice").textContent.includes(savedWords.text)) {
      el("notice").textContent = el("notice").textContent.replace(savedWords.text, "").trim();
      el("notice").hidden = !el("notice").textContent;
    }
    savedWords = null;
    el("schedule-form").reset();
    el("schedule-title").textContent = schedule ? "Edit schedule" : "Schedule this chat";
    el("schedule-id").value = schedule?.id || "";
    openedRevision = schedule?.revision || null;
    el("schedule-name").value = schedule?.name || start.name || "";
    el("schedule-prompt").value = schedule?.prompt || start.prompt || "";
    el("schedule-mode").value = schedule?.mode || "default";
    showModels(schedule?.model || "");
    const chat = schedule ? schedule.chat_id || "" : start.chat_id || "";
    openedFrom = start.chat_id || "";
    showTarget(chat, chat || start.chat_id || "");
    const shown = triggerOf(schedule?.spec || { kind: "cron", expression: "0 7 * * *" });
    choose(shown.when);
    for (const name of ["weekday", "date", "time", "kind", "value"]) el(`schedule-${name}`).value = shown[name];
    const off = Boolean(schedule) && !(schedule.approved && schedule.enabled);
    saved = { spec: schedule?.spec || null, fields: timingFields(), off };
    showTrigger();
    el("schedule-approval").hidden = !schedule || schedule.approved;
    // A masked prompt is not the real one: saving it would replace the prompt with the mask.
    el("schedule-masked").hidden = !masked;
    for (const field of el("schedule-form").querySelectorAll("input, select, textarea")) field.disabled = masked;
    el("schedule-save").disabled = masked || !zone;
    el("schedule-save").textContent = !schedule || schedule.approved ? "Done" : "Save and approve";
    el("schedule-advanced").open = masked || Boolean(shown.kind);
    showSaved(schedule);
    editorError(zone ? null : latest.timezone_error || "Home Assistant time zone unavailable; schedule entry is paused.");
    if (!editor.open) editor.showModal();
  }
  /** Schedule in a chat's menu: edit the chat's schedule, or start a new one from the chat. */
  async function openForChat(id) {
    try {
      await load();
      const schedule = scheduleOfChat(id);
      if (schedule) { openEditor(schedule, { chat_id: id }); return; }
      const task = (await api(`tasks/${encodeURIComponent(id)}`)).task;
      // The run log keeps only the newest runs; the chat itself keeps the ID of the schedule that opened it.
      const origin = latest.schedules.find((item) => item.id === task.schedule_id);
      if (origin) { openEditor(origin, { chat_id: id }); return; }
      const first = (task.turns || [])[0];
      openEditor(null, { chat_id: id, name: (task.title || "Untitled chat").slice(0, 80), prompt: first?.message || "" });
    } catch (error) { showError(error); }
  }
  document.addEventListener("thread-action", (event) => {
    if (event.detail.action === "schedule") openForChat(event.detail.id);
  });
  /**
   * The Scheduled runs header: how many schedules there are. It needs the owner
   * when the time zone is unknown (no schedule runs) or a proposal waits for
   * approval.
   */
  function showScheduleSectionStatus(schedules) {
    const waiting = schedules.filter((schedule) => !schedule.approved).length;
    let text = schedules.length === 1 ? "1 schedule" : `${schedules.length} schedules`;
    if (waiting) text = `${waiting} waiting for your approval`;
    if (!zone) text = "Paused: time zone unavailable";
    setSectionStatus("scheduled-work", text, Boolean(waiting) || !zone);
  }
  async function refresh() {
    if (refreshing || !dialog.open) return;
    refreshing = true;
    try {
      const data = await load();
      el("schedule-timezone").textContent = zone ? `Home Assistant time zone: ${zone}` : data.timezone_error;
      const titles = await Promise.all(data.schedules.map((schedule) => chatOfSchedule(schedule) && chatTitle(chatOfSchedule(schedule))));
      const list = el("schedule-list"); list.replaceChildren();
      for (const [index, schedule] of data.schedules.entries()) {
        const item = scheduleRow(schedule, titles[index]);
        const actions = node("div", "", "settings-actions");
        const editButton = button("Edit", () => openEditor(schedule));
        editButton.disabled = Boolean(schedule.prompt_redacted || !zone);
        if (schedule.prompt_redacted) item.append(node("p", canApprove(schedule)
          ? "Prompt contains masked credentials. Create a replacement with a complete prompt; editing is disabled."
          : "Prompt contains masked credentials, so this proposal cannot be approved or edited. Delete it and make a new one with a complete prompt.", "muted"));
        actions.append(editButton);
        // Each action carries the revision the row shows; a newer change refuses it, and the row stays.
        const action = schedule.approved ? schedule.enabled ? "pause" : "resume" : "approve";
        if (canApprove(schedule)) actions.append(button({pause: "Pause", resume: "Resume", approve: "Approve this proposal"}[action], () => api(`schedules/${schedule.id}/${action}`, {revision: schedule.revision})));
        actions.append(button("Delete", () => api(`schedules/${schedule.id}/delete`, {revision: schedule.revision})));
        item.append(actions); list.append(item);
      }
      if (!data.schedules.length) list.append(node("p", "No schedules saved. To make one, open a chat, press the button with three dots and choose Schedule.", "muted"));
      showScheduleSectionStatus(data.schedules);
      const runs = el("schedule-runs"); runs.replaceChildren();
      for (const run of data.runs) runs.append(runLine(run, dialog));
      if (!data.runs.length) runs.append(node("p", "No runs yet.", "muted"));
    } catch (error) { message(error); }
    finally { refreshing = false; }
  }
  el("schedule-form").onsubmit = async (event) => {
    event.preventDefault();
    if (!zone) { editorError("Home Assistant time zone unavailable; schedule entry is paused."); return; }
    const id = el("schedule-id").value;
    el("schedule-save").disabled = true;
    try {
      const data = {
        name: el("schedule-name").value, prompt: el("schedule-prompt").value, mode: el("schedule-mode").value,
        spec: specOfForm(), model: el("schedule-model").value || null, chat_id: el("schedule-chat").value,
      };
      // The revision the editor opened with: a newer change elsewhere refuses this edit, and the draft stays.
      if (id) data.revision = openedRevision;
      await api(id ? `schedules/${id}` : "schedules", data, id ? "PATCH" : "POST");
      editor.close();
      savedNote("Schedule saved and approved.");
      await refresh();
    } catch (error) { editorError(error); }
    finally { el("schedule-save").disabled = false; }
  };
  /** Pause, resume or approve the schedule in the editor, then show its new state. */
  el("schedule-toggle").onclick = async () => {
    const id = el("schedule-id").value;
    try {
      // The revision the editor opened with, not the newest one a background refresh may hold.
      await api(`schedules/${id}/${el("schedule-toggle").dataset.action}`, { revision: openedRevision });
      await load();
      const changed = latest.schedules.find((item) => item.id === id);
      if (changed) { openEditor(changed, { chat_id: openedFrom }); el("schedule-advanced").open = true; }
      else editor.close();
      await refresh();
    } catch (error) { editorError(error); }
  };
  el("schedule-delete").onclick = async () => {
    try {
      await api(`schedules/${el("schedule-id").value}/delete`, { revision: openedRevision });
      editor.close();
      await refresh();
    } catch (error) { editorError(error); }
  };
  // A choice under "When?" and a timing of More options replace each other.
  for (const choice of choices)
    choice.onchange = () => { el("schedule-kind").value = ""; showTrigger(); };
  el("schedule-kind").onchange = () => {
    const kind = el("schedule-kind").value;
    choose(kind ? "" : "daily");
    // 60 minutes is every hour: 24 runs on a day of 24 hours, the day's limit. A shorter one waits after its 24th run.
    el("schedule-value").value = { minutes: "60", hours: "1" }[kind] || "";
    showTrigger();
  };
  for (const name of ["weekday", "date", "time"]) el(`schedule-${name}`).oninput = showNext;
  // The browser cannot point at a field it refuses while More options is closed.
  el("schedule-form").addEventListener("invalid", (event) => {
    if (el("schedule-advanced").contains(event.target)) el("schedule-advanced").open = true;
  }, true);
  // The sentence about Read only stands under Permissions in More options, and follows the chat and the choice.
  const modeNote = node("p", "", "muted");
  modeNote.id = "schedule-mode-note";
  modeNote.hidden = true;
  el("schedule-mode").after(modeNote);
  el("schedule-chat").onchange = () => { showTargetNote(); showModeNote(); };
  el("schedule-mode").onchange = showModeNote;
  new MutationObserver(() => {
    clearInterval(timer);
    if (dialog.open) { refresh(); timer = setInterval(refresh, 15000); }
  }).observe(dialog, {attributes: true, attributeFilter: ["open"]});
  dialog.addEventListener("close", () => {
    clearInterval(timer);
    chatTitles.clear();
  });
  editor.addEventListener("close", () => chatTitles.clear());
  showTrigger();
  watchProposals();
})();
