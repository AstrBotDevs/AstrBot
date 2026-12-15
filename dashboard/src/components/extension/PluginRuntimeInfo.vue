<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { pluginApi } from "@/api/v1";
import type { PluginRuntimeStatus } from "@/api/generated/openapi-v1";
import { useI18n, useModuleI18n } from "@/i18n/composables";

const props = defineProps<{ pluginId: string }>();
const { locale } = useI18n();
const { tm, getRaw } = useModuleI18n("features/extension");
const status = ref<PluginRuntimeStatus>();
const expanded = ref(false);
const loading = ref(false);
const unavailable = ref(false);
const controller = new AbortController();
let timer: number | undefined;

async function refresh() {
  window.clearTimeout(timer);
  if (document.hidden || loading.value) return;
  loading.value = true;
  try {
    const { data } = await pluginApi.runtime(props.pluginId, controller.signal);
    if (data.status !== "ok") throw new Error("Runtime unavailable");
    status.value = data.data;
    unavailable.value = false;
  } catch {
    unavailable.value = true;
  } finally {
    loading.value = false;
    if (!controller.signal.aborted && !document.hidden) {
      timer = window.setTimeout(refresh, 5000);
    }
  }
}

onMounted(() => {
  document.addEventListener("visibilitychange", refresh);
  void refresh();
});
onBeforeUnmount(() => {
  controller.abort();
  window.clearTimeout(timer);
  document.removeEventListener("visibilitychange", refresh);
});

const colors = {
  ready: "success",
  stopped: "secondary",
  starting: "info",
  waiting_connection: "info",
  waiting_dependency: "info",
  restarting: "warning",
  disconnected: "error",
  circuit_open: "error",
  failed: "error",
};
const stateLabel = computed(() => {
  const state = status.value?.state;
  if (!state || unavailable.value) return tm("status.unknown");
  if (
    !expanded.value &&
    ["failed", "disconnected", "circuit_open"].includes(state)
  ) {
    return tm("detail.runtime.abnormal");
  }
  return tm(`detail.runtime.states.${state}`);
});
const stateHint = computed(
  () => status.value && getRaw(`detail.runtime.hints.${status.value.state}`),
);
const metrics = ["active", "total", "failed", "cancelled"] as const;
const runner = computed(() => status.value?.runner);
const error = computed(() => status.value?.last_error);
const errorLabel = computed(() => {
  const code = error.value?.code;
  return code &&
    [
      "heartbeat_timeout",
      "runner_exited",
      "runner_disconnected",
      "UNSUPPORTED_SDK_VERSION",
      "UNSUPPORTED_SDK_PACKAGE",
    ].includes(code)
    ? tm(`detail.runtime.${code}`)
    : code;
});
const dateFormat = computed(
  () =>
    new Intl.DateTimeFormat(locale.value, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    }),
);

function duration(seconds: number) {
  const parts = [
    Math.floor(seconds / 3600),
    Math.floor(seconds / 60) % 60,
    Math.floor(seconds) % 60,
  ];
  return parts.map((part) => String(part).padStart(2, "0")).join(":");
}
</script>

