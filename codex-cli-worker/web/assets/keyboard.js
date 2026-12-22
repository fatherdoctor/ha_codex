"use strict";
/**
 * Keep the message box and the other text fields in view while an on-screen
 * keyboard is open. The Home Assistant app shows this page in a frame that
 * does not always get shorter when the keyboard opens, so a page that fills
 * 100dvh can end under the keyboard. While a keyboard covers part of the page,
 * the page sets --visible-height to the part above it (chat.css sizes the page
 * and the open dialog to it), and the focused field scrolls into that part.
 */
(() => {
  const root = document.documentElement;
  // The time an on-screen keyboard takes to open, for a frame that gets no resize event.
  const KEYBOARD_OPEN_MS = 350;
  const FIELDS =
    'textarea, select, [contenteditable="true"], input:not([type="checkbox"], [type="radio"], [type="button"], [type="submit"], [type="file"], [type="range"])';

  /** The visual viewport of the Home Assistant page around this frame, or null when the page cannot read it. */
  function hostViewport() {
    try {
      if (!window.frameElement) return null;
      return window.parent.visualViewport || null;
    } catch (_) {
      // A frame from another origin: only this page's own viewport counts.
      return null;
    }
  }

  /** The height of this page, in CSS pixels, that no keyboard covers. */
  function visibleHeight() {
    const own = window.visualViewport;
    let height = own ? own.height : window.innerHeight;
    const host = hostViewport();
    if (host) {
      const frame = window.frameElement.getBoundingClientRect();
      height = Math.min(height, host.offsetTop + host.height - frame.top);
    }
    return Math.round(height);
  }

  /** True while a pinch zoom is in use: the viewport is then smaller because of the zoom, not a keyboard. */
  function zoomed() {
    const viewports = [window.visualViewport, hostViewport()];
    return viewports.some((viewport) => viewport && viewport.scale > 1.01);
  }

  /** Size the page to the part above the keyboard, or give it the full height back. */
  function fit() {
    if (zoomed()) return;
    const height = visibleHeight();
    if (height > 0 && height < window.innerHeight - 1) {
      root.style.setProperty("--visible-height", `${height}px`);
      root.dataset.keyboard = "open";
    } else {
      root.style.removeProperty("--visible-height");
      delete root.dataset.keyboard;
    }
  }

  /** Scroll the focused text field into the visible part of the page. */
  function reveal() {
    const field = document.activeElement;
    if (field && field.matches && field.matches(FIELDS))
      field.scrollIntoView({ block: "nearest" });
  }

  function onViewportChange() {
    fit();
    reveal();
  }

  for (const viewport of [window.visualViewport, hostViewport()]) {
    if (!viewport) continue;
    viewport.addEventListener("resize", onViewportChange);
    viewport.addEventListener("scroll", onViewportChange);
  }
  window.addEventListener("resize", onViewportChange);
  document.addEventListener("focusin", (event) => {
    if (!event.target.matches || !event.target.matches(FIELDS)) return;
    setTimeout(onViewportChange, KEYBOARD_OPEN_MS);
  });
  fit();
})();
