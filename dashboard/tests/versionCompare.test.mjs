import test from 'node:test';
import assert from 'node:assert/strict';

import {
  normalizeVersionForCompare,
  versionsMismatch,
} from '../src/utils/versionCompare.mjs';

test('versionsMismatch ignores leading v and SemVer build metadata', () => {
  const sha = '4a7cd5f341dfef38fee4a32174098269f0956f4e';

  assert.equal(normalizeVersionForCompare(`v4.30.5+${sha}`), '4.30.5');
  assert.equal(versionsMismatch('4.30.5', `v4.30.5+${sha}`), false);
  assert.equal(versionsMismatch('v4.30.0-beta.2', `v4.30.0-beta.2+${sha}`), false);
  assert.equal(versionsMismatch('4.30.5', `v4.30.4+${sha}`), true);
  assert.equal(versionsMismatch('4.30.0-beta.2', `v4.30.0-beta.3+${sha}`), true);
  assert.equal(versionsMismatch('4.30.5', ''), false);
  assert.equal(versionsMismatch(null, `v4.30.5+${sha}`), false);
});
