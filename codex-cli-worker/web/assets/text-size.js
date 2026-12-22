// Apply the text size before the page draws, so the page never jumps from one size to another while it loads.
// This is the one place that decides the size of a visit: the choice saved on this device, else "larger" on a
// touch screen and "normal" with a mouse. chat-settings.js starts from the size set here and keeps it in step after.
(() => {
  let size = null;
  try {
    size = localStorage.getItem("codex-text-size");
  } catch (_) {
    /* Storage may be disabled: the page takes the default of the device. */
  }
  if (!["normal", "larger", "largest"].includes(size))
    size = matchMedia("(pointer: coarse)").matches ? "larger" : "normal";
  if (size !== "normal") document.documentElement.dataset.textSize = size;
})();
