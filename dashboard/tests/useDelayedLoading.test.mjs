import assert from "node:assert/strict";
import test from "node:test";
import { nextTick, ref } from "vue";
import { useDelayedLoading } from "../src/composables/useDelayedLoading.ts";

const DELAY = 150;

test("fast loads never flip the flag", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const loading = ref(true);
  const visible = useDelayedLoading(loading, DELAY);

  await nextTick();
  assert.equal(visible.value, false);

  loading.value = false;
  await nextTick();
  t.mock.timers.tick(DELAY * 4);
  await nextTick();

  assert.equal(visible.value, false);
});

test("the flag flips only after the whole delay elapses", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const loading = ref(true);
  const visible = useDelayedLoading(loading, DELAY);

  await nextTick();
  t.mock.timers.tick(DELAY - 1);
  await nextTick();
  assert.equal(visible.value, false);

  t.mock.timers.tick(1);
  await nextTick();
  assert.equal(visible.value, true);
});

test("a load finishing mid-wait cancels the pending flag", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const loading = ref(true);
  const visible = useDelayedLoading(loading, DELAY);

  await nextTick();
  t.mock.timers.tick(DELAY - 50);
  loading.value = false;
  await nextTick();

  t.mock.timers.tick(DELAY * 2);
  await nextTick();
  assert.equal(visible.value, false);
});

test("the flag drops as soon as the load ends", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const loading = ref(true);
  const visible = useDelayedLoading(loading, DELAY);

  await nextTick();
  t.mock.timers.tick(DELAY);
  await nextTick();
  assert.equal(visible.value, true);

  loading.value = false;
  await nextTick();
  assert.equal(visible.value, false);
});

test("a second slow load waits for its own threshold", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const loading = ref(false);
  const visible = useDelayedLoading(loading, DELAY);

  await nextTick();
  loading.value = true;
  await nextTick();
  t.mock.timers.tick(DELAY);
  await nextTick();
  assert.equal(visible.value, true);

  loading.value = false;
  await nextTick();
  loading.value = true;
  await nextTick();

  t.mock.timers.tick(DELAY - 1);
  await nextTick();
  assert.equal(visible.value, false);

  t.mock.timers.tick(1);
  await nextTick();
  assert.equal(visible.value, true);
});
