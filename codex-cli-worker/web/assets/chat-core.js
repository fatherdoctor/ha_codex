"use strict";
// The page's shared base, loaded first: the element helper, labels, state, the session and fetch helpers,
// poll() and busyAction(), text and date helpers, the duration and checks helpers, the icons and the theme.
// It uses no name of the later files.
/** Return the page element with the given id. */
const $ = (id) => document.getElementById(id);
// When the page root carries data-remote-paused, every Remote Control part is hidden and no remote-control request runs.
const REMOTE_PAUSED = document.documentElement.hasAttribute("data-remote-paused");
const labels = {
  queued: "Starting",
  in_queue: "In queue",
  running: "Working",
  waiting_for_input: "Needs your reply",
  completed: "Completed",
  failed: "Failed",
  stopping: "Stopping",
  cancelled: "Stopped",
};
// The chats whose stop is recorded while the worker still holds them: their last turn can still write.
const stoppingIds = new Set();
/** Let the status of a stopped chat or turn read "stopping" for as long as the worker holds the chat. */
function markStopping(record, id) {
  if (record.status !== "cancelled") return;
  // Read at each drawing, so a record that was fetched earlier follows the newest list.
  Object.defineProperty(record, "status", {
    configurable: true,
    enumerable: true,
    get: () => (stoppingIds.has(id) ? "stopping" : "cancelled"),
  });
}
/** Take over from an answer of the worker which chats are stopping, and mark the chats that it holds. */
function noteStopping(data) {
  const listed = Array.isArray(data.tasks);
  const chats = listed ? data.tasks : data.task ? [data.task] : [];
  if (listed) {
    const one = data.active_task_id ? [data.active_task_id] : [];
    const active = Array.isArray(data.active_task_ids) ? data.active_task_ids : one;
    const others = new Set(chats.filter((chat) => chat.status !== "cancelled").map((chat) => chat.task_id));
    stoppingIds.clear();
    // One that this page of the list does not show can be the open chat; its own record says whether it was stopped.
    for (const id of active) if (!others.has(id)) stoppingIds.add(id);
  }
  for (const chat of chats) {
    markStopping(chat, chat.task_id);
    const turn = chat.current_turn_id && (chat.turns || []).find((entry) => entry.turn_id === chat.current_turn_id);
    if (turn) markStopping(turn, chat.task_id);
  }
}
// Mirrors the worker's limits for images attached to a message.
const UPLOAD_MAX_BYTES = 10 * 1024 * 1024;
const UPLOADS_PER_MESSAGE = 6;
const UPLOAD_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
const UPLOAD_MAX_EDGE = 2048;
// DraftMap is adapted from https://github.com/fatherdoctor/parlor-room, branch release/v0.5,
// https://github.com/fatherdoctor/parlor-room/commit/10877eda36c0
// parlor_room/web/lib/device-prefs.js lines 73-119 (readDraft, saveDraft, clearDrafts) and
// parlor_room/web/composer/box.js lines 40-41 and 59-66 (restore once per window).
// MIT License, Copyright (c) 2026 the Parlor Room contributors. The full notice is in web/NOTICE.
const DRAFT_PREFIX = "codex-draft-record:";
// Where an older page keeps a draft as plain text, and shows whatever is there as text. Nothing new is stored here.
const OLD_DRAFT_PREFIX = "codex-draft:";
// The form of a write identifier, as DraftMap.nextWrite() makes it.
const WRITE_ID = /^[0-9a-z]+-[0-9a-z]+-[0-9a-z]*$/;
const CHANGED_CHAT_NOTICE = "The chat changed while you were typing, so press Send again to send this draft.";
/**
 * The typed text of each chat by its id, null for a new chat. Every edit is written to two places: the tab's
 * sessionStorage, this window's own copy that outlives a reload, and the localStorage copy that outlives the app.
 * The window's copy is read first; the shared copy is read once per chat in a new window. Each edit carries the
 * chat's revision and a write identifier, so a send can tell whether the chat changed and a clear can leave a
 * later write from another window alone. When storage is full or blocked, the text is kept on this page only, as
 * the files always are.
 */
