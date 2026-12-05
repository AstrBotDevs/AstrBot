<script setup>
import {
  Activity,
  Bot,
  Box,
  Check,
  ChevronDown,
  Clock3,
  FileCog,
  Hash,
  Heart,
  Hourglass,
  LoaderCircle,
  Pause,
  Play,
  PlugZap,
  Puzzle,
  RefreshCw,
  Search,
  Send,
  UserRound,
  Workflow,
  Wrench,
  X,
} from "@lucide/vue";
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { EventSourcePolyfill } from "event-source-polyfill";
import { useDisplay } from "vuetify";
import { logApi, traceApi, pluginApi, sessionApi } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { ensurePlatformLogosLoaded, getPlatformIcon } from "@/utils/platformUtils";
import defaultPluginIcon from "/favicon.svg";
import TraceMessagePreview from "./TraceMessagePreview.vue";

const { tm } = useModuleI18n("features/trace");
const { tm: configTm } = useModuleI18n("features/config");
const { mobile: compactLayout } = useDisplay({ mobileBreakpoint: 641 });
const props = defineProps({
  recordingEnabled: { type: Boolean, default: true },
  recordingBusy: { type: Boolean, default: false },
});
const emit = defineEmits(["toggle-recording"]);
const maxItems = 300;
const events = ref([]);
const selectedSpanId = ref(null);
const searchText = ref("");
const filtersOpen = ref(false);
const selectedFilters = ref([]);
const loading = ref(true);
const historyBusy = ref(false);
const detailBusy = ref(false);
const historyError = ref("");
const detailError = ref("");
const totalRecords = ref(0);
const historyPage = ref(1);
const pageSize = ref(50);
const storageWarning = ref(false);
let metadataLoaded = false;
let historyRequest = 0;
let detailRequest = 0;
let detailRetryTimer = null;
let detailRetryAttempts = 0;
let queryTimer = null;
let liveRefreshTimer = null;
let liveRefreshTimerDelay = 0;
let pendingLiveRefresh = false;
let liveRefreshFollowUps = 0;
let liveRefreshDeadline = 0;
const liveRefreshWindowMs = 5 * 60 * 1000;
let historyRetryDelay = 0;
const clockNow = ref(Date.now() / 1000);
const durationTimer = ref(null);
const connected = ref(false);
const connectionFailed = ref(false);
const recordingLabel = computed(() =>
  !props.recordingEnabled
    ? tm("controls.start")
    : connectionFailed.value
      ? tm("controls.connectionLost")
      : connected.value
        ? tm("controls.pauseButton")
        : tm("connecting"),
);
const recordingIcon = computed(() =>
  !props.recordingEnabled
    ? Play
    : connectionFailed.value
      ? Activity
      : connected.value
        ? Pause
        : LoaderCircle,
);
const eventSource = ref(null);
const retryTimer = ref(null);
const retryAttempts = ref(0);
const lastEventId = ref(null);
const maxRetryAttempts = 10;
const baseRetryDelay = 1000;
const maxRetryDelay = 30000;
let hasOpenedStream = false;
const eventIndex = new Map();
// SSE traces stay listed until the asynchronous history write exposes them.
const liveTraceIds = new Set();
// Unconfirmed live traces evicted from the in-memory page; counted until the next fetch.
const evictedLiveTraceIds = new Set();
// Snapshots the storage queue rejected; they may still emit and be retried.
const rejectedTraceIds = new Set();
// Traces evicted from page one that may still emit span updates.
const retiredTraceIds = new Map();
const retiredTraceTtlMs = 30 * 60 * 1000;
const umoNames = ref({});
const plugins = ref({});
const failedPluginLogos = reactive(new Set());
const failedPlatformLogos = reactive(new Set());
const handlerDetails = reactive({});
const expandedGroups = reactive(new Set());
const expandedAgents = reactive(new Set());
const expandedDetails = reactive(new Set());
const enteringTraceIds = reactive(new Set());
const traceEnterTimers = new Map();
const traceListElement = ref(null);
const traceWorkspaceElement = ref(null);
const traceExplorerBodyElement = ref(null);
const detailElement = ref(null);
const detailCloseButton = ref(null);
const filterPanelElement = ref(null);
const filterToggleButton = ref(null);
const traceWorkspaceWidth = ref(0);
const traceExplorerBodyWidth = ref(0);
const pendingTraceEntryIds = new Set();
let traceEntryFrame = null;
let traceListAnimation = null;
let traceWorkspaceResizeObserver = null;
let traceExplorerResizeObserver = null;
let lastFocusedBeforeDetail = null;
let lastFocusedBeforeFilters = null;

const detailOverlay = computed(() => traceExplorerBodyWidth.value < 1340);
const filterOverlay = computed(() => traceWorkspaceWidth.value < 900);
const totalPages = computed(() => Math.max(1, Math.ceil(totalRecords.value / pageSize.value)));
const pageRangeStart = computed(() =>
  totalRecords.value ? (historyPage.value - 1) * pageSize.value + 1 : 0,
);
const pageRangeEnd = computed(() =>
  Math.min(historyPage.value * pageSize.value, totalRecords.value),
);
const pageRangeText = computed(() =>
  tm("pagination.range", {
    start: pageRangeStart.value,
    end: pageRangeEnd.value,
    total: totalRecords.value,
  }),
);

const actionLabels = {
  event_received: "eventReceived",
  pipeline_start: "pipelineStart",
  pipeline_end: "pipelineEnd",
  stage_start: "stageStart",
  stage_end: "stageEnd",
  handler_start: "handlerStart",
  handler_end: "handlerEnd",
  agent_start: "agentStart",
  agent_end: "agentEnd",
  astr_agent_prepare: "agentPrepare",
  astr_agent_complete: "agentComplete",
  agent_tool_call: "agentToolCall",
  agent_tool_result: "agentToolResult",
  response_ready: "responseReady",
  response_sent: "responseSent",
};

const actionIcons = {
  event_received: Activity,
  pipeline_start: Workflow,
  pipeline_end: Check,
  stage_start: Workflow,
  stage_end: Check,
  agent_start: Bot,
  agent_end: Check,
  astr_agent_prepare: Bot,
  astr_agent_complete: Check,
  agent_tool_call: Workflow,
  agent_tool_result: Check,
  response_ready: Send,
  response_sent: Send,
};

const selectedEvent = computed(() => {
  if (!selectedSpanId.value) return null;
  return eventIndex.get(selectedSpanId.value) || null;
});

const normalizedSearch = computed(() => searchText.value.trim().toLowerCase());

