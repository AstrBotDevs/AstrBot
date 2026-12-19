import { createRequire } from "node:module";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { build } from "vite";

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const dashboardRoot = path.resolve(__dirname, "..");
const runtimeOutputFile = path.resolve(
  dashboardRoot,
  "..",
  "astrbot",
  "core",
  "utils",
  "t2i",
  "template",
  "shiki_runtime.iife.js",
);
const shikiRequire = createRequire(require.resolve("shiki/package.json"));

const languageNames = [
  "bash",
  "c",
  "css",
  "cpp",
  "csharp",
  "dart",
  "go",
  "html",
  "javascript",
  "json",
  "jsx",
  "kotlin",
  "lua",
  "markdown",
  "php",
  "powershell",
  "python",
  "r",
  "ruby",
  "rust",
  "scala",
  "sql",
  "swift",
  "tsx",
  "typescript",
  "xml",
  "yaml",
];

const themeNames = ["github-light", "github-dark"];

const languageAliases = {
  bat: "powershell",
  "c++": "cpp",
  cc: "cpp",
  cjs: "javascript",
  cxx: "cpp",
  console: "bash",
  cts: "typescript",
  cs: "csharp",
  dockerfile: "bash",
  golang: "go",
  h: "c",
  "h++": "cpp",
  hh: "cpp",
  hpp: "cpp",
  env: "bash",
  htm: "html",
  js: "javascript",
  kt: "kotlin",
  kts: "kotlin",
  md: "markdown",
  mjs: "javascript",
  mts: "typescript",
  plain: "text",
  plaintext: "text",
  ps1: "powershell",
  pwsh: "powershell",
  py: "python",
  rs: "rust",
  shell: "bash",
  shellscript: "bash",
  sh: "bash",
  svg: "xml",
  text: "text",
  ts: "typescript",
  txt: "text",
  vue: "html",
  xhtml: "html",
  xml: "xml",
  yml: "yaml",
  zsh: "bash",
};

function resolveShikiModule(specifier) {
  return pathToFileURL(shikiRequire.resolve(specifier)).href;
}

