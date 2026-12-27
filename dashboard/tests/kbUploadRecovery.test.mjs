import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

const source = readFileSync(new URL('../src/views/knowledge-base/components/DocumentsTab.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'documents-tab' })
const { outputText } = ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
})

test('a reload resumes the upload for its knowledge base until the task finishes', async () => {
  const taskId = 'b5ab554c-f354-4158-ad8a-99fbe2520958'
  const storage = new Map()
  const sessionStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  }
  const ok = data => ({ data: { status: 'ok', data } })
  const progress = { file_index: 1, file_name: 'second.md', stage: 'embedding', current: 3, total: 6 }
  let status = 'processing'
  const knowledgeApi = {
    documents: () => ok({ items: status === 'completed' ? [{ doc_name: 'saved.md' }] : [] }),
    uploadDocument: () => ok({ task_id: taskId, file_count: 2 }),
    task: id => {
      assert.equal(id, taskId)
      return ok({ status, progress })
    },
  }

  async function mount(kbId) {
    let mounted, unmount, poll
    const window = {
      sessionStorage,
      setInterval(fn) {
        poll = fn
        return 1
      },
    }
    const modules = {
      vue: { ...vue, onMounted: fn => { mounted = fn }, onUnmounted: fn => { unmount = fn } },
      './TavilyKeyDialog.vue': {},
      'vue-router': { useRouter: () => ({}) },
      '@/api/v1': { knowledgeApi, providerApi: { listByProviderType: () => ok([]) }, configProfileApi: { get: () => ok({}) } },
      '@/i18n/composables': { useModuleI18n: () => ({ tm: key => key }), useI18n: () => ({}) },
    }
    const exports = {}
    vm.runInNewContext(outputText, {
      exports, require: name => modules[name], window, sessionStorage, FormData, console,
      clearInterval: () => { poll = undefined },
    })
    const tab = exports.default.setup({ kbId }, { expose() {}, emit() {} })
    await mounted()
    return { tab, unmount, poll: () => poll?.() }
  }

  const first = await mount('kb1')
  first.tab.selectedFiles.value = [new File([], 'first.md'), new File([], 'second.md')]
  await first.tab.uploadFiles()
  await first.poll()
  assert.equal(first.tab.documents.value[1].uploadProgress.current, 3)
  first.unmount()
  const other = await mount('kb2')
  await other.poll()
  assert.equal(other.tab.documents.value.length, 0)
  other.unmount()

  const reloaded = await mount('kb1')
  await reloaded.poll()
  const [active] = reloaded.tab.documents.value
  assert.equal(active?.doc_name, 'second.md')
  assert.equal(active.uploadProgress.current, 3)
  assert.deepEqual([...storage.values()], [taskId])
  status = 'completed'
  await reloaded.poll()
  assert.equal(reloaded.tab.documents.value.length, 1)
  assert.equal(reloaded.tab.documents.value[0].doc_name, 'saved.md')
  assert.equal(storage.size, 0)
  reloaded.unmount()
})
