"use strict";
// Whether the page still reaches the worker, told by its own repeating reads: the list, the open chat and its steps.
// Loads right after chat-core.js; controls() in chat-shell.js shows the state and switches the answer buttons off.

// A read that has no answer after this many milliseconds counts as late. It still ends at its own, longer limit.
const LATE_READ_MS = 5000;
// The newest read of each kind, by name. Only that one counts, so an old answer never hides a newer failure.
const reads = new Map();
/** Whether the newest read of this kind failed or is late; without a name, whether any kind did. */
function connectionLost(name) {
  if (name) return Boolean(reads.get(name)?.lost);
  return [...reads.values()].some((read) => read.lost);
}
/** Keep how a read stands and, when that changes, update the lines and the buttons. */
function noteRead(name, read, lost) {
  if (reads.get(name) !== read || read.lost === lost) return;
  read.lost = lost;
  controls();
}
/** Whether a failed read means a lost connection. A refusal (4xx), such as a deleted chat, is an answer. */
function readLost({ status, answered }) {
  if (status >= 400 && status < 500) return false;
  return !answered || status >= 500;
}
/**
 * Run one read of the page and follow how it goes. The error of a lost read is marked, so that showError() leaves
 * it to the connection line. A read that starts while its kind is lost keeps that state until it is answered.
 */
async function watchRead(name, send) {
  const read = { lost: connectionLost(name) };
  reads.set(name, read);
  const late = setTimeout(() => noteRead(name, read, true), LATE_READ_MS);
  try {
    const data = await send();
    noteRead(name, read, false);
    return data;
  } catch (error) {
    error.lostRead = readLost(error);
    noteRead(name, read, error.lostRead);
    throw error;
  } finally {
    clearTimeout(late);
  }
}
/** Forget the reads of the chat that was open; selectChat() calls controls() after this. */
function forgetChatReads() {
  reads.delete("chat");
  reads.delete("steps");
}
/** Show or hide the connection line in the chat and in the chat list. */
function drawConnection() {
  for (const id of ["chat-connection", "list-connection"]) $(id).hidden = !connectionLost();
}
/**
 * The error to show for an answer to a permission or a question. The worker's own words stay, and so does an ended
 * session, which has its own banner. Anything else leaves open whether the answer arrived.
 */
function answerError(error) {
  if (error.lostRead || error.answered || error.status === 401) return error;
  return new Error("Your answer could not be confirmed. Look at this chat again before you answer once more.");
}
