import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { compile } from 'vue';
import { parse } from 'vue/compiler-sfc';

test('an upload finishing during a settings refresh keeps the saved chunk size', async () => {
  const url = new URL('../src/views/knowledge-base/KBDetail.vue', import.meta.url);
  const { descriptor } = parse(readFileSync(url, 'utf8'));
  const script = descriptor.scriptSetup.content;
  const refresh = script.slice(script.indexOf('let kbRequestId'), script.indexOf('const formatDate'));
  const kb = { value: { chunk_size: 512, doc_count: 0 } };
  const requests = [];
  const scope = vm.createContext({
    kb,
    kbId: { value: 'kb1' },
    loading: { value: false },
    knowledgeApi: { get: () => new Promise((resolve) => requests.push(resolve)) },
  });
  vm.runInContext(ts.transpile(refresh), scope);

  // Use the actual tab event bindings without mounting the Vuetify dashboard.
  function tab(name) {
    const tag = descriptor.template.content.match(new RegExp(`<${name}\\b[^>]*>`))[0];
    return compile(tag, { isCustomElement: () => true })(scope).props;
  }
  tab('SettingsTab').onUpdated({ chunk_size: 1024, doc_count: 0 });
  tab('DocumentsTab').onRefresh();

  // The newer document count arrives before the refresh triggered by saving.
  const reply = (docCount) => ({
    data: { status: 'ok', data: { chunk_size: 1024, doc_count: docCount } },
  });
  requests[1](reply(2));
  requests[0](reply(1));
  await new Promise(setImmediate);

  assert.equal(kb.value.chunk_size, 1024);
  assert.equal(kb.value.doc_count, 2);
});
