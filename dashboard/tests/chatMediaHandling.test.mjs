import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { File } from "node:buffer";
import { ref, shallowRef, computed, watch, nextTick, effectScope } from "vue";
import ts from "typescript";

function setupMediaHandling() {
  const context = ref("chat-a");
  let resolveUpload;
  const revoked = [];
  let blobCount = 0;
  const fileApi = {
    upload: () =>
      new Promise((resolve) => {
        resolveUpload = resolve;
      }),
    initUpload: async () => ({ upload_id: "u1" }),
    uploadChunk: async () => ({}),
    completeUpload: async () => ({}),
    abortUpload: async () => ({}),
    statusUpload: async () => ({}),
  };
  const sandbox = vm.createContext({
    exports: {},
    ref,
    shallowRef,
    computed,
    watch,
    fileApi,
    useChunkedUpload: () => ({ start: async () => null, resume: async () => null, cancel: async () => {}, errorMessage: ref(""), percent: ref(0), status: ref("idle") }),
    FormData,
    URL: {
      createObjectURL: () => `blob:preview-${++blobCount}`,
      revokeObjectURL: (url) => revoked.push(url),
    },
    crypto: {},
    console,
  });
  const source = readFileSync(
    new URL("../src/composables/useMediaHandling.ts", import.meta.url),
    "utf8",
  );
  const parsed = ts.createSourceFile("media.ts", source, ts.ScriptTarget.Latest, true);
  const code = parsed.statements
    .filter((node) => !ts.isImportDeclaration(node))
    .map((node) => node.getText(parsed))
    .join("\n")
    .replace("export function", "function");
  vm.runInContext(ts.transpile(code), sandbox);
  const scope = effectScope();
  const media = scope.run(() =>
    sandbox.useMediaHandling({ contextKey: () => context.value }),
  );
  return {
    media,
    context,
    waitForUpload: async () => {
      for (let i = 0; i < 50 && !resolveUpload; i++) {
        await new Promise((resolve) => setTimeout(resolve, 1));
      }
      assert.ok(resolveUpload, "upload should start");
      const resolve = resolveUpload;
      resolveUpload = undefined;
      return resolve;
    },
    revoked,
    cleanup: () => scope.stop(),
  };
}

test("an upload completing after switching chats stays with the original chat", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    const upload = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    const resolve = await waitForUpload();
    context.value = "chat-b";
    await nextTick();
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;

    assert.equal(media.stagedFiles.value.length, 0);

    context.value = "chat-a";
    await nextTick();
    assert.deepEqual(
      Array.from(media.stagedFiles.value, (file) => file.attachment_id),
      ["upload-A"],
    );
  } finally {
    cleanup();
  }
});

test("staged files follow their own chat across session switches", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    const upload = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    const resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;
    assert.equal(media.stagedFiles.value.length, 1);

    context.value = "chat-b";
    await nextTick();
    assert.equal(media.stagedFiles.value.length, 0);

    context.value = "chat-a";
    await nextTick();
    assert.equal(media.stagedFiles.value.length, 1);

    context.value = "chat-b";
    await nextTick();
    assert.equal(media.stagedFiles.value.length, 0);
  } finally {
    cleanup();
  }
});


test("cleanup revokes staged attachment URLs from every conversation", async () => {
  const { media, context, waitForUpload, revoked, cleanup } = setupMediaHandling();
  try {
    let upload = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    let resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;
    context.value = "chat-b";
    await nextTick();

    upload = media.processAndUploadFile(
      new File(["B"], "B.txt", { type: "text/plain" }),
    );
    resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-B", filename: "B.txt", type: "file" } } });
    await upload;
    context.value = "chat-a";
    await nextTick();

    media.cleanupMediaCache();

    assert.equal(new Set(revoked).size, 2);
    assert.equal(media.stagedFiles.value.length, 0);
    context.value = "chat-b";
    await nextTick();
    assert.equal(media.stagedFiles.value.length, 0);
  } finally {
    cleanup();
  }
});

test("discarding a conversation revokes only its staged attachments", async () => {
  const { media, context, waitForUpload, revoked, cleanup } = setupMediaHandling();
  try {
    const upload = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    const resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;
    context.value = "chat-b";
    await nextTick();

    media.discardStaged("chat-a");
    context.value = "chat-a";
    await nextTick();

    assert.equal(media.stagedFiles.value.length, 0);
    assert.equal(revoked.length, 1);
  } finally {
    cleanup();
  }
});
