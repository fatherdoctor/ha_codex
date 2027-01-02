"use strict";
/* global marked, katex */
/**
 * Markdown for chat messages.
 *
 * Messages are untrusted text. The bundled marked library only splits a message
 * into tokens; the elements are built here one at a time and every piece of
 * text is added as text, so nothing in a message can become markup or script.
 */
// Unusual text, such as thousands of unclosed asterisks, can keep the parser
// busy for minutes. A message that is very long or takes too long to parse is
// shown as plain text instead.
const MARKDOWN_MAX_LENGTH = 50000;
const MARKDOWN_BUDGET_MS = 300;
let markdownDeadline = 0;
/** Stop parsing once the time is used up; otherwise let the parser carry on. */
function markdownTick() {
  if (performance.now() > markdownDeadline)
    throw new Error("Markdown parsing took too long");
  return false;
}
const markdownParser = new marked.Marked({
  gfm: true,
  // A single Enter stays a line break, as it was before messages were formatted.
  breaks: true,
  tokenizer: {
    // The first rules tried for each block and for each piece of text.
    space: markdownTick,
    escape: markdownTick,
    // HTML is shown as typed and never interpreted. Leaving it to the text
    // rules keeps the Markdown around it working.
    html() {},
    // The exception is <br>, the only way to break a line inside a table cell.
    tag(src) {
      const match = /^<br\s*\/?>/i.exec(src);
      if (match) return { type: "html", raw: match[0], text: match[0] };
    },
  },
});
// Read math before marked treats a backslash before punctuation as an escape.
// Each token keeps its source with the delimiters, for the code fallback, and the
// formula without them. All three delimiters are two characters long.
markdownParser.use({
  extensions: [
    {
      name: "displayMath",
      level: "block",
      start(src) {
        return src.search(/^ {0,3}(?:\\\[|\$\$)/m);
      },
      tokenizer(src) {
        markdownTick();
        const match = /^ {0,3}(\\\[[\s\S]*?\\\]|\$\$[\s\S]*?\$\$)/.exec(src);
        if (!match) return;
        const end = /^[ \t]*(?:\n|$)/.exec(src.slice(match[0].length));
        if (end)
          return {
            type: "displayMath",
            raw: match[0] + end[0],
            text: match[1],
            formula: match[1].slice(2, -2),
            display: true,
          };
      },
    },
    {
      name: "inlineMath",
      level: "inline",
      start(src) {
        return src.search(/\\(?:\(|\[)|\$\$/);
      },
      tokenizer(src) {
        markdownTick();
        const match = /^(?:\\\([^\n]*?\\\)|\\\[[\s\S]*?\\\]|\$\$[\s\S]*?\$\$)/.exec(src);
        if (match)
          return {
            type: "inlineMath",
            raw: match[0],
            text: match[0],
            formula: match[0].slice(2, -2),
            // \[ \] and $$ $$ inside a sentence are still display math.
            display: !match[0].startsWith("\\("),
          };
      },
    },
  ],
});
const markdownInlineTags = { strong: "strong", em: "em", del: "del" };
const markdownLinkSchemes = ["http:", "https:", "mailto:"];
// The only Home Assistant screens a message can link to, each as the whole target.
const markdownScreenPath = new RegExp(`^(?:${[
  "/config/integrations/dashboard",
  "/config/integrations/dashboard/add\\?domain=[a-z0-9_]+",
  "/config/devices/dashboard",
  "/config/automation/dashboard",
  "/config/automation/edit/[A-Za-z0-9_]+",
].join("|")})$`);
/** Return a link target that is safe to open: a Home Assistant screen, a web or a mail address. */
function markdownUrl(href) {
  return markdownScreenPath.test(href) ? href : markdownWebUrl(href);
}
/** Return a web or mail address that is safe to open, or nothing for any other URL. */
function markdownWebUrl(href) {
  try {
    const url = new URL(href);
    return markdownLinkSchemes.includes(url.protocol) ? url.href : "";
  } catch (_) {
    // Relative targets such as file paths would open inside the worker's own page.
    return "";
  }
}
/** Build a link that opens outside the chat without passing the page along. */
function markdownLink(href, title) {
  const link = document.createElement("a");
  link.href = href;
  // The chat runs in a frame of Home Assistant, so its screens open in the top window.
  link.target = markdownScreenPath.test(href) ? "_top" : "_blank";
  link.rel = "noreferrer noopener";
  if (title) link.title = title;
  return link;
}
/** Build the read-only tick box of a task list item. */
function markdownCheckbox(token) {
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = Boolean(token.checked);
  box.disabled = true;
  return box;
}
/** The words a link or an image writes for itself: the text of a link's label, an image's alt text. */
function markdownLinkLabel(token) {
  if (token.type === "image") return (token.text || "").trim();
  let label = "";
  for (const part of token.tokens || []) {
    if (["text", "escape", "codespan", "inlineMath"].includes(part.type)) label += part.text ?? "";
    // The only HTML token this parser accepts is a line break.
    else if (part.type === "br" || part.type === "html") label += " ";
    else if (part.tokens) label += markdownLinkLabel(part);
  }
  return label.trim();
}
// Bare addresses need a recognizable host so ordinary words and plain numbers stay as they are.
const markdownBareAddress =
  /^(?:[\p{L}\p{M}\p{N}.-]+\.[\p{L}\p{M}][\p{L}\p{M}\p{N}-]*\.?|\d{1,3}(?:\.\d{1,3}){3}|\[[\da-f:.]+\])(?::\d+)?(?:[/?#]\S*)?$/iu;
const markdownAddressScheme = /^[a-z][a-z0-9+.-]*:\/\//i;
/** Return the host of an address, or nothing when the address cannot be read. */
function markdownHostName(address) {
  try {
    return new URL(address).hostname;
  } catch (_) {
    return "";
  }
}
/**
 * Return the host a link really opens when its label reads as one address and opens another, or nothing. A link
 * shows only its words, so a label of one place can send the owner to another; the host the link opens is added
 * beside those words. Words that are no address, a label that already names the host it opens, and a target with no
 * host of its own, such as a Home Assistant screen or a target that stays text, add nothing.
 */
function markdownOpenedHost(token, href) {
  // A picture with no words inside a link shows its own address, so that address is what the link reads as.
  const picture = (token.tokens || []).find((part) => part.type === "image");
  // Characters that draw nothing, such as a zero-width space, must not hide an address from the check.
  const label = (markdownLinkLabel(token) || picture?.href || "").replace(/\p{Cf}/gu, "");
  const hasScheme = markdownAddressScheme.test(label);
  if (/\s/.test(label) || (!hasScheme && !markdownBareAddress.test(label))) return "";
  const shown = markdownHostName(hasScheme ? label : `https://${label}`);
  const opened = markdownHostName(href);
  // A label with an impossible port still reads as an address, so one that cannot be parsed counts as another host.
  return shown !== opened ? opened : "";
}
/**
 * Return the download card for a link or image that points at a file the chat
 * offers, or null. `fileLink` comes from the page and knows the chat's files; it
 * also receives the words the link writes for itself, so the card can keep them
 * beside the name or path it shows.
 */
function markdownFileCard(token, parent, fileLink) {
  if (!fileLink || !["link", "image"].includes(token.type)) return null;
  return parent.closest("a") ? null : fileLink(token.href, markdownLinkLabel(token));
}
/** Add the text-level parts of a block: emphasis, code, links, line breaks. */
function markdownInline(tokens, parent, inCell = false, fileLink = null) {
  for (const token of tokens || []) {
    const card = markdownFileCard(token, parent, fileLink);
    if (card) parent.append(card);
    else if (markdownInlineTags[token.type]) {
      const node = document.createElement(markdownInlineTags[token.type]);
      parent.append(node);
      markdownInline(token.tokens, node, inCell, fileLink);
    } else if (token.type === "codespan") {
      parent.append(markdownCodeSpan(token.text));
    } else if (token.type === "inlineMath") {
      parent.append(mathElement(token) ?? markdownCodeSpan(token.text));
    } else if (token.type === "br" || (inCell && token.type === "html")) {
      parent.append(document.createElement("br"));
    } else if (token.type === "checkbox") {
      parent.append(markdownCheckbox(token));
    } else if (token.type === "link") {
      const href = markdownUrl(token.href);
      // Any other target keeps its label only.
      const node = href
        ? markdownLink(href, token.title)
        : document.createElement("span");
      parent.append(node);
      markdownInline(token.tokens, node, inCell, fileLink);
      // A label that reads as one address and opens another says where it goes.
      const host = markdownOpenedHost(token, href);
      if (host) node.append(` (${host})`);
    } else if (token.type === "image") {
      // Images are never loaded from a message, because a remote one would
      // tell its server that the message was read. Offer a link instead.
      const href = parent.closest("a") ? "" : markdownWebUrl(token.href);
      const label = token.text || token.href;
      if (href) {
        const link = markdownLink(href, token.title);
        link.append(label);
        // The words of a picture can read as another address too.
        const host = markdownOpenedHost(token, href);
        if (host) link.append(` (${host})`);
        parent.append(link);
      } else parent.append(label);
    } else if (token.tokens) markdownInline(token.tokens, parent, inCell, fileLink);
    else
      parent.append(
        ["text", "escape"].includes(token.type) ? token.text : token.raw,
      );
  }
}
/** Inline code: the text in a code element, shown as typed. */
function markdownCodeSpan(text) {
  const code = document.createElement("code");
  code.textContent = text;
  return code;
}
/** Build one table cell, aligned as its column asks. */
function markdownCell(cell, tag, fileLink) {
  const node = document.createElement(tag);
  if (cell.align) node.style.textAlign = cell.align;
  markdownInline(cell.tokens, node, true, fileLink);
  return node;
}
/** Add the block-level parts of a message: paragraphs, lists, code, tables. */
function markdownBlocks(tokens, parent, fileLink = null) {
  for (const token of tokens || []) {
    if (token.type === "space" || token.type === "def") continue;
    if (token.type === "paragraph") {
      const node = document.createElement("p");
      markdownInline(token.tokens, node, false, fileLink);
      parent.append(node);
    } else if (token.type === "heading") {
      // The page already uses h1 and h2, so message headings start below them.
      const node = document.createElement(`h${Math.min(token.depth + 2, 6)}`);
      markdownInline(token.tokens, node, false, fileLink);
      parent.append(node);
    } else if (token.type === "code") {
      parent.append(markdownCodeBlock(token));
    } else if (token.type === "displayMath") {
      parent.append(mathElement(token) ?? markdownCodeBlock(token));
    } else if (token.type === "blockquote") {
      const node = document.createElement("blockquote");
      markdownBlocks(token.tokens, node, fileLink);
      parent.append(node);
    } else if (token.type === "list") {
      const list = document.createElement(token.ordered ? "ol" : "ul");
      if (token.ordered && Number(token.start) !== 1)
        list.start = Number(token.start);
      for (const item of token.items) {
        const node = document.createElement("li");
        if (item.task) node.className = "md-task";
        markdownBlocks(item.tokens, node, fileLink);
        list.append(node);
      }
      parent.append(list);
    } else if (token.type === "checkbox") {
      parent.append(markdownCheckbox(token));
    } else if (token.type === "table") {
      // The wrapper scrolls a wide table sideways instead of the whole chat.
      const wrapper = document.createElement("div");
      wrapper.className = "md-table";
      const table = document.createElement("table");
      const head = document.createElement("tr");
      for (const cell of token.header) head.append(markdownCell(cell, "th", fileLink));
      table.createTHead().append(head);
      const body = table.createTBody();
      for (const cells of token.rows) {
        const row = document.createElement("tr");
        for (const cell of cells) row.append(markdownCell(cell, "td", fileLink));
        body.append(row);
      }
      wrapper.append(table);
      parent.append(wrapper);
    } else if (token.type === "hr") parent.append(document.createElement("hr"));
    // The text of a list item that has no blank lines around it.
    else if (token.tokens) markdownInline(token.tokens, parent, false, fileLink);
    else parent.append(token.text ?? token.raw);
  }
}
/**
 * A code block: a bar with the Copy button at its left and the language name,
 * then the code. The bar sits above the code, so the button never covers the
 * first line on a narrow screen.
 */
function markdownCodeBlock(token) {
  const block = document.createElement("div");
  block.className = "md-code";
  const bar = document.createElement("div");
  bar.className = "md-code-bar";
  const pre = document.createElement("pre");
  const code = document.createElement("code");
  code.textContent = token.text;
  pre.append(code);
  // The hidden status is placed against the bar, so it scrolls with the message.
  bar.style.position = "relative";
  const status = document.createElement("span");
  status.className = "sr-only";
  status.setAttribute("role", "status");
  bar.append(markdownCopyButton(code, status), status);
  const lang = (token.lang || "").trim().split(/\s+/)[0];
  if (lang) {
    const label = document.createElement("span");
    label.className = "md-lang";
    label.textContent = lang;
    bar.append(label);
  }
  block.append(bar, pre);
  return block;
}
const COPY_LABEL = "Copy";
const COPY_RESET_MS = 2000;
/**
 * A button that copies the text of `code`, then shows for a moment what it did.
 * Its accessible name stays "Copy code", so `status`, a live region, tells a
 * screen reader the outcome.
 */
function markdownCopyButton(code, status) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "md-copy";
  button.textContent = COPY_LABEL;
  button.setAttribute("aria-label", "Copy code");
  let reset = 0;
  button.addEventListener("click", async () => {
    // Emptied first, so a second click with the same outcome is a change too.
    status.textContent = "";
    const copied = await copyCodeText(code);
    button.textContent = copied ? "Copied" : "Selected, copy it";
    status.textContent = copied ? "Code copied" : "Copy failed. The code is selected, copy it by hand.";
    clearTimeout(reset);
    reset = setTimeout(() => {
      button.textContent = COPY_LABEL;
      status.textContent = "";
    }, COPY_RESET_MS);
  });
  return button;
}
/**
 * Put the text of `code` on the clipboard and return true. Some web views, such
 * as a phone app's, have no clipboard or refuse it; then select the text so the
 * owner can copy it by hand, and return false.
 */
async function copyCodeText(code) {
  try {
    await navigator.clipboard.writeText(code.textContent);
    return true;
  } catch (_) {
    const range = document.createRange();
    range.selectNodeContents(code);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    return false;
  }
}
// Math is typeset by the bundled KaTeX as MathML, which the browser draws in the
// text color with the bundled math font. A formula that KaTeX refuses, that is
// too long, or that starts after the time limit shows as code instead.
const MATH_MAX_LENGTH = 2000;
const MATH_BUDGET_MS = 300;
const MATH_CACHE_SIZE = 500;
const MATH_OPTIONS = {
  output: "mathml",
  throwOnError: true,
  // No links, images or classes from a message, as for Markdown images.
  trust: false,
  // A refused command shows as its source in the text color, not in red.
  errorColor: "currentColor",
  // Stop a macro loop or a huge size at once.
  maxExpand: 1000,
  maxSize: 5,
};
let mathDeadline = 0;
// The typeset element of each formula, so a redraw copies it instead of typesetting
// again. A formula KaTeX refused or one that is too long is kept as null.
const mathCache = new Map();
/** Return the typeset element of a math token, or null to show its source as code. */
function mathElement(token) {
  const key = (token.display ? "d" : "i") + token.formula;
  if (mathCache.has(key)) return mathCache.get(key)?.cloneNode(true) ?? null;
  // An old web view with no MathML, or a script that did not load.
  if (typeof MathMLElement === "undefined" || typeof katex === "undefined") return null;
  let node = null;
  if (token.formula.length <= MATH_MAX_LENGTH) {
    // Out of time: not kept, so a later redraw typesets the formula.
    if (performance.now() > mathDeadline) return null;
    node = mathTypeset(token);
  }
  if (mathCache.size >= MATH_CACHE_SIZE) mathCache.clear();
  mathCache.set(key, node);
  return node?.cloneNode(true) ?? null;
}
/** Typeset one formula with KaTeX, or return null when KaTeX refuses it. */
function mathTypeset(token) {
  const node = document.createElement("span");
  node.className = token.display ? "md-math md-math-display" : "md-math";
  try {
    katex.render(token.formula, node, { ...MATH_OPTIONS, displayMode: token.display });
    return node;
  } catch (_) {
    return null;
  }
}
// The chat is redrawn whenever it changes, so each message is parsed only once.
const markdownCache = new Map();
/** Split a message into Markdown tokens, or return null to show it as plain text. */
function markdownTokens(text) {
  if (text.length > MARKDOWN_MAX_LENGTH) return null;
  if (markdownCache.has(text)) return markdownCache.get(text);
  let tokens = null;
  markdownDeadline = performance.now() + MARKDOWN_BUDGET_MS;
  try {
    tokens = markdownParser.lexer(text);
  } catch (_) {
    // Too slow, or nested too deeply for the parser.
  }
  if (markdownCache.size >= 200) markdownCache.clear();
  markdownCache.set(text, tokens);
  return tokens;
}
/**
 * Build a message element with its text formatted as Markdown. `fileLink`, when
 * given, turns a link to one of the chat's own files into a download card.
 */
function renderMarkdown(text, className, fileLink = null) {
  const node = document.createElement("div");
  node.className = className;
  text = String(text || "");
  const tokens = markdownTokens(text);
  // One time limit for all the formulas of the message.
  mathDeadline = performance.now() + MATH_BUDGET_MS;
  if (tokens)
    try {
      markdownBlocks(tokens, node, fileLink);
      node.classList.add("markdown");
      return node;
    } catch (_) {
      node.replaceChildren();
    }
  node.textContent = text;
  return node;
}
/** Return a message without its Markdown symbols, for one-line previews. */
function markdownPlain(text) {
  const node = renderMarkdown(text, "");
  for (const label of node.querySelectorAll(".md-code-bar")) label.remove();
  // A preview shows the source of a formula, not the text of its symbols.
  for (const math of node.querySelectorAll(".md-math")) {
    math.textContent = math.querySelector("annotation")?.textContent ?? math.textContent;
  }
  // Blocks carry no spaces between them, so keep their words apart.
  for (const part of node.querySelectorAll(
    "p, li, h3, h4, h5, h6, pre, th, td, br",
  )) {
    part.before(" ");
    part.after(" ");
  }
  return node.textContent.replace(/\s+/g, " ").trim();
}
