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
 * Builds a GitHub-style anchor slug for a Markdown heading.
 *
 * Args:
 *   text: Heading text used to build the slug.
 *   counts: Slugs already handed out, used to append a numeric suffix.
 *
 * Returns:
 *   The unique slug, or an empty string when the text has no usable letters.
 */
export function slugifyMarkdownHeading(
  text: string,
  counts: Map<string, number>,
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

  const count = counts.get(base) ?? 0;
  counts.set(base, count + 1);
  return count === 0 ? base : `${base}-${count}`;
}

/**
 * Resolves a Markdown link or image target against a repository URL.
 *
 * GitHub repositories need distinct endpoints for files (`blob`) and images
 * (`raw`), which is what keeps README screenshots visible and keeps links from
 * being treated as WebUI routes.
 *
 * Args:
 *   baseUrl: Repository URL the document belongs to, when known.
 *   target: Target exactly as written in the Markdown source.
 *   kind: Whether the target is a link or an image.
 *
 * Returns:
 *   The resolved absolute target, or the untouched target when it is already
 *   absolute or no repository URL is known.
 */
export function resolveMarkdownUrl(
  baseUrl: string | null | undefined,
  target: string,
  kind: MarkdownUrlKind,
): string {
  const value = String(target ?? "").trim();
  const base = String(baseUrl ?? "").trim();
  if (!value || !base || ABSOLUTE_URL_RE.test(value)) return value;

  const path = value.replace(/^\.\//, "").replace(/^\/+/, "");
  if (!path) return value;

  const github = GITHUB_REPO_RE.exec(base);
  if (github) {
    const [, owner, repo] = github;
    const raw = kind === "image" ? "raw.githubusercontent.com" : "github.com";
    const kindPath = kind === "image" ? "" : "/blob";
    return `https://${raw}/${owner}/${repo}${kindPath}/HEAD/${path}`;
  }

  // A base that points at a document (e.g. a changelog URL) resolves targets
  // like a browser would; a repository-like base is treated as a directory.
  const lastSegment = base.replace(/\/+$/, "").split("/").pop() ?? "";
  if (lastSegment.includes(".")) {
    try {
      return new URL(value, base).href;
    } catch {
      return value;
    }
  }

  return `${base.replace(/\/+$/, "")}/${path}`;
}

/**
 * Rewrites the URL carried by a single Markdown token in place.
 *
 * Args:
 *   token: Token to rewrite; tokens without a URL are ignored.
 *   baseUrl: Repository URL used to resolve relative targets.
 */
function rewriteMarkdownTokenUrl(
  token: MarkdownTokenLike,
  baseUrl: string | null | undefined,
): void {
  const resolveAttr = (name: string, kind: MarkdownUrlKind) => {
    if (!Array.isArray(token.attrs)) return;
    token.attrs = token.attrs.map(([key, value]) =>
      key === name && value ? [key, resolveMarkdownUrl(baseUrl, value, kind)] : [key, value],
    );
  };

  // markdown-it links carry `href` directly; raw token pairs keep it in attrs.
  if (token.type === "link" && typeof token.href === "string") {
    token.href = resolveMarkdownUrl(baseUrl, token.href, "link");
  }
  if (token.type === "link" || token.type === "link_open") {
    resolveAttr("href", "link");
  }
  if (token.type === "image") {
    if (typeof token.src === "string") {
      token.src = resolveMarkdownUrl(baseUrl, token.src, "image");
    }
    resolveAttr("src", "image");
  }
}

/** Characters that must never be produced when decoding an entity. */
const MARKUP_CHARACTERS = new Set(["<", ">", "&"]);

/** Named entities that commonly appear in README files. */
const NAMED_ENTITIES: Record<string, string> = {
  amp: "&",
  bull: "•",
  copy: "©",
  deg: "°",
  emsp: "\u2003",
  ensp: "\u2002",
  euro: "€",
  gt: ">",
  hellip: "…",
  laquo: "«",
  larr: "←",
  ldquo: "“",
  lsquo: "‘",
  lt: "<",
  mdash: "—",
  middot: "·",
  nbsp: "\u00a0",
  ndash: "–",
  para: "¶",
  plusmn: "±",
  quot: '"',
  raquo: "»",
  rarr: "→",
  rdquo: "”",
  reg: "®",
  rsquo: "’",
  sect: "§",
  shy: "\u00ad",
  sup2: "²",
  sup3: "³",
  thinsp: "\u2009",
  times: "×",
  trade: "™",
  zwj: "\u200d",
  zwnj: "\u200c",
};

/**
 * Decodes HTML entities that the raw HTML renderer would otherwise escape.
 *
 * Raw HTML blocks are re-escaped by the renderer, which turns `&nbsp;` into the
 * visible text `&amp;nbsp;`. Entities are decoded here so they behave like any
 * other HTML text, while markup-producing entities stay encoded.
 *
 * Args:
 *   html: Raw HTML carried by a token.
 *
 * Returns:
 *   The fragment with safe entities decoded.
 */
function decodeHtmlEntities(html: string): string {
  return html.replace(
    /&(#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);/g,
    (match, entity: string) => {
      let decoded: string | undefined;
      if (entity.startsWith("#")) {
        const codePoint =
          entity[1] === "x" || entity[1] === "X"
            ? Number.parseInt(entity.slice(2), 16)
            : Number.parseInt(entity.slice(1), 10);
        if (!Number.isFinite(codePoint) || codePoint <= 0 || codePoint > 0x10ffff) {
          return match;
        }
        decoded = String.fromCodePoint(codePoint);
      } else {
        decoded = NAMED_ENTITIES[entity.toLowerCase()];
      }
      if (!decoded || MARKUP_CHARACTERS.has(decoded)) return match;
      return decoded;
    },
  );
}

/**
 * Rewrites relative `src`/`href` values inside a raw HTML fragment.
 *
 * README files often embed badges and logos as raw HTML, which never reaches
 * the Markdown link/image tokens.
 *
 * Args:
 *   html: Raw HTML carried by a token.
 *   baseUrl: Repository URL used to resolve relative targets.
 *
 * Returns:
 *   The fragment with resolved URLs.
 */
function rewriteMarkdownHtmlUrls(
  html: string,
  baseUrl: string | null | undefined,
): string {
  if (!baseUrl) return html;
  return html.replace(
    /\b(src|href)\s*=\s*("|')([^"']*)\2/gi,
    (match, attribute: string, quote: string, value: string) => {
      const kind: MarkdownUrlKind =
        attribute.toLowerCase() === "src" ? "image" : "link";
      const resolved = resolveMarkdownUrl(baseUrl, value, kind);
      return resolved === value
        ? match
        : `${attribute}=${quote}${resolved}${quote}`;
    },
  );
}

/**
 * Creates the token transformer shared by every Markdown renderer.
 *
 * The transformer removes HTML comments before they can reach the renderer,
 * assigns GitHub-style heading anchors so table-of-contents links work, and
 * resolves repository-relative links and images.
 *
 * Args:
 *   baseUrl: Repository URL the rendered document belongs to, when known.
 *
 * Returns:
 *   A `preTransformTokens` hook for the Markdown parser.
 */
export function createMarkdownTokenTransformer(baseUrl?: string | null) {
  return <T extends MarkdownTokenLike>(tokens: T[]): T[] => {
    const slugCounts = new Map<string, number>();
    const transformed: T[] = [];

    for (let index = 0; index < tokens.length; index += 1) {
      const token = tokens[index];
      if (token.type === "html_block" && isHtmlComment(token.content)) {
        continue;
      }

      if (token.type === "heading_open") {
        const slug = slugifyMarkdownHeading(
          String(tokens[index + 1]?.content ?? ""),
          slugCounts,
        );
        if (slug) token.attrs = [...(token.attrs ?? []), ["id", slug]];
      }

      if (token.type === "inline" && Array.isArray(token.children)) {
        token.children = token.children.filter(
          (child) => !(child.type === "html_inline" && isHtmlComment(child.content)),
        );
        for (const child of token.children) {
          rewriteMarkdownTokenUrl(child, baseUrl);
        }
      }

      transformed.push(token);
    }

    return transformed;
  };
}

/**
 * Builds the parser options shared by every Markdown renderer.
 *
 * Args:
 *   baseUrl: Repository URL the rendered document belongs to, when known.
 *
 * Returns:
 *   Parser options for `MarkdownRender`.
 */
export function createMarkdownParseOptions(baseUrl?: string | null) {
  return { preTransformTokens: createMarkdownTokenTransformer(baseUrl) };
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
 *   baseUrl: Repository URL used to resolve relative targets.
 *
 * Returns:
 *   Markdown source ready for the renderer.
 */
export function prepareMarkdownSource(
  source: string,
  baseUrl?: string | null,
): string {
  let fenceMarker: string | null = null;

  return String(source ?? "")
    .split("\n")
    .map((line) => {
      const fence = FENCE_RE.exec(line);
      if (fenceMarker) {
        if (fence && fence[2][0] === fenceMarker[0] && fence[2].length >= fenceMarker.length) {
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
            : rewriteMarkdownHtmlUrls(decodeHtmlEntities(part), baseUrl),
        )
        .join("");
    })
    .join("\n");
}
