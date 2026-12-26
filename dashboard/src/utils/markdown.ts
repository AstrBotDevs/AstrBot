/**
 * Shared Markdown rendering configuration for every WebUI surface.
 *
 * Chat messages, plugin READMEs, changelogs, announcements and release notes
 * all parse Markdown through these helpers, so the same file looks the same
 * everywhere: GitHub-flavored Markdown, raw HTML limited to safe tags (which
 * keeps `<details>`/`<summary>` working), never-visible HTML comments and
 * repository-relative links resolved against the source repository when the
 * surface knows it.
 */

import type { ParseOptions } from "markstream-vue";

/** Raw HTML policy shared by every renderer. */
export const MARKDOWN_HTML_POLICY = "safe" as const;

/** Live node budget used while a message is still streaming. */
export const MARKDOWN_MAX_LIVE_NODES = 320;

/** Heading typography shared by every renderer. */
export const MARKDOWN_HEADING_STYLE = {
  "--ms-text-h1": "1.5rem",
  "--ms-text-h2": "1.25rem",
  "--ms-text-h3": "1.125rem",
  "--ms-text-h4": "1rem",
  "--ms-text-h5": "1rem",
  "--ms-text-h6": "1rem",
  "--ms-flow-heading-1-mt": "0",
  "--ms-flow-heading-1-mb": "0.5em",
  "--ms-flow-heading-2-mt": "1em",
  "--ms-flow-heading-2-mb": "0.4em",
  "--ms-flow-heading-3-mt": "0.8em",
  "--ms-flow-heading-3-mb": "0.3em",
  "--ms-flow-heading-4-mt": "0.6em",
  "--ms-flow-heading-4-mb": "0.2em",
  "--ms-flow-heading-5-mt": "0.4em",
  "--ms-flow-heading-5-mb": "0.15em",
  "--ms-flow-heading-6-mt": "0.4em",
  "--ms-flow-heading-6-mb": "0.15em",
};

/** Options that vary per surface while the parser itself stays shared. */
export interface MarkdownRenderOptions {
  /** Base URL used to resolve relative links and images, when known. */
  baseUrl?: string | null;
  /** Whether the base URL points at a repository or at a fetched document. */
  baseKind?: "repo" | "document";
  /** Drops external targets that do not resolve to HTTPS. */
  httpsOnly?: boolean;
}

/** Minimal token shape shared by MarkdownIt and the streaming parser. */
export interface MarkdownTokenLike {
  type?: string;
  content?: string | null;
  attrs?: [string, string | null][] | null;
  children?: MarkdownTokenLike[] | null;
  href?: string | null;
  src?: string | null;
}

/** Kind of Markdown target being resolved. */
export type MarkdownUrlKind = "link" | "image";

/** Absolute targets (schemes, protocol-relative URLs and fragments). */
const ABSOLUTE_URL_RE = /^(?:[a-z][a-z0-9+.-]*:|\/\/|#)/i;

/** A GitHub repository URL such as `https://github.com/owner/repo(.git)`. */
const GITHUB_REPO_RE =
  /^https?:\/\/github\.com\/([^/\s]+)\/([^/\s]+?)(?:\.git)?\/?$/i;

/**
 * Matches a raw HTML URL attribute, quoted or unquoted, so URLs are resolved.
 *
 * `src`/`href` are matched through a negative lookbehind so `data-src` and
 * `data-href` are not mistaken for them. `srcset` is matched as its own
 * attribute because it carries a comma-separated candidate list, not one URL.
 */
const HTML_URL_ATTRIBUTE_RE =
  /(?<![-\w:])(src|href|srcset)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))/gi;

