// Math in chat replies is typeset by the bundled KaTeX as MathML, with the bundled math font (CX-MATH-RENDER).
// Run with tests/web_fixture.py serving the page on port 9137. The messages are built by the page's own
// renderMarkdown, the function that draws every chat message, and shown in a box the width of a message.
// 1. The quadratic formula gives a math element, in a sentence (\( \)) and on its own line (\[ \] and $$ $$).
// 2. A \left( around a fraction is at least as high as the fraction, and the bundled math font is loaded.
// 3. \href and \includegraphics make no link and no image; their text has the color of the text around it.
// 4. An unknown command, a 2,001-character formula and a browser with no MathML show the source as code.
// 5. At phone width a wide matrix scrolls inside its message; the message itself does not get wider.
// 6. Math follows the text color in the light and the dark theme.
// 7. A redraw copies the typeset element and does not call katex.render again.
// 8. With 200 formulas, the ones past the 300 ms limit show as code, and a later redraw typesets them.
// 9. A chat list preview shows the source of a formula.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

const base = 'http://127.0.0.1:9137/preview/';
const QUADRATIC = 'x = \\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}';

/** Draw `text` as a chat message in a box of the given width; return a summary of what it holds. */
function show(page, text, width = 600) {
  return page.evaluate(([text, width]) => {
    const box = document.createElement('div');
    box.className = 'test-math-box';
    box.style.cssText = `position: absolute; top: 0; left: 0; width: ${width}px; background: var(--bg); z-index: 99`;
    box.append(renderMarkdown(text, 'message'));
    document.querySelector('.test-math-box')?.remove();
    document.body.append(box);
    return {
      math: box.querySelectorAll('.md-math math').length,
      display: box.querySelectorAll('.md-math-display math[display="block"]').length,
      code: [...box.querySelectorAll('code')].map(code => code.textContent),
      links: box.querySelectorAll('a, img').length,
    };
  }, [text, width]);
}

/** Count the katex.render calls while `action` runs. */
async function renderCalls(page, action) {
  await page.evaluate(() => {
    window.testRenderCalls = 0;
    const render = katex.render;
    katex.render = (...args) => { window.testRenderCalls++; return render(...args); };
    window.testRestoreRender = () => { katex.render = render; };
  });
  await action();
  return page.evaluate(() => { window.testRestoreRender(); return window.testRenderCalls; });
}

/** Return the color of each element inside the math, and the color of the paragraph around it. */
function mathColors(page) {
  return page.evaluate(() => {
    const paragraph = document.querySelector('.test-math-box p');
    const colors = [...paragraph.querySelectorAll('.md-math math, .md-math math *')]
      .filter(node => node.localName !== 'annotation')
      .map(node => getComputedStyle(node).color);
    return {text: getComputedStyle(paragraph).color, colors: [...new Set(colors)]};
  });
}

/** Time the first formula the page typesets: KaTeX's cold start. */
async function timeColdStart(page) {
  const cold = await page.evaluate(() => {
    const start = performance.now();
    const node = renderMarkdown('Cold \\( \\sqrt{q^2 + 7} \\) start.', 'message');
    return {ms: performance.now() - start, math: node.querySelectorAll('math').length};
  });
  console.log(`first formula: ${cold.ms.toFixed(1)} ms`);
  assert.equal(cold.math, 1, 'the first formula is typeset within the limit');
}

async function checkTypesetting(page) {
  const inline = await show(page, `The roots are \\( ${QUADRATIC} \\) for any a.`);
  assert.deepEqual([inline.math, inline.display, inline.code], [1, 0, []], 'inline math is typeset in the sentence');
  const display = await show(page, `The roots:\n\n\\[ ${QUADRATIC} \\]\n\n$$ ${QUADRATIC} $$\n\nDone.`);
  assert.deepEqual([display.math, display.display, display.code], [2, 2, []], 'display math is typeset as a block');
  const annotation = await page.locator('.test-math-box annotation').first().textContent();
  assert.equal(annotation.trim(), QUADRATIC, 'the MathML keeps the LaTeX source');
}