const filteredEvents = computed(() => {
  return events.value.filter((event) => {
    if (!selectedFilters.value.every((filter) => matchesFilter(event, filter))) {
      return false;
    }
    if (!normalizedSearch.value) return true;
    const searchable = [
      event.message_outline,
      event.umo,
      umoNames.value[event.umo],
      event.sender_name,
      event.plugin_names,
      ...event.records.map((record) => recordSearchText(record)),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return searchable.includes(normalizedSearch.value);
  });
});

const filters = computed(() => [
  { key: "errors", label: tm("filters.errors") },
  { key: "models", label: tm("filters.models") },
  { key: "plugins", label: tm("filters.plugins") },
]);

const activeFilterCount = computed(() => selectedFilters.value.length);
const hasActiveFilters = computed(() => selectedFilters.value.length > 0);
const hasActiveServerFilters = computed(() =>
  Boolean(normalizedSearch.value) || selectedFilters.value.length > 0,
);

watch(filteredEvents, (visibleEvents) => {
  if (selectedSpanId.value && !visibleEvents.some((event) => event.span_id === selectedSpanId.value)) {
    const previous = eventIndex.get(selectedSpanId.value);
    if (previous?.model_version === 3) previous.records = [];
    selectedSpanId.value = null;
  }
});

const traceRows = computed(() => filteredEvents.value.map((event) => ({
  event,
  duration: formatDuration(Math.max(0, ((event.completed ? event.last_time : Math.max(clockNow.value, event.last_time)) - event.first_time) * 1000)),
  spans: event.span_count ?? timelineRecords(event).length,
})));

const traceHeaders = computed(() => [
  { title: tm("columns.status"), key: "status", width: 96 },
  { title: tm("columns.platform"), key: "platform", width: 64, minWidth: 64, headerProps: { class: "text-no-wrap" } },
  { title: tm("columns.timestamp"), key: "timestamp", width: 152, minWidth: 152 },
  { title: tm("columns.duration"), key: "duration", width: 96 },
  { title: tm("columns.message"), key: "message", minWidth: 220 },
  { title: tm("columns.category"), key: "category", width: 180, minWidth: 180, headerProps: { class: "text-no-wrap" } },
  { title: "UMO", key: "umo", minWidth: 180 },
  { title: tm("columns.sender"), key: "sender", width: 110, minWidth: 110 },
  { title: tm("columns.spans"), key: "spans", width: 80 },
]);

const selectedStats = computed(() => {
  const event = selectedEvent.value;
  if (!event) return { duration: "-", handlers: 0, responses: 0 };
  const duration = Math.max(0, ((event.completed ? event.last_time : Math.max(clockNow.value, event.last_time)) - event.first_time) * 1000);
  return {
    duration: formatDuration(duration),
    handlers: event.records.filter(
      (record) => record.kind === "plugin_handler" && record.action === "handler_start",
    ).length,
    responses: timelineRecords(event).filter((record) => record.kind === "response").length,
  };
});

const selectedTokenUsage = computed(() => {
  const latest = new Map();
  for (const record of selectedEvent.value?.records || []) {
    if (record.action !== "astr_agent_complete" && record.kind !== "agent") continue;
    const usage = record.fields?.stats?.token_usage;
    if (!usage || !["input_other", "input_cached", "output"].every((key) => Number.isSafeInteger(usage[key]) && usage[key] >= 0)) continue;
    // Runner stats are cumulative snapshots, not per-request deltas.
    latest.set(record.owner_span_id || record.operation_span_id || "root", usage);
  }
  if (!latest.size) return null;
  let input = 0, output = 0, cached = 0;
  for (const usage of latest.values()) {
    input += usage.input_other + usage.input_cached;
    output += usage.output;
    cached += usage.input_cached;
  }
  const total = input + output;
  return total > 0 ? { total, input, output, cached } : null;
});

const selectedRecords = computed(() => selectedEvent.value ? timelineRecords(selectedEvent.value) : []);

const timelineGroups = computed(() => {
  const groups = [];
  const records = selectedRecords.value;
  const parents = new Map();
  const agents = new Map();
  records.forEach((record, index) => {
    if (record.operation_span_id && record.parent_span_id !== undefined) {
      parents.set(record.operation_span_id, record.parent_span_id);
    }
    if (record.action === "agent_start" && record.operation_span_id) {
      agents.set(record.operation_span_id, index);
    }
  });
  for (const [index, record] of records.entries()) {
    const ancestors = [];
    const visited = new Set(record.operation_span_id ? [record.operation_span_id] : []);
    let ancestor = record.owner_span_id || parents.get(record.operation_span_id);
    while (ancestor && !visited.has(ancestor)) {
      visited.add(ancestor);
      if (agents.has(ancestor) && agents.get(ancestor) < index) ancestors.unshift(ancestor);
      ancestor = parents.get(ancestor);
    }
    // Responses stay on the main line even when their owning Agent is folded.
    if (record.kind === "response") ancestors.length = 0;
    const agentId = record.action === "agent_start" ? record.operation_span_id : null;
    const type = `${record.action}:${recordLabel(record)}:${ancestors.join(":")}:${agentId || ""}`;
    const fields = record.fields || {};
    const category = record.kind === "plugin_handler" ? fields.handler_category || (
      fields.handler_type === "OnCallingFuncToolEvent" ? "llm_tool" :
      fields.handler_type && fields.handler_type !== "AdapterMessageEvent" ? "hook" : "listener"
    ) : null;
    const previous = groups[groups.length - 1];
    // Only adjacent records are grouped, preserving the execution order.
    if (previous?.type === type) {
      previous.records.push(record);
    } else {
      groups.push({ key: record.key, type, records: [record], ancestors, agentId, category });
    }
  }
  return groups;
});

const timelineRows = computed(() => {
  const rows = [];
  const agentErrors = new Map();
  const agentMetadata = new Map();
  for (const group of timelineGroups.value) {
    for (const id of group.ancestors) {
      agentErrors.set(id, (agentErrors.get(id) || 0) + group.records.filter((record) => record.fields.status === "error").length);
    }
    // Attribute metadata to the nearest Agent, including through plugin/tool spans.
    const owner = group.ancestors.at(-1);
    if (!owner) continue;
    if (!agentMetadata.has(owner)) agentMetadata.set(owner, { models: [], personas: [], toolCalls: 0 });
    const metadata = agentMetadata.get(owner);
    for (const record of group.records) {
      if (record.action === "astr_agent_prepare") {
        const provider = record.fields.chat_provider;
        if (provider?.model && !metadata.models.some((model) => model.id === provider.model && model.provider === provider.id)) {
          metadata.models.push({ id: provider.model, provider: provider.id || "" });
        }
        const persona = record.fields.persona_id;
        if (persona && !metadata.personas.includes(persona)) metadata.personas.push(persona);
      }
      if (record.action === "agent_tool_call") metadata.toolCalls += 1;
    }
  }
  for (const group of timelineGroups.value) {
    if (group.ancestors.some((id) => !expandedAgents.has(id))) continue;
    const depth = group.ancestors.length;
    const detailsExpanded = expandedDetails.has(group.key);
    if (group.records.length === 1) {
      const agentId = group.agentId;
      rows.push({ key: group.key, record: group.records[0], category: group.category, depth,
        agentId, agentInfo: agentId ? agentMetadata.get(agentId) : null,
        expanded: agentId ? expandedAgents.has(agentId) : detailsExpanded,
        detailsExpanded, errors: agentId ? (agentErrors.get(agentId) || 0) + Number(group.records[0].fields.status === "error") : 0 });
      continue;
    }
    const expanded = expandedGroups.has(group.key);
    const errors = group.records.filter((record) => record.fields.status === "error").length;
    const plugins = [...new Set(group.records.map((record) =>
      record.fields.plugin_display_name || record.fields.plugin,
    ).filter(Boolean))].join(", ");
    const metadata = [...new Set(group.records.filter((record) =>
      record.action === "agent_start",
    ).map((record) => recordSubtitle(record)))];
    rows.push({ key: `${group.key}:group`, record: group.records[0], group, expanded, errors, plugins, metadata, category: group.category, depth });
    if (expanded) {
      for (const record of group.records) {
        const detailsExpanded = expandedDetails.has(record.key);
        rows.push({ key: record.key, record, nested: true, depth: depth + 1,
          category: group.category, detailsExpanded, expanded: detailsExpanded });
      }
    }
  }
  return rows;
});

watch(selectedSpanId, async (spanId, previousSpanId) => {
  expandedGroups.clear();
  expandedAgents.clear();
  expandedDetails.clear();
  await nextTick();
  if (spanId && detailOverlay.value) {
    detailCloseButton.value?.focus();
  } else if (!spanId && previousSpanId && lastFocusedBeforeDetail?.isConnected) {
    lastFocusedBeforeDetail.focus();
    lastFocusedBeforeDetail = null;
  }
});

watch(detailOverlay, async (isOverlay) => {
  if (!isOverlay || !selectedSpanId.value) return;
  await nextTick();
  detailCloseButton.value?.focus();
});

watch(filterOverlay, async (isOverlay) => {
  if (!isOverlay || !filtersOpen.value) return;
  await nextTick();
  filterPanelElement.value?.focus();
});

function timelineRecords(event) {
  const records = [];
  for (const record of event.records) {
    if (["stage_start", "stage_end", "pipeline_start", "wake_evaluated", "sel_persona"].includes(record.action)) continue;
    if (record.action === "response_ready" && event.records.some((item) => item.action === "response_sent")) continue;
    if (record.action === "handler_end" || record.action === "agent_end") {
      const startAction = record.action === "handler_end" ? "handler_start" : "agent_start";
      const start = [...records].reverse().find((item) =>
        item.action === startAction && !item.completed &&
        (item.operation_span_id && record.operation_span_id
          ? item.operation_span_id === record.operation_span_id
          : item.fields.handler_full_name === record.fields.handler_full_name),
      );
      if (start) {
        start.fields = { ...start.fields, ...record.fields };
        start.completed = true;
        continue;
      }
    }
    records.push({ ...record, fields: { ...record.fields } });
  }
  return records;
}

function matchesFilter(event, filter) {
  if (filter === "errors") return event.status === "error";
  if (filter === "models") {
    return event.has_models ?? event.records.some((record) => record.kind === "agent" ||
      ["astr_agent_prepare", "astr_agent_complete"].includes(record.action));
  }
  if (filter === "plugins") {
    return event.has_plugins ?? event.records.some((record) => record.kind === "plugin_handler");
  }
  return true;
}

function recordSearchText(record) {
  return [
    record.action,
    record.kind,
    record.fields?.plugin,
    record.fields?.plugin_display_name,
    record.fields?.handler,
    record.fields?.handler_type,
    record.fields?.stage,
    record.fields?.message,
  ]
    .filter(Boolean)
    .join(" ");
}

function normalizeTracePayload(payload) {
  const summary = payload.trace;
  const attrs = summary.attributes || {};
  const finished = summary.state !== "running";
  const time = Number(payload.time_unix_nano || summary.updated_time_unix_nano || summary.start_time_unix_nano) / 1e9;
  const meta = {
    span_id: summary.trace_id, name: summary.name, model_version: 3,
    umo: attrs["astrbot.umo"] || "", sender_name: attrs["astrbot.sender_name"] || "",
    message_type: attrs["astrbot.message_type"] || attrs["astrbot.umo"]?.split(":")[1] || "",
    message_outline: attrs["astrbot.message_outline"] || "",
    config_name: attrs["astrbot.config_name"] || "",
    plugin_names: attrs["astrbot.plugins"] || "",
    platform_id: attrs["astrbot.platform_id"] || "",
    platform_name: attrs["astrbot.platform_name"] || "",
    time: Number(summary.start_time_unix_nano) / 1e9,
    last_time: Number(summary.end_time_unix_nano) / 1e9 || time,
    completed: finished, status: summary.has_errors ? "error" : finished ? "success" : "running",
    has_models: summary.has_models, has_plugins: summary.has_plugins,
    has_commands: summary.has_commands ?? (payload.spans
      ? payload.spans.some((span) => span.attributes?.["astrbot.handler_category"] === "command")
      : undefined),
    span_count: summary.span_count, truncated: summary.truncated,
    model_updated_ns: String(summary.updated_time_unix_nano || summary.start_time_unix_nano),
  };
  const records = [];
  const spans = payload.spans || (payload.span ? [payload.span] : []);
  const items = [
    ...spans.map((span) => ({ span })),
    ...spans.flatMap((span) => (span.events || []).map((event) => ({ event }))),
    ...(payload.event ? [{ event: payload.event }] : []),
  ];
  for (const item of items) {
    const model = item.span || item.event;
    const inspectedModel = item.span ? { ...model, events: undefined } : model;
    const fields = {};
    for (const [key, value] of Object.entries(model.attributes || {})) {
      if (!key.startsWith("astrbot.")) continue;
      const name = key.slice(8);
      fields[name] = value;
      if (["chat_provider", "stats", "tools", "tool_name"].includes(name) && typeof value === "string") {
        try { fields[name] = JSON.parse(value); } catch { /* Plain text is valid. */ }
      }
    }
    if (item.event) {
      records.push({
        span_id: summary.trace_id, record_id: model.event_id,
        owner_span_id: model.span_id,
        action: model.name, time: Number(model.time_unix_nano) / 1e9,
        fields, kind: fields.kind, model: inspectedModel,
      });
      continue;
    }
    const root = model.span_id === summary.root_span_id;
    // Read legacy action metadata only when an old span has no call type.
    const kind = root ? "message" : fields.kind || {
      handler_start: "plugin_handler", agent_start: "agent", agent_tool_call: "tool",
    }[fields.action];
    const transitions = {
      message: ["event_received", "pipeline_end"],
      plugin_handler: ["handler_start", "handler_end"],
      agent: ["agent_start", "agent_end"],
      tool: ["agent_tool_call", "agent_tool_result"],
    };
    const [action, endAction] = transitions[kind] || [];
    if (!action) continue;
    delete fields.action;
    delete fields.end_action;
    delete fields.duration_ms;
    const started = Number(model.start_time_unix_nano) / 1e9;
    records.push({
      span_id: summary.trace_id, record_id: model.span_id + ":start",
      operation_span_id: model.span_id, parent_span_id: model.parent_span_id,
      action, time: started,
      fields: { ...fields, kind, status: "running" },
      kind, model: inspectedModel,
    });
    if (model.end_time_unix_nano) {
      const ended = Number(model.end_time_unix_nano) / 1e9;
      records.push({
        span_id: summary.trace_id, record_id: model.span_id + ":end",
        operation_span_id: model.span_id, parent_span_id: model.parent_span_id,
        action: endAction,
        time: ended, kind,
        fields: { ...fields, duration_ms: Math.max(0, Number(BigInt(model.end_time_unix_nano) - BigInt(model.start_time_unix_nano)) / 1e6),
          status: model.status?.code === 2 ? "error" : "success",
          error: model.status?.message || fields.error },
        model: inspectedModel,
      });
    }
  }
  return { meta, records };
}

function processNewTraces(newTraces, display = true) {
  if (!Array.isArray(newTraces)) return;
  for (const packet of newTraces) {
    const normalized = packet?.trace ? normalizeTracePayload(packet) : null;
    const trace = normalized?.meta || packet;
    if (!trace?.span_id) continue;
    if (["stage_start", "stage_end", "pipeline_start", "wake_evaluated"].includes(trace.action)) continue;
    let event = eventIndex.get(trace.span_id);
    if (!event) {
      event = reactive({
        span_id: trace.span_id, name: trace.name || "AstrMessageEvent",
        umo: trace.umo || "", sender_name: trace.sender_name || "",
        message_outline: trace.message_outline || "",
        platform_id: "", platform_name: "",
        first_time: trace.time || Date.now() / 1000,
        last_time: trace.time || Date.now() / 1000,
        status: "running", completed: false, records: [],
      });
      eventIndex.set(trace.span_id, event);
    }
    // display=false keeps hidden live traces out of the current page.
    if (display && !events.value.includes(event)) events.value.unshift(event);
    if (normalized) {
      if (!event.model_updated_ns || trace.model_updated_ns.padStart(20, "0") >= event.model_updated_ns.padStart(20, "0")) {
        Object.assign(event, trace);
        event.first_time = trace.time;
      }
    } else {
      event.umo = event.umo || trace.umo || "";
      event.message_type = trace.fields?.message_type || event.message_type || event.umo.split(":")[1] || "";
      event.sender_name = event.sender_name || trace.sender_name || "";
      event.message_outline = event.message_outline || trace.message_outline || "";
      event.platform_id = trace.fields?.platform_id || event.platform_id;
      if (trace.fields?.platform_name) {
        event.platform_name = trace.fields.platform_name;
      }
      event.first_time = Math.min(event.first_time, trace.time || event.first_time);
      event.last_time = Math.max(event.last_time, trace.time || event.last_time);
    }
    // Only the inspected trace retains span bodies. Other live packets update
    // bounded list summaries; history is paged independently from SQLite.
    const records = normalized
      ? selectedSpanId.value === trace.span_id || packet.spans ? normalized.records : []
      : [trace];
    for (const record of records) {
      const recordKey = record.record_id || `${trace.span_id}:${record.sequence ?? record.time}:${record.action}`;
      const value = { ...record, key: recordKey, kind: record.kind || record.fields?.kind, fields: record.fields || {} };
      const existing = event.records.findIndex((item) => item.key === recordKey);
      if (existing === -1) event.records.push(value);
      else event.records[existing] = value;
      if (!normalized) {
        if (record.action === "pipeline_end") event.completed = true;
        if (record.status === "error" || record.fields?.status === "error") event.status = "error";
        else if (record.action === "pipeline_end") event.status = event.status === "error" ? "error" : "success";
      }
    }
    event.records.sort((a, b) => (a.time || 0) - (b.time || 0));
  }
  events.value.sort((a, b) => b.first_time - a.first_time);
  if (events.value.length > maxItems) {
    const removed = events.value.splice(maxItems);
    removed.forEach((event) => {
      eventIndex.delete(event.span_id);
      liveTraceIds.delete(event.span_id);
      retireTrace(event);
    });
  }
}

function pruneRetiredTraces() {
  const cutoff = Date.now() - retiredTraceTtlMs;
  for (const [traceId, retiredAt] of retiredTraceIds) {
    if (retiredAt > cutoff) break;
    retiredTraceIds.delete(traceId);
  }
}

function retireTrace(event) {
  // Keep evicted IDs so late SSE packets are not mistaken for new traces.
  rejectedTraceIds.delete(event.span_id);
  retiredTraceIds.delete(event.span_id);
  retiredTraceIds.set(event.span_id, Date.now());
  pruneRetiredTraces();
}

async function fetchTraceHistory(reset = true, reloadMetadata = false, animateNew = false, live = false) {
  const request = ++historyRequest;
  historyBusy.value = true;
  historyError.value = "";
  if (!metadataLoaded || reloadMetadata) {
    try {
      const response = await pluginApi.list();
      plugins.value = Object.fromEntries(
        (response.data?.data || []).filter((plugin) => plugin.name).map((plugin) => [plugin.name, plugin]),
      );
    } catch (error) {
      console.error("Failed to fetch trace plugin metadata:", error);
    }
    try {
      const response = await sessionApi.activeUmos();
      umoNames.value = Object.fromEntries(
        (response.data?.data?.umo_infos || []).map((info) => [
          info.umo, info.user_alias || info.auto_name || info.display_name || info.umo,
        ]),
      );
    } catch (error) {
      console.error("Failed to fetch session aliases:", error);
    }
    metadataLoaded = true;
  }
  try {
    const response = await traceApi.history({
      limit: pageSize.value, page: historyPage.value,
      query: searchText.value.trim().slice(0, 256),
      errors: selectedFilters.value.includes("errors"),
      models: selectedFilters.value.includes("models"),
      plugins: selectedFilters.value.includes("plugins"),
    });
    if (request !== historyRequest) return;
    if (response.data?.status !== "ok") throw new Error("Trace history request failed");
    const data = response.data.data;
    const traces = data.traces || [];
    const isDefaultFirstPage = (data.page || historyPage.value) === 1
      && !hasActiveServerFilters.value;
    const serverTraceIds = new Set(traces.map((trace) => trace.trace_id));
    for (const traceId of serverTraceIds) {
      liveTraceIds.delete(traceId);
      evictedLiveTraceIds.delete(traceId);
      rejectedTraceIds.delete(traceId);
      retiredTraceIds.delete(traceId);
    }
    // The server total reconciles prior evictions; pending writes are picked
    // up by the deferred history refreshes.
    evictedLiveTraceIds.clear();
    if (isDefaultFirstPage) {
      // The writer commits asynchronously: keep SSE traces the server does not
      // expose yet, but drop ones that no longer fit page one.
      const oldest = traces.at(-1);
      const cutoff = traces.length >= pageSize.value && oldest
        ? Number(oldest.start_time_unix_nano) / 1e9
        : -Infinity;
      for (const traceId of liveTraceIds) {
        const event = eventIndex.get(traceId);
        if (!event || event.first_time < cutoff) {
          if (event) evictedLiveTraceIds.add(traceId);
          liveTraceIds.delete(traceId);
        }
      }
    }
    const keep = new Set([
      ...serverTraceIds,
      ...(isDefaultFirstPage ? liveTraceIds : []),
    ]);
    const newTraceIds = traces
      .map((trace) => trace.trace_id)
      .filter((traceId) => traceId && !eventIndex.has(traceId));
    processNewTraces(traces.map((trace) => ({ trace })));
    events.value = [...keep]
      .map((traceId) => eventIndex.get(traceId))
      .filter(Boolean)
      .sort((a, b) => b.first_time - a.first_time);
    if (isDefaultFirstPage) {
      for (const event of events.value.splice(pageSize.value)) {
        if (liveTraceIds.delete(event.span_id)) evictedLiveTraceIds.add(event.span_id);
        eventIndex.delete(event.span_id);
        retireTrace(event);
      }
    }
    for (const traceId of liveTraceIds) {
      if (!eventIndex.has(traceId)) liveTraceIds.delete(traceId);
    }
    // Unconfirmed live traces stay indexed while another page hides them so a
    // return to the unfiltered first page can restore them.
    const indexedIds = new Set([...keep, ...liveTraceIds]);
    if (selectedSpanId.value) indexedIds.add(selectedSpanId.value);
    for (const [id, event] of eventIndex) {
      if (indexedIds.has(id)) continue;
      eventIndex.delete(id);
      rejectedTraceIds.delete(id);
      retireTrace(event);
    }
    if (animateNew && isDefaultFirstPage) {
      const animatedTraceIds = [];
      for (const traceId of newTraceIds) {
        if (!eventIndex.has(traceId)) continue;
        animatedTraceIds.push(traceId);
        enteringTraceIds.add(traceId);
        const timer = setTimeout(() => {
          enteringTraceIds.delete(traceId);
          traceEnterTimers.delete(traceId);
        }, 300);
        traceEnterTimers.set(traceId, timer);
      }
      animateTraceListInsertion(animatedTraceIds);
    }
    totalRecords.value = (data.total || 0) + (isDefaultFirstPage ? liveTraceIds.size : 0);
    evictedLiveTraceIds.clear();
    historyPage.value = data.page || historyPage.value;
    storageWarning.value = Boolean(data.storage?.error || data.storage?.dropped);
    if (reset && selectedSpanId.value) loadTraceDetail(selectedSpanId.value);
  } catch (error) {
    if (request === historyRequest) historyError.value = tm("history.loadFailed");
    console.error("Failed to fetch trace history:", error);
  } finally {
    if (request === historyRequest) {
      historyBusy.value = false;
      loading.value = false;
      if (historyError.value) {
        // Keep retrying a failed history load with capped backoff.
        historyRetryDelay = Math.min(Math.max(historyRetryDelay * 2, 1000), maxRetryDelay);
        liveRefreshFollowUps = 0;
        if (liveRefreshTimer) {
          clearTimeout(liveRefreshTimer);
          liveRefreshTimer = null;
          liveRefreshTimerDelay = 0;
        }
        pendingLiveRefresh = false;
        scheduleLiveRefresh(historyRetryDelay);
      } else {
        historyRetryDelay = 0;
        if (pendingLiveRefresh) {
          pendingLiveRefresh = false;
          scheduleLiveRefresh(0);
        } else if (live && Date.now() < liveRefreshDeadline) {
          // Keep reconciling at a capped rate while writes may still be queued.
          scheduleLiveRefresh(Math.min(800 * 2 ** liveRefreshFollowUps, 30000));
          liveRefreshFollowUps += 1;
        }
      }
    }
  }
}

async function loadTraceDetail(traceId, resetRetries = false) {
  if (resetRetries) {
    detailRetryAttempts = 0;
    detailError.value = "";
    if (detailRetryTimer) {
      clearTimeout(detailRetryTimer);
      detailRetryTimer = null;
    }
  } else if (detailRetryTimer || detailBusy.value) {
    return;
  }
  const request = ++detailRequest;
  detailBusy.value = true;
  detailError.value = "";
  try {
    const response = await traceApi.detail(traceId);
    if (request !== detailRequest || selectedSpanId.value !== traceId) return;
    if (response.data?.status !== "ok") throw new Error("Trace detail request failed");
    processNewTraces([response.data.data], false);
    detailRetryAttempts = 0;
  } catch (error) {
    if (request === detailRequest && selectedSpanId.value === traceId) {
      // The trace may still be in the asynchronous write queue; retry briefly.
      if (detailRetryAttempts < 4) {
        detailRetryAttempts += 1;
        detailRetryTimer = setTimeout(() => {
          detailRetryTimer = null;
          if (selectedSpanId.value === traceId) loadTraceDetail(traceId);
        }, 500 * 2 ** (detailRetryAttempts - 1));
      } else {
        detailError.value = tm("history.detailFailed");
      }
    }
    console.error("Failed to fetch trace details:", error);
  } finally {
    if (request === detailRequest) detailBusy.value = false;
  }
}

watch([searchText, selectedFilters], () => {
  historyPage.value = 1;
  // Drop any in-flight response for the previous query immediately.
  historyRequest += 1;
  if (queryTimer) clearTimeout(queryTimer);
  queryTimer = setTimeout(() => fetchTraceHistory(), 250);
}, { deep: true });

function scheduleLiveRefresh(delay = 400) {
  const wait = Math.max(delay, historyRetryDelay);
  if (liveRefreshTimer) {
    if (wait >= liveRefreshTimerDelay) return;
    clearTimeout(liveRefreshTimer);
  }
  liveRefreshTimerDelay = wait;
  liveRefreshTimer = setTimeout(() => {
    liveRefreshTimer = null;
    liveRefreshTimerDelay = 0;
    if (historyBusy.value) {
      pendingLiveRefresh = true;
      return;
    }
    fetchTraceHistory(true, false, false, true);
  }, wait);
}

function connectSSE() {
  if (eventSource.value) eventSource.value.close();
  const token = localStorage.getItem("token");
  const source = new EventSourcePolyfill(logApi.liveUrl(), {
    headers: { Authorization: token ? `Bearer ${token}` : "" },
    heartbeatTimeout: 300000,
    lastEventId: lastEventId.value || undefined,
    withCredentials: true,
  });
  eventSource.value = source;
  source.onopen = () => {
    const shouldReconcile = hasOpenedStream
      || retryAttempts.value > 0
      || Boolean(historyError.value);
    connected.value = true;
    connectionFailed.value = false;
    retryAttempts.value = 0;
    hasOpenedStream = true;
    if (shouldReconcile) {
      liveRefreshFollowUps = 0;
      liveRefreshDeadline = Date.now() + liveRefreshWindowMs;
      fetchTraceHistory(true, false, false, true);
    }
  };
  source.onmessage = (event) => {
    if (event.lastEventId) lastEventId.value = event.lastEventId;
    try {
      const payload = JSON.parse(event.data);
      if (payload?.type === "trace") {
        const traceId = payload.trace?.trace_id || payload.span?.trace_id || payload.span_id;
        pruneRetiredTraces();
        const wasKnown = eventIndex.has(traceId);
        const wasRetired = !wasKnown && retiredTraceIds.has(traceId);
        // Page one absorbs new traces locally; later pages refetch because their boundaries shift.
        const canInsertLive = historyPage.value === 1
          && !hasActiveServerFilters.value;
        if (wasRetired) {
          if (payload.trace?.state && payload.trace.state !== "running") {
            retiredTraceIds.delete(traceId);
            // A finished/error trace can now enter filtered results or total counts.
            liveRefreshFollowUps = 0;
            liveRefreshDeadline = Date.now() + liveRefreshWindowMs;
            scheduleLiveRefresh();
          }
        } else if (wasKnown || canInsertLive) {
          const knownEvent = eventIndex.get(traceId);
          // Hidden live traces stay out of events until page one can show them.
          processNewTraces([payload], canInsertLive || Boolean(knownEvent && events.value.includes(knownEvent)));
          if (!wasKnown && eventIndex.has(traceId)) {
            if (payload.storage_accepted !== false) {
              liveTraceIds.add(traceId);
              totalRecords.value += 1;
            }
            enteringTraceIds.add(traceId);
            const timer = setTimeout(() => {
              enteringTraceIds.delete(traceId);
              traceEnterTimers.delete(traceId);
            }, 300);
            traceEnterTimers.set(traceId, timer);
            animateTraceListInsertion([traceId]);
            const overflow = events.value.splice(pageSize.value);
            for (const event of overflow) {
              if (liveTraceIds.delete(event.span_id)) evictedLiveTraceIds.add(event.span_id);
              eventIndex.delete(event.span_id);
              retireTrace(event);
            }
            if (overflow.some((event) => event.span_id === selectedSpanId.value)) {
              selectedSpanId.value = null;
            }
          }
        } else {
          // Track unconfirmed traces even while another page or filter hides them,
          // but only the newest page's worth can return on the first page.
          processNewTraces([payload], false);
          if (eventIndex.has(traceId) && payload.storage_accepted !== false) liveTraceIds.add(traceId);
          if (liveTraceIds.size > pageSize.value) {
            const excess = [...liveTraceIds]
              .map((id) => [id, eventIndex.get(id)])
              .sort((a, b) => (a[1]?.first_time ?? 0) - (b[1]?.first_time ?? 0))
              .slice(0, liveTraceIds.size - pageSize.value);
            for (const [id, event] of excess) {
              liveTraceIds.delete(id);
              eventIndex.delete(id);
              if (event) retireTrace(event);
            }
          }
        }
        const liveEvent = eventIndex.get(traceId);
        const isDisplayedLive = Boolean(liveEvent && events.value.includes(liveEvent));
        if (payload.storage_accepted === false) {
          const wasLive = liveTraceIds.delete(traceId);
          if (wasLive) {
            if (isDisplayedLive) totalRecords.value = Math.max(0, totalRecords.value - 1);
          } else if (evictedLiveTraceIds.delete(traceId) && canInsertLive) {
            totalRecords.value = Math.max(0, totalRecords.value - 1);
          }
          if (!wasRetired && (wasLive || rejectedTraceIds.has(traceId) || !wasKnown)) {
            rejectedTraceIds.add(traceId);
          }
          storageWarning.value = true;
        } else if (rejectedTraceIds.delete(traceId)) {
          if (wasKnown && liveEvent && !liveTraceIds.has(traceId)) {
            liveTraceIds.add(traceId);
            if (isDisplayedLive) totalRecords.value += 1;
          }
        }
        if (!wasKnown && !wasRetired && !canInsertLive) {
          liveRefreshFollowUps = 0;
          liveRefreshDeadline = Date.now() + liveRefreshWindowMs;
          scheduleLiveRefresh();
        }
        if (!canInsertLive && payload.trace?.state && payload.trace.state !== "running" && liveTraceIds.has(traceId)) {
          liveRefreshFollowUps = 0;
          liveRefreshDeadline = Date.now() + liveRefreshWindowMs;
          scheduleLiveRefresh();
        }
      }
    } catch (error) {
      console.error("Failed to parse trace payload:", error);
    }
  };
  source.onerror = () => {
    connected.value = false;
    source.close();
    if (retryAttempts.value >= maxRetryAttempts) {
      connectionFailed.value = true;
      return;
    }
    const delay = Math.min(baseRetryDelay * 2 ** retryAttempts.value, maxRetryDelay);
    if (retryTimer.value) clearTimeout(retryTimer.value);
    retryTimer.value = setTimeout(() => {
      retryAttempts.value += 1;
      connectSSE();
    }, delay);
  };
}

function selectEvent(spanId) {
  const previousSpanId = selectedSpanId.value;
  if (detailRetryTimer) {
    clearTimeout(detailRetryTimer);
    detailRetryTimer = null;
  }
  if (spanId) {
    detailRetryAttempts = 0;
    detailError.value = "";
  }
  if (spanId && !previousSpanId && detailOverlay.value) {
    const activeElement = document.activeElement;
    const selectedRow = document.querySelector(`[data-trace-id="${spanId}"]`);
    lastFocusedBeforeDetail = activeElement instanceof HTMLElement && activeElement !== document.body
      ? activeElement
      : selectedRow instanceof HTMLElement ? selectedRow : null;
  }
  const previous = eventIndex.get(previousSpanId);
  if (previous?.model_version === 3 && previousSpanId !== spanId) previous.records = [];
  selectedSpanId.value = spanId;
  if (spanId && eventIndex.get(spanId)?.model_version === 3) loadTraceDetail(spanId, true);
  nextTick(() => {
    const row = document.querySelector(`[data-trace-id="${spanId || previousSpanId}"]`);
    row?.scrollIntoView({ block: "nearest" });
    if (!spanId) row?.focus();
  });
}

function clearSearch() {
  searchText.value = "";
}

function getFocusableElements(container) {
  if (!container) return [];
  return [...container.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
  )].filter((element) => element.getClientRects().length > 0);
}

