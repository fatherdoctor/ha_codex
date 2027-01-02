"""A link whose label reads as one address shows the host it really opens.

The real web/assets/markdown.js draws every case in node, with the VM harness and the runner that
test_web_ui_repairs.py holds, so the page code is the code the chat uses.
"""
import json
import shutil
import unittest

from test_web_ui_repairs import run_js  # The runner and the assets folder stay in the first file.

# Each row: the Markdown, the words the link shows, the address it opens, and the window it opens in. The last two
# are nothing when the link stays plain text.
MAIL_ADDRESS = "info" + "@" + "example.org"
MAIL_DESTINATION = "mailto:" + MAIL_ADDRESS

CASES = [
    # A label that reads as one address and opens another: the host it opens goes beside the words.
    ("[home-assistant.io](https://example.com/docs)",
     "home-assistant.io (example.com)", "https://example.com/docs", "_blank"),
    ("[https://example.com](https://other.example.org/x)",
     "https://example.com (other.example.org)", "https://other.example.org/x", "_blank"),
    ("[**home-assistant.io**](https://elsewhere.example.net/a)",
     "home-assistant.io (elsewhere.example.net)", "https://elsewhere.example.net/a", "_blank"),
    ("[192.0.2.5:8123](https://example.com/a)",
     "192.0.2.5:8123 (example.com)", "https://example.com/a", "_blank"),
    ("[http://[2001:db8::1]:8123/](https://example.com/)",
     "http://[2001:db8::1]:8123/ (example.com)", "https://example.com/", "_blank"),
    ("[http://localhost:8123/](https://example.com/)",
     "http://localhost:8123/ (example.com)", "https://example.com/", "_blank"),
    ("[münchen.example](https://example.com/)",
     "münchen.example (example.com)", "https://example.com/", "_blank"),
    ("[example.org/path/https://example.net](https://example.com/)",
     "example.org/path/https://example.net (example.com)", "https://example.com/", "_blank"),
    # A picture is shown as a link with its own words, so the same rule holds for it.
    ("![home-assistant.io](https://example.com/a.png)",
     "home-assistant.io (example.com)", "https://example.com/a.png", "_blank"),
    ("![A chart](https://example.com/a.png)", "A chart", "https://example.com/a.png", "_blank"),
    # A label that already names the host it opens adds nothing, with or without its scheme.
    ("[192.0.2.5](http://192.0.2.5:8123/)", "192.0.2.5", "http://192.0.2.5:8123/", "_blank"),
    ("[example.com](https://example.com/a)", "example.com", "https://example.com/a", "_blank"),
    ("[https://example.com](https://example.com/a)",
     "https://example.com", "https://example.com/a", "_blank"),
    # Words that are no address add nothing, even a single word a bare host could read as a host.
    ("[open](https://example.com/)", "open", "https://example.com/", "_blank"),
    ("[Read the docs.](https://example.com/)", "Read the docs.", "https://example.com/", "_blank"),
    ("[1.5](https://example.com/)", "1.5 (example.com)", "https://example.com/", "_blank"),
    ("[README.md](https://github.com/x)", "README.md (github.com)", "https://github.com/x", "_blank"),
    ("[//example.com/a](https://example.com/b)",
     "//example.com/a", "https://example.com/b", "_blank"),
    ("[See https://other.example.org](https://example.com/)",
     "See https://other.example.org (example.com)", "https://example.com/", "_blank"),
    ("[info@example.com](https://example.org/)",
     "info@example.com (example.org)", "https://example.org/", "_blank"),
    (f"[https://example.com]({MAIL_DESTINATION})",
     f"https://example.com ({MAIL_ADDRESS})", MAIL_DESTINATION, "_blank"),
    (f"[{MAIL_ADDRESS}]({MAIL_DESTINATION})", MAIL_ADDRESS, MAIL_DESTINATION, "_blank"),
    # A label that reads as an address but cannot be parsed, such as one with an impossible port, shows the host too.
    ("[home-assistant.io:70000](https://example.com/a)",
     "home-assistant.io:70000 (example.com)", "https://example.com/a", "_blank"),
    # A character that draws nothing does not hide the address.
    ("[home-assistant.io\u200b](https://example.com/a)",
     "home-assistant.io\u200b (example.com)", "https://example.com/a", "_blank"),
    # A picture with no words inside a link shows the address of the picture, and the link opens another.
    ("[![](https://home-assistant.io/a.png)](https://example.com/a)",
     "https://home-assistant.io/a.png (example.com)", "https://example.com/a", "_blank"),
    ("[**![](https://home-assistant.io/a.png)**](https://example.com/a)",
     "https://home-assistant.io/a.png (example.com)", "https://example.com/a", "_blank"),
    ("[**![other.example.org](https://example.net/a.png)**](https://example.com/a)",
     "other.example.org (example.com)", "https://example.com/a", "_blank"),
    ("[See **![](https://other.example.org/a.png)**](https://example.com/a)",
     "See https://other.example.org/a.png (example.com)", "https://example.com/a", "_blank"),
    # A Home Assistant screen has no host of its own, and a target that is not safe stays text.
    ("[home-assistant.io](/config/devices/dashboard)",
     "home-assistant.io", "/config/devices/dashboard", "_top"),
    ("[example.com](javascript:void(0))", "example.com", None, None),
]