/** Matches any HTML entity so it can be decoded before the renderer escapes it. */
const HTML_ENTITY_RE = /&(#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);/g;

/**
 * Checks whether a Markdown block or inline value is only an HTML comment.
 *
 * Args:
 *   source: Raw HTML value coming from a Markdown token.
 *
 * Returns:
 *   True when the value contains nothing but a single HTML comment.
 */
export function isHtmlComment(source?: string | null): boolean {
  return /^\s*<!--[\s\S]*-->\s*$/.test(String(source ?? ""));
}

/**
 * Extracts the visible text of a heading token.
 *
 * Raw Markdown (for example `**Bold**` or `[text](url)`) must not leak into the
 * anchor slug, so only text and inline-code content is kept.
 *
 * Args:
 *   token: Heading inline token or one of its children.
 *
 * Returns:
 *   The text a reader would see for this token.
 */
function markdownInlineText(token?: MarkdownTokenLike | null): string {
  if (!token) return "";
  if (token.type === "image") return "";
  if (Array.isArray(token.children) && token.children.length > 0) {
    return token.children.map(markdownInlineText).join("");
  }
  if (token.type === "text" || token.type === "code_inline") {
    return String(token.content ?? "");
  }
  if (token.type === "html_inline") {
    return String(token.content ?? "").replace(/<[^>]*>/g, "");
  }
  return "";
}

/**
 * Builds a GitHub-style anchor slug for a Markdown heading.
 *
 * Args:
 *   text: Rendered heading text used to build the slug.
 *   usedIds: Ids already present in the document, both generated and authored.
 *
 * Returns:
 *   The unique slug, or an empty string when the text has no usable letters.
 */
export function slugifyMarkdownHeading(
  text: string,
  usedIds: Set<string>,
): string {
  const base = String(text ?? "")
    .trim()
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^\p{Letter}\p{Number}\s-]/gu, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-");

  if (!base) return "";

  let slug = base;
  let suffix = 1;
  while (usedIds.has(slug)) {
    slug = `${base}-${suffix}`;
    suffix += 1;
  }
  usedIds.add(slug);
  return slug;
}

/**
 * Collects ids authored in raw HTML so generated heading ids never collide.
 *
 * Args:
 *   tokens: Top-level Markdown tokens.
 *
 * Returns:
 *   Every `id` value found in raw HTML or token attributes.
 */
function collectMarkdownIds(tokens: MarkdownTokenLike[]): Set<string> {
  const ids = new Set<string>();
  const collectFromHtml = (html?: string | null) => {
    const value = String(html ?? "");
    const attributeRe = /\bid\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))/gi;
    for (const match of value.matchAll(attributeRe)) {
      const id = match[1] ?? match[2] ?? match[3];
      if (id) ids.add(id);
    }
  };
  const walk = (list: MarkdownTokenLike[]) => {
    for (const token of list) {
      if (token.type === "html_block" || token.type === "html_inline") {
        collectFromHtml(token.content);
      }
      if (Array.isArray(token.attrs)) {
        for (const [key, value] of token.attrs) {
          if (key === "id" && value) ids.add(value);
        }
      }
      if (Array.isArray(token.children)) walk(token.children);
    }
  };
  walk(tokens);
  return ids;
}

/**
 * Resolves a Markdown link or image target against a repository URL.
 *
 * GitHub repositories need distinct endpoints for files (`blob`) and images
 * (`raw`), which is what keeps README screenshots visible and keeps links from
 * being treated as WebUI routes. Other repository URLs are treated as
 * directories, while fetched documents are resolved like a browser would so
 * their sibling links keep working even without a file extension.
 *
 * Args:
 *   baseUrl: Repository or document URL the Markdown belongs to, when known.
 *   target: Target exactly as written in the Markdown source.
 *   kind: Whether the target is a link or an image.
 *   baseKind: Whether the base URL is a repository or a fetched document.
 *
 * Returns:
 *   The resolved absolute target, or the untouched target when it is already
 *   absolute or no base URL is known.
 */
