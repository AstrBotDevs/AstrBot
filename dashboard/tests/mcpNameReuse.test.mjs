import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { isDeepStrictEqual } from 'node:util';
import vm from 'node:vm';
import { parse } from 'vue/compiler-sfc';

test('server name reuse requires fresh consent for every affected profile', async () => {
  const source = readFileSync(new URL('../src/components/extension/McpServersSection.vue', import.meta.url), 'utf8');
  const script = parse(source).descriptor.script.content
    .replace(/^import [^;]+;/gm, '')
    .replace('export default', 'const component =');
  const original = { team: ['Work'] };
  const changed = { team: ['Work', 'Research'] };
  const prompts = [];
  const requests = [];
  const { methods } = vm.runInNewContext(`${script}\ncomponent`, {
    McpServerDialog: {},
    OutlinedActionListItem: {},
    askForConfirmationDialog(message) {
      prompts.push(message);
      return prompts.length === 2 || prompts.length === 3;
    },
    mcpApi: {
      async create({ confirmed_profiles: confirmed }) {
        requests.push(confirmed);
        const profiles = requests.length < 3 ? original : changed;
        if (!isDeepStrictEqual(confirmed, profiles)) {
          throw { response: { status: 409, data: { data: { code: 'mcp_name_reuse', profiles } } } };
        }
        return { data: { status: 'ok' } };
      },
    },
  });
  const section = {
    ...methods,
    tm: key => key,
    getServers() {},
    showMcpServerDialog: true,
  };
  // Imported JSON cannot acknowledge a warning. Cancel leaves the form open.
  await section.saveServer('team', { confirmed_profiles: original });
  assert.deepEqual(requests, [undefined]);
  assert.match(prompts[0], /team.*Work/s);
  assert.equal(section.showMcpServerDialog, true);
  assert.equal(section.serverDialogLoading, false);

  await section.saveServer('team', {});
  assert.deepEqual(requests, [undefined, undefined, original, changed]);
  assert.match(prompts[2], /Research/);
  assert.equal(section.showMcpServerDialog, false);
});
