import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

function loadRuntime() {
  const bundle = new URL(
    "../../astrbot/core/utils/t2i/template/shiki_runtime.iife.js",
    import.meta.url,
  );
  const window = {};
  const loaded = [];
  // Observe parsing instead of relying on machine-dependent timing thresholds.
  runInNewContext(readFileSync(bundle, "utf8"), {
    window,
    JSON: {
      stringify: JSON.stringify,
      parse(source) {
        const value = JSON.parse(source);
        if (value.scopeName || value.tokenColors) loaded.push(value.name);
        return value;
      },
    },
  });
  return { loaded, window };
}

test("T2I parses grammars and themes only when highlighting a block", () => {
  const { loaded, window } = loadRuntime();
  const { highlightAllCodeBlocks, renderCodeToHtml } = window.AstrBotT2IShiki;
  highlightAllCodeBlocks({ querySelectorAll: () => [] }, "github-dark");
  assert.deepEqual(loaded, []);

  const python = renderCodeToHtml("print(42)", "py", "github-light");
  assert.match(python, /shiki github-light.*>print<\/span>/);
  assert.equal(renderCodeToHtml("print(42)", "python", "github-light"), python);
  assert.deepEqual(loaded.sort(), ["github-light", "python"]);

  const md = renderCodeToHtml(
    "```js\nconst x = 1\n```",
    "markdown",
    "github-light",
  );
  assert.match(md, />const<\/span>/);

  const parentElement = { classList: { contains: () => false } };
  const code = {
    className: "language-html",
    textContent: "<p>Hi</p>",
    parentElement,
  };
  highlightAllCodeBlocks({ querySelectorAll: () => [code] }, "github-dark");
  assert.match(parentElement.outerHTML, /shiki github-dark.*>p<\/span>/);
  assert.equal(
    renderCodeToHtml("<x>", "unknown"),
    renderCodeToHtml("<x>", "text"),
  );
});

test("T2I preloads grammars for code fences nested in Markdown blockquotes", () => {
  const cases = [
    {
      markdown: "> ```python\n> print(1)\n> ```\n",
      loadedLanguage: "python",
      highlightedToken: "print",
    },
    {
      markdown: ">   ```python\n>   print(1)\n>   ```\n",
      loadedLanguage: "python",
      highlightedToken: "print",
    },
    {
      markdown: ">> ~~~js\n>> const x = 1\n>> ~~~\n",
      loadedLanguage: "javascript",
      highlightedToken: "const",
    },
    {
      markdown: "> > ```js\n> > const x = 1\n> > ```\n",
      loadedLanguage: "javascript",
      highlightedToken: "const",
    },
  ];

  for (const { markdown, loadedLanguage, highlightedToken } of cases) {
    const { loaded, window } = loadRuntime();
    const html = window.AstrBotT2IShiki.renderCodeToHtml(
      markdown,
      "markdown",
      "github-light",
    );
    assert.match(
      html,
      new RegExp(
        `<span style="color:#[0-9A-Fa-f]{6}">${highlightedToken}</span>`,
      ),
      JSON.stringify(markdown),
    );
    assert.ok(loaded.includes(loadedLanguage), JSON.stringify(markdown));
  }

  for (const markdown of [
    "> ```\n> print(1)\n> ```\n",
    "> plain `code` and ``inline`` text\n> text ```python inline\n",
  ]) {
    const { loaded, window } = loadRuntime();
    window.AstrBotT2IShiki.renderCodeToHtml(
      markdown,
      "markdown",
      "github-light",
    );
    assert.deepEqual(
      loaded.sort(),
      ["github-light", "markdown"],
      JSON.stringify(markdown),
    );
  }
});