function trapFocus(event, container, isOverlay) {
  if (!isOverlay || event.key !== "Tab" || !container) return;
  const focusable = getFocusableElements(container);
  if (!focusable.length) {
    event.preventDefault();
    container.focus();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && (document.activeElement === first || document.activeElement === container)) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && (document.activeElement === container || document.activeElement === last)) {
    event.preventDefault();
    first.focus();
  }
}

async function toggleFilters() {
  if (filtersOpen.value) {
    await closeFilters();
    return;
  }
  lastFocusedBeforeFilters = document.activeElement instanceof HTMLElement
    ? document.activeElement
    : filterToggleButton.value;
  filtersOpen.value = true;
  await nextTick();
  filterPanelElement.value?.focus();
}

async function closeFilters() {
  if (!filtersOpen.value) return;
  filtersOpen.value = false;
  await nextTick();
  const target = lastFocusedBeforeFilters?.isConnected
    ? lastFocusedBeforeFilters
    : filterToggleButton.value;
  target?.focus();
  lastFocusedBeforeFilters = null;
}

function changeHistoryPage(page) {
  if (page === historyPage.value) return;
  historyPage.value = page;
  selectEvent(null);
  fetchTraceHistory();
}

function changeHistoryPageSize(size) {
  const nextSize = Number(size);
  if (![25, 50, 100].includes(nextSize) || nextSize === pageSize.value) return;
  pageSize.value = nextSize;
  historyPage.value = 1;
  selectEvent(null);
  fetchTraceHistory();
}