export function resolveMarkdownUrl(
  baseUrl: string | null | undefined,
  target: string,
  kind: MarkdownUrlKind,
  baseKind: "repo" | "document" = "repo",
): string {
  const value = String(target ?? "").trim();
  const base = String(baseUrl ?? "").trim();
  if (!value || !base || ABSOLUTE_URL_RE.test(value)) return value;

  const path = value.replace(/^\.\//, "").replace(/^\/+/, "");
  if (!path) return value;

  const github = GITHUB_REPO_RE.exec(base);
  if (github) {
    const [, owner, repo] = github;
    const host = kind === "image" ? "raw.githubusercontent.com" : "github.com";
    const kindPath = kind === "image" ? "" : "/blob";
    return `https://${host}/${owner}/${repo}${kindPath}/HEAD/${path}`;
  }

  if (baseKind === "document") {
    try {
      return new URL(value, base).href;
    } catch {
      return value;
    }
  }

  return `${base.replace(/\/+$/, "")}/${path}`;
}

/**
 * Checks whether a resolved target is safe for a document that only allows
 * HTTPS.
 *
 * Args:
 *   target: Resolved or authored URL.
 *
 * Returns:
 *   True for in-document anchors and HTTPS URLs, false otherwise.
 */
function isHttpsTarget(target: string): boolean {
  const value = String(target ?? "").trim();
  if (!value) return false;
  if (value.startsWith("#")) return true;
  try {
    return new URL(value).protocol === "https:";
  } catch {
    return false;
  }
}

/** Schemes a Markdown document may reference at all. */
const ALLOWED_URL_SCHEMES = new Set(["http:", "https:", "mailto:", "tel:"]);

/**
 * Checks whether a resolved target uses an allowed scheme.
 *
 * Marks and plugins own the documents rendered here, and no surface opens a
 * local file, so `file:` and every other scheme stays out even though the
 * renderer's own sanitizer tolerates `file:///` links.
 *
 * Args:
 *   target: Resolved or authored URL.
 *
 * Returns:
 *   True for relative targets, in-document anchors and allowlisted schemes.
 */
function isAllowedTargetScheme(target: string): boolean {
  const value = String(target ?? "").trim();
  if (!value) return false;
  // Relative targets keep working; they are resolved by the browser.
  if (value.startsWith("#") || value.startsWith("?")) return true;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    // Unparseable targets are relative or malformed; nothing to open.
    return !/^[a-z][a-z0-9+.-]*:/i.test(value);
  }
  return ALLOWED_URL_SCHEMES.has(url.protocol);
}

/**
 * Resolves one target and applies the surface URL policy.
 *
 * Args:
 *   options: Surface options holding the base URL and HTTPS policy.
 *   target: Target exactly as written in the Markdown source.
 *   kind: Whether the target is a link or an image.
 *
 * Returns:
 *   The resolved target, or an empty string when the target is rejected.
 */
function resolveMarkdownTarget(
  options: MarkdownRenderOptions,
  target: string,
  kind: MarkdownUrlKind,
): string {
  const resolved = resolveMarkdownUrl(
    options.baseUrl,
    target,
    kind,
    options.baseKind,
  );
  if (!isAllowedTargetScheme(resolved)) return "";
  if (!options.httpsOnly) return resolved;
  return isHttpsTarget(resolved) ? resolved : "";
}

/**
 * Reads an attribute from a token without assuming it exists.
 *
 * Args:
 *   token: Token holding the attributes.
 *   name: Attribute name to read.
 *
 * Returns:
 *   The attribute value, or an empty string when it is missing.
 */
function getTokenAttribute(token: MarkdownTokenLike, name: string): string {
  const pair = Array.isArray(token.attrs)
    ? token.attrs.find(([key]) => key === name)
    : undefined;
  return String(pair?.[1] ?? "");
}

/**
 * Rewrites the URL carried by a single Markdown token in place.
 *
 * A rejected target is cleared rather than kept, so the renderer drops the
 * link or image instead of falling back to the authored value.
 *
 * Args:
 *   token: Token to rewrite; tokens without a URL are ignored.
 *   options: Surface options holding the base URL and HTTPS policy.
 */
function rewriteMarkdownTokenUrl(
  token: MarkdownTokenLike,
  options: MarkdownRenderOptions,
): void {
  const resolveAttr = (name: string, kind: MarkdownUrlKind) => {
    if (!Array.isArray(token.attrs)) return;
    token.attrs = token.attrs.map(([key, value]) => {
      if (key !== name || !value) return [key, value];
      return [key, resolveMarkdownTarget(options, value, kind)];
    });
  };

  // markdown-it links carry `href` directly; raw token pairs keep it in attrs.
  if (token.type === "link" && typeof token.href === "string") {
    token.href = resolveMarkdownTarget(options, token.href, "link");
  }
  if (token.type === "link" || token.type === "link_open") {
    resolveAttr("href", "link");
  }
  if (token.type === "image") {
    if (typeof token.src === "string") {
      token.src = resolveMarkdownTarget(options, token.src, "image");
    }
    resolveAttr("src", "image");
  }
}

/**
 * Drops anchors and images whose resolved target is not HTTPS.
 *
 * The anchor text is kept so the document still reads correctly; only the
 * clickable wrapper disappears.
 *
 * Args:
 *   children: Inline tokens of one Markdown block.
 *
 * Returns:
 *   The inline tokens without rejected targets.
 */
