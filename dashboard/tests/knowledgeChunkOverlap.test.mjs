import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { compileScript, parse } from 'vue/compiler-sfc';

function setupTab(name, kb, knowledgeApi = {}) {
  const path = new URL(`../src/views/knowledge-base/components/${name}.vue`, import.meta.url);
  const { descriptor } = parse(readFileSync(path, 'utf8'));
  const script = compileScript(descriptor, { id: name }).content;
  const code = ts.transpile(script, {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  });
  const modules = {
    vue: { ...vue, onMounted() {}, onUnmounted() {} },
    'vue-router': { useRouter: () => ({}) },
    '@/api/v1': { knowledgeApi },
    '@/i18n/composables': {
      useI18n: () => ({}),
      useModuleI18n: () => ({ tm: key => key }),
    },
    './TavilyKeyDialog.vue': {},
  };
  const exports = {};
  runInNewContext(code, { exports, FormData, require: id => modules[id] });
  return exports.default.setup({ kb, kbId: 'kb' }, { emit() {}, expose() {} });
}

test('file and URL uploads send explicit overlap values and omit a cleared field', async (t) => {
  const uploadDocument = t.mock.fn(() => ({ data: {} }));
  const importDocumentFromUrl = t.mock.fn(() => ({ data: {} }));
  const tab = setupTab('DocumentsTab', {}, { uploadDocument, importDocumentFromUrl });
  tab.selectedFiles.value = [new File(['sample'], 'sample.txt')];
  tab.uploadUrl.value = 'https://example.invalid/sample';

  for (const [input, fileValue, urlValue] of [
    [0, '0', 0],
    [12, '12', 12],
    [null, null, undefined],
    ['', null, undefined],
  ]) {
    tab.uploadSettings.value.chunk_overlap = input;
    await tab.uploadFiles();
    await tab.uploadFromUrl();
    const form = uploadDocument.mock.calls.at(-1).arguments[1];
    const payload = importDocumentFromUrl.mock.calls.at(-1).arguments[1];
    assert.deepEqual([form.get('chunk_overlap'), payload.chunk_overlap], [fileValue, urlValue]);
    assert.equal(Object.hasOwn(payload, 'chunk_overlap'), urlValue !== undefined);
  }
});

test('the upload and settings forms distinguish a saved zero from a missing overlap', () => {
  for (const [kb, uploadValue, settingsValue] of [
    [{ chunk_overlap: 0 }, 0, 0],
    [{}, null, 50],
  ]) {
    const documents = setupTab('DocumentsTab', kb);
    documents.initUploadSettings();
    const settings = setupTab('SettingsTab', kb);
    assert.deepEqual(
      [documents.uploadSettings.value.chunk_overlap, settings.formData.value.chunk_overlap],
      [uploadValue, settingsValue],
    );
  }
});