<template>
  <section class="runtime">
    <h3 class="text-subtitle-1 font-weight-bold" :class="{ 'mb-3': expanded }">
      <button
        type="button"
        class="d-flex align-center ga-2 w-100"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        <v-icon color="primary" icon="mdi-pulse" size="20" />
        {{ tm("detail.runtime.title") }}
        <v-chip
          v-if="status || unavailable"
          class="text-wrap h-auto py-1"
          size="small"
          :color="status && !unavailable ? colors[status.state] : 'secondary'"
        >
          {{ stateLabel }}
        </v-chip>
        <v-progress-circular v-else indeterminate size="16" width="2" />
        <v-spacer />
        <v-icon
          :icon="expanded ? 'mdi-chevron-up' : 'mdi-chevron-down'"
          size="20"
        />
      </button>
    </h3>
    <template v-if="expanded && status && !unavailable">
      <p v-if="stateHint" class="mb-3">{{ stateHint }}</p>
      <dl class="facts">
        <div>
          <dt>{{ tm("detail.runtime.kind") }}</dt>
          <dd>
            {{
              status.kind === "in_process" ? tm("detail.runtime.native") : "SDK"
            }}
            <template v-if="runner">
              ·
              {{
                runner.transport === "stdio" ? "stdio" : "WebSocket"
              }}</template
            >
          </dd>
        </div>
        <div>
          <dt>{{ tm("detail.runtime.uptime") }}</dt>
          <dd
            :title="
              status.started_at
                ? dateFormat.format(status.started_at * 1000)
                : undefined
            "
          >
            {{
              status.uptime_seconds == null
                ? "—"
                : duration(status.uptime_seconds)
            }}
          </dd>
        </div>
        <div v-for="metric in metrics" :key="metric">
          <dt>{{ tm(`detail.runtime.calls.${metric}`) }}</dt>
          <dd>{{ status.calls[metric] }}</dd>
        </div>
      </dl>
      <dl v-if="runner" class="runner">
        <div>
          <dt>{{ tm("detail.runtime.versions") }}</dt>
          <dd>
            SDK {{ runner.sdk_version ?? tm("status.unknown") }} · API
            {{ runner.sdk_api_version ?? "—" }} · RPC
            {{ runner.protocol_version ?? "—" }}
          </dd>
        </div>
        <div>
          <dt>{{ tm("detail.runtime.supported") }}</dt>
          <dd>{{ runner.supported_sdk_api_versions }}</dd>
        </div>
        <div>
          <dt>{{ tm("detail.runtime.heartbeat") }}</dt>
          <dd>
            {{
              runner.last_heartbeat_at
                ? dateFormat.format(runner.last_heartbeat_at * 1000)
                : "—"
            }}
            <span v-if="runner.missed_heartbeats" class="text-warning">
              {{
                tm("detail.runtime.missed", { count: runner.missed_heartbeats })
              }}
            </span>
          </dd>
        </div>
        <div>
          <dt>
            {{
              tm(
                runner.transport === "stdio"
                  ? "detail.runtime.restarts"
                  : "detail.runtime.reconnects",
              )
            }}
          </dt>
          <dd>{{ runner.restart_count }}</dd>
        </div>
        <div v-if="runner.next_retry_at">
          <dt>{{ tm("detail.runtime.retry") }}</dt>
          <dd>{{ dateFormat.format(runner.next_retry_at * 1000) }}</dd>
        </div>
        <div v-if="runner.last_exit_code != null">
          <dt>{{ tm("detail.runtime.exitCode") }}</dt>
          <dd>{{ runner.last_exit_code }}</dd>
        </div>
      </dl>
      <div v-if="status.calls.oldest.length" class="mt-4">
        <h4>{{ tm("detail.runtime.oldest") }}</h4>
        <div v-for="call of status.calls.oldest" :key="call.id" class="call">
          <span>{{ call.operation }}</span>
          <code>{{ call.id }}</code>
          <strong>{{ duration(call.elapsed_seconds) }}</strong>
        </div>
      </div>
      <div v-if="error" class="mt-4">
        <h4>{{ tm("detail.runtime.lastError") }}</h4>
        <div class="call">
          <span
            >{{ errorLabel
            }}<template v-if="error.operation">
              · {{ error.operation }}</template
            ></span
          >
          <code v-if="error.invocation_id">{{ error.invocation_id }}</code>
          <time>{{ dateFormat.format(error.at * 1000) }}</time>
        </div>
      </div>
    </template>
    <div
      v-if="expanded && (status || unavailable)"
      class="d-flex align-center ga-2 mt-3"
    >
      <p v-if="unavailable" role="status">
        {{ tm("detail.runtime.unavailable") }}
      </p>
      <p v-else class="note">{{ tm("detail.runtime.sampling") }}</p>
      <v-spacer />
      <v-btn
        icon="mdi-refresh"
        size="small"
        variant="text"
        :title="tm('detail.runtime.refresh')"
        :aria-label="tm('detail.runtime.refresh')"
        :loading="loading"
        @click="refresh"
      />
    </div>
  </section>
</template>

<style scoped>
.runtime {
  grid-column: 1 / -1;
  font-variant-numeric: tabular-nums;
}
button {
  min-height: 40px;
  color: inherit;
  font: inherit;
}
.v-chip {
  min-width: min-content;
}
.facts,
.runner {
  display: grid;
  gap: 12px 20px;
}
.facts {
  background: var(--soft-bg);
  border-radius: var(--astrbot-radius-card);
  padding: 16px 20px;
  grid-template-columns: 2fr 1.5fr repeat(4, 1fr);
}
.runner {
  margin-top: 16px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
dt,
.note,
code {
  color: var(--muted);
  font-size: 0.8125rem;
}
dd {
  margin: 4px 0 0;
  font-weight: 600;
}
.call {
  display: flex;
  gap: 6px 16px;
  align-items: center;
  flex-wrap: wrap;
  padding-block: 6px;
}
.call > :last-child {
  margin-inline-start: auto;
}
code {
  user-select: all;
}
@container (max-width: 800px) {
  .facts {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@container (max-width: 550px) {
  .facts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    padding: 16px;
  }
  .runner {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
