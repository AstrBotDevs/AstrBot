<template>
  <v-dialog v-model="open" max-width="780" scrollable>
    <template #activator="{ props }">
      <slot :activator-props="props" />
    </template>
    <v-card rounded="xl">
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{
        tm("hookReview.title")
      }}</v-card-title>
      <v-card-subtitle class="pt-2 px-6 text-wrap">{{
        tm("hookReview.scope")
      }}</v-card-subtitle>
      <div class="px-6 pt-4 pb-2">
        <v-text-field
          v-model="query"
          :placeholder="tm('hookReview.search')"
          :aria-label="tm('hookReview.search')"
          density="compact"
          variant="outlined"
          hide-details
          clearable
        >
          <template #prepend-inner
            ><Search :size="18" aria-hidden="true"
          /></template>
        </v-text-field>
      </div>
      <v-card-text class="review-body px-6 pt-0">
        <v-progress-linear
          v-if="busy"
          indeterminate
          :aria-label="tm('hookReview.loading')"
        />
        <p v-if="inventoryError" role="alert" class="text-error my-2">
          {{ tm("hookReview.inventoryError") }}
        </p>
        <section
          v-for="[event, items] in groups"
          :key="event"
          class="hook-group"
        >
          <button
            type="button"
            class="group-heading"
            :aria-expanded="isExpanded(event)"
            :aria-controls="panelId + event"
            :title="event"
            @click="toggleGroup(event)"
          >
            <span class="group-name">
              <ChevronRight
                class="group-chevron"
                :size="16"
                aria-hidden="true"
              />
              {{ eventLabel(items[0]) }}
              <span
                class="group-count"
                :aria-label="tm('hookReview.entries', { count: items.length })"
                >{{ items.length }}</span
              >
            </span>
            <span v-if="isExpanded(event)" class="time-heading">{{
              tm("hookReview.mean")
            }}</span>
          </button>
          <div
            v-show="isExpanded(event)"
            :id="panelId + event"
            class="group-rows"
          >
            <article
              v-for="item in items"
              :key="item.full_name"
              class="hook-row"
            >
              <div class="handler">
                <div class="handler-name" :title="item.full_name">
                  <strong>{{ item.owner }}</strong>
                  <span class="name-divider" aria-hidden="true">/</span>
                  <span>{{ item.handler }}</span>
                </div>
                <div
                  class="handler-meta"
                  :title="item.description || undefined"
                >
                  {{
                    tm(
                      item.reserved
                        ? "hookReview.builtin"
                        : "hookReview.external",
                    )
                  }}<template v-if="item.runtime_kind === 'sdk'"> · SDK</template
                  ><template v-if="!item.available">
                    · {{ tm("hookReview.unavailable") }}</template
                  ><template v-if="item.description">
                    · {{ item.description }}</template
                  >
                </div>
                <p
                  v-if="saveErrors.has(item.full_name)"
                  role="alert"
                  class="text-caption text-error"
                >
                  {{ tm("hookReview.saveError") }}
                </p>
              </div>
              <span
                class="duration"
                :aria-label="tm('hookReview.mean') + ' ' + duration(item)"
                >{{ duration(item) }}</span
              >
              <v-switch
                :model-value="saving.get(item.full_name) ?? item.enabled"
                :aria-label="
                  tm('hookReview.toggle', {
                    handler: `${item.owner} · ${item.handler}`,
                  })
                "
                :disabled="saving.has(item.full_name)"
                :loading="saving.has(item.full_name)"
                hide-details
                density="compact"
                color="primary"
                @update:model-value="toggle(item, $event === true)"
              />
            </article>
          </div>
        </section>
        <p v-if="!busy && !groups.size && !inventoryError" class="my-4">
          {{ tm(query ? "hookReview.filtered" : "hookReview.empty") }}
        </p>
      </v-card-text>
      <v-divider />
      <v-card-actions class="px-5">
        <v-btn
          variant="text"
          :disabled="busy || saving.size > 0"
          @click="refresh"
          >{{ tm("hookReview.refresh") }}</v-btn
        >
        <v-spacer /><v-btn variant="text" @click="open = false">{{
          tm("hookReview.close")
        }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>
<script setup lang="ts">
import { computed, getCurrentInstance, ref, watch } from "vue";
import { ChevronRight, Search } from "@lucide/vue";
import {
  buildSearchQuery,
  matchesText,
  normalizeLoose,
} from "@/utils/pluginSearch";
import { pluginApi, type EventHook } from "@/api/v1";

import { useI18n, useModuleI18n } from "@/i18n/composables";

const { tm, getRaw } = useModuleI18n("features/chat");
const { locale } = useI18n();
const open = ref(false);
const query = ref<string | null>("");
const panelId = `hook-review-${getCurrentInstance()!.uid}-`;
const expanded = ref(new Set(["OnLLMRequestEvent"]));
const collapsedMatches = ref(new Set<string>());
const terms = computed(() =>
  (query.value || "")
    .trim()
    .split(/\s+/u)
    .filter(Boolean)
    .map(buildSearchQuery)
    .filter((term): term is NonNullable<typeof term> => term !== null),
);

watch(terms, () => collapsedMatches.value.clear());

function isExpanded(event: string) {
  return terms.value.length
    ? !collapsedMatches.value.has(event)
    : expanded.value.has(event);
}

function toggleGroup(event: string) {
  const set = terms.value.length ? collapsedMatches.value : expanded.value;
  if (set.has(event)) set.delete(event);
  else set.add(event);
}
const hooks = ref<EventHook[]>([]);
const busy = ref(false);
const saving = ref(new Map<string, boolean>());
const saveErrors = ref(new Set<string>());
const inventoryError = ref(false);
let pending: Promise<void> | undefined;

function eventLabel(hook: EventHook): string {
  return getRaw("hookReview.events." + hook.event) ?? hook.event;
}

function matchesHookField(
  field: string,
  term: NonNullable<ReturnType<typeof buildSearchQuery>>,
) {
  if (matchesText(field, term)) return true;
  const key = term.loose;
  if (!key || (key.length < 3 && !/^\p{Script=Han}{2}$/u.test(key)))
    return false;
  const value = normalizeLoose(field);
  let cursor = 0;
  for (const char of key) {
    const index = value.indexOf(char, cursor);
    if (index < 0) return false;
    cursor = index + char.length;
  }
  return true;
}

const groups = computed(() => {
  const result = new Map<string, EventHook[]>();
  for (const hook of hooks.value) {
    const fields = [
      hook.owner,
      hook.runtime_kind,
      hook.plugin.replace(/^astrbot_plugin_/i, ""),
      hook.handler,
      hook.event,
      eventLabel(hook),
    ];
    if (
      !terms.value.every(
        (term) =>
          matchesText(hook.full_name, term) ||
          fields.some((field) => matchesHookField(field, term)),
      )
    )
      continue;
    const group = result.get(hook.event) || [];
    group.push(hook);
    result.set(hook.event, group);
  }
  return result;
});

function duration(hook: EventHook) {
  const ms = hook.average_ms;
  return ms == null
    ? "-- ms"
    : ms.toLocaleString(locale.value, { maximumFractionDigits: 2 }) + " ms";
}

function refresh() {
  if (pending) return pending;
  busy.value = true;
  inventoryError.value = false;
  saveErrors.value.clear();
  pending = pluginApi
    .eventHooks()
    .then(({ data }) => {
      if (data.status !== "ok" || !Array.isArray(data.data)) throw Error();
      hooks.value = data.data;
    })
    .catch(() => {
      inventoryError.value = true;
      hooks.value = [];
    })
    .finally(() => {
      busy.value = false;
      pending = undefined;
    });
  return pending;
}

async function toggle(item: EventHook, enabled: boolean) {
  const id = item.full_name;
  if (saving.value.has(id)) return;
  saving.value.set(id, enabled);
  saveErrors.value.delete(id);
  try {
    const { data } = await pluginApi.setEventHookEnabled(id, enabled);
    if (data.status !== "ok" || data.data?.enabled !== enabled) throw Error();
    if (pending) {
      // An inventory read already in flight can predate this write.
      await pending;
      await refresh();
    } else {
      const current = hooks.value.find((hook) => hook.full_name === id);
      if (current) current.enabled = enabled;
    }
  } catch {
    await pending;
    await refresh();
    if (
      hooks.value.find((hook) => hook.full_name === id)?.enabled !== enabled
    ) {
      saveErrors.value.add(id);
    }
  } finally {
    saving.value.delete(id);
  }
}

watch(open, (value, _, onCleanup) => {
  if (!value) return;
  void refresh();
  window.addEventListener("focus", refresh);
  onCleanup(() => window.removeEventListener("focus", refresh));
});
</script>
<style scoped>
.review-body {
  min-height: 220px;
  max-height: min(65vh, 580px);
  overflow-y: auto;
}
.hook-group {
  --group-line: rgba(var(--v-theme-on-surface), 0.13);
  --time-width: 110px;
  --switch-width: 42px;
  --row-gap: 14px;
  overflow: hidden;
  border: 1px solid var(--group-line);
  border-radius: 18px;
}
.hook-group + .hook-group {
  margin-top: 12px;
}
.group-heading,
.hook-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) var(--time-width) var(--switch-width);
  gap: var(--row-gap);
  align-items: center;
  padding-inline: 16px;
}
.group-heading {
  width: 100%;
  min-height: 48px;
  text-align: start;
  color: inherit;
  background: rgba(var(--v-theme-on-surface), 0.025);
  cursor: pointer;
}
.group-heading:hover {
  background: rgba(var(--v-theme-on-surface), 0.055);
}
.group-heading:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: -3px;
}
.group-name {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
}
.group-chevron {
  flex: none;
  opacity: 0.65;
}
.group-heading[aria-expanded="true"] .group-chevron {
  transform: rotate(90deg);
}
.group-count,
.duration {
  border-radius: 999px;
  background: rgba(var(--v-theme-on-surface), 0.065);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.group-count {
  padding: 1px 7px;
  font-weight: 500;
  font-size: 12px;
}
.group-rows {
  border-top: 1px solid var(--group-line);
}
.hook-row {
  min-height: 60px;
  padding-block: 8px;
}
.hook-row + .hook-row {
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.065);
}
.handler {
  min-width: 0;
  overflow-wrap: anywhere;
}
.handler-name {
  font-size: 14px;
  line-height: 1.4;
}
.name-divider {
  margin-inline: 5px;
  opacity: 0.38;
}
.handler-meta,
.time-heading {
  color: rgba(var(--v-theme-on-surface), var(--v-medium-emphasis-opacity));
  font-size: 12px;
}
.handler-meta {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-top: 3px;
}
.time-heading,
.duration {
  justify-self: end;
}
.duration {
  padding: 2px 9px;
  font-size: 13px;
}
.hook-row .v-switch {
  justify-self: center;
}
@media (max-width: 600px) {
  .hook-group {
    --time-width: 62px;
    --switch-width: 34px;
    --row-gap: 6px;
  }
  .hook-row,
  .group-heading {
    padding-inline: 10px;
  }
}
</style>