function stripInsecureInlineTargets(
  children: MarkdownTokenLike[],
): MarkdownTokenLike[] {
  const kept: MarkdownTokenLike[] = [];
  let index = 0;

  while (index < children.length) {
    const child = children[index];
    const target =
      child.type === "image"
        ? getTokenAttribute(child, "src") || child.src
        : getTokenAttribute(child, "href") || child.href;

    if (child.type === "link_open" && target && !isHttpsTarget(target)) {
      // Skip the opening token and its matching close, keep the link text.
      let depth = 1;
      index += 1;
      while (index < children.length && depth > 0) {
        const inner = children[index];
        if (inner.type === "link_open") depth += 1;
        else if (inner.type === "link_close") depth -= 1;
        if (depth > 0) kept.push(inner);
        index += 1;
      }
      continue;
    }

    if (child.type === "image" && target && !isHttpsTarget(target)) {
      index += 1;
      continue;
    }

    kept.push(child);
    index += 1;
  }

  return kept;
}

/** Characters that must never be produced when decoding an entity. */
const MARKUP_CHARACTERS = new Set(["<", ">", "&"]);

/** Lazily created element used to decode the full named-entity set. */
let entityDecoder: HTMLTextAreaElement | null = null;

/**
 * Decodes HTML entities that the raw HTML renderer would otherwise escape.
 *
 * Raw HTML blocks are re-escaped by the renderer, which turns `&nbsp;` into the
 * visible text `&amp;nbsp;`. The browser's own decoder handles the full named
 * entity set, while markup-producing entities stay encoded so they cannot
 * introduce new HTML.
 *
 * Args:
 *   html: Raw HTML carried by a token.
 *
 * Returns:
 *   The fragment with safe entities decoded.
 */
function decodeHtmlEntities(html: string): string {
  if (!html.includes("&")) return html;
  if (!entityDecoder) {
    if (typeof document === "undefined") return html;
    entityDecoder = document.createElement("textarea");
  }
  const decoder = entityDecoder;

  return html.replace(HTML_ENTITY_RE, (match, entity: string) => {
    decoder.innerHTML = `&${entity};`;
    const decoded = decoder.value;
    if (!decoded || decoded === `&${entity};`) return match;
    for (const character of decoded) {
      if (MARKUP_CHARACTERS.has(character)) return match;
    }
    return decoded;
  });
}

/**
 * Rewrites relative `src`/`href`/`srcset` values inside a raw HTML fragment.
 *
 * README files often embed badges and logos as raw HTML, which never reaches
 * the Markdown link/image tokens. Quoted and unquoted attribute values are both
 * resolved; rejected values lose the whole attribute. A `srcset` loses only the
 * candidates that were rejected, so one insecure entry cannot smuggle the rest
 * past the HTTPS policy. Targets outside the scheme allowlist, including
 * `file:` URLs, are dropped even when no base URL is configured.
 *
 * Args:
 *   html: Raw HTML carried by a token.
 *   options: Surface options holding the base URL and HTTPS policy.
 *
 * Returns:
 *   The fragment with resolved URLs.
 */
function rewriteMarkdownHtmlUrls(
  html: string,
  options: MarkdownRenderOptions,
): string {
  if (!html.includes("<")) return html;
  // No early return: the scheme allowlist applies even when no base URL is set.

  return html.replace(
    HTML_URL_ATTRIBUTE_RE,
    (
      match,
      attribute: string,
      doubleQuoted?: string,
      singleQuoted?: string,
      unquoted?: string,
    ) => {
      const value = doubleQuoted ?? singleQuoted ?? unquoted ?? "";
      if (!value) return match;
      const name = attribute.toLowerCase();

      if (name === "srcset") {
        const candidates = value
          .split(",")
          .map((candidate) => candidate.trim())
          .filter(Boolean)
          .map((candidate) => {
            const [, url = "", descriptor = ""] =
              /^(\S+)(?:\s+(.*))?$/.exec(candidate) ?? [];
            const resolved = resolveMarkdownTarget(options, url, "image");
            return resolved
              ? `${resolved}${descriptor ? ` ${descriptor}` : ""}`
              : "";
          })
          .filter(Boolean);
        if (!candidates.length) return "";
        const joined = candidates.join(", ");
        if (joined === value) return match;
        return `${attribute}="${joined.replace(/"/g, "&quot;")}"`;
      }

      const kind: MarkdownUrlKind = name === "src" ? "image" : "link";
      const resolved = resolveMarkdownTarget(options, value, kind);
      if (!resolved) return "";
      if (resolved === value && doubleQuoted !== undefined) return match;
      // Resolved URLs can contain quotes, so always emit a quoted attribute.
      return `${attribute}="${resolved.replace(/"/g, "&quot;")}"`;
    },
  );
}