async function buildVirtualSource() {
  const shikiImport = JSON.stringify(
    pathToFileURL(require.resolve("shiki")).href,
  );
  // Keep shared grammars in the bundle once and parse them only on first use.
  const grammars = {};
  const languages = { text: [] }; // Shiki handles plain text without a grammar.
  for (const name of languageNames) {
    const { default: langModule } = await import(
      resolveShikiModule(`@shikijs/langs/${name}`)
    );
    languages[name] = [...new Set(langModule.map((grammar) => grammar.name))];
    for (const grammar of langModule) {
      grammars[grammar.name] ??= JSON.stringify(grammar);
    }
  }

  const themes = {};
  for (const name of themeNames) {
    const { default: theme } = await import(
      resolveShikiModule(`@shikijs/themes/${name}`)
    );
    themes[name] = JSON.stringify(theme);
  }

  return `import { createHighlighterCoreSync, createJavaScriptRegexEngine } from ${shikiImport};

const grammars = ${JSON.stringify(grammars)};
const languages = ${JSON.stringify(languages)};
const themes = ${JSON.stringify(themes)};
const languageAliases = ${JSON.stringify(languageAliases)};
const loadedLanguages = new Set();
const loadedThemes = new Set();
let highlighter;

function hasOwn(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function normalizeLanguage(language) {
  const normalized = String(language || "").trim().toLowerCase();
  if (hasOwn(languageAliases, normalized)) {
    return languageAliases[normalized];
  }
  return hasOwn(languages, normalized) ? normalized : "text";
}

function normalizeTheme(theme) {
  const normalized = String(theme || "").trim();
  return hasOwn(themes, normalized) ? normalized : "github-light";
}

function extractLanguage(codeElement) {
  const className = codeElement.className || "";
  const match = className.match(/language-([\\w+#.-]+)/i);
  return match ? match[1] : "";
}

function ensureLanguage(lang) {
  const missing = languages[lang].filter((name) => !loadedLanguages.has(name));
  if (!missing.length) {
    return;
  }
  highlighter.loadLanguageSync(
    ...missing.map((name) => JSON.parse(grammars[name])),
  );
  missing.forEach((name) => loadedLanguages.add(name));
}

function preloadMarkdownFences(text) {
  for (const line of text.split(/\\r\\n|\\r|\\n/)) {
    let index = 0;
    const length = line.length;
    // Consume leading container markers: nested blockquotes and list items.
    while (index < length) {
      const ch = line[index];
      if (ch === " " || ch === "\\t" || ch === ">") {
        index += 1;
        continue;
      }
      let markerEnd;
      if (ch === "-" || ch === "+" || ch === "*") {
        markerEnd = index + 1;
      } else if (ch >= "0" && ch <= "9") {
        markerEnd = index;
        while (
          markerEnd < length &&
          line[markerEnd] >= "0" &&
          line[markerEnd] <= "9"
        ) {
          markerEnd += 1;
        }
        if (line[markerEnd] !== "." && line[markerEnd] !== ")") {
          break;
        }
        markerEnd += 1;
      } else {
        break;
      }
      // List markers must be followed by whitespace; blockquotes may be adjacent.
      let next = markerEnd;
      while (next < length && (line[next] === " " || line[next] === "\\t")) {
        next += 1;
      }
      if (next === markerEnd) {
        break;
      }
      index = next;
    }
    const ch = line[index];
    if (ch === "\`" || ch === "~") {
      const match = line
        .slice(index)
        .match(/^(?:\`{3,}|~{3,})[ \\t]*([^\\s\`~]+)/);
      if (match) {
        ensureLanguage(normalizeLanguage(match[1]));
      }
    }
  }
}

function renderCodeToHtml(code, language, theme) {
  const text = String(code || "");
  const lang = normalizeLanguage(language);
  const normalizedTheme = normalizeTheme(theme);
  highlighter ??= createHighlighterCoreSync({
    engine: createJavaScriptRegexEngine(),
    langs: [],
    themes: [],
  });

  if (!loadedThemes.has(normalizedTheme)) {
    highlighter.loadThemeSync(JSON.parse(themes[normalizedTheme]));
    loadedThemes.add(normalizedTheme);
  }

  try {
    ensureLanguage(lang);
    if (lang === "markdown") {
      preloadMarkdownFences(text);
    }
    return highlighter.codeToHtml(text, {
      lang,
      theme: normalizedTheme,
    });
  } catch (error) {
    console.warn("Failed to render T2I code block with Shiki.", error);
    return highlighter.codeToHtml(text, {
      lang: "text",
      theme: normalizedTheme,
    });
  }
}

function highlightAllCodeBlocks(root, theme) {
  if (!root) {
    return;
  }

  root.querySelectorAll("pre > code").forEach((codeElement) => {
    const preElement = codeElement.parentElement;
    if (!preElement || preElement.classList.contains("shiki")) {
      return;
    }

    preElement.outerHTML = renderCodeToHtml(
      codeElement.textContent || "",
      extractLanguage(codeElement),
      theme,
    );
  });
}

window.AstrBotT2IShiki = Object.freeze({
  highlightAllCodeBlocks,
  normalizeLanguage,
  renderCodeToHtml,
});
`;
}

async function main() {
  const tempDir = mkdtempSync(
    path.join(tmpdir(), "astrbot-t2i-shiki-runtime-"),
  );
  const entryPath = path.join(tempDir, "entry.mjs");

  try {
    writeFileSync(entryPath, await buildVirtualSource(), "utf-8");
    await build({
      configFile: false,
      esbuild: {
        charset: "ascii",
        // Keep embedded tab-newline pairs from becoming trailing whitespace.
        supported: { "template-literal": false },
      },
      logLevel: "info",
      publicDir: false,
      build: {
        chunkSizeWarningLimit: 1500,
        cssCodeSplit: false,
        emptyOutDir: false,
        lib: {
          entry: entryPath,
          fileName: () => path.basename(runtimeOutputFile),
          formats: ["iife"],
          name: "AstrBotT2IShikiRuntime",
        },
        minify: "esbuild",
        outDir: path.dirname(runtimeOutputFile),
        rollupOptions: {
          output: {
            inlineDynamicImports: true,
          },
        },
        sourcemap: false,
        target: "es2018",
      },
    });
  } finally {
    rmSync(tempDir, { force: true, recursive: true });
  }

  console.log(`Built ${runtimeOutputFile}`);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
