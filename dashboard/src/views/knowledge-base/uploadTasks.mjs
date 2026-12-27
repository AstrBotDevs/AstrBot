import { reactive } from "vue";

// Only task IDs survive a refresh. File names, URLs and progress stay in memory.
export function createUploadTasks(kbId, getStorage = () => sessionStorage) {
  const key = `astrbot.kb.uploads.${kbId}`;
  const tasks = reactive(new Map());

  function savedIds() {
    try {
      const ids = JSON.parse(getStorage().getItem(key) || "[]");
      const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
      return new Set(ids.filter(id => typeof id === "string" && uuid.test(id)));
    } catch {
      return new Set();
    }
  }

  function remember(id, pending) {
    // A request from a previous mount can finish after another upload starts.
    const ids = savedIds();
    if (pending) ids.add(id);
    else ids.delete(id);
    try {
      if (ids.size) getStorage().setItem(key, JSON.stringify([...ids]));
      else getStorage().removeItem(key);
    } catch {
      // A tab without storage can still follow its active requests.
    }
  }

  for (const id of savedIds()) {
    tasks.set(id, { restored: true, files: [{}] });
  }

  function add(id, names) {
    remember(id, true);
    tasks.set(id, { restored: false, files: names.map(name => ({ name })) });
  }

  function update(id, response) {
    const task = tasks.get(id);
    if (!task) return;
    const { status, data, message } = response;
    if (status === "ok" && data.status === "processing" && data.progress) {
      const progress = data.progress;
      if (task.restored) {
        // The progress endpoint reports only the current file of a batch.
        task.files = [{ name: progress.file_name, progress }];
      } else {
        const file = task.files[progress.file_index ?? 0];
        if (file) file.progress = progress;
      }
    }
    const finished = status === "ok"
      ? data.status === "completed" || data.status === "failed"
      : message === "找不到该任务";
    if (finished) {
      tasks.delete(id);
      remember(id, false);
    }
  }

  return { tasks, add, update };
}
