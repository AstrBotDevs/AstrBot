/**
 * Helpers for the "switch version" confirmation.
 *
 * The release feed only exposes a tag, a publish date and the changelog body,
 * so both the upgrade/downgrade direction and the "this release migrates data"
 * signal have to be derived from those fields.
 */

const COMPATIBILITY_HEADING_RE =
  /^#{2,6}\s*(兼容性与升级说明|兼容性说明|升级说明|升级提示|升级须知|迁移说明|破坏性变更|不兼容变更|导航与配置迁移|compatibility and upgrade notes|breaking changes?|upgrade notes?|migration notes?|navigation and configuration changes)\s*$/i;

const BREAKING_KEYWORD_RE =
  /(不兼容的?(?:变更|改动|api)|破坏性(?:变更|改动)|breaking change|incompatible (?:change|api))/i;
const MIGRATION_KEYWORD_RE = /(迁移|migrat(?:e|ion))/i;
const REFACTOR_KEYWORD_RE = /(重构|refactor)/i;
const BACKUP_WARNING_RE = /(升级前请.{0,6}备份|回退旧版|恢复升级前的备份)/i;

/** Split a release tag like `v4.30.0-beta.2` into comparable parts. */
export function parseVersion(tag) {
  if (typeof tag !== "string") return null;
  const match = tag
    .trim()
    .match(/^v?(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/);
  if (!match) return null;
  return {
    core: [Number(match[1]), Number(match[2]), Number(match[3] || 0)],
    pre: match[4] ? match[4].split(".") : [],
  };
}

/**
 * Compare two release tags using semver precedence.
 *
 * Returns 1 when `a` is newer, -1 when `b` is newer, 0 when equal and null when
 * either tag cannot be parsed (for example a commit-based tag).
 */
export function compareVersions(a, b) {
  const left = parseVersion(a);
  const right = parseVersion(b);
  if (!left || !right) return null;

  for (let index = 0; index < left.core.length; index += 1) {
    if (left.core[index] !== right.core[index]) {
      return left.core[index] > right.core[index] ? 1 : -1;
    }
  }

  if (!left.pre.length && !right.pre.length) return 0;
  // A release outranks any of its pre-releases.
  if (!left.pre.length) return 1;
  if (!right.pre.length) return -1;

  const length = Math.max(left.pre.length, right.pre.length);
  for (let index = 0; index < length; index += 1) {
    const part = left.pre[index];
    const other = right.pre[index];
    if (part === undefined) return -1;
    if (other === undefined) return 1;
    const partIsNumber = /^\d+$/.test(part);
    const otherIsNumber = /^\d+$/.test(other);
    if (partIsNumber && otherIsNumber) {
      if (Number(part) !== Number(other)) {
        return Number(part) > Number(other) ? 1 : -1;
      }
    } else if (partIsNumber !== otherIsNumber) {
      // Numeric identifiers always have lower precedence than alphanumeric ones.
      return partIsNumber ? -1 : 1;
    } else if (part !== other) {
      return part > other ? 1 : -1;
    }
  }
  return 0;
}

/** Describe the move from the running version to the selected one. */
export function getSwitchDirection(currentTag, targetTag) {
  const comparison = compareVersions(targetTag, currentTag);
  if (comparison === null) return "unknown";
  if (comparison > 0) return "upgrade";
  if (comparison < 0) return "downgrade";
  return "reinstall";
}

/** Pick the compatibility section that matches the dashboard language. */
function pickCompatibilitySection(sections, locale) {
  const prefersEnglish =
    typeof locale === "string" && locale.toLowerCase().startsWith("en");
  const english = sections.find(
    (section) =>
      !/[\u4e00-\u9fff]/.test(section.heading) &&
      /compatibility|breaking|upgrade|migration|navigation/i.test(section.heading),
  );
  const chinese = sections.find((section) =>
    /[\u4e00-\u9fff]/.test(section.heading),
  );
  const ordered = prefersEnglish
    ? [english, chinese, sections[0]]
    : [chinese, english, sections[0]];
  return ordered.find(Boolean) || null;
}

/** Collect every highest-level compatibility section in the changelog body. */
function extractCompatibilitySections(body) {
  const lines = String(body || "").split(/\r?\n/);
  const sections = [];

  for (let index = 0; index < lines.length; index += 1) {
    const heading = lines[index].match(COMPATIBILITY_HEADING_RE);
    if (!heading) continue;

    const level = (lines[index].match(/^#+/)?.[0] || "#").length;
    let end = lines.length;
    for (let next = index + 1; next < lines.length; next += 1) {
      const nextLevel = (lines[next].match(/^#+/)?.[0] || "").length;
      if (nextLevel > 0 && nextLevel <= level) {
        end = next;
        break;
      }
    }
    sections.push({
      heading: heading[0].trim(),
      text: lines.slice(index + 1, end).join("\n"),
    });
    index = end - 1;
  }
  return sections;
}

/** Turn the compatibility bullets into short, plain-text lines. */
function extractNotes(sectionText) {
  return sectionText
    .split(/\r?\n/)
    .filter((line) => /^\s*[-*+]\s+/.test(line))
    .map((line) =>
      line
        .replace(/^\s*[-*+]\s+/, "")
        .replace(/`([^`]+)`/g, "$1")
        .replace(/\*\*([^*]+)\*\*/g, "$1")
        .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
        .trim(),
    )
    .filter(Boolean)
    .slice(0, 6);
}

/**
 * Decide whether a changelog advertises compatibility work that needs care.
 *
 * `flags` is empty for routine releases. "compatibility" means the release has
 * an explicit compatibility/upgrade section, which in AstrBot changelogs is
 * where refactors, removed options and database migrations are announced.
 *
 * @param {string} body Raw release notes.
 * @param {string} locale Dashboard locale, used to prefer the matching section.
 * @returns {{flags: string[], notes: string[], major: boolean}}
 */
export function detectReleaseRisk(body, locale) {
  const sections = extractCompatibilitySections(body);
  const section = pickCompatibilitySection(sections, locale);

  if (!section) {
    const text = String(body || "");
    const major =
      BREAKING_KEYWORD_RE.test(text) || BACKUP_WARNING_RE.test(text);
    return {
      flags: major ? ["breaking"] : [],
      notes: [],
      major,
    };
  }

  const flags = [];
  const text = `${section.heading}\n${section.text}`;
  if (BREAKING_KEYWORD_RE.test(text)) flags.push("breaking");
  if (MIGRATION_KEYWORD_RE.test(text)) flags.push("migration");
  if (REFACTOR_KEYWORD_RE.test(text)) flags.push("refactor");
  if (!flags.length) flags.push("compatibility");

  return {
    flags,
    notes: extractNotes(section.text),
    major: true,
  };
}

/**
 * Collect the releases a downgrade from `currentTag` to `targetTag` would undo.
 *
 * A downgrade is data-destroying when any release in ``(targetTag,
 * currentTag]`` announced compatibility work: those migrations have already
 * run and the older code cannot roll them back. The caller renders this list
 * separately from the target release's own notes.
 *
 * @param {string} currentTag Running version.
 * @param {string} targetTag Version selected in the release list.
 * @param {Array<{tag_name: string, body?: string}>} releases Release feed.
 * @param {string} locale Dashboard locale, used to prefer the matching section.
 * @returns {{hazards: Array<{tag: string, flags: string[], notes: string[]}>, complete: boolean}}
 */
export function getDowngradeHazards(
  currentTag,
  targetTag,
  releases,
  locale,
) {
  const list = Array.isArray(releases) ? releases : [];
  const hazards = [];
  const targetKnown = list.some(
    (release) => release && release.tag_name === targetTag,
  );

  for (const release of list) {
    if (!release || typeof release.tag_name !== "string") continue;
    const toCurrent = compareVersions(release.tag_name, currentTag);
    const toTarget = compareVersions(release.tag_name, targetTag);
    if (toCurrent === null || toTarget === null) continue;
    // Only the releases above the selected target and up to the running one.
    if (toCurrent > 0 || toTarget <= 0) continue;

    const risk = detectReleaseRisk(release.body || "", locale);
    if (risk.major) {
      hazards.push({
        tag: release.tag_name,
        flags: risk.flags,
        notes: risk.notes,
      });
    }
  }

  hazards.sort((left, right) => compareVersions(right.tag, left.tag) || 0);
  return { hazards, complete: targetKnown };
}

