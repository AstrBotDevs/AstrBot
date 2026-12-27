import assert from "node:assert/strict";
import test from "node:test";
import { createUploadTasks } from "../src/views/knowledge-base/uploadTasks.mjs";

test("reload recovers each upload until its own task finishes", () => {
  const values = new Map();
  const storage = {
    getItem: key => values.get(key),
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  const open = (kb = "papers") => createUploadTasks(kb, () => storage);
  const first = "ab7d3b9e-8337-4581-b7a5-c1235e59f399";
  const second = "cf069671-49af-4713-95c6-febabc7ddfd1";

  const previous = open();
  open().add(second, ["notes.md"]);
  previous.add(first, ["one.md", "two.md"]); // Accepted after leaving the tab.
  assert.deepEqual(JSON.parse([...values.values()][0]).sort(), [first, second]);
  assert.equal(open("other").tasks.size, 0);

  const resumed = open();
  resumed.update(second, { status: "ok", data: { status: "completed" } });
  resumed.update(first, { status: "error", message: "temporarily unavailable" });
  const reloaded = open();
  assert.deepEqual([...reloaded.tasks.keys()], [first]);
  const progress = { file_index: 1, file_name: "two.md", stage: "embedding", current: 3, total: 6 };
  reloaded.update(first, { status: "ok", data: { status: "processing", progress } });
  assert.deepEqual(reloaded.tasks.get(first).files, [{ name: "two.md", progress }]);

  reloaded.update(first, { status: "error", message: "找不到该任务" });
  assert.equal(open().tasks.size, 0);
});
