import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import * as vue from "vue";
import { compileScript, parse } from "vue/compiler-sfc";

const { h, ref } = vue;
const icons = (names) =>
  Object.fromEntries(names.map((name) => [name, { render: () => h("svg") }]));
const empty = { default: { render: () => null } };
const i18n = {
  useI18n: () => ({ t: (key) => key, locale: ref("zh-CN") }),
  useModuleI18n: () => ({
    tm: (key, params) => (params ? `${key}(${Object.values(params)})` : key),
  }),
};
// Renders the activator and the items, keeping the menu's v-model.
const styledMenu = {
  default: {
    setup: (_, { attrs, slots }) => () =>
      h("menu", attrs, [slots.activator?.({ props: {} }), slots.default?.()]),
  },
};

// Mount a chat component into a plain object tree so nodes can be found and
// their handlers called without a DOM.
function mount(file, stubs, props, globals = {}) {
  const source = readFileSync(
    new URL(`../src/components/chat/${file}`, import.meta.url),
    "utf8",
  );
  const { descriptor } = parse(source);
  const module = { exports: {} };
  const code = compileScript(descriptor, { id: file, inlineTemplate: true });
  vm.runInNewContext(
    ts.transpileModule(code.content, {
      compilerOptions: { module: ts.ModuleKind.CommonJS },
    }).outputText,
    { module, exports: module.exports, require: (name) => stubs[name] ?? vue, ...globals },
  );
  // offsetParent: every node counts as shown; style: the input box resizes itself.
  const node = (type, text = "") => ({ type, text, props: {}, children: [], style: {}, offsetParent: {} });
  const detach = (child) =>
    child.parent?.children.splice(child.parent.children.indexOf(child), 1);
  const app = vue
    .createRenderer({
      createElement: node,
      createText: (text) => node("text", text),
      createComment: () => node("comment"),
      insert(child, parent, anchor) {
        detach(child);
        child.parent = parent;
        const index = anchor ? parent.children.indexOf(anchor) : -1;
        parent.children.splice(index < 0 ? parent.children.length : index, 0, child);
      },
      remove: detach,
      setText: (child, text) => (child.text = text),
      setElementText: (child, text) => ((child.text = text), (child.children = [])),
      patchProp: (child, key, _old, value) => (child.props[key] = value),
      parentNode: (child) => child.parent,
      nextSibling: (child) =>
        child.parent?.children[child.parent.children.indexOf(child) + 1],
    })
    .createApp({
      render: () =>
        h(module.exports.default, {
          ...props,
          ...Object.fromEntries(
            ["start", "cancel", "configureStt", "startRecording", "cancelRecording"].map((name) => [
              `on${name[0].toUpperCase()}${name.slice(1)}`,
              (...args) => events.push([name, ...args]),
            ]),
          ),
        }),
    });
  const events = [];
  for (const [name, type] of Object.entries({
    VBtn: "button",
    VListItem: "li",
    VListItemTitle: "title",
    VListItemSubtitle: "subtitle",
  }))
    app.component(name, {
      inheritAttrs: false,
      setup: (_, { attrs, slots }) => () => h(type, attrs, slots.default?.()),
    });
  app.component("VTooltip", { setup: (_, { slots }) => () => h("tip", slots.default?.()) });
  app.config.warnHandler = () => {};
  const root = node("root");
  app.mount(root);
  const all = (type, from = root) => [
    ...(from.type === type ? [from] : []),
    ...from.children.flatMap((child) => all(type, child)),
  ];
  const text = (from) =>
    from.children.length ? from.children.map(text).join("") : from.text;
  return { events, all, text, stop: () => app.unmount() };
}

const mountMenu = (props, globals) =>
  mount(
    "ChatVoiceMenu.vue",
    {
      "@lucide/vue": icons(["AudioLines", "ChevronUp", "Mic", "X"]),
      "@/components/shared/StyledMenu.vue": styledMenu,
      "@/i18n/composables": i18n,
    },
    props,
    globals,
  );