class DraftMap extends Map {
  constructor() {
    super();
    this.warned = new Set();
    this.carried = new Set();
    // The chat revision captured when drafting started, by chat id; kept through the edits that follow.
    this.revisions = new Map();
    // The message that a draft corrects, by chat id: {turn_id, restored}; restored is the text that was in the box.
    this.corrections = new Map();
    this.writeSeq = 0;
    this.takeOldSlots();
  }
  /** The stored names with this prefix, or none when storage is blocked. open() returns the storage. */
  static keys(open, prefix) {
    try {
      const storage = open();
      return Array.from({ length: storage.length }, (_, i) => storage.key(i)).filter((key) => key?.startsWith(prefix));
    } catch (_) {
      return [];
    }
  }
  /**
   * Move every draft out of the slots of an older page, once per page load, so a page that goes back to the older
   * version finds them free. They hold plain text, or a record when an earlier build of this code wrote it.
   */
  takeOldSlots() {
    for (const key of DraftMap.keys(() => localStorage, OLD_DRAFT_PREFIX)) this.takeOldSlot(localStorage, key, true);
    for (const key of DraftMap.keys(() => sessionStorage, OLD_DRAFT_PREFIX)) this.takeOldSlot(sessionStorage, key, false);
  }
  takeOldSlot(storage, key, shared) {
    const id = key.slice(OLD_DRAFT_PREFIX.length) || null;
    try {
      let record = this.readBoth(storage, id);
      if (!record) return;
      const unshared = Boolean(record.text) && !record.write;
      if (unshared) record = { ...record, write: this.nextWrite() };
      if (record.text || !shared) this.store(storage, id, record);
      else storage.removeItem(key);
      if (!shared && record.text) this.shareTaken(id, record, unshared);
    } catch (_) {
      /* Storage may be full: the old slot keeps the text, readBoth() still finds it, and the next load tries again. */
    }
  }
  /** Read a chat's draft in one storage, with what is still in the slot of an older page because its move failed. */
  readBoth(storage, id) {
    const now = DraftMap.parse(storage.getItem(this.slot(id)));
    const old = DraftMap.parseOld(storage.getItem(OLD_DRAFT_PREFIX + (id || "")));
    return old ? DraftMap.join(old, now) : now;
  }
  /**
   * Store a chat's record in one storage. It replaces what a failed move left in the slot of an older page: a text there
   * goes only when the new slot holds the record, and at once when the box was emptied or sent. In a full storage the
   * record gets the room of the old text; when it does not fit there either, the old text is put back.
   */
  store(storage, id, record) {
    const old = OLD_DRAFT_PREFIX + (id || "");
    if (!record.text) storage.removeItem(old);
    const value = JSON.stringify(record);
    try {
      storage.setItem(this.slot(id), value);
    } catch (error) {
      const left = storage.getItem(old);
      if (left === null) throw error;
      storage.removeItem(old);
      try {
        storage.setItem(this.slot(id), value);
      } catch (_) {
        storage.setItem(old, left);
        throw error;
      }
    }
    storage.removeItem(old);
  }
  /**
   * Read the slot of an older page. It is a record only when it is, byte for byte, what an earlier build of this code
   * wrote, with that build's form of write identifier. Anything else is the person's own text and stays as typed, also
   * text that happens to be JSON with the same field names.
   */
  static parseOld(raw) {
    const record = DraftMap.parse(raw);
    if (!record) return null;
    const known = typeof record.revision === "string" && (record.write === null || WRITE_ID.test(record.write));
    return known && JSON.stringify(record) === raw ? record : { text: raw, revision: "", write: null };
  }
  /** Join the draft of an older page with the one in the new slot: two different texts both stay, the old page's first. */
  static join(old, now) {
    if (!now) return old;
    if (!old.text || old.text === now.text) return now;
    return now.text ? { ...now, text: `${old.text}\n\n${now.text}` } : old;
  }
  /** Keep a taken text past the close of the app too, but never over the shared draft of another window. */
  shareTaken(id, record, unshared) {
    const shared = this.readShared(id);
    if (unshared ? shared?.text : shared?.write !== record.write) return;
    try {
      this.store(localStorage, id, { ...record, warned: false });
    } catch (_) {
      /* Storage may be full or disabled. */
    }
  }
  /** Where a chat's draft is stored. A null id identifies the new-chat box. */
  slot(id) {
    return DRAFT_PREFIX + (id || "");
  }
  /** Read one stored draft: a JSON record, the plain text of an earlier version, or null when there is none. */
  static parse(raw) {
    if (raw === null || raw === undefined) return null;
    try {
      const parsed = JSON.parse(raw);
      // A record this code wrote carries a text and a write identifier; plain text, even text that parses as
      // JSON, is read as the text it is.
      if (parsed && typeof parsed === "object" && typeof parsed.text === "string" && "write" in parsed)
        return parsed;
    } catch (_) {
      /* Not JSON: an earlier version stored the plain text. */
    }
    return { text: String(raw), revision: "", write: null };
  }
  readWindow(id) {
    try {
      return this.readBoth(sessionStorage, id);
    } catch (_) {
      return null;
    }
  }
  readShared(id) {
    try {
      return this.readBoth(localStorage, id);
    } catch (_) {
      return null;
    }
  }
  /** A new write identifier, stored with the chat's draft so a clear can tell this write from a later one. */
  nextWrite() {
    this.writeSeq += 1;
    return `${Date.now().toString(36)}-${this.writeSeq.toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }
  /** Take a stored record into this page, with its revision and its carry mark. */
  adopt(id, record) {
    super.set(id, record);
    if (record.revision) this.revisions.set(id, record.revision);
    if (record.carried) this.carried.add(id);
    if (record.warned) this.warned.add(id);
    if (record.correction) this.corrections.set(id, record.correction);
  }
  /**
   * Read a chat's draft (readDraft): this window's own copy first. Only when this window has none, and has not
   * restored this chat before, the shared copy comes back; it is then kept as this window's copy too.
   */
  readDraft(id) {
    if (this.has(id)) return super.get(id).text;
    const own = this.readWindow(id);
    if (own) {
      this.adopt(id, own);
      return own.text;
    }
    const shared = this.readShared(id);
    // Keep the result of the first restore, including an empty result, through reloads.
    const record = shared?.text ? shared : { text: "", revision: "", write: null };
    this.adopt(id, record);
    this.writeWindow(id, record);
    return record.text;
  }
  /** Write this window's own copy; false when the storage did not take it. */
  writeWindow(id, record) {
    try {
      this.store(sessionStorage, id, record);
      return true;
    } catch (_) {
      return false; // Storage may be full or disabled.
    }
  }
  /**
   * Write a chat's draft (saveDraft) to this window's copy and, for a text that is not empty, to the shared copy.
   * Each edit carries the chat revision captured when drafting started and a write identifier. An emptied box keeps
   * an empty marker in this window's copy and clears the shared copy only while this window still owns it. The same
   * text again, as from a controls update or a chat switch, is no new write.
   */
  saveDraft(id, text) {
    if (!this.has(id)) {
      // Not read on this page yet: take over the revision and the write identifier that went with this window's copy.
      const kept = this.readWindow(id);
      if (kept) this.adopt(id, kept);
    }
    if (!text) {
      // Drafting ended: the next text starts with its own revision and no warning.
      this.revisions.delete(id);
      this.warned.delete(id);
      this.carried.delete(id);
    }
    if (text && !this.revisions.has(id)) {
      const chat = draftChatRecord(id);
      // A list summary row carries no turns, so its revision could never match the open chat's; capture nothing
      // until the chat is open and state.task gives the full record.
      if (chat && Array.isArray(chat.turns)) this.revisions.set(id, chatRevision(chat));
    }
    const own = super.get(id);
    if (own && own.text === text) {
      // A text typed before its chat was loaded gets its revision now.
      if (text && own.revision !== (this.revisions.get(id) || "")) this.restamp(id);
      return this;
    }
    const write = text ? this.nextWrite() : null;
    // Spaces around a text are not sent, so they do not make it another Send.
    const submission = own && own.text.trim() === text.trim() ? own.submission : undefined;
    const record = { text, revision: this.revisions.get(id) || "", write, carried: this.carried.has(id),
      correction: this.corrections.get(id), submission };
    super.set(id, record);
    const kept = this.writeWindow(id, { ...record, warned: this.warned.has(id) });
    if (text) {
      try {
        this.store(localStorage, id, record);
        // Only the shared copy has this text: an older one left in this window must not hide it after a reload.
        if (!kept) for (const key of [this.slot(id), OLD_DRAFT_PREFIX + (id || "")]) sessionStorage.removeItem(key);
      } catch (_) {
        /* Storage may be full or disabled. */
      }
    } else {
      this.clearShared(id, own?.write ?? null);
    }
    return this;
  }
  /**
   * Store the revision and the carry mark of an unchanged text. It keeps its write identifier, and the shared copy
   * follows only while this window still owns it.
   */
  restamp(id) {
    const own = super.get(id);
    if (!own) return;
    const record = { text: own.text, write: own.write, revision: this.revisions.get(id) || "", carried: this.carried.has(id),
      correction: this.corrections.get(id), submission: own.submission };
    super.set(id, record);
    this.writeWindow(id, { ...record, warned: this.warned.has(id) });
    if (!own.write || this.readShared(id)?.write !== own.write) return;
    try {
      this.store(localStorage, id, record);
    } catch (_) {
      /* Storage may be full or disabled. */
    }
  }
  warn(id) {
    this.warned.add(id);
    this.writeWindow(id, { ...super.get(id), warned: true });
  }
  /** The person pressed Send again after the warning: the text now belongs to the chat as it is shown. */
  confirm(id) {
    this.warned.delete(id);
    this.carried.delete(id);
    const chat = draftChatRecord(id);
    if (chat) this.revisions.set(id, chatRevision(chat));
    this.restamp(id);
  }
  /**
   * Another window removed the shared draft of a chat after its own send or an emptied box. If this window holds a
   * different unsent text for that chat, put it in the free place, so it also stays when this window closes. A
   * deletion and a sign-out empty the shared draft before they remove it, so they bring nothing back.
   */
  keepOwn(event) {
    if (!event.key?.startsWith(DRAFT_PREFIX) || event.newValue !== null) return;
    const id = event.key.slice(DRAFT_PREFIX.length) || null;
    const own = this.has(id) ? super.get(id) : this.readWindow(id);
    const removed = DraftMap.parse(event.oldValue);
    if (!own?.text || !removed?.text || own.write === removed.write) return;
    try {
      if (event.storageArea === localStorage && localStorage.getItem(event.key) === null)
        localStorage.setItem(event.key, JSON.stringify({ ...own, warned: false }));
    } catch (_) {
      /* Storage may be full or disabled. */
    }
  }
  /**
   * Remove a chat's shared draft. With `owned`, only while the shared copy still carries that write identifier;
   * without it, always, and no other window puts its text back (keepOwn).
   */
  clearShared(id, owned) {
    const shared = this.readShared(id);
    if (!shared) return;
    if (owned !== undefined && shared.write !== owned) return; // A later write from another window survives.
    DraftMap.removeShared(this.slot(id), owned === undefined);
    DraftMap.removeShared(OLD_DRAFT_PREFIX + (id || ""), false); // Left there when its move failed.
  }
  /** Remove one shared draft. With `final` it is emptied first, which tells the other windows to put nothing back. */
  static removeShared(key, final) {
    try {
      if (final) localStorage.setItem(key, "");
    } catch (_) {
      /* Storage may be full. */
    }
    try {
      localStorage.removeItem(key);
    } catch (_) {
      /* Storage may be disabled. */
    }
  }
  /** Clear one chat's draft everywhere, with its revision and warnings, as a deletion in this window does. */
  delete(id) {
    this.clearShared(id);
    return this.discardDraft(id);
  }
  /**
   * Clear one chat's draft after an accepted send, or when its text moved to the new chat: this window's copy goes,
   * and the shared copy only while this window still owns it, so a later write from another window survives.
   */
  discardDraft(id) {
    this.saveDraft(id, "");
    this.setCorrection(id, null);
    // A message of files alone has an empty text too, so its identity is ended here and not by the edit.
    if (super.get(id)?.submission) this.setSubmission(id, undefined);
  }
  /**
   * The identity of one Send of this draft. It is stored with the draft, so it outlives a reload and the close of the
   * app like the text, and an edit of the text or an accepted send ends it. makeId() gives a new one.
   */
  submissionId(id, makeId) {
    return super.get(id)?.submission || this.setSubmission(id, makeId());
  }
  setSubmission(id, submission) {
    super.set(id, { text: "", write: null, ...super.get(id), submission });
    this.restamp(id);
    return submission;
  }
  /** Tie a chat's draft to the message it corrects, or end that with null. An emptied box alone does not end it. */
  setCorrection(id, correction) {
    if (correction) this.corrections.set(id, correction);
    else if (!this.corrections.delete(id)) return;
    this.restamp(id);
  }
  /** Clear a sent draft or a cancelled correction; return the text that was in the box before, which is the draft again. */
  endDraft(id) {
    const restored = this.corrections.get(id)?.restored || "";
    this.discardDraft(id);
    if (restored) this.saveDraft(id, restored);
    return restored;
  }
  /** Clear every shared draft, as a sign-out does. */
  clearDrafts() {
    for (const prefix of [DRAFT_PREFIX, OLD_DRAFT_PREFIX])
      for (const key of DraftMap.keys(() => localStorage, prefix)) DraftMap.removeShared(key, true);
  }
  /** Clear this window's own drafts, as a sign-out does. */
  clearWindow() {
    const keys = [DRAFT_PREFIX, OLD_DRAFT_PREFIX].flatMap((prefix) => DraftMap.keys(() => sessionStorage, prefix));
    for (const key of keys) {
      try {
        sessionStorage.removeItem(key);
      } catch (_) {
        /* Storage may be disabled. */
      }
    }
    this.clear();
    this.warned.clear();
    this.carried.clear();
    this.revisions.clear();
    this.corrections.clear();
  }
  /**
   * Whether the saved draft of a chat is older than the chat's title and turn state: those the page shows, or those of
   * a record just read from the worker.
   */
  isStale(id, chat = draftChatRecord(id)) {
    if (id === null || id === undefined) return this.carried.has(null);
    const saved = this.revisions.get(id);
    if (!saved) return false;
    return Boolean(chat) && chatRevision(chat) !== saved;
  }
  get(id) {
    return this.readDraft(id);
  }
  set(id, text) {
    return this.saveDraft(id, text);
  }
}
const state = {
  id: null,
  task: null,
  chats: [],
  queue: [],
  edit: null,
  files: [],
  draftFiles: new Map(),
  next: null,
  active: null,
  busy: false,
  loading: false,
  generation: 0,
  drafts: new DraftMap(),
  signature: "",
  approvalsShown: new Set(),
  listSignature: "",
  catalog: null,
  chatSettings: new Map(),
  settingsBusy: false,
  activity: null,
  permissionModes: new Map(),
  // Earlier answers whose "Worked for" line the owner opened. The latest answer keeps this in state.activity.
  workedOpen: new Set(),
  // The saved steps of earlier answers, by "<chat id>/<turn id>", loaded the first time their line opens.
  earlierSteps: new Map(),
};
/** The record of a chat the draft revision compares with: the open chat itself, or its row in the loaded list. */
function draftChatRecord(id) {
  if (id === null || id === undefined) return null;
  if (id === state.id) return state.task || null;
  return state.chats.find((chat) => chat.task_id === id) || null;
}
/**
 * A short string of a chat's title and turn state, so a rename, another device's send (a new turn), or an ended
 * turn (the last turn's status) changes it. The chat-level status field is left out: it moves while a person works
 * and must not, by itself, make a send warn. The last turn's own status is included, so a turn ending changes it.
 */
function chatRevision(chat) {
  if (!chat) return "";
  const turns = chat.turns || [];
  const last = turns.at(-1);
  // A turn that goes from queued to running has not ended, so the two count as one. So do a stop and its end.
  const status = ["queued", "running"].includes(last?.status) ? "working"
    : last?.status === "stopping" ? "cancelled" : last?.status || "";
  return JSON.stringify([chat.title || "", turns.length, last?.turn_id || "", status, chat.queued_message?.queue_id || ""]);
}
/** Whether the chat has a message waiting in the queue. */
function chatQueued(id) {
  return (id === state.id && Boolean(state.task?.queued_message)) ||
    state.queue.some((entry) => entry.task_id === id);
}
const effortLabels = {
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra High",
  max: "Max",
  ultra: "Ultra",
  minimal: "Minimal",
};
const effortDescriptions = {
  low: "Fast responses with lighter reasoning.",
  medium: "Balances speed and reasoning depth.",
  high: "More reasoning for complex problems.",
  xhigh: "Extra reasoning for demanding tasks.",
  max: "Maximum reasoning for the hardest problems.",
  ultra: "Maximum reasoning with automatic task delegation.",
};
/** Every repeating check of the page, by the name given to poll(). */
const polls = {};
/**
 * Register a check that repeats. run() calls fn now, unless the page is
 * hidden, and then waits delayFn(result, failed) milliseconds before the next
 * run; null from delayFn ends the repeats until the next run() or after(); a
 * stop() while fn is still working ends them too. result
 * is what fn returned, or undefined when the page was hidden or fn failed;
 * failed tells whether fn failed, so a delay rule can try a failed read again
 * at its short step instead of reading the missing result as no data.
 * run() returns what fn returns, and a failure of fn reaches its caller; a
 * failure in a run that the timer started goes to onError. whileHidden is for
 * a check that must also run on a hidden page.
 */
function poll(name, fn, delayFn, { whileHidden = false, onError = () => {} } = {}) {
  let timer = 0;
  // Counts the stops, so a run that was in flight when stop() was called does not schedule its repeat.
  let stops = 0;
  const entry = {
    /** Whether a later run is scheduled. */
    get waiting() {
      return timer !== 0;
    },
    stop() {
      clearTimeout(timer);
      timer = 0;
      stops += 1;
    },
    /** Run after this many milliseconds, in place of any run that was scheduled. */
    after(delay) {
      entry.stop();
      timer = setTimeout(() => {
        timer = 0;
        entry.run().catch(onError);
      }, delay);
    },
    async run() {
      entry.stop();
      const started = stops;
      let result;
      let failed = false;
      try {
        if (whileHidden || !document.hidden) result = await fn();
        return result;
      } catch (error) {
        failed = true;
        throw error;
      } finally {
        // A stop() during fn (Settings closed while the reply was in flight) ends the repeats.
        const delay = stops === started ? delayFn(result, failed) : null;
        if (delay !== null) entry.after(delay);
      }
    },
  };
  polls[name] = entry;
  return entry;
}
/**
 * Run one button's action: the button is disabled while fn works and enabled
 * again when it ends. A failure goes to onError; without onError it reaches
 * the caller.
 */
async function busyAction(button, fn, onError) {
  button.disabled = true;
  try {
    await fn();
  } catch (error) {
    if (!onError) throw error;
    onError(error);
  } finally {
    button.disabled = false;
  }
}
/*
 * Home Assistant lets this page reach the worker through an ingress session,
 * a cookie that the Home Assistant tab renews. When the tab sleeps, the
 * session can lapse and every request gets HTTP 401 before it reaches the
 * worker. The page then asks Home Assistant, through the parent window, for a
 * new session and sends the request once more. If that fails too, a banner
 * asks the owner to reload; the HTTP code is never shown.
 */
const SESSION_EXPIRED = "Your Home Assistant session expired. Reload the page to continue.";
let ingressRenewal = null;
/** The app's slug from the Home Assistant address of this panel, or "" when the address does not show it. */
function ingressSlug(parentPath) {
  const match = /^\/(?:app|hassio\/ingress)\/([a-z0-9_]+)\/?$/.exec(parentPath || "");
  return match ? match[1] : "";
}
/**
 * Ask Home Assistant for a new ingress session and store it as the frontend
 * does. Newer Home Assistant has a command for this; older releases pass the
 * request to the Supervisor. True when a new session cookie was set.
 */
async function renewIngressSession() {
  let hass = null;
  let parentPath = "";
  try {
    if (window.parent === window) return false;
    hass = window.parent.document.querySelector("home-assistant")?.hass;
    parentPath = window.parent.location.pathname;
  } catch (_) {
    return false; // Not inside the Home Assistant frontend.
  }
  if (typeof hass?.callWS !== "function") return false;
  const slug = ingressSlug(parentPath);
  const requests = [];
  if (slug) requests.push({ type: "supervisor/ingress/session", slug });
  requests.push({ type: "supervisor/api", endpoint: "/ingress/session", method: "post" });
  for (const request of requests) {
    try {
      const reply = await hass.callWS(request);
      const session = reply?.session ?? reply?.data?.session;
      if (typeof session !== "string" || !session) continue;
      const secure = location.protocol === "https:" ? ";Secure" : "";
      document.cookie = `ingress_session=${session};path=/api/hassio_ingress/;SameSite=Strict${secure}`;
      return true;
    } catch (_) {
      // Try the older request next.
    }
  }
  return false;
}
/** Show or hide the banner that asks the owner to reload the page. */
function showSessionExpired(expired) {
  $("session-banner").hidden = !expired;
}
// Reload the Home Assistant tab, which starts a new session; this page alone when it is not inside one.
$("session-reload").onclick = () => {
  try {
    if (window.parent !== window) return window.parent.location.reload();
  } catch (_) {
    // A parent on another origin: reload this page only.
  }
  location.reload();
};
let sessionGeneration = 0;
// Every request to the worker ends after this many milliseconds when it gets no answer. When the limit
// passes the page is free again, the typed text stays, and a plain line says nobody knows whether the
// request arrived. The page never sends the request again by itself.
const REQUEST_TIMEOUT_MS = 15000;
// Seven requests are known to take longer, each named here. Two get this limit: the download of a file for
// the share sheet (fileForShare), and the message send that carries attached files (chat-compose.js).
const LONG_REQUEST_TIMEOUT_MS = 60000;
// The third is the clone of a repository: the worker answers when git ends, and stops git after 300 seconds.
const CLONE_PATH = "github/repos/clone";
const CLONE_TIMEOUT_MS = 310000;
// The other four are Remote Control requests (remote_host.py): a new pairing code, a stop, Full access, and
// Take back. The worker gives a new pairing code 90 seconds and a stop 30 seconds;
// ending a command that passed its limit takes up to 6 seconds more.
const REMOTE_PAIR_TIMEOUT_MS = 110000;
// A stop takes up to 30 seconds plus cleanup, and two can run back to back. Full access uses this limit
// because changing it restarts Remote Control when it is on; Take back uses it for the stop its route runs
// (chat-thread.js).
const REMOTE_STOP_TIMEOUT_MS = 90000;
/** The plain error of a request that reached its limit: nobody knows whether it arrived. */
function timeoutError(limitMs) {
  return workerError(
    `The worker did not answer within ${Math.round(limitMs / 1000)} seconds. ` +
      "Nobody knows whether it arrived. Nothing was sent again.",
  );
}
/**
 * The plain error of a message from the box whose request the network dropped. The request may have reached the
 * worker, so it promises nothing about that. dropped tells the send to show the lost connection (chat-compose.js).
 */
function droppedError() {
  const error = workerError(
    "The connection dropped while your message was going out, so we don’t know whether it arrived, " +
      "but your text and files are still in the box for you to send again when the connection line goes away.",
  );
  error.dropped = true;
  return error;
}
/**
 * fetch() for the worker: on HTTP 401 renew the ingress session and send the
 * request once more. Requests that fail together share one renewal, and a
 * request sent before a renewal finished is sent again without a new one.
 * Every request carries a limit (options.limitMs, REQUEST_TIMEOUT_MS by
 * default) for all of it, a session renewal and the whole body included: when
 * it passes the request ends and throws a plain error that says nobody knows
 * whether the request arrived. A signal of the caller ends the request too;
 * that is not a timeout. options.fromBox marks the send of the message box: when
 * the network drops it, a plain error says so (droppedError). Any other dropped
 * request keeps the browser's own error.
 */
async function pageFetch(url, options = {}) {
  const {
    limitMs = url === CLONE_PATH ? CLONE_TIMEOUT_MS : REQUEST_TIMEOUT_MS, signal, fromBox = false, ...rest
  } = options;
  const generation = sessionGeneration;
  const controller = new AbortController();
  const relayCallerSignal = () => controller.abort();
  signal?.addEventListener("abort", relayCallerSignal, { once: true });
  if (signal?.aborted) controller.abort(); // An already-ended request ends at once, as before.
  const timer = setTimeout(() => controller.abort(), limitMs);
  try {
    const send = async () => {
      const answer = await fetch(url, { ...rest, signal: controller.signal });
      // Wait for the whole body while the limit runs; the caller then reads the kept copy at once.
      await answer.clone().arrayBuffer();
      return answer;
    };
    const response = await send();
    if (response.status !== 401) {
      showSessionExpired(false); // The session works again, for example after a sign-in in another tab.
      return response;
    }
    let renewed = generation !== sessionGeneration;
    if (!renewed) {
      ingressRenewal ||= renewIngressSession()
        .then((ok) => {
          if (ok) sessionGeneration += 1;
          return ok;
        })
        .finally(() => {
          ingressRenewal = null;
        });
      // Home Assistant's answer to the renewal has no limit of its own, so this request's end stops the wait.
      const ended = new Promise((_, reject) => {
        controller.signal.addEventListener("abort", () => reject(controller.signal.reason), { once: true });
      });
      renewed = await Promise.race([ingressRenewal, ended]);
    }
    const retry = renewed ? await send() : response;
    showSessionExpired(retry.status === 401);
    if (retry.status === 401) throw workerError(SESSION_EXPIRED, 401);
    return retry;
  } catch (error) {
    // The limit passed and the caller did not end the request: say nobody knows whether it arrived.
    if (controller.signal.aborted && !signal?.aborted) {
      ingressRenewal = null; // A renewal that never answers must not hold the next request too.
      throw timeoutError(limitMs);
    }
    // An error with a status is an answer (the expired session), not a dropped request.
    if (fromBox && !signal?.aborted && error?.name !== "AbortError" && error?.status === undefined)
      throw droppedError();
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", relayCallerSignal);
  }
}
/**
 * Send a JSON request to the worker API and return the parsed response. An
 * options object with limitMs sets the request's limit; without it the
 * request carries the default REQUEST_TIMEOUT_MS. fromBox marks the send of the
 * message box (pageFetch).
 */
async function api(path, body, method, { limitMs, fromBox } = {}) {
  const response = await pageFetch(path.replace(/^\//, ""), {
    method: method || (body === undefined ? "GET" : "POST"),
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    ...(limitMs === undefined ? {} : { limitMs }),
    ...(fromBox ? { fromBox } : {}),
  });
  const data = await response.json().catch(() => null);
  if (!data)
    throw workerError(
      `The worker returned HTTP ${response.status}. Try refreshing.`,
      response.status,
    );
  if (!response.ok || !data.ok)
    throw workerError(
      data.error || `The worker returned HTTP ${response.status}.`,
      response.status,
      Boolean(data.error),
    );
  noteStopping(data);
  return data;
}

/** Build an error that keeps the HTTP status so callers can tell 404 apart; answered: the words are the worker's own. */
function workerError(message, status, answered = false) {
  const error = new Error(message);
  error.status = status;
  error.answered = answered;
  return error;
}
/** Create an element with the given text and optional class name. */
function textNode(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text || "";
  if (className) node.className = className;
  return node;
}
/** Show or clear the error line above the composer. The connection line speaks for a lost read (chat-connection.js). */
function showError(error) {
  if (error?.lostRead) return;
  $("error").textContent = error ? String(error.message || error) : "";
  $("error").hidden = !error;
}
// The Home Assistant app shows this page in a web view (WKWebView on iPhone and iPad, a WebView on Android) that
// ignores the download attribute and Content-Disposition: attachment, so a download link does nothing there. Where
// that web view has the system share sheet, a tap shares the file instead; its Save Image and Save to Files keep it.
const IN_HA_APP = /Home Assistant\/|; wv\)/.test(navigator.userAgent);
// The share sheet refuses or mislabels a file of an unknown type, and the files route always answers
// application/octet-stream, so the type comes from the name for the kinds Codex usually makes.
const SHARE_TYPES = {
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif", webp: "image/webp",
  pdf: "application/pdf", txt: "text/plain", md: "text/markdown", csv: "text/csv", json: "application/json",
};
/** Return the file at url, fetched for the share sheet, typed by its name where the server gives no useful type. */
async function fileForShare(url, name) {
  // The download of a file for the share sheet: a large file can need more than the short limit.
  const response = await pageFetch(url, { cache: "no-store", limitMs: LONG_REQUEST_TIMEOUT_MS });
  if (response.status === 410) throw new Error("The attachment was removed. Attach the original file again.");
  if (!response.ok) throw new Error("The file could not be loaded. Try again.");
  const blob = await response.blob();
  const extension = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
  return new File([blob], name, { type: SHARE_TYPES[extension] || blob.type || "application/octet-stream" });
}
// One for the page, not for each link: there is one share sheet, and a redraw of the chat makes new links.
let shareBusy = false;
/**
 * In the Home Assistant app, make a tap on a download link open the share sheet with the file. Elsewhere, and
 * where the web view has no share sheet, the link downloads as before. A tap fetches the file; if the web view then
 * refuses the share because the tap is too old, the link asks for a second tap, which shares the kept file at once.
 * In every other case the file is dropped, so the next save gets it as it is then.
 */
function offerAppSave(link, name) {
  if (!IN_HA_APP || typeof navigator.share !== "function" || typeof navigator.canShare !== "function") return;
  const label = link.textContent;
  let kept = null;
  link.addEventListener("click", async (event) => {
    event.preventDefault();
    if (shareBusy) return;
    shareBusy = true;
    showError(null);
    let file = kept;
    kept = null;
    try {
      file ||= await fileForShare(link.href, name);
      if (!navigator.canShare({ files: [file] }))
        throw new Error("This app cannot save this file. Open Home Assistant in a web browser to download it.");
      await navigator.share({ files: [file] });
    } catch (error) {
      if (error?.name === "NotAllowedError" && file) kept = file;
      else if (error?.name !== "AbortError") showError(error); // AbortError: the user closed the share sheet.
    } finally {
      link.textContent = kept ? "Tap again to save" : label;
      shareBusy = false;
    }
  });
}
/**
 * Format a timestamp in the browser's locale as a day and month, or as a full
 * date and time when full is set. Returns "" for a value that is not a date.
 */
function dateLabel(value, full = false) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return full
    ? date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
    : date.toLocaleDateString([], { month: "short", day: "numeric" });
}
/** "12s", "1m 05s", or "1h 02m": how long the running exchange has taken so far. */
function elapsedLabel(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60);
  if (hours) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  return minutes ? `${minutes}m ${seconds.padStart(2, "0")}s` : `${seconds}s`;
}
/** Format the exchange's duration, or return "" when its start or end was not saved. */
function workedLabel(turn) {
  const started = Date.parse(turn?.started_at || "");
  const completed = Date.parse(turn?.completed_at || "");
  if (!Number.isFinite(started) || !Number.isFinite(completed) || completed < started) return "";
  return `Worked for ${elapsedLabel(completed - started)}`;
}
/** One 24 px Material Design icon, the set Home Assistant uses, filled with the text color. */
function mdiIcon(path, className) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("row-icon", className);
  const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}
/** mdiPin: a pinned chat. */
function pinIcon() {
  return mdiIcon("M16,12V4H17V2H7V4H8V12L6,14V16H11.2V22H12.8V16H18V14L16,12Z", "pin-icon");
}
/** mdiClockOutline: a message that waits in the queue. */
function queueIcon() {
  return mdiIcon(
    "M12,20A8,8 0 0,0 20,12A8,8 0 0,0 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20M12,2A10,10 0 0,1 22,12A10,10 0 0,1 12,22C6.47,22 2,17.5 2,12A10,10 0 0,1 12,2M12.5,7V12.25L17,14.92L16.25,16.15L11,13V7H12.5Z",
    "queue-icon",
  );
}
/** mdiMessageOutline: an ordinary chat. */
function chatIcon() {
  return mdiIcon("M20,2H4A2,2 0 0,0 2,4V22L6,18H20A2,2 0 0,0 22,16V4A2,2 0 0,0 20,2M20,16H5.17L4,17.17V4H20V16Z", "chat-icon");
}
/** A small spinner for a chat that is working now. */
function spinnerIcon() {
  const spinner = textNode("span", "", "row-icon row-spinner");
  spinner.setAttribute("aria-hidden", "true");
  return spinner;
}
/**
 * The Home Assistant theme variables the page reads, by name without the leading "--". Home Assistant sets them on
 * its own document; the page runs in an iframe and does not inherit them, so haTheme() copies them to this page's
 * root. Each use in chat.css and studio.css has a fallback, so a name a frontend version lacks changes nothing.
 */
const haThemeTokens = [
  // Colors: studio.css maps these onto the page's own --bg, --sidebar, --surface, --text, --muted, --line and --accent.
  "primary-color", "primary-background-color", "secondary-background-color", "card-background-color",
  "primary-text-color", "secondary-text-color", "divider-color", "disabled-text-color", "error-color", "warning-color",
  "text-light-primary-color",
  // Filled buttons and filled fields, as on the add-on's Configuration tab.
  "ha-color-fill-primary-loud-resting", "ha-color-on-primary-loud",
  "input-fill-color", "input-ink-color", "input-label-ink-color", "input-idle-line-color",
  // Font and type scale.
  "ha-font-family-body", "ha-font-size-s", "ha-font-size-m",
];
/** The filled colors that carry text, each with the variable of the text on it. */
const haFillTokens = [
  ["primary-color", "text-light-primary-color"],
  ["ha-color-fill-primary-loud-resting", "ha-color-on-primary-loud"],
];
/** The least contrast of white text on a filled color (WCAG 2, level AA). */
const MIN_CONTRAST = 4.5;
// A canvas turns any opaque CSS color into #rrggbb; nothing is drawn on it.
const colorReader = document.createElement("canvas").getContext("2d");
/** The WCAG contrast of white text on a color, given as red, green and blue from 0 to 255. */
function whiteContrast(channels) {
  const [red, green, blue] = channels.map((channel) => {
    const part = channel / 255;
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  });
  return 1.05 / (0.2126 * red + 0.7152 * green + 0.0722 * blue + 0.05);
}
/**
 * A darker form of a color on which white text is easy to read, or "" when the color can stay: it passes
 * already, or it cannot be read. Home Assistant's own blue has a fixed darker blue; any other color loses 5 %
 * of its light at a time until it passes.
 */
function darkerFill(color) {
  colorReader.fillStyle = "#000000"; // The canvas keeps this black when it cannot read the color; black passes.
  colorReader.fillStyle = color;
  const hex = colorReader.fillStyle;
  if (!/^#[0-9a-f]{6}$/.test(hex)) return "";
  if (hex === "#009ac7") return "#00708f";
  const channels = [1, 3, 5].map((start) => parseInt(hex.slice(start, start + 2), 16));
  let darker = channels;
  for (let percent = 95; whiteContrast(darker) < MIN_CONTRAST; percent -= 5)
    darker = channels.map((channel) => Math.round((channel * percent) / 100));
  return darker === channels ? "" : `rgb(${darker.join(", ")})`;
}
/**
 * Follow Home Assistant's theme: copy its variables to this page's root and set data-theme to light or dark. A
 * variable the theme does not set is removed, so a theme change never leaves an old color behind. In the light
 * theme, a filled color too light for white text is made darker on this page, with white text on it. With no parent
 * window (the standalone preview) or one the page may not read, the page keeps its own palette and the system's
 * light or dark setting.
 */
function haTheme() {
  let dark = matchMedia("(prefers-color-scheme: dark)").matches;
  try {
    if (window.parent !== window) {
      const host = window.parent.document.querySelector("home-assistant") || window.parent.document.documentElement;
      const style = window.parent.getComputedStyle(host);
      if (typeof host.hass?.themes?.darkMode === "boolean") dark = host.hass.themes.darkMode;
      else if (style.colorScheme === "dark") dark = true;
      else if (style.colorScheme === "light") dark = false;
      for (const token of haThemeTokens) {
        const value = style.getPropertyValue("--" + token).trim();
        if (value) document.documentElement.style.setProperty("--" + token, value);
        else document.documentElement.style.removeProperty("--" + token);
      }
      for (const [fill, text] of dark ? [] : haFillTokens) {
        const darker = darkerFill(style.getPropertyValue("--" + fill).trim());
        if (!darker) continue;
        document.documentElement.style.setProperty("--" + fill, darker);
        document.documentElement.style.setProperty("--" + text, "#ffffff");
      }
    }
  } catch (_error) { /* A cross-origin parent: keep the page's own palette. */ }
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}