/**
 * Creates the parser hooks shared by every Markdown renderer.
 *
 * The transformer removes HTML comments before they can reach the renderer,
 * assigns GitHub-style heading anchors so table-of-contents links work, and
 * resolves repository-relative links and images.
 *
 * Args:
 *   options: Surface options holding the base URL and HTTPS policy.
 *
 * Returns:
 *   Token and node hooks for the Markdown parser.
 */
export function createMarkdownParseOptions(
  options: MarkdownRenderOptions = {},
): ParseOptions {
  const preTransformTokens = <T extends MarkdownTokenLike>(
    tokens: T[],
  ): T[] => {
    const usedIds = collectMarkdownIds(tokens);
    const transformed: T[] = [];

    for (let index = 0; index < tokens.length; index += 1) {
      const token = tokens[index];
      if (token.type === "html_block" && isHtmlComment(token.content)) {
        continue;
      }

      if (token.type === "heading_open") {
        const slug = slugifyMarkdownHeading(
          markdownInlineText(tokens[index + 1]),
          usedIds,
        );
        if (slug) token.attrs = [...(token.attrs ?? []), ["id", slug]];
      }

      if (token.type === "inline" && Array.isArray(token.children)) {
        token.children = token.children.filter(
          (child) =>
            !(child.type === "html_inline" && isHtmlComment(child.content)),
        );
        for (const child of token.children) {
          rewriteMarkdownTokenUrl(child, options);
        }
        if (options.httpsOnly) {
          token.children = stripInsecureInlineTargets(token.children);
        }
      }

      transformed.push(token);
    }

    return transformed;
  };

  if (!options.baseUrl && !options.httpsOnly) return { preTransformTokens };

  // Markstream parses Markdown inside HTML blocks (e.g. centered README
  // badges) after the token hook runs. Lists and tables use fields other
  // than `children`, so visit the parsed nodes in each block's subtree.
  function visit(value: unknown): void {
    if (Array.isArray(value)) {
      value.forEach(visit);
    } else if (value && typeof value === "object" && "type" in value) {
      if (value.type === "link" || value.type === "image") {
        rewriteMarkdownTokenUrl(value as MarkdownTokenLike, options);
      }
      Object.values(value).forEach(visit);
    }
  }

  return {
    preTransformTokens,
    postTransformNodes(nodes) {
      for (const node of nodes) {
        if (node.type === "html_block") visit(node);
      }
      return nodes;
    },
  };
}

/** Matches a fenced code block delimiter with its indentation. */
const FENCE_RE = /^(\s*)(`{3,}|~{3,})/;

/** Matches an inline code span, keeping it in the split result. */
const INLINE_CODE_RE = /(`+[^`]*`+)/g;

/**
 * Applies HTML fixes that the renderer cannot apply from tokens.
 *
 * Raw HTML blocks are rendered from the source slice, so entities and relative
 * URLs inside them have to be normalized before parsing. Fenced code blocks and
 * inline code spans stay untouched.
 *
 * Args:
 *   source: Markdown source as written by the document author.
 *   options: Surface options holding the base URL and HTTPS policy.
 *
 * Returns:
 *   Markdown source ready for the renderer.
 */
export function prepareMarkdownSource(
  source: string,
  options: MarkdownRenderOptions = {},
): string {
  let fenceMarker: string | null = null;

  return String(source ?? "")
    .split("\n")
    .map((line) => {
      const fence = FENCE_RE.exec(line);
      if (fenceMarker) {
        if (
          fence &&
          fence[2][0] === fenceMarker[0] &&
          fence[2].length >= fenceMarker.length
        ) {
          fenceMarker = null;
        }
        return line;
      }
      if (fence) {
        fenceMarker = fence[2];
        return line;
      }

      return line
        .split(INLINE_CODE_RE)
        .map((part, index) =>
          index % 2 === 1
            ? part
            : rewriteMarkdownHtmlUrls(decodeHtmlEntities(part), options),
        )
        .join("");
    })
    .join("\n");
}
