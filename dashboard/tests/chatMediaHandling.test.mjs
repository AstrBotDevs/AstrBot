import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { File } from "node:buffer";
import { ref, shallowRef, computed, watch, nextTick, effectScope } from "vue";
import ts from "typescript";

function setupMediaHandling() {
  const context = ref("chat-a");
  const uploadResolvers = [];
  const chunkResolvers = [];
  const chunkUploaders = [];
  const revoked = [];
  let blobCount = 0;
  const fileApi = {
    upload: () =>
      new Promise((resolve) => {
        uploadResolvers.push(resolve);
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
    useChunkedUpload: () => {
      const uploader = {
        start: () => new Promise((resolve) => chunkResolvers.push(resolve)),
        resume: async () => null,
        cancel: async () => {},
        errorMessage: ref(""),
        percent: ref(0),
        status: ref("idle"),
      };
      chunkUploaders.push(uploader);
      return uploader;
    },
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
      for (let i = 0; i < 50 && uploadResolvers.length === 0; i++) {
        await new Promise((resolve) => setTimeout(resolve, 1));
      }
      assert.ok(uploadResolvers.length > 0, "upload should start");
      return uploadResolvers.shift();
    },
    waitForChunkedUpload: async () => {
      for (let i = 0; i < 50 && chunkResolvers.length === 0; i++) {
        await new Promise((resolve) => setTimeout(resolve, 1));
      }
      assert.ok(chunkResolvers.length > 0, "chunked upload should start");
      return chunkResolvers.shift();
    },
    chunkUploaders,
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


test("the same file can be staged independently in two chats", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    const file = () => new File(["A"], "A.txt", { type: "text/plain" });
    let upload = media.processAndUploadFile(file());
    let resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;

    context.value = "chat-b";
    await nextTick();
    upload = media.processAndUploadFile(file());
    resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-B", filename: "A.txt", type: "file" } } });
    assert.ok(await upload);

    assert.deepEqual(
      Array.from(media.stagedFiles.value, (item) => item.attachment_id),
      ["upload-B"],
    );
    context.value = "chat-a";
    await nextTick();
    assert.deepEqual(
      Array.from(media.stagedFiles.value, (item) => item.attachment_id),
      ["upload-A"],
    );
  } finally {
    cleanup();
  }
});

test("active upload progress is scoped to the visible chat", async () => {
  const { media, context, waitForChunkedUpload, cleanup } = setupMediaHandling();
  try {
    const upload = media.processAndUploadFile({
      name: "A.txt",
      size: 33 * 1024 * 1024,
      type: "text/plain",
      lastModified: 0,
    });
    const resolve = await waitForChunkedUpload();
    assert.equal(media.activeUploadViews.value.length, 1);

    context.value = "chat-b";
    await nextTick();
    assert.equal(media.activeUploadViews.value.length, 0);

    context.value = "chat-a";
    await nextTick();
    assert.equal(media.activeUploadViews.value.length, 1);

    resolve({ attachment_id: "upload-A", filename: "A.txt", type: "file" });
    await upload;
    assert.equal(media.activeUploadViews.value.length, 0);
  } finally {
    cleanup();
  }
});


test("failed upload controls are scoped to the visible chat", async () => {
  const { media, context, waitForChunkedUpload, chunkUploaders, cleanup } = setupMediaHandling();
  try {
    const upload = media.processAndUploadFile({
      name: "A.txt",
      size: 33 * 1024 * 1024,
      type: "text/plain",
      lastModified: 0,
    });
    const resolve = await waitForChunkedUpload();
    chunkUploaders[0].status.value = "error";
    resolve(null);
    await upload;

    context.value = "chat-b";
    await nextTick();
    assert.equal(media.failedUploadViews.value.length, 0);

    context.value = "chat-a";
    await nextTick();
    assert.equal(media.failedUploadViews.value.length, 1);
  } finally {
    cleanup();
  }
});

test("renaming an unsaved chat moves staged attachments to the new session", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    context.value = "";
    await nextTick();
    const upload = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    const resolve = await waitForUpload();
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;

    context.value = "chat-new";
    await nextTick();
    media.renameContext("", "chat-new");

    assert.equal(media.stagedFiles.value.length, 1);
    context.value = "";
    await nextTick();
    assert.equal(media.stagedFiles.value.length, 0);
  } finally {
    cleanup();
  }
});

test("an upload started before the unsaved chat becomes a session lands in that session", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    context.value = "";
    await nextTick();
    const upload = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    const resolve = await waitForUpload();

    context.value = "chat-new";
    await nextTick();
    media.renameContext("", "chat-new");
    resolve({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await upload;

    assert.equal(media.stagedFiles.value.length, 1);
    context.value = "";
    await nextTick();
    assert.equal(media.stagedFiles.value.length, 0);
  } finally {
    cleanup();
  }
});

test("an explicit upload context keeps a whole selection in the original chat", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    const first = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
      "chat-a",
    );
    const resolveFirst = await waitForUpload();
    context.value = "chat-b";
    await nextTick();
    resolveFirst({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await first;

    const second = media.processAndUploadFile(
      new File(["C"], "C.txt", { type: "text/plain" }),
      "chat-a",
    );
    const resolveSecond = await waitForUpload();
    resolveSecond({ data: { data: { attachment_id: "upload-C", filename: "C.txt", type: "file" } } });
    await second;

    assert.equal(media.stagedFiles.value.length, 0);
    context.value = "chat-a";
    await nextTick();
    assert.deepEqual(
      Array.from(media.stagedFiles.value, (item) => item.attachment_id),
      ["upload-A", "upload-C"],
    );
  } finally {
    cleanup();
  }
});

test("a new unsaved chat does not inherit a pending upload from the previous unsaved chat", async () => {
  const { media, context, waitForUpload, cleanup } = setupMediaHandling();
  try {
    context.value = "";
    await nextTick();
    const uploadA = media.processAndUploadFile(
      new File(["A"], "A.txt", { type: "text/plain" }),
    );
    const resolveA = await waitForUpload();

    context.value = "chat-session1";
    await nextTick();
    media.renameContext("", "chat-session1");

    context.value = "";
    await nextTick();
    const uploadB = media.processAndUploadFile(
      new File(["B"], "B.txt", { type: "text/plain" }),
    );
    const resolveB = await waitForUpload();

    resolveB({ data: { data: { attachment_id: "upload-B", filename: "B.txt", type: "file" } } });
    await uploadB;
    assert.deepEqual(
      Array.from(media.stagedFiles.value, (item) => item.attachment_id),
      ["upload-B"],
    );

    resolveA({ data: { data: { attachment_id: "upload-A", filename: "A.txt", type: "file" } } });
    await uploadA;
    context.value = "chat-session1";
    await nextTick();
    assert.deepEqual(
      Array.from(media.stagedFiles.value, (item) => item.attachment_id),
      ["upload-A"],
    );
  } finally {
    cleanup();
  }
});