function retryConnection() {
  retryAttempts.value = 0;
  connectionFailed.value = false;
  connectSSE();
}

function formatTime(timestamp) {
  if (!timestamp) return "-";
  const date = new Date(timestamp * 1000);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${month}-${day} ${date.toLocaleTimeString([], { hour12: false })}.${String(date.getMilliseconds()).padStart(3, "0")}`;
}

function formatDuration(duration) {
  if (!Number.isFinite(duration)) return "-";
  if (duration < 1000) return `${Math.round(duration)} ms`;
  return `${(duration / 1000).toFixed(2)} s`;
}

function shortSpan(spanId) {
  return spanId ? spanId.slice(0, 8) : "-";
}

function statusLabel(event) {
  if (event.status === "error") return tm("status.error");
  if (event.status === "success") return tm("status.complete");
  return tm("status.live");
}

function statusClass(event) {
  if (event.status === "error") return "is-error";
  return event.status === "success" ? "is-success" : "is-live";
}

function recordLabel(record, grouped = false) {
  const key = actionLabels[record.action];
  let label = key ? tm(`actions.${key}`) : record.action;
  if (grouped) {
    label = ["handlerStart", "agentStart", "agentToolCall", "agentToolResult", "responseReady", "responseSent"].includes(key)
      ? tm(`groups.${key}`) : tm("groups.repeated", { label });
  }
  if (record.action === "event_received" && record.fields?.platform_id) {
    return `${label} (${record.fields.platform_id})`;
  }
  if (record.action === "handler_start" || record.action === "handler_end") {
    const fields = record.fields || {};
    const category = fields.handler_category || (
      fields.handler_type === "OnCallingFuncToolEvent" ? "llm_tool" :
      fields.handler_type && fields.handler_type !== "AdapterMessageEvent" ? "hook" : null
    );
    return category ? `${label} (${tm(`handlerCategories.${category}`)})` : label;
  }
  return label;
}

async function loadHandlerDescription(record) {
  const plugin = record.fields.plugin;
  if (!plugin || ["loading", "ready"].includes(handlerDetails[plugin]?.status)) return;
  const state = reactive({ status: "loading", descriptions: {} });
  handlerDetails[plugin] = state;
  try {
    const response = await pluginApi.get(plugin);
    if (response.data?.status !== "ok" || !response.data.data) {
      throw new Error("Plugin detail is unavailable");
    }
    const components = response.data.data.components || [];
    const pending = Array.isArray(components) ? [...components] : Object.values(components).flat();
    // Command groups can contain nested handlers, just as in the plugin detail page.
    for (let index = 0; index < pending.length; index++) {
      const component = pending[index];
      if (!component || typeof component !== "object") continue;
      const description = String(component.description || component.desc || "").trim();
      if (component.handler_full_name) state.descriptions[component.handler_full_name] = description;
      if (component.handler_name) state.descriptions[component.handler_name] = description;
      if (Array.isArray(component.subcommands)) pending.push(...component.subcommands);
    }
    state.status = "ready";
  } catch (error) {
    state.status = "error";
    console.error("Failed to fetch trace handler descriptions:", error);
  }
}

function recordSubtitle(record) {
  const fields = record.fields || {};
  if (record.action === "handler_start" || record.action === "handler_end") {
    return `${fields.plugin_display_name || fields.plugin || "Plugin"} · ${fields.handler || "handler"} · ${fields.handler_type || ""}`;
  }
  if (record.action === "stage_start" || record.action === "stage_end") return fields.stage || "";
  if (record.action === "response_sent" || record.action === "response_ready") {
    return "";
  }
  if (record.action === "agent_start") {
    const runner = fields.runtime || "astrbot";
    if (runner === "astrbot") return configTm("aiSettings.localSettingsTitle");
    return ["dify", "coze", "dashscope", "deerflow"].includes(runner)
      ? configTm(`aiSettings.runners.${runner}.title`) : runner;
  }
  if (record.action === "agent_tool_call") return fields.tool_name?.name || fields.tool_name || "tool";
  if (record.action === "event_received") return fields.message || "";
  if (record.fields?.error) return record.fields.error;
  return "";
}

function recordIcon(record) {
  return actionIcons[record.action] || Activity;
}

function recordClass(record) {
  if (record.fields?.status === "error") return "is-error";
  if (record.kind === "agent") return "is-agent";
  if (record.kind === "plugin_handler") return "is-plugin";
  if (record.action === "response_sent") return "is-response";
  return "is-system";
}

function formatFields(fields) {
  if (!fields || Object.keys(fields).length === 0) return "";
  const safeFields = { ...fields };
  try {
    return JSON.stringify(safeFields, null, 2);
  } catch {
    return String(fields);
  }
}

/**
 * Slides the current row group down before revealing newly inserted rows.
 *
 * Args:
 *   insertedIds: Trace IDs inserted by the current list update.
 *
 * Returns:
 *   Nothing.
 */
function animateTraceListInsertion(insertedIds) {
  for (const traceId of insertedIds) pendingTraceEntryIds.add(traceId);
  if (traceEntryFrame !== null) return;
  traceEntryFrame = requestAnimationFrame(async () => {
    traceEntryFrame = null;
    const currentIds = [...pendingTraceEntryIds];
    pendingTraceEntryIds.clear();
    const tbody = traceListElement.value?.querySelector(".trace-list-table tbody");
    if (
      !tbody
      || !currentIds.length
      || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
    ) return;
    const currentTransform = getComputedStyle(tbody).transform;
    const currentY = currentTransform === "none"
      ? 0
      : new DOMMatrixReadOnly(currentTransform).m42;
    await nextTick();
    const insertedHeight = currentIds.reduce((height, traceId) => {
      const row = traceListElement.value?.querySelector(`[data-trace-id="${traceId}"]`);
      return height + (row?.getBoundingClientRect().height || 0);
    }, 0);
    if (!insertedHeight) return;
    traceListAnimation?.cancel();
    tbody.style.transform = `translateY(${currentY - insertedHeight}px)`;
    void tbody.offsetHeight;
    const animation = tbody.animate(
      [
        { transform: `translateY(${currentY - insertedHeight}px)` },
        { transform: "translateY(0)" },
      ],
      {
        duration: 240,
        easing: "cubic-bezier(0.2, 0, 0, 1)",
        fill: "forwards",
      },
    );
    traceListAnimation = animation;
    animation.onfinish = () => {
      if (traceListAnimation !== animation) return;
      tbody.style.removeProperty("transform");
      animation.cancel();
      traceListAnimation = null;
    };
  });
}

onMounted(async () => {
  void ensurePlatformLogosLoaded();
  durationTimer.value = setInterval(() => { clockNow.value = Date.now() / 1000; }, 1000);
  if (traceWorkspaceElement.value) {
    traceWorkspaceWidth.value = traceWorkspaceElement.value.getBoundingClientRect().width;
    if (typeof ResizeObserver !== "undefined") {
      traceWorkspaceResizeObserver = new ResizeObserver(([entry]) => {
        traceWorkspaceWidth.value = entry.contentRect.width;
      });
      traceWorkspaceResizeObserver.observe(traceWorkspaceElement.value);
    }
  }
  if (traceExplorerBodyElement.value) {
    traceExplorerBodyWidth.value = traceExplorerBodyElement.value.getBoundingClientRect().width;
    if (typeof ResizeObserver !== "undefined") {
      traceExplorerResizeObserver = new ResizeObserver(([entry]) => {
        traceExplorerBodyWidth.value = entry.contentRect.width;
      });
      traceExplorerResizeObserver.observe(traceExplorerBodyElement.value);
    }
  }
  const initialHistory = fetchTraceHistory();
  connectSSE();
  await initialHistory;
});

onBeforeUnmount(() => {
  historyRequest++;
  detailRequest++;
  if (queryTimer) clearTimeout(queryTimer);
  if (liveRefreshTimer) clearTimeout(liveRefreshTimer);
  if (detailRetryTimer) clearTimeout(detailRetryTimer);
  if (durationTimer.value) clearInterval(durationTimer.value);
  eventSource.value?.close();
  if (retryTimer.value) clearTimeout(retryTimer.value);
  for (const timer of traceEnterTimers.values()) clearTimeout(timer);
  traceEnterTimers.clear();
  pendingTraceEntryIds.clear();
  if (traceEntryFrame !== null) cancelAnimationFrame(traceEntryFrame);
  traceListAnimation?.cancel();
  traceWorkspaceResizeObserver?.disconnect();
  traceExplorerResizeObserver?.disconnect();
  traceListElement.value?.querySelector("tbody")?.style.removeProperty("transform");
});
</script>

<template>
  <v-defaults-provider :defaults="{ VSelect: { menuProps: { contentClass: 'trace-menu' } } }">
  <div class="trace-explorer">
    <div class="trace-explorer-toolbar">
      <v-btn
        ref="filterToggleButton"
        class="filter-toggle-btn"
        size="small"
        variant="tonal"
        :aria-expanded="filtersOpen"
        :aria-label="hasActiveFilters ? `${tm('filters.button')} (${activeFilterCount})` : tm('filters.button')"
        aria-controls="trace-filter-panel"
        @click="toggleFilters"
      >
        <v-icon icon="mdi-filter-variant" size="17" />
        <span class="toolbar-button-label">{{ tm("filters.button") }}</span>
        <span v-if="hasActiveFilters" class="filter-status-count" aria-hidden="true">{{ activeFilterCount }}</span>
      </v-btn>
      <div class="trace-search">
        <Search :size="16" aria-hidden="true" />
        <input v-model="searchText" :placeholder="tm('search', { count: totalRecords })" :aria-label="tm('search', { count: totalRecords })" />
        <button v-if="searchText" type="button" class="icon-button" :aria-label="tm('clearSearch')" @click="clearSearch">
          <X :size="15" aria-hidden="true" />
        </button>
      </div>
      <v-btn
        class="trace-recording-btn"
        size="small"
        variant="tonal"
        :loading="recordingBusy"
        :disabled="recordingBusy"
        :aria-pressed="recordingEnabled"
        :aria-label="tm(recordingEnabled ? 'controls.pause' : 'controls.resume')"
        :title="tm(recordingEnabled ? 'controls.pause' : 'controls.resume')"
        @click="emit('toggle-recording')"
      >
        <component :is="recordingIcon" :size="16" :class="{ 'trace-connecting-icon': recordingEnabled && !connected && !connectionFailed }" aria-hidden="true" />
        <span class="toolbar-button-label">{{ recordingLabel }}</span>
      </v-btn>
      <v-btn
        class="refresh-button"
        size="small"
        variant="tonal"
        :loading="historyBusy"
        :disabled="historyBusy"
        :aria-label="tm('refresh')"
        :title="tm('refresh')"
        @click="fetchTraceHistory(true, true, true)"
      >
        <RefreshCw :size="16" aria-hidden="true" />
        <span class="toolbar-button-label">{{ tm("refresh") }}</span>
      </v-btn>
    </div>

    <v-alert v-if="historyError" class="trace-banner-alert" type="error" variant="tonal" density="compact">
      <div class="trace-banner-alert-content">
        <span>{{ historyError }}</span>
        <v-btn size="small" variant="text" :loading="historyBusy" :disabled="historyBusy" @click="fetchTraceHistory(true, true, true)">
          {{ tm("refresh") }}
        </v-btn>
      </div>
    </v-alert>
    <v-alert v-if="storageWarning" class="trace-banner-alert" type="warning" variant="tonal" density="compact">{{ tm("history.storageWarning") }}</v-alert>
    <v-alert v-if="connectionFailed" class="trace-banner-alert" type="warning" variant="tonal" density="compact">
      <div class="trace-banner-alert-content">
        <span>{{ tm("history.connectionLost") }}</span>
        <v-btn size="small" variant="text" @click="retryConnection">{{ tm("refresh") }}</v-btn>
      </div>
    </v-alert>
    <div ref="traceWorkspaceElement" class="trace-workspace">
      <button v-if="filtersOpen" type="button" class="trace-filter-backdrop" :aria-label="tm('filters.close')" @click="closeFilters" />
      <aside
        v-if="filtersOpen"
        id="trace-filter-panel"
        ref="filterPanelElement"
        class="trace-filter-panel"
        :role="filterOverlay ? 'dialog' : 'complementary'"
        :aria-modal="filterOverlay ? 'true' : undefined"
        :aria-label="tm('filters.title')"
        tabindex="-1"
        @keydown.esc.stop="closeFilters"
        @keydown.tab="trapFocus($event, filterPanelElement, filterOverlay)"
      >
        <div class="trace-filter-heading">
          <span>{{ tm("filters.title") }}</span>
          <v-btn v-if="hasActiveFilters" size="small" variant="text" @click="selectedFilters = []">{{ tm("filters.reset") }}</v-btn>
          <button type="button" class="icon-button" :aria-label="tm('filters.close')" @click="closeFilters"><X :size="16" aria-hidden="true" /></button>
        </div>
        <div class="trace-filter-options">
          <label v-for="filter in filters" :key="filter.key" class="trace-filter-option">
            <v-checkbox-btn v-model="selectedFilters" :value="filter.key" :aria-label="filter.label" color="primary" density="compact" hide-details />
            <span>{{ filter.label }}</span>
          </label>
        </div>
        <p class="trace-filter-hint">{{ tm("filters.hint") }}</p>
      </aside>
    <div
      ref="traceExplorerBodyElement"
      class="trace-explorer-body"
      :class="{ 'has-detail': selectedEvent, 'detail-inline': selectedEvent && !detailOverlay }"
    >
      <section ref="traceListElement" class="trace-list" :aria-label="tm('traceList')">
        <div v-if="loading" class="trace-empty-state">{{ tm("loading") }}</div>
        <div v-else-if="compactLayout" class="trace-mobile-list">
          <div v-if="!traceRows.length" class="trace-empty-state">{{ tm("empty") }}</div>
          <TransitionGroup
            v-else
            name="trace-mobile-card"
            tag="div"
            class="trace-mobile-cards"
          >
            <button
              v-for="item in traceRows"
              :key="item.event.span_id"
              type="button"
              class="trace-mobile-card"
              :class="{ selected: item.event.span_id === selectedSpanId }"
              :data-trace-id="item.event.span_id"
              :aria-pressed="item.event.span_id === selectedSpanId"
              @click="selectEvent(item.event.span_id)"
            >
              <span class="trace-mobile-card-top">
                <span class="trace-status-badge" :class="statusClass(item.event)">{{ statusLabel(item.event) }}</span>
                <span class="trace-mobile-platform" :title="item.event.platform_id || item.event.platform_name">
                  <img v-if="getPlatformIcon(item.event.platform_name) && !failedPlatformLogos.has(getPlatformIcon(item.event.platform_name))" :src="getPlatformIcon(item.event.platform_name)" :alt="item.event.platform_name" @error="failedPlatformLogos.add(getPlatformIcon(item.event.platform_name))" />
                  <Activity v-else :size="14" aria-hidden="true" />
                </span>
                <time class="trace-mobile-time trace-numeric">
                  <Clock3 :size="13" aria-hidden="true" />
                  <span>{{ formatTime(item.event.first_time) }}</span>
                </time>
              </span>
              <span class="trace-mobile-message">{{ item.event.message_outline || tm("untitled") }}</span>
              <span class="trace-mobile-categories">
                <v-chip v-if="matchesFilter(item.event, 'models')" size="x-small" variant="tonal" color="primary">{{ tm("classification.agent") }}</v-chip>
                <v-chip v-if="item.event.has_commands ?? item.event.records.some((record) => record.kind === 'plugin_handler' && record.fields.handler_category === 'command')" size="x-small" variant="tonal" color="success">{{ tm("classification.command") }}</v-chip>
                <v-chip v-if="item.event.message_type === 'GroupMessage'" size="x-small" variant="tonal">{{ tm("classification.group") }}</v-chip>
                <v-chip v-else-if="item.event.message_type === 'FriendMessage'" size="x-small" variant="tonal">{{ tm("classification.private") }}</v-chip>
              </span>
              <span class="trace-mobile-context">
                <span class="trace-mobile-field trace-mobile-field--umo" :title="`UMO: ${item.event.umo || '-'}`">
                  <Hash :size="13" aria-hidden="true" />
                  <span class="trace-mobile-sr">UMO</span>
                  <span class="trace-mobile-umo">{{ umoNames[item.event.umo] || item.event.umo || "-" }}</span>
                </span>
                <span class="trace-mobile-field trace-mobile-field--sender" :title="`${tm('columns.sender')}: ${item.event.sender_name || '-'}`">
                  <UserRound :size="13" aria-hidden="true" />
                  <span class="trace-mobile-sr">{{ tm("columns.sender") }}</span>
                  <span class="trace-mobile-sender">{{ item.event.sender_name || "-" }}</span>
                </span>
              </span>
              <span class="trace-mobile-card-footer trace-numeric">
                <span class="trace-mobile-field" :title="tm('columns.duration')">
                  <Hourglass :size="13" aria-hidden="true" />
                  <span>{{ item.duration }}</span>
                </span>
                <span class="trace-mobile-field" :title="tm('columns.spansHint')">
                  <Workflow :size="13" aria-hidden="true" />
                  <span>{{ tm("columns.spans") }} {{ item.spans }}</span>
                </span>
              </span>
            </button>
          </TransitionGroup>
        </div>
        <v-data-table-server
          v-else
          class="trace-list-table"
          :headers="traceHeaders"
          :items="traceRows"
          item-value="event.span_id"
          :page="historyPage"
          :items-per-page="pageSize"
          :items-length="totalRecords"
          :items-per-page-options="[25, 50, 100]"
          :items-per-page-text="tm('pagination.perPage')"
          :page-text="pageRangeText"
          :no-data-text="tm('empty')"
          @update:options="({ page, itemsPerPage }) => {
            if (page === historyPage && itemsPerPage === pageSize) return;
            historyPage = itemsPerPage !== pageSize ? 1 : page;
            pageSize = itemsPerPage;
            selectEvent(null);
            fetchTraceHistory();
          }"
          :mobile="false"
          hover
          :row-props="({ item }) => ({
            class: {
              'trace-list-row': true,
              selected: item.event.span_id === selectedSpanId,
              'trace-list-row--entering': enteringTraceIds.has(item.event.span_id),
            },
            'data-trace-id': item.event.span_id,
            'aria-selected': item.event.span_id === selectedSpanId,
            tabindex: 0,
            onAnimationend: (event) => {
              if (event.target !== event.currentTarget) return;
              const timer = traceEnterTimers.get(item.event.span_id);
              if (timer) clearTimeout(timer);
              traceEnterTimers.delete(item.event.span_id);
              enteringTraceIds.delete(item.event.span_id);
            },
            onKeydown: (event) => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                selectEvent(item.event.span_id);
              }
            },
          })"
          @click:row="(_, { item }) => selectEvent(item.event.span_id)"
          fixed-header
          height="100%"
          disable-sort
        >
          <template #header.spans><span :title="tm('columns.spansHint')">{{ tm("columns.spans") }}</span></template>
          <template #item.status="{ item: { event } }">
            <span class="trace-status-badge" :class="statusClass(event)">{{ statusLabel(event) }}</span>
          </template>
          <template #item.platform="{ item: { event } }">
            <span class="trace-item-platform" :title="event.platform_id || event.platform_name">
              <img v-if="getPlatformIcon(event.platform_name) && !failedPlatformLogos.has(getPlatformIcon(event.platform_name))" :src="getPlatformIcon(event.platform_name)" :alt="event.platform_name" @error="failedPlatformLogos.add(getPlatformIcon(event.platform_name))" />
              <Activity v-else :size="16" aria-hidden="true" />
            </span>
          </template>
          <template #item.timestamp="{ item: { event } }">
            <span class="text-no-wrap trace-numeric">{{ formatTime(event.first_time) }}</span>
          </template>
          <template #item.duration="{ item }">
            <span class="text-no-wrap trace-numeric">{{ item.duration }}</span>
          </template>
          <template #item.message="{ item: { event } }">
            <span class="trace-cell-text" :title="event.message_outline || tm('untitled')">{{ event.message_outline || tm("untitled") }}</span>
          </template>
          <template #item.category="{ item: { event } }">
            <div class="trace-category-chips">
              <v-chip v-if="matchesFilter(event, 'models')" size="small" variant="tonal" color="primary">{{ tm("classification.agent") }}</v-chip>
              <v-chip v-if="event.has_commands ?? event.records.some((record) => record.kind === 'plugin_handler' && record.fields.handler_category === 'command')" size="small" variant="tonal" color="success">{{ tm("classification.command") }}</v-chip>
              <v-chip v-if="event.message_type === 'GroupMessage'" size="small" variant="tonal">{{ tm("classification.group") }}</v-chip>
              <v-chip v-else-if="event.message_type === 'FriendMessage'" size="small" variant="tonal">{{ tm("classification.private") }}</v-chip>
            </div>
          </template>
          <template #item.umo="{ item: { event } }">
            <v-tooltip :text="event.umo" location="top" content-class="trace-tooltip">
              <template #activator="{ props }">
                <span v-bind="props" class="trace-cell-text" :class="{ 'trace-hover-name': umoNames[event.umo] && umoNames[event.umo] !== event.umo }">{{ umoNames[event.umo] || event.umo || "-" }}</span>
              </template>
            </v-tooltip>
          </template>
          <template #item.sender="{ item: { event } }">
            <span class="trace-cell-text" :title="event.sender_name">{{ event.sender_name || "-" }}</span>
          </template>
          <template #item.spans="{ item }">
            <span class="trace-numeric" :title="tm('columns.spansHint')">{{ item.spans }}</span>
          </template>
        </v-data-table-server>
        <div v-if="compactLayout && !loading && totalRecords > 0" class="trace-mobile-pagination">
          <span class="trace-mobile-range">
            {{ pageRangeText }}
          </span>
          <v-select
            class="trace-page-size"
            :model-value="pageSize"
            :items="[25, 50, 100]"
            :aria-label="tm('pagination.perPage')"
            density="compact"
            hide-details
            rounded="lg"
            variant="outlined"
            @update:model-value="changeHistoryPageSize"
          />
          <v-pagination
            class="trace-page-selector"
            :model-value="historyPage"
            :length="totalPages"
            :total-visible="3"
            density="compact"
            rounded="circle"
            @update:model-value="changeHistoryPage"
          />
        </div>
      </section>

      <button
        v-if="selectedEvent && detailOverlay"
        type="button"
        class="trace-detail-backdrop"
        :aria-label="tm('closeDetails')"
        @click="selectEvent(null)"
      />
      <section
        v-if="selectedEvent"
        ref="detailElement"
        class="trace-detail"
        :role="detailOverlay ? 'dialog' : undefined"
        :aria-modal="detailOverlay ? 'true' : undefined"
        :aria-label="selectedEvent.message_outline || tm('untitled')"
        tabindex="-1"
        @keydown.esc.stop="selectEvent(null)"
        @keydown.tab="trapFocus($event, detailElement, detailOverlay)"
      >
        <div class="trace-detail-header">
          <div class="trace-detail-summary">
            <div class="trace-detail-kicker"><span class="trace-status-badge" :class="statusClass(selectedEvent)">{{ statusLabel(selectedEvent) }}</span><span>{{ shortSpan(selectedEvent.span_id) }}</span></div>
            <TraceMessagePreview :key="selectedEvent.span_id" class="trace-message-title" tag="h2" :lines="2" :text="selectedEvent.message_outline || tm('untitled')" />
            <div class="trace-detail-meta">
            <p class="trace-detail-meta-row" aria-label="UMO">
              <Hash :size="14" aria-hidden="true" />
              <v-tooltip :text="selectedEvent.umo" location="top" content-class="trace-tooltip">
                <template #activator="{ props }">
                  <span v-bind="props" :class="{ 'trace-hover-name': umoNames[selectedEvent.umo] && umoNames[selectedEvent.umo] !== selectedEvent.umo }">{{ umoNames[selectedEvent.umo] || selectedEvent.umo || "-" }}</span>
                </template>
              </v-tooltip>
            </p>
            <p class="trace-detail-meta-row" :aria-label="tm('columns.sender')">
              <UserRound :size="14" aria-hidden="true" />
              <span>{{ selectedEvent.sender_name || "-" }}</span>
            </p>
            <p v-if="selectedEvent.config_name" class="trace-detail-meta-row">
              <FileCog :size="14" aria-hidden="true" />
              <span>{{ tm("configProfile") }} · {{ selectedEvent.config_name }}</span>
            </p>
            </div>
          </div>
          <div class="trace-detail-actions">
            <div class="trace-detail-time">{{ formatTime(selectedEvent.first_time) }}</div>
            <button ref="detailCloseButton" type="button" class="icon-button" :aria-label="tm('closeDetails')" @click="selectEvent(null)"><X :size="17" aria-hidden="true" /></button>
          </div>
        </div>

        <div class="trace-detail-body">
        <v-alert v-if="selectedEvent.truncated" class="mt-3" type="warning" variant="tonal" density="compact">{{ tm("history.truncated") }}</v-alert>
        <div v-if="detailBusy" class="trace-empty-state" aria-live="polite"><LoaderCircle :size="20" class="trace-connecting-icon" /><span>{{ tm("loading") }}</span></div>
        <v-alert v-if="detailError" class="mt-3" type="error" variant="tonal" density="compact">
          {{ detailError }}
          <v-btn size="small" variant="text" @click="loadTraceDetail(selectedSpanId)">{{ tm("refresh") }}</v-btn>
        </v-alert>
        <div v-if="!detailBusy && !detailError" class="trace-stat-grid" :class="{ 'has-tokens': matchesFilter(selectedEvent, 'models') }">
          <div class="trace-stat"><Clock3 :size="15" /><span>{{ tm("duration") }}</span><strong>{{ selectedStats.duration }}</strong></div>
          <div class="trace-stat"><PlugZap :size="15" /><span>{{ tm("handlers") }}</span><strong>{{ selectedStats.handlers }}</strong></div>
          <div class="trace-stat"><Send :size="15" /><span>{{ tm("responses") }}</span><strong>{{ selectedStats.responses }}</strong></div>
          <v-tooltip v-if="matchesFilter(selectedEvent, 'models')" location="top" content-class="trace-tooltip">
            <template #activator="{ props }">
              <div v-bind="props" class="trace-stat" tabindex="0"><Hash :size="15" /><span>{{ tm("tokens.title") }}</span><strong>{{ selectedTokenUsage ? selectedTokenUsage.total >= 1000000 ? (selectedTokenUsage.total / 1000000).toFixed(2) + " M" : (selectedTokenUsage.total / 1000).toFixed(2) + " k" : "—" }}</strong></div>
            </template>
            <div class="trace-token-breakdown">{{ selectedTokenUsage ? tm('tokens.breakdown', { input: selectedTokenUsage.input.toLocaleString(), output: selectedTokenUsage.output.toLocaleString(), cached: selectedTokenUsage.cached.toLocaleString() }) : tm('tokens.unavailable') }}</div>
          </v-tooltip>
        </div>

        <div class="trace-timeline">
          <div v-for="(row, index) in timelineRows" :key="row.key" class="timeline-record" :class="{ 'timeline-group': row.group, 'timeline-nested': row.nested, 'timeline-agent': row.agentId }" :style="{ '--timeline-depth': row.depth }">
            <div class="timeline-rail">
              <span class="timeline-icon-stack" :class="{ 'is-stacked': row.group && !row.expanded }">
              <span
                v-for="(record, iconIndex) in row.group && !row.expanded ? row.group.records.slice(0, 3) : [row.record]"
                :key="record.key"
                class="timeline-icon"
                :class="recordClass(record)"
                :style="{ '--stack-index': iconIndex }"
              >
                <img
                  v-if="record.action === 'event_received' && getPlatformIcon(selectedEvent.platform_name) && !failedPlatformLogos.has(getPlatformIcon(selectedEvent.platform_name))"
                  class="timeline-platform-logo"
                  :src="getPlatformIcon(selectedEvent.platform_name)"
                  alt=""
                  @error="failedPlatformLogos.add(getPlatformIcon(selectedEvent.platform_name))"
                />
                <img
                  v-else-if="record.kind === 'plugin_handler'"
                  class="timeline-plugin-logo"
                  :src="plugins[record.fields.plugin]?.logo && !failedPluginLogos.has(plugins[record.fields.plugin].logo) ? plugins[record.fields.plugin].logo : defaultPluginIcon"
                  alt=""
                  @error="failedPluginLogos.add(plugins[record.fields.plugin]?.logo)"
                />
                <component v-else :is="recordIcon(record)" :size="14" aria-hidden="true" />
              </span>
              </span>
              <span v-if="index < timelineRows.length - 1" class="timeline-line" />
            </div>
            <div class="timeline-content">
              <button
                type="button"
                class="timeline-row-toggle"
                :aria-expanded="row.expanded"
                :aria-label="row.agentId ? tm('compact.toggleAgent', { action: tm(row.expanded ? 'collapse' : 'expand') }) : undefined"
                @click="row.group
                  ? row.expanded ? expandedGroups.delete(row.group.key) : expandedGroups.add(row.group.key)
                  : row.agentId
                    ? row.expanded ? expandedAgents.delete(row.agentId) : expandedAgents.add(row.agentId)
                    : row.expanded ? expandedDetails.delete(row.record.key) : expandedDetails.add(row.record.key)"
              >
                <div class="timeline-heading">
                  <span class="timeline-title">
                    <strong>{{ row.record.kind === 'plugin_handler' ? tm('compact.pluginHandler')
                      : row.record.action === 'agent_start' ? tm('compact.agentExecution')
                      : row.record.action === 'event_received' ? tm('actions.eventReceived')
                      : recordLabel(row.record, Boolean(row.group)) }}</strong>
                    <template v-if="row.agentInfo">
                      <v-tooltip v-for="model in row.agentInfo.models" :key="model.id + ':' + model.provider" location="top" content-class="trace-tooltip">
                        <template #activator="{ props }">
                          <v-chip v-bind="props" class="timeline-metadata-chip" size="x-small" variant="tonal"><template #prepend><Box :size="12" aria-hidden="true" /></template>{{ model.id }}</v-chip>
                        </template>
                        <div>{{ model.id }}</div>
                        <div v-if="model.provider">{{ tm("chips.provider", { id: model.provider }) }}</div>
                      </v-tooltip>
                      <v-chip v-for="persona in row.agentInfo.personas" :key="persona" class="timeline-metadata-chip" size="x-small" variant="tonal" :title="tm('chips.persona', { id: persona })"><template #prepend><Heart :size="12" aria-hidden="true" /></template>{{ persona }}</v-chip>
                      <v-chip v-if="row.agentInfo.toolCalls" class="timeline-metadata-chip" size="x-small" variant="tonal"><template #prepend><Wrench :size="12" aria-hidden="true" /></template>{{ tm("chips.toolCalls", { count: row.agentInfo.toolCalls }) }}</v-chip>
                    </template>
                    <v-chip v-if="row.category" size="x-small" variant="tonal">{{ tm(`handlerCategories.${row.category}`) }}</v-chip>
                    <span v-if="row.group" class="timeline-group-count">{{ tm("groups.count", { count: row.group.records.length }) }}</span>
                    <span v-if="row.record.action === 'agent_start'" class="timeline-duration">{{ formatDuration(row.record.completed ? row.record.fields.duration_ms || 0 : Math.max(0, (clockNow - row.record.time) * 1000)) }}</span>
                    <span v-if="row.errors" class="timeline-group-errors">{{ tm("groups.errors", { count: row.errors }) }}</span>
                  </span>
                  <span class="timeline-heading-actions">
                    <time :title="formatTime(row.record.time)">+{{ formatDuration(Math.max(0, (row.record.time - selectedEvent.first_time) * 1000)) }}</time>
                    <ChevronDown :size="14" class="timeline-expansion-icon" :class="{ 'is-collapsed': !row.expanded }" aria-hidden="true" />
                  </span>
                </div>
              </button>
              <div v-if="row.group" class="timeline-subtitle timeline-group-summary">
                  <v-chip v-if="row.plugins" class="timeline-metadata-chip" size="x-small" variant="tonal" :title="row.plugins"><template #prepend><Puzzle :size="12" aria-hidden="true" /></template>{{ row.plugins }}</v-chip>
                  <v-chip v-for="label in row.metadata" :key="label" class="timeline-metadata-chip" size="x-small" variant="tonal">{{ label }}</v-chip>
              </div>
              <template v-else v-for="record in [row.record]" :key="record.key">
              <div v-if="record.kind === 'plugin_handler'" class="timeline-subtitle">
                <v-tooltip :text="record.fields.plugin" location="top" content-class="trace-tooltip">
                  <template #activator="{ props }">
                    <v-chip v-bind="props" class="trace-hover-name timeline-metadata-chip" size="x-small" variant="tonal"><template #prepend><Puzzle :size="12" aria-hidden="true" /></template>{{ record.fields.plugin_display_name || record.fields.plugin || "Plugin" }}</v-chip>
                  </template>
                </v-tooltip>
                ·
                <v-tooltip location="top" content-class="trace-tooltip" @update:model-value="(open) => open && loadHandlerDescription(record)">
                  <template #activator="{ props }">
                    <span v-bind="props" class="trace-hover-name" tabindex="0">{{ record.fields.handler }}</span>
                  </template>
                  <div class="trace-handler-description">
                    <template v-if="!handlerDetails[record.fields.plugin] || handlerDetails[record.fields.plugin].status === 'loading'">{{ tm("handlerDescription.loading") }}</template>
                    <template v-else-if="handlerDetails[record.fields.plugin].status === 'error'">{{ tm("handlerDescription.loadFailed") }}</template>
                    <template v-else>{{ handlerDetails[record.fields.plugin].descriptions[record.fields.handler_full_name || record.fields.handler] || tm("handlerDescription.empty") }}</template>
                  </div>
                </v-tooltip>
                <span v-if="record.fields.handler_type && record.fields.handler_type !== 'AdapterMessageEvent'"> · {{ record.fields.handler_type }}</span>
                <span v-if="record.fields.duration_ms != null"> · {{ formatDuration(record.fields.duration_ms) }}</span>
              </div>
              <div v-else-if="record.kind === 'response'" class="timeline-subtitle">
                <TraceMessagePreview v-if="record.fields.message" class="trace-response-outline" :text="record.fields.message" />
              </div>
              <div v-else-if="record.action === 'agent_start'" class="timeline-subtitle">
                <v-chip class="timeline-metadata-chip" size="x-small" variant="tonal">{{ recordSubtitle(record) }}</v-chip>
              </div>
              <div v-else-if="record.action === 'event_received'" class="timeline-subtitle">
                <v-chip v-if="record.fields.platform_id" class="timeline-metadata-chip" size="x-small" variant="tonal" :title="record.fields.platform_id">{{ record.fields.platform_id }}</v-chip>
                <TraceMessagePreview v-if="record.fields.message" class="trace-response-outline" :text="record.fields.message" />
              </div>
              <div v-else-if="recordSubtitle(record)" class="timeline-subtitle">{{ recordSubtitle(record) }}</div>
              <details v-if="row.agentId && row.expanded" class="timeline-fields"><summary>{{ tm("compact.rawData") }}</summary><pre>{{ formatFields(record.model || record.fields) }}</pre></details>
              <div v-else-if="row.detailsExpanded" class="timeline-fields"><pre>{{ formatFields(record.model || record.fields) }}</pre></div>
              </template>
            </div>
          </div>
        </div>
        </div>
      </section>
    </div>
    </div>
  </div>
  </v-defaults-provider>
</template>

<style scoped>
.trace-detail-meta {
  display: grid;
  gap: 5px;
}

.trace-detail-meta-row {
  align-items: flex-start;
  display: flex;
  gap: 7px;
}

.trace-detail-meta-row > svg {
  flex: 0 0 auto;
  margin-top: 1px;
}

.trace-detail-meta-row > span {
  min-width: 0;
}

.trace-numeric {
  font-variant-numeric: tabular-nums;
}

.trace-response-outline {
  background: rgba(var(--v-theme-on-surface), 0.035);
  border-radius: var(--trace-radius-control);
  color: rgb(var(--v-theme-on-surface));
  font-size: 12px;
  margin-top: 7px;
  max-width: 100%;
  overflow-wrap: anywhere;
  padding: 9px 11px;
  white-space: pre-wrap;
  width: 100%;
}

.trace-hover-name {
  cursor: help;
  text-decoration-line: underline;
  text-decoration-style: dotted;
  text-underline-offset: 4px;
}

.trace-handler-description {
  max-height: 320px;
  max-width: min(400px, calc(100vw - 48px));
  overflow: auto;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.timeline-plugin-logo {
  border-radius: 50%;
  height: 19px;
  object-fit: contain;
  width: 19px;
}

.timeline-platform-logo {
  height: 19px;
  object-fit: contain;
  width: 19px;
}

.timeline-icon-stack {
  display: block;
  height: 26px;
  position: relative;
  width: 26px;
}

.timeline-icon-stack.is-stacked {
  margin-top: 6px;
}

.is-stacked .timeline-icon {
  background:
    linear-gradient(var(--timeline-icon-background), var(--timeline-icon-background)),
    rgb(var(--v-theme-surface));
  left: calc(var(--stack-index) * 3px);
  position: absolute;
  top: calc(var(--stack-index) * -3px);
  z-index: calc(3 - var(--stack-index));
}

.timeline-row-toggle {
  background: transparent;
  border: 0;
  border-radius: var(--trace-radius-control);
  color: inherit;
  cursor: pointer;
  display: block;
  min-height: 28px;
  padding: 5px 7px;
  text-align: left;
  width: 100%;
}

.timeline-row-toggle:hover {
  background: rgba(var(--v-theme-on-surface), 0.04);
}

.timeline-row-toggle:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: 2px;
}

.timeline-title {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 5px 7px;
  min-width: 0;
}

.timeline-heading-actions {
  align-items: center;
  display: inline-flex;
  flex: 0 0 auto;
  gap: 10px;
}

.timeline-duration {
  color: var(--trace-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.timeline-group-count {
  background: rgba(var(--v-theme-on-surface), 0.06);
  border-radius: 6px;
  color: var(--trace-muted);
  font-size: 11px;
  padding: 2px 6px;
  white-space: nowrap;
}

.timeline-group-errors {
  color: rgb(var(--v-theme-error));
  font-size: 11px;
  white-space: nowrap;
}

.timeline-group-summary {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
}

.timeline-metadata-chip {
  max-width: 100%;
  vertical-align: middle;
}

.timeline-metadata-chip :deep(.v-chip__prepend) {
  margin-inline-end: 5px;
}

.timeline-title .timeline-metadata-chip {
  max-width: 200px;
}

.timeline-metadata-chip :deep(.v-chip__content) {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.timeline-expansion-icon {
  color: var(--trace-muted);
  transition: transform 0.15s ease;
}

.timeline-expansion-icon.is-collapsed {
  transform: rotate(-90deg);
}

.trace-explorer {
  --trace-border: rgba(var(--v-theme-on-surface), 0.1);
  --trace-control-background: rgba(var(--v-theme-on-surface), 0.06);
  --trace-detail-inline-width: 520px;
  --trace-muted: rgba(var(--v-theme-on-surface), 0.62);
  --trace-radius-card: 12px;
  --trace-radius-control: 10px;
  --trace-radius-shell: 14px;
  background: rgb(var(--v-theme-surface));
  border: 1px solid var(--trace-border);
  border-radius: var(--trace-radius-shell);
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.trace-explorer :deep(.v-btn),
.trace-explorer :deep(.v-alert),
.trace-explorer :deep(.v-field) {
  border-radius: var(--trace-radius-control);
}

.trace-banner-alert {
  align-items: center;
  flex: 0 0 auto;
  margin: 8px 12px;
  min-height: 44px;
  padding: 8px 10px;
}

.trace-banner-alert :deep(.v-alert__prepend) {
  align-self: center;
  margin-inline-end: 8px;
}

.trace-banner-alert :deep(.v-alert__content) {
  font-size: 12px;
  line-height: 1.5;
  min-width: 0;
}

.trace-banner-alert-content {
  align-items: center;
  display: flex;
  gap: 12px;
  justify-content: space-between;
  min-width: 0;
}

.trace-banner-alert-content > span {
  min-width: 0;
  overflow-wrap: anywhere;
}

.trace-banner-alert-content :deep(.v-btn) {
  flex: 0 0 auto;
}

.trace-explorer-toolbar {
  align-items: center;
  border-bottom: 1px solid var(--trace-border);
  display: flex;
  gap: 10px;
  min-height: 52px;
  padding: 8px 12px;
}

.trace-explorer-toolbar :deep(.v-btn) {
  background: var(--trace-control-background);
  height: 36px;
}

.trace-explorer-toolbar :deep(.v-btn__underlay) {
  display: none;
}

.filter-toggle-btn {
  flex: 0 0 auto;
}

.trace-explorer-toolbar :deep(.v-btn__content) {
  gap: 6px;
}

.filter-status-count {
  align-items: center;
  background: rgb(var(--v-theme-primary));
  border-radius: 999px;
  color: rgb(var(--v-theme-on-primary));
  display: inline-flex;
  font-size: 10px;
  height: 17px;
  justify-content: center;
  min-width: 17px;
  padding: 0 4px;
}

.trace-workspace {
  container-name: trace-workspace;
  container-type: inline-size;
  display: flex;
  flex: 1;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  position: relative;
}

.trace-filter-panel {
  background: rgb(var(--v-theme-surface));
  border-right: 1px solid var(--trace-border);
  flex: 0 0 280px;
  min-height: 0;
  overflow: auto;
  padding: 14px;
}

.trace-filter-panel:focus {
  outline: none;
}

.trace-filter-heading {
  align-items: center;
  display: flex;
  font-size: 14px;
  font-weight: 650;
  gap: 4px;
  min-height: 34px;
}

.trace-filter-heading > span {
  flex: 1;
}

.trace-filter-options {
  display: grid;
  gap: 2px;
  margin-top: 8px;
}

.trace-filter-option {
  align-items: center;
  cursor: pointer;
  display: flex;
  font-size: 13px;
  min-height: 36px;
}

.trace-filter-option :deep(.v-selection-control) {
  flex: 0 0 auto;
  min-height: 36px;
}

.trace-filter-hint {
  color: var(--trace-muted);
  font-size: 12px;
  line-height: 1.6;
  margin: 12px 0 0;
}

.trace-filter-backdrop {
  display: none;
}

.trace-search {
  align-items: center;
  background: var(--trace-control-background);
  border: 1px solid transparent;
  border-radius: var(--trace-radius-control);
  color: var(--trace-muted);
  display: flex;
  flex: 1;
  gap: 8px;
  height: 36px;
  min-width: 0;
  padding: 0 11px;
}

.trace-search:focus-within {
  border-color: rgba(var(--v-theme-primary), 0.6);
}

.trace-search input {
  background: transparent;
  border: 0;
  color: rgb(var(--v-theme-on-surface));
  font-size: 13px;
  min-width: 0;
  outline: 0;
  width: 100%;
}

.icon-button {
  align-items: center;
  background: transparent;
  border: 0;
  border-radius: var(--trace-radius-control);
  color: var(--trace-muted);
  cursor: pointer;
  display: inline-flex;
  height: 32px;
  justify-content: center;
  padding: 4px;
  width: 32px;
}

.icon-button:hover {
  background: rgba(var(--v-theme-on-surface), 0.08);
  color: rgb(var(--v-theme-on-surface));
}

.icon-button:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: 2px;
}

.trace-recording-btn,
.refresh-button {
  flex: 0 0 auto;
  white-space: nowrap;
}

.trace-recording-btn {
  min-width: 0;
}

.toolbar-button-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.trace-connecting-icon {
  animation: trace-connecting-spin 1s linear infinite;
}

@keyframes trace-connecting-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .trace-connecting-icon {
    animation: none;
  }
}

.trace-explorer-body {
  container-name: trace-body;
  container-type: inline-size;
  display: flex;
  flex: 1;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  position: relative;
}

.trace-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  isolation: isolate;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
}

.trace-list-table {
  --v-table-header-height: 40px;
  background: transparent;
  border-radius: 0;
  flex: 1;
  height: 100%;
  min-height: 0;
}

.trace-list-table :deep(.v-table__wrapper) {
  overflow-anchor: none;
  scrollbar-gutter: stable;
}

.trace-list-table :deep(.v-table__wrapper > table) {
  min-width: 1140px;
}

.trace-list-table :deep(th),
.trace-list-table :deep(td) {
  font-size: 13px;
  padding-inline: 10px;
}

.trace-list-table :deep(.trace-list-row--entering) {
  animation: trace-row-enter 240ms cubic-bezier(0.2, 0, 0, 1) both;
}

@keyframes trace-row-enter {
  from {
    opacity: 0;
  }

  to {
    opacity: 1;
  }
}

.trace-list-table :deep(.trace-list-row.selected) {
  background: rgba(var(--v-theme-primary), 0.1);
}

.trace-list-table :deep(.trace-list-row:focus-visible) {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: -2px;
}

.trace-cell-text {
  display: block;
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.trace-category-chips {
  align-items: center;
  display: flex;
  flex-wrap: nowrap;
  gap: 6px;
  overflow: hidden;
}

.trace-item-platform {
  align-items: center;
  color: var(--trace-muted);
  display: inline-flex;
  height: 20px;
  justify-content: center;
  vertical-align: middle;
  width: 20px;
}

.trace-item-platform img {
  height: 20px;
  object-fit: contain;
  width: 20px;
}

.trace-mobile-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
  padding: 10px;
}

.trace-mobile-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.trace-mobile-card {
  background: rgba(var(--v-theme-on-surface), 0.025);
  border: 1px solid var(--trace-border);
  border-radius: var(--trace-radius-card);
  color: rgb(var(--v-theme-on-surface));
  cursor: pointer;
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 8px;
  min-height: 44px;
  padding: 12px;
  text-align: left;
  width: 100%;
}

.trace-mobile-card:hover {
  background: rgba(var(--v-theme-on-surface), 0.045);
}

.trace-mobile-card.selected {
  background: rgba(var(--v-theme-primary), 0.08);
  border-color: rgba(var(--v-theme-primary), 0.36);
}

.trace-mobile-card-enter-active {
  transition:
    opacity 240ms cubic-bezier(0.2, 0, 0, 1),
    transform 240ms cubic-bezier(0.2, 0, 0, 1);
}

.trace-mobile-card-enter-from {
  opacity: 0;
  transform: translateY(-8px);
}

.trace-mobile-card-move {
  transition: transform 240ms cubic-bezier(0.2, 0, 0, 1);
}

.trace-mobile-card:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: 2px;
}

.trace-mobile-card-top,
.trace-mobile-card-footer,
.trace-mobile-context {
  align-items: center;
  display: flex;
  gap: 8px;
}

.trace-mobile-platform {
  align-items: center;
  color: var(--trace-muted);
  display: inline-flex;
  height: 18px;
  justify-content: center;
  width: 18px;
}

.trace-mobile-platform img {
  height: 18px;
  object-fit: contain;
  width: 18px;
}

.trace-mobile-time {
  align-items: center;
  color: var(--trace-muted);
  display: inline-flex;
  font-size: 11px;
  gap: 4px;
  margin-left: auto;
  white-space: nowrap;
}

.trace-mobile-message {
  display: -webkit-box;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
  overflow: hidden;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.trace-mobile-categories {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.trace-mobile-context {
  color: var(--trace-muted);
  font-size: 12px;
  gap: 10px;
  min-width: 0;
}

.trace-mobile-field {
  align-items: center;
  display: inline-flex;
  gap: 4px;
  min-width: 0;
}

.trace-mobile-field > svg {
  flex: 0 0 auto;
}

.trace-mobile-sr {
  clip-path: inset(50%);
  height: 1px;
  overflow: hidden;
  position: absolute;
  white-space: nowrap;
  width: 1px;
}

.trace-mobile-umo,
.trace-mobile-sender {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.trace-mobile-field--umo {
  flex: 1 1 auto;
}

.trace-mobile-field--sender {
  flex: 0 1 40%;
}

.trace-mobile-card-footer {
  color: var(--trace-muted);
  font-size: 11px;
  justify-content: space-between;
}

.trace-mobile-pagination {
  align-items: center;
  border-top: 1px solid var(--trace-border);
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 10px;
}

.trace-mobile-range {
  color: var(--trace-muted);
  flex: 1 1 130px;
  font-size: 12px;
}

.trace-page-size {
  flex: 0 0 82px;
}

.trace-page-selector {
  flex: 1 0 100%;
  justify-content: center;
}

.trace-detail-backdrop {
  background: rgba(var(--v-theme-on-surface), 0.16);
  border: 0;
  cursor: pointer;
  inset: 0;
  position: absolute;
  z-index: 2;
}

.trace-detail-backdrop:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: -2px;
}

.trace-detail {
  background: rgb(var(--v-theme-surface));
  border: 1px solid var(--trace-border);
  border-radius: var(--trace-radius-shell);
  bottom: 8px;
  box-shadow: -10px 0 30px rgba(0, 0, 0, 0.16);
  max-width: calc(100% - 16px);
  min-height: 0;
  min-width: 0;
  overflow-x: hidden;
  overflow-y: auto;
  padding: 0;
  position: absolute;
  right: 8px;
  top: 8px;
  width: min(760px, calc(100% - 16px));
  z-index: 3;
}

.trace-detail:focus {
  outline: none;
}

.trace-detail-actions {
  align-items: center;
  display: flex;
  flex: 0 0 auto;
  gap: 8px;
}

.trace-detail-header {
  align-items: flex-start;
  background: rgb(var(--v-theme-surface));
  border-bottom: 1px solid var(--trace-border);
  display: flex;
  gap: 16px;
  justify-content: space-between;
  margin: 0;
  min-width: 0;
  padding: 18px 22px 12px;
  position: sticky;
  top: 0;
  z-index: 2;
}

.trace-detail-body {
  padding: 0 22px 28px;
}

.trace-detail-kicker {
  align-items: center;
  color: var(--trace-muted);
  display: flex;
  flex-wrap: wrap;
  font-size: 11px;
  gap: 8px;
  min-width: 0;
  text-transform: uppercase;
}

.trace-detail-summary {
  flex: 1;
  min-width: 0;
}

.trace-message-title {
  display: block;
  font-size: 17px;
  font-weight: 650;
  margin: 8px 0 4px;
  max-width: 100%;
  min-width: 0;
  overflow: hidden;
  width: 100%;
}

.trace-detail-header p {
  color: var(--trace-muted);
  font-size: 12px;
  margin: 0;
  overflow-wrap: anywhere;
}

.trace-detail-time {
  color: var(--trace-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.trace-status-badge {
  --trace-status-accent: rgb(var(--v-theme-on-surface));
  align-items: center;
  background: rgba(var(--v-theme-on-surface), 0.05);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.12);
  border-radius: 999px;
  color: rgb(var(--v-theme-on-surface));
  display: inline-flex;
  font-size: 11px;
  gap: 5px;
  padding: 3px 8px;
  text-transform: none;
  white-space: nowrap;
}

.trace-status-badge::before {
  background: var(--trace-status-accent);
  border-radius: 50%;
  content: "";
  height: 6px;
  width: 6px;
}

.trace-status-badge.is-live {
  --trace-status-accent: rgb(var(--v-theme-info));
  background: rgba(var(--v-theme-info), 0.1);
  border-color: rgba(var(--v-theme-info), 0.28);
}

.trace-status-badge.is-success {
  --trace-status-accent: rgb(var(--v-theme-success));
  background: rgba(var(--v-theme-success), 0.1);
  border-color: rgba(var(--v-theme-success), 0.28);
}

.trace-status-badge.is-error {
  --trace-status-accent: rgb(var(--v-theme-error));
  background: rgba(var(--v-theme-error), 0.1);
  border-color: rgba(var(--v-theme-error), 0.28);
}

.trace-stat-grid {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  margin: 24px 0 22px;
}

.trace-stat-grid.has-tokens {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.trace-token-breakdown {
  white-space: pre-line;
}

.trace-stat {
  background: rgba(var(--v-theme-on-surface), 0.04);
  border-radius: var(--trace-radius-card);
  display: grid;
  gap: 4px;
  grid-template-columns: 16px 1fr;
  padding: 10px 11px;
}

.trace-stat svg {
  color: var(--trace-muted);
  grid-row: span 2;
  margin-top: 2px;
}

.trace-stat span {
  color: var(--trace-muted);
  font-size: 12px;
}

.trace-stat strong {
  font-size: 13px;
  font-weight: 650;
}

.trace-timeline {
  max-width: 900px;
}

.timeline-record {
  display: grid;
  gap: 12px;
  grid-template-columns: 26px minmax(0, 1fr);
  margin-left: calc(min(var(--timeline-depth, 0), 3) * 18px);
  min-height: 44px;
  padding-top: 8px;
}

.timeline-rail {
  align-items: center;
  display: flex;
  flex-direction: column;
}

.timeline-icon {
  --timeline-icon-background: rgba(var(--v-theme-on-surface), 0.035);
  align-items: center;
  background: var(--timeline-icon-background);
  border: 1px solid var(--trace-border);
  border-radius: 50%;
  display: inline-flex;
  height: 26px;
  justify-content: center;
  width: 26px;
  z-index: 1;
}

.timeline-icon.is-system {
  color: var(--trace-muted);
}

.timeline-icon.is-plugin,
.timeline-icon.is-agent {
  color: rgb(var(--v-theme-primary));
}

.timeline-icon.is-response {
  color: rgb(var(--v-theme-success));
}

.timeline-icon.is-error {
  --timeline-icon-background: rgba(var(--v-theme-error), 0.08);
  color: rgb(var(--v-theme-error));
}

.timeline-line {
  background: var(--trace-border);
  flex: 1;
  width: 1px;
}

.timeline-content {
  min-width: 0;
  padding-bottom: 10px;
}

.timeline-heading {
  align-items: center;
  display: flex;
  gap: 10px;
  justify-content: space-between;
  min-width: 0;
}

.timeline-heading strong {
  font-size: 13px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.timeline-heading time {
  color: var(--trace-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.timeline-subtitle {
  color: var(--trace-muted);
  font-size: 12px;
  line-height: 1.5;
  margin-top: 5px;
  overflow-wrap: anywhere;
}

.timeline-fields {
  margin-top: 8px;
}

.timeline-fields summary {
  color: var(--trace-muted);
  cursor: pointer;
  font-size: 12px;
}

.timeline-fields pre {
  background: rgba(var(--v-theme-on-surface), 0.035);
  border-radius: var(--trace-radius-control);
  color: var(--trace-muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  font-size: 12px;
  line-height: 1.5;
  margin: 6px 0 0;
  max-height: 280px;
  overflow: auto;
  padding: 11px;
  white-space: pre-wrap;
  word-break: break-word;
}

.trace-empty-state {
  align-items: center;
  color: var(--trace-muted);
  display: flex;
  flex: 1;
  flex-direction: column;
  font-size: 13px;
  gap: 8px;
  justify-content: center;
  min-height: 180px;
}

@media (pointer: coarse) {
  .timeline-row-toggle {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .timeline-expansion-icon {
    transition: none;
  }

  .trace-list-table :deep(.trace-list-row--entering) {
    animation: none;
  }

  .trace-mobile-card-enter-active,
  .trace-mobile-card-move {
    transition: none;
  }

  .trace-mobile-card-enter-from {
    opacity: 1;
    transform: none;
  }
}

@container trace-workspace (max-width: 899.98px) {
  .trace-filter-panel {
    border: 1px solid var(--trace-border);
    border-radius: var(--trace-radius-shell);
    bottom: 8px;
    box-shadow: 10px 0 30px rgba(0, 0, 0, 0.18);
    left: 8px;
    position: absolute;
    top: 8px;
    width: min(340px, calc(100% - 16px));
    z-index: 5;
  }

  .trace-filter-backdrop {
    background: rgba(var(--v-theme-on-surface), 0.16);
    border: 0;
    cursor: pointer;
    display: block;
    inset: 0;
    position: absolute;
    z-index: 4;
  }
}

@container trace-body (max-width: 899px) {
  .trace-stat-grid,
  .trace-stat-grid.has-tokens {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.trace-explorer-body.has-detail.detail-inline {
  display: grid;
  grid-template-columns: minmax(0, 1fr) var(--trace-detail-inline-width);
}

.detail-inline .trace-list {
  border-right: 1px solid var(--trace-border);
}

.detail-inline .trace-detail {
  border: 0;
  border-left: 1px solid var(--trace-border);
  border-radius: 0;
  box-shadow: none;
  bottom: auto;
  inset: auto;
  max-width: none;
  min-width: 0;
  position: relative;
  right: auto;
  top: auto;
  width: 100%;
  z-index: auto;
}

.detail-inline .trace-detail-backdrop {
  display: none;
}

@media (max-width: 640px) {
  .trace-explorer {
    --trace-radius-shell: 12px;
  }

  .trace-explorer-toolbar {
    display: grid;
    gap: 8px;
    grid-template-columns: minmax(0, 1fr) auto;
    padding: 8px;
  }

  .trace-banner-alert {
    margin: 8px;
  }

  .trace-search {
    grid-column: 1;
    grid-row: 1;
    height: 44px;
  }

  .filter-toggle-btn {
    grid-column: 2;
    grid-row: 1;
  }

  .trace-recording-btn {
    grid-column: 1;
    grid-row: 2;
    width: 100%;
  }

  .refresh-button {
    grid-column: 2;
    grid-row: 2;
    margin: 0;
  }

  .trace-explorer-toolbar :deep(.v-btn) {
    height: 44px;
  }

  .trace-filter-option {
    min-height: 44px;
  }

  .trace-mobile-pagination {
    padding-bottom: max(8px, env(safe-area-inset-bottom));
  }

  .trace-detail-backdrop {
    display: none;
  }

  .trace-detail {
    border: 0;
    border-radius: 0;
    box-shadow: none;
    inset: 0;
    max-width: none;
    padding: 0;
    width: 100%;
  }

  .trace-detail-header {
    margin: 0;
    padding: 14px 14px 10px;
  }

  .trace-detail-body {
    padding: 0 14px calc(20px + env(safe-area-inset-bottom));
  }

  .trace-detail-time {
    display: none;
  }

  .trace-stat-grid,
  .trace-stat-grid.has-tokens {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .timeline-record {
    gap: 9px;
    margin-left: calc(min(var(--timeline-depth, 0), 3) * 12px);
  }

  .timeline-heading {
    align-items: flex-start;
  }
}

@media (max-width: 420px) {
  .toolbar-button-label {
    display: none;
  }
}
</style>