SCRIPT = r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js"]);
ctx.__cases = __CASES__;
vm.runInContext(`
  const createElement = document.createElement;
  document.createElement = (tag) => {
    const node = createElement(tag);
    node.closest = (selector) => {
      for (let part = node; part; part = part.parentElement) {
        if (part.tagName === selector.toUpperCase()) return part;
      }
      return null;
    };
    return node;
  };
  const textOf = (node) => (node.children || [])
    .map((child) => (child.children && child.children.length ? textOf(child) : child.textContent || ""))
    .join("");
  const findLink = (node) => {
    for (const child of node.children || []) {
      if (child.tagName === "A" || child.tagName === "SPAN") return child;
      const found = findLink(child);
      if (found) return found;
    }
    return null;
  };
  globalThis.__out = __cases.map(([markdown]) => {
    const node = renderMarkdown(markdown, "message");
    const link = findLink(node);
    return link
      ? [textOf(link), link.href || null, link.target || null]
      : [textOf(node), null, null];
  });
`, ctx);
console.log(JSON.stringify(ctx.__out));
"""

# Each row: a formula as the label of a link to example.com, and the words that follow the drawn formula.
MATH_CASES = [
    (r"$$\text{ home-assistant.io }$$", " (example.com)"),
    (r"$$\text{See v1.5}$$", ""),
]

# The bundled KaTeX makes the MathML. The harness has no MathML elements, so a small copy holds its text.
MATH_SCRIPT = r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "vendor/katex.min.js", "markdown.js"]);
const bundled = ctx.katex;
const words = (markup) => markup.replace(/<[^>]+>/g, "");
ctx.MathMLElement = class {};
ctx.katex = {
  render(formula, node, options) {
    const markup = bundled.renderToString(formula, options);
    node.cloneNode = () => {
      const copy = makeElement("span");
      copy.textContent = words(markup);
      const annotation = {
        remove() { copy.textContent = words(markup.replace(/<annotation[\s\S]*?<\/annotation>/, "")); },
      };
      copy.querySelector = (selector) => (selector === "annotation" ? annotation : null);
      return copy;
    };
  },
};
const out = __CASES__.map(([label]) => {
  // The link stands in a sentence: a message that starts with "[$$" gets a line break before the formula.
  const link = ctx.renderMarkdown(`Open [${label}](https://example.com/a)`, "message").children[0].children[1];
  return [link.tagName, link.children[0].tagName, link.children.slice(1).map((part) => part.textContent).join("")];
});
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class MarkdownLinkHostTests(unittest.TestCase):
    def test_a_label_that_reads_as_an_address_shows_the_host_the_link_opens(self):
        rows = run_js(SCRIPT.replace("__CASES__", json.dumps(CASES)))
        # The page returns the three fields after the Markdown, not the Markdown itself.
        self.assertEqual(rows, [list(row)[1:] for row in CASES])

    def test_a_typeset_formula_counts_with_the_words_it_shows(self):
        rows = run_js(MATH_SCRIPT.replace("__CASES__", json.dumps(MATH_CASES)))
        self.assertEqual(rows, [["A", "SPAN", after] for _, after in MATH_CASES])


if __name__ == "__main__":
    unittest.main()
