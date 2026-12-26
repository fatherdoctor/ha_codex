"use strict";
// Whether the page still reaches the worker. The reads of the list, the open chat and its steps go through followRead();
// controls() shows the state. Loads after chat-core.js and uses the later files only once every script has loaded.

// A read without an answer for this long is late. It still runs on, up to its own limit in chat-core.js.
const READ_LATE_MS = 5000;
// The reads that failed or are late, by name ("list", "chat" or "steps"), with the state.generation they belong to.
const failedReads = new Map();
// The number of the newest read that got an answer, by name.
const answeredReads = new Map();
let readCount = 0;
/** Whether the page waits for the worker to answer again. A failed read of a chat that is no longer open says nothing. */
function connectionLost() {
  return [...failedReads].some(([name, generation]) => name === "list" || generation === state.generation);
}
/** Whether an error means that no complete answer of the worker came. Its own refusals are answers. */
function noAnswer(error) {
  return !error.status || Boolean(error.unreadable);
}
/** Take over how one read went, and update the page when that changes the state of the connection. */
function noteRead({ name, generation, number }, failed) {
  if (name !== "list" && generation !== state.generation) return;
  const answered = answeredReads.get(name) || 0;
  if (failed && number < answered) return; // A newer read has an answer already.
  const before = connectionLost();
  if (failed) failedReads.set(name, generation);
  else {
    failedReads.delete(name);
    answeredReads.set(name, Math.max(number, answered));
  }
  if (before !== connectionLost()) controls();
}
/**
 * Wait for a read and return its answer. A read that is late or gets no answer sets the lost state, and the next answer
 * ends it. The error of a lost read is marked, so that no error line repeats what the connection line says.
 */
async function followRead(name, request) {
  const read = { name, generation: state.generation, number: ++readCount };
  const late = setTimeout(() => noteRead(read, true), READ_LATE_MS);
  try {
    const data = await request;
    noteRead(read, false);
    return data;
  } catch (error) {
    error.connectionLine = noAnswer(error);
    noteRead(read, error.connectionLine);
    throw error;
  } finally {
    clearTimeout(late);
  }
}
/** Show or hide the line in the chat and in the chat list; returns whether the connection is lost. */
function showConnection() {
  const lost = connectionLost();
  for (const id of ["connection-chat", "connection-list"]) $(id).hidden = !lost;
  return lost;
}
/** The error to show for an answer to a card: without an answer of the worker, nobody knows whether it arrived. */
function answerError(error) {
  if (error.connectionLine || !noAnswer(error)) return error;
  return new Error("Your answer could not be confirmed. Look at the chat again before you answer once more.");
}