test("one click dictates; the menu offers dictation, then sending audio", () => {
  const view = mountMenu(
    { sttAvailable: true },
    { matchMedia: () => ({ matches: true }), navigator: { platform: "MacIntel" } },
  );
  // On macOS the caret's tooltip names Control+B for holding to send audio.
  assert.match(view.text(view.all("button")[1]), /voice\.holdHint\(Control\+B\)/);
  view.all("button")[0].props.onClick();
  const rows = view.all("li");
  assert.deepEqual(
    rows.map((row) => view.text(row).trim()),
    ["voice.transcribevoice.transcribeHint", "voice.sendAudiovoice.sendAudioHint"],
  );
  rows.forEach((row) => row.props.onClick());
  assert.deepEqual(view.events, [
    ["start", "transcribe"],
    ["start", "transcribe"],
    ["start", "audio"],
  ]);
  view.stop();
});

test("without a speech-to-text model the mic opens the menu, which leads to the settings", async () => {
  const view = mountMenu({ sttAvailable: false });
  view.all("button")[0].props.onClick();
  await vue.nextTick();
  assert.equal(view.all("menu")[0].props.modelValue, true);
  const [dictate] = view.all("li");
  assert.match(view.text(dictate), /voice\.noSttModel ·\s*voice\.configure/);
  dictate.props.onClick();
  assert.deepEqual(view.events, [["configureStt"]]);
  view.stop();
});

test("while recording the same spot cancels", () => {
  const view = mountMenu({ recordingMode: "audio" });
  const buttons = view.all("button");
  assert.equal(buttons.length, 1);
  buttons[0].props.onClick();
  assert.deepEqual(view.events, [["cancel"]]);
  view.stop();
});

function mountInput(props) {
  const listeners = {};
  const view = mount(
    "ChatInput.vue",
    {
      vue: { ...vue, vModelText: {} },
      vuetify: { useDisplay: () => ({ mobile: ref(false) }) },
      "@lucide/vue": icons(["ArrowUp", "Check", "Plus", "Square"]),
      "./AudioWaveform.vue": empty,
      "./ChatVoiceMenu.vue": empty,
      "./ConfigSelector.vue": empty,
      "./ProviderModelMenu.vue": empty,
      "./CommandSuggestion.vue": empty,
      "@/components/shared/StyledMenu.vue": styledMenu,
      "@/i18n/composables": i18n,
      "@/stores/customizer": { useCustomizerStore: () => ({ uiTheme: "" }) },
      "@/utils/imeInput.mjs": { isComposingEnter: () => false },
      "@/api/v1": { commandApi: { list: async () => ({ data: {} }) } },
      "./attachmentPresentation": { attachmentPresentation: () => ({}) },
    },
    {
      prompt: "",
      stagedImagesUrl: [],
      stagedAudioUrl: "",
      disabled: false,
      isRecording: false,
      isRunning: false,
      ...props,
    },
    {
      document: {
        addEventListener: (type, fn) => (listeners[type] = fn),
        removeEventListener() {},
      },
      window: { setTimeout, clearTimeout, innerHeight: 900, matchMedia: () => ({}) },
      console: { warn() {}, error() {} },
    },
  );
  return { view, listeners };
}

test("Esc cancels a recording", () => {
  const { view, listeners } = mountInput({ isRecording: true, recordingMode: "transcribe" });
  listeners.keyup({ key: "Escape" });
  assert.deepEqual(view.events, [["cancelRecording"]]);
  view.stop();
});

test("holding Ctrl+B anywhere on the page for half a second records audio", async () => {
  const { view, listeners } = mountInput({});
  const ctrlB = (tagName) => ({ ctrlKey: true, keyCode: 66, target: { tagName }, preventDefault() {} });
  listeners.keydown(ctrlB("INPUT")); // typing in another field
  listeners.keydown(ctrlB("BODY"));
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.deepEqual(view.events, []);
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.deepEqual(view.events, [["startRecording", "audio"]]);
  view.stop();
});
