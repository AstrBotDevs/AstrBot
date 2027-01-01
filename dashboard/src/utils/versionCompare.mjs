export function normalizeVersionForCompare(version) {
  return String(version || '')
    .trim()
    .replace(/^v/i, '')
    .replace(/\+.*$/, '');
}

export function versionsMismatch(versionA, versionB) {
  const normalizedA = normalizeVersionForCompare(versionA);
  const normalizedB = normalizeVersionForCompare(versionB);
  return Boolean(normalizedA && normalizedB && normalizedA !== normalizedB);
}