async function checkBracketHeight(page) {
  await show(page, 'Then \\[ \\left( \\frac{a + 1}{b + 2} \\right) \\]');
  await page.evaluate(() => document.fonts.ready);
  const heights = await page.evaluate(() => {
    const math = document.querySelector('.test-math-box math');
    const paren = [...math.querySelectorAll('mo')].find(mo => mo.textContent === '(');
    return {paren: paren.getBoundingClientRect().height, frac: math.querySelector('mfrac').getBoundingClientRect().height};
  });
  assert.ok(heights.paren >= heights.frac, `the bracket (${heights.paren}px) is as high as the fraction (${heights.frac}px)`);
  // A system math font can also pass the height check, so the bundled face itself must load from the page's assets.
  const font = await page.evaluate(() => ({
    faces: [...document.fonts].filter(face => face.family.replace(/["']/g, '') === 'Codex Math').map(face => face.status),
    fetched: performance.getEntriesByType('resource').some(entry => entry.name.endsWith('/vendor/noto-sans-math.woff2')),
  }));
  assert.deepEqual(font.faces, ['loaded'], 'the bundled Codex Math face is declared and loaded');
  assert.ok(font.fetched, 'the page fetched the bundled noto-sans-math.woff2');
}

async function checkUntrusted(page) {
  const result = await show(page, 'See \\( \\href{https://example.com}{x} + \\includegraphics{https://example.com/a.png} \\) here.');
  assert.equal(result.math, 1, 'the formula is still typeset');
  assert.equal(result.links, 0, 'no link and no image');
  const {text, colors} = await mathColors(page);
  assert.deepEqual(colors, [text], 'the refused commands have the text color');
}

async function checkFallbacks(page) {
  const unknown = await show(page, 'Before\n\n\\[ \\notacommand{x} \\]\n\nand \\( \\alsonot \\) after.');
  assert.equal(unknown.math, 0, 'an unknown command is not typeset');
  assert.deepEqual(unknown.code, ['\\[ \\notacommand{x} \\]', '\\( \\alsonot \\)'], 'its source shows as code');
  // The formula between the delimiters keeps its two spaces: 1,999 letters make 2,001 characters.
  const tooLong = await show(page, `Long \\( ${'x'.repeat(1999)} \\) one.`);
  assert.deepEqual([tooLong.math, tooLong.code.length], [0, 1], 'a 2,001-character formula shows as code');
  const noMathML = await page.evaluate(() => {
    const saved = window.MathMLElement;
    delete window.MathMLElement;
    const node = renderMarkdown('Old \\( y = mx + b \\) view.', 'message');
    window.MathMLElement = saved;
    return [node.querySelectorAll('math').length, node.querySelector('code')?.textContent];
  });
  assert.deepEqual(noMathML, [0, '\\( y = mx + b \\)'], 'a browser with no MathML shows the source as code');
  const again = await show(page, 'Old \\( y = mx + b \\) view.');
  assert.equal(again.math, 1, 'that fallback is not kept: a browser with MathML typesets the formula');
}

async function checkPhoneScroll(page) {
  const cells = Array.from({length: 24}, (_, i) => `a_{${i}}`).join(' & ');
  await show(page, `A wide one:\n\n\\[ \\begin{pmatrix} ${cells} \\\\ ${cells} \\end{pmatrix} \\]`, 358);
  const sizes = await page.evaluate(() => {
    const box = document.querySelector('.test-math-box');
    const block = box.querySelector('.md-math-display');
    return {box: box.scrollWidth, width: box.clientWidth, block: block.scrollWidth, shown: block.clientWidth,
            overflow: getComputedStyle(block).overflowX};
  });
  assert.equal(sizes.overflow, 'auto');
  assert.ok(sizes.block > sizes.shown, 'the matrix is wider than the message and scrolls');
  assert.ok(sizes.box <= sizes.width, 'the message does not get wider');
}

async function checkThemes(page) {
  const seen = [];
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({colorScheme});
    // The page sets its theme from Home Assistant, or from the system when it has no Home Assistant around it.
    await page.evaluate(() => haTheme());
    await show(page, `Theme \\( ${QUADRATIC} \\) check.`);
    const {text, colors} = await mathColors(page);
    assert.deepEqual(colors, [text], `${colorScheme}: math has the text color`);
    seen.push(text);
  }
  assert.notEqual(seen[0], seen[1], 'the two themes have different text colors');
  await page.emulateMedia({colorScheme: 'light'});
  await page.evaluate(() => haTheme());
}

async function checkRedraw(page) {
  const text = `Redraw \\( ${QUADRATIC} + 1 \\) and \\[ e^{i\\pi} + 1 = 0 \\]`;
  assert.equal(await renderCalls(page, () => show(page, text)), 2, 'the first draw typesets both formulas');
  assert.equal(await renderCalls(page, () => show(page, text)), 0, 'a redraw typesets nothing again');
  assert.equal((await show(page, text)).math, 2, 'and still shows both');
}

async function checkTimeLimit(page) {
  const text = Array.from({length: 200}, (_, i) => `Item \\( x_{${i}} = \\frac{${i}}{z} \\)`).join('\n\n');
  // Each formula takes 5 ms here, so the 300 ms limit ends the typesetting part way through.
  const slow = await page.evaluate(text => {
    const render = katex.render;
    katex.render = (...args) => { const end = performance.now() + 5; while (performance.now() < end); return render(...args); };
    const start = performance.now();
    const node = renderMarkdown(text, 'message');
    const elapsed = performance.now() - start;
    katex.render = render;
    return {elapsed, math: node.querySelectorAll('math').length, code: node.querySelectorAll('code').length};
  }, text);
  console.log(`200 slow formulas: ${slow.elapsed.toFixed(0)} ms, ${slow.math} typeset, ${slow.code} as code`);
  assert.ok(slow.math > 0 && slow.code > 0 && slow.math + slow.code === 200, 'formulas past the limit show as code');
  assert.ok(slow.elapsed < 600, 'the limit holds the drawing time');
  const fast = await page.evaluate(text => {
    const start = performance.now();
    const node = renderMarkdown(text, 'message');
    return {elapsed: performance.now() - start, math: node.querySelectorAll('math').length};
  }, text);
  console.log(`200 formulas redrawn: ${fast.elapsed.toFixed(0)} ms, ${fast.math} typeset`);
  assert.equal(fast.math, 200, 'a later redraw typesets the formulas the limit left as code');
}

async function checkPreview(page) {
  const preview = await page.evaluate(() => markdownPlain('Area is \\( \\pi r^2 \\) here.'));
  assert.equal(preview, 'Area is \\pi r^2 here.');
}

(async () => {
  const browser = await chromium.launch({headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  try {
    const context = await browser.newContext({viewport: {width: 390, height: 844}});
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(base);
    await page.waitForFunction(() => typeof renderMarkdown === 'function' && typeof katex === 'object');
    await timeColdStart(page);
    await checkTypesetting(page);
    await checkBracketHeight(page);
    await checkUntrusted(page);
    await checkFallbacks(page);
    await checkPhoneScroll(page);
    await checkThemes(page);
    await checkRedraw(page);
    await checkTimeLimit(page);
    await checkPreview(page);
    assert.deepEqual(errors, [], 'no page errors');
    console.log('browser_math: PASS');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exit(1);
});
