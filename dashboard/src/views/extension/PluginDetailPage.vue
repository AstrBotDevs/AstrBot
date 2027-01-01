<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import axios from "axios";
import defaultPluginIcon from "/favicon.svg";
import { pluginApi } from "@/api/v1";
import PluginRuntimeInfo from "@/components/extension/PluginRuntimeInfo.vue";
import MarkdownContent from "@/components/shared/MarkdownContent.vue";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { usePluginI18n } from "@/utils/pluginI18n";
import PluginPlatformChip from "@/components/shared/PluginPlatformChip.vue";

const props = defineProps({
  plugin: {
    type: Object,
    required: true,
  },
  marketPlugin: {
    type: Object,
    default: null,
  },
  sourceTab: {
    type: String,
    default: "installed",
  },
  state: {
    type: Object,
    required: true,
  },
});

const { tm, router, route } = props.state;
const { locale } = useI18n();
const { getRaw } = useModuleI18n("features/extension");
const {
  categoryName,
  pluginName,
  pluginDesc: resolvePluginDesc,
  pluginViewTitle,
  pluginViewDescription,
} = usePluginI18n();

const selectedTab = ref("");
const documents = ref({});
const expandedCommandGroups = ref(new Set());
const logoLoadFailed = ref(false);
const detailHeaderRef = ref(null);
const isHeaderStuck = ref(false);
let scrollContainer = null;
const pluginDetail = ref(null);

const pluginData = computed(() => pluginDetail.value || props.plugin);
const displayName = computed(() => pluginName(pluginData.value));
const detailSourceTab = computed(() =>
  props.sourceTab === "market" ? "market" : "installed",
);
const isMarketDetail = computed(() => detailSourceTab.value === "market");
const backLabel = computed(() =>
  isMarketDetail.value
    ? tm("detail.backToMarket")
    : tm("detail.backToInstalled"),
);

const pluginDesc = computed(() => {
  const plugin = pluginData.value || {};
  const desc =
    plugin.desc ||
    plugin.description ||
    props.marketPlugin?.desc ||
    props.marketPlugin?.description ||
    "";
  return String(resolvePluginDesc(plugin, desc) || "").trim();
});

const logoSrc = computed(() => {
  const logo = pluginData.value?.logo || props.marketPlugin?.logo || "";
  if (logoLoadFailed.value) {
    return defaultPluginIcon;
  }
  return typeof logo === "string" && logo.trim().length
    ? logo
    : defaultPluginIcon;
});

const authorDisplay = computed(() => {
  const plugin = pluginData.value || {};
  const marketPlugin = props.marketPlugin || {};
  const author =
    plugin.author ||
    marketPlugin.author ||
    plugin.author_name ||
    marketPlugin.author_name ||
    plugin.owner ||
    marketPlugin.owner;

  if (Array.isArray(author)) {
    return author.join(", ");
  }
  if (author && typeof author === "object") {
    return author.name || "";
  }
  return typeof author === "string" ? author.trim() : "";
});

const getWebHref = (value, allowHttp = false) => {
  if (typeof value !== "string") return "";
  try {
    const url = new URL(value);
    return url.protocol === "https:" || (allowHttp && url.protocol === "http:")
      ? url.href
      : "";
  } catch {
    return "";
  }
};

const contributorsDisplay = computed(() => {
  const contributors = pluginData.value?.contributors;
  if (!Array.isArray(contributors)) return [];
  return contributors.flatMap((contributor) => {
    const name = contributor?.name;
    if (typeof name !== "string" || !name.trim()) return [];
    const address = contributor.contact?.email;
    const email = typeof address === "string" ? address.trim() : "";
    const emailHref = /^[^\s@\uD800-\uDFFF]+@[^\s@\uD800-\uDFFF]+$/u.test(email)
      ? `mailto:${encodeURIComponent(email).replace("%40", "@")}`
      : "";
    const homepageHref = getWebHref(contributor.contact?.homepage);
    return [
      {
        name: name.trim(),
        initial: Array.from(name.trim())[0].toUpperCase(),
        email,
        emailHref,
        homepageHref,
      },
    ];
  });
});

const fundingDisplay = computed(() => {
  const funding = pluginData.value?.links?.funding;
  if (!funding || typeof funding !== "object" || Array.isArray(funding)) {
    return [];
  }

  const platformLabels = {
    github: "GitHub Sponsors",
    afdian: tm("detail.info.fundingAfdian"),
    open_collective: "Open Collective",
    buy_me_a_coffee: "Buy Me a Coffee",
    patreon: "Patreon",
    ko_fi: "Ko-fi",
  };
  const links = Object.entries(platformLabels).flatMap(([platform, label]) => {
    const href = getWebHref(funding[platform]);
    return href ? [{ label, href }] : [];
  });

  if (Array.isArray(funding.custom)) {
    for (const value of funding.custom) {
      const href = getWebHref(value);
      if (href) links.push({ label: new URL(href).hostname, href });
    }
  }
  return links;
});

const categoryDisplay = computed(() =>
  categoryName(
    isMarketDetail.value
      ? props.marketPlugin?.market_category
      : pluginData.value?.install_source?.category,
  ),
);

const authorWebsite = computed(() => {
  const plugin = pluginData.value || {};
  const marketPlugin = props.marketPlugin || {};
  return (
    plugin.social_link ||
    marketPlugin.social_link ||
    plugin.author_url ||
    marketPlugin.author_url ||
    plugin.homepage ||
    marketPlugin.homepage ||
    ""
  );
});

const repoUrl = computed(
  () => pluginData.value?.repo || props.marketPlugin?.repo || "",
);

const firstPresentValue = (...values) =>
  values.find(
    (value) =>
      value !== undefined &&
      value !== null &&
      value !== "" &&
      (!Array.isArray(value) || value.length > 0),
  );

const versionDisplay = computed(() =>
  String(
    firstPresentValue(pluginData.value?.version, props.marketPlugin?.version) ||
      "",
  ).trim(),
);

const starsDisplay = computed(() => {
  const value = firstPresentValue(
    pluginData.value?.stars,
    props.marketPlugin?.stars,
  );
  return value === undefined ? "" : String(value);
});

const tagsDisplay = computed(() => {
  const tags = firstPresentValue(
    pluginData.value?.tags,
    props.marketPlugin?.tags,
  );
  if (!Array.isArray(tags)) return [];
  return tags.filter((tag) => typeof tag === "string" && tag.trim().length > 0);
});

const astrbotVersionDisplay = computed(() =>
  String(
    firstPresentValue(
      pluginData.value?.astrbot_version,
      props.marketPlugin?.astrbot_version,
    ) || "",
  ).trim(),
);

const supportPlatformsDisplay = computed(() => {
  const platforms = firstPresentValue(
    pluginData.value?.support_platforms,
    props.marketPlugin?.support_platforms,
  );
  if (!Array.isArray(platforms)) return [];
  return platforms.filter((platform) => typeof platform === "string");
});

const updatedAtDisplay = computed(() => {
  if (!isMarketDetail.value) return "";

  const value = firstPresentValue(
    pluginData.value?.updated_at,
    props.marketPlugin?.updated_at,
  );
  if (!value) return "";

  const updatedAt = new Date(value);
  if (Number.isNaN(updatedAt.getTime())) return "";

  return new Intl.DateTimeFormat(locale.value, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(updatedAt);
});

const infoRows = computed(() =>
  [
    { label: tm("detail.info.version"), value: versionDisplay.value },
    {
      label: tm("detail.info.author"),
      value: contributorsDisplay.value.length
        ? ""
        : authorDisplay.value || tm("status.unknown"),
    },
    { label: tm("detail.info.category"), value: categoryDisplay.value },
    {
      label: tm("detail.info.stars"),
      value: starsDisplay.value,
      kind: "stars",
    },
    { label: tm("detail.info.updatedAt"), value: updatedAtDisplay.value },
    {
      label: tm("detail.info.astrbotVersion"),
      value: astrbotVersionDisplay.value,
    },
    {
      label: tm("detail.info.supportPlatforms"),
      value: supportPlatformsDisplay.value,
      kind: "platforms",
    },
    ...(resourceLinks.value.length === 1 ? resourceLinks.value : []),
    { label: tm("detail.info.tags"), value: tagsDisplay.value, kind: "tags" },
  ].filter((row) => row.href || row.value.length),
);

const resourceLinks = computed(() => {
  const links = pluginData.value?.links;
  return [
    {
      label: tm("detail.info.repository"),
      href: getWebHref(repoUrl.value, true),
      icon: "mdi-source-branch",
    },
    {
      label: tm("detail.info.pluginHomepage"),
      href: getWebHref(links?.homepage),
      icon: "mdi-home-outline",
    },
    {
      label: tm("detail.info.authorWebsite"),
      href: getWebHref(authorWebsite.value, true),
      icon: "mdi-account-outline",
    },
    {
      label: tm("detail.info.issues"),
      href: getWebHref(links?.issues),
      icon: "mdi-message-alert-outline",
    },
    {
      label: tm("detail.info.documentation"),
      href: getWebHref(links?.documentation),
      icon: "mdi-book-open-page-variant-outline",
    },
    {
      label: tm("detail.info.community"),
      href: getWebHref(links?.community),
      icon: "mdi-forum-outline",
    },
  ]
    .filter((link) => link.href)
    .map((link) => ({
      ...link,
      host: new URL(link.href).hostname,
    }));
});

const normalizeHandlerList = (source) => {
  if (!source || typeof source !== "object") return [];
  if (Array.isArray(source.handlers)) {
    return source.handlers.filter(
      (handler) => handler && typeof handler === "object",
    );
  }
  if (Array.isArray(source.command_handlers)) {
    return source.command_handlers.filter(
      (handler) => handler && typeof handler === "object",
    );
  }
  if (Array.isArray(source.commands)) {
    return source.commands
      .filter(
        (command) =>
          command &&
          (typeof command === "string" || typeof command === "object"),
      )
      .map((command) =>
        typeof command === "string"
          ? { cmd: command, type: "指令" }
          : { type: command.type || "指令", ...command },
      );
  }
  return [];
};

const componentGroupOrder = [
  "page",
  "skill",
  "command",
  "llm_tool",
  "listener",
  "hook",
];

const componentGroupIcons = {
  page: "mdi-monitor-dashboard",
  skill: "mdi-lightning-bolt",
  command: "mdi-console-line",
  llm_tool: "mdi-tools",
  listener: "mdi-broadcast",
  hook: "mdi-hook",
};

const getFallbackHandlerGroupKey = (handler) => {
  const type = String(handler?.type || "").trim();
  const eventType = String(handler?.event_type || "").trim();
  const eventTypeH = String(handler?.event_type_h || "").trim();

  if (["指令", "指令组", "正则匹配"].includes(type)) {
    return "command";
  }
  if (eventType === "OnCallingFuncToolEvent" || eventTypeH === "函数工具") {
    return "llm_tool";
  }
  if (type === "事件监听器") {
    return "listener";
  }
  return "hook";
};

const getComponentGroupKey = (component) => {
  const type = String(
    component?.type || component?.component_type || "",
  ).trim();
  if (componentGroupOrder.includes(type)) return type;
  return getFallbackHandlerGroupKey(component);
};

const normalizeComponent = (component, fallbackType = "") => {
  const type = fallbackType || getComponentGroupKey(component);
  const normalized = { ...component, type };
  if (component?.type && component.type !== type && !normalized.display_type) {
    normalized.display_type = component.type;
  }
  return normalized;
};

const normalizeComponentList = (source) => {
  if (!source || typeof source !== "object") return [];
  const { components } = source;

  if (
    components &&
    typeof components === "object" &&
    !Array.isArray(components)
  ) {
    return componentGroupOrder.flatMap((key) =>
      Array.isArray(components[key])
        ? components[key]
            .filter((component) => component && typeof component === "object")
            .map((component) => normalizeComponent(component, key))
        : [],
    );
  }

  if (Array.isArray(components)) {
    return components
      .filter((component) => component && typeof component === "object")
      .map((component) => normalizeComponent(component));
  }

  return normalizeHandlerList(source).map((handler) => ({
    ...handler,
    type: getFallbackHandlerGroupKey(handler),
  }));
};

const components = computed(() => {
  const pluginComponents = normalizeComponentList(pluginData.value);
  if (pluginComponents.length > 0) return pluginComponents;
  return normalizeComponentList(props.marketPlugin);
});

const getHandlerCommand = (handler) =>
  String(
    handler?.name ||
      handler?.cmd ||
      handler?.handler_name ||
      tm("status.unknown"),
  ).trim();

const getHandlerDisplayName = (handler, groupKey) => {
  if (groupKey === "page") {
    return pluginViewTitle(
      pluginData.value,
      handler,
      handler?.title ||
        handler?.name ||
        handler?.page_name ||
        tm("status.unknown"),
    );
  }
  if (handler?.name) {
    return handler.name;
  }
  if (["llm_tool", "listener"].includes(groupKey)) {
    return handler?.handler_name || handler?.cmd || tm("status.unknown");
  }
  return handler?.cmd || handler?.handler_name || tm("status.unknown");
};

const getHandlerTiming = (handler) =>
  String(handler?.event_type_h || handler?.event_type || "").trim();

const isCommandGroupExpanded = (key) => expandedCommandGroups.value.has(key);

const toggleCommandGroup = (key) => {
  const next = new Set(expandedCommandGroups.value);
  if (next.has(key)) {
    next.delete(key);
  } else {
    next.add(key);
  }
  expandedCommandGroups.value = next;
};

const getComponentDescription = (component) => {
  const fallback = component?.description || component?.desc || "";
  const description = String(
    component.type === "page"
      ? pluginViewDescription(pluginData.value, component, fallback)
      : fallback,
  ).trim();
  // The dashboard API uses this placeholder for undocumented handlers.
  return description === "无描述" ? "" : description;
};

const openComponentPage = (component) => {
  const targetPluginName = component?.plugin_name || pluginData.value?.name;
  const targetPageName = component?.page_name || component?.name;
  if (!targetPluginName || !targetPageName) return;
  router.push({
    name: "PluginView",
    params: {
      pluginName: targetPluginName,
      pageName: targetPageName,
    },
  });
};

const getCommandRowKey = (component, path) =>
  component?.handler_full_name || component?.path || path.join(" ");

const buildCommandComponentRows = (commandComponents) => {
  const rows = [];

  const appendRows = (component, path = [], depth = 0) => {
    const name = getHandlerCommand(component);
    const nextPath = [...path, name];
    const key = getCommandRowKey(component, nextPath);
    const children = Array.isArray(component?.subcommands)
      ? component.subcommands.filter(
          (child) => child && typeof child === "object",
        )
      : [];

    rows.push({
      key,
      name,
      description: getComponentDescription(component),
      childCount: children.length,
      depth,
    });

    if (!children.length || !isCommandGroupExpanded(key)) return;
    children.forEach((child) => appendRows(child, nextPath, depth + 1));
  };

  commandComponents.forEach((component) => appendRows(component));
  return rows;
};

const groupedComponentSections = computed(() => {
  const groups = new Map(componentGroupOrder.map((key) => [key, []]));
  for (const component of components.value) {
    groups.get(component.type)?.push(component);
  }
  return componentGroupOrder.flatMap((key) => {
    const items = groups.get(key);
    if (!items.length) return [];
    const rows =
      key === "command"
        ? buildCommandComponentRows(items)
        : items.map((component) => ({
            key:
              component.handler_full_name ||
              component.path ||
              component.name ||
              component.handler_name ||
              component.cmd,
            name: getHandlerDisplayName(component, key),
            description: getComponentDescription(component),
            timing: key === "hook" ? getHandlerTiming(component) : "",
            component,
          }));
    return [
      {
        key,
        title: tm(`detail.handlerGroups.${key}`),
        icon: componentGroupIcons[key],
        count: items.length,
        rows,
        compact:
          key !== "page" &&
          rows.every(
            (row) => !row.description && !row.timing && !row.childCount,
          ),
      },
    ];
  });
});

const goBack = () => {
  router.push({
    name:
      detailSourceTab.value === "market"
        ? "ExtensionMarketplace"
        : "Extensions",
  });
};

const showPermissionIds = ref(false);
const permissionIcons = {
  agent: "mdi-robot-outline",
  assets: "mdi-paperclip",
  conversation: "mdi-chat-outline",
  llm: "mdi-creation",
  message: "mdi-message-outline",
  models: "mdi-creation",
  "models.decision": "mdi-auto-fix",
  "models.inspect": "mdi-magnify",
  "models.synthesize": "mdi-volume-high",
  "models.transcribe": "mdi-microphone",
  plugin: "mdi-puzzle-outline",
  render: "mdi-image-outline",
  service: "mdi-server-network",
  session: "mdi-translate",
  storage: "mdi-database-outline",
  web: "mdi-web",
};

const pluginCapabilities = computed(() =>
  !isMarketDetail.value && Array.isArray(pluginData.value?.capabilities)
    ? pluginData.value.capabilities
    : [],
);

const permissionSections = computed(() => {
  const labels = getRaw("dialogs.permissions.items") ?? {};
  return ["special", "basic"]
    .map((type) => ({
      type,
      items: pluginCapabilities.value
        .filter((cap) => cap.type === type)
        .map((cap) => ({
          ...cap,
          title: labels[cap.id]?.title ?? cap.id,
          description:
            labels[cap.id]?.description ?? tm("dialogs.permissions.unknown"),
          icon:
            cap.type === "special"
              ? "mdi-shield-key"
              : permissionIcons[cap.id] ??
                permissionIcons[cap.id.split(".")[0]] ??
                "mdi-shield-check-outline",
        })),
    }))
    .filter((section) => section.items.length);
});

const updateHeaderStuckState = () => {
  const headerEl = detailHeaderRef.value;
  const scrollTop = scrollContainer
    ? scrollContainer.scrollTop
    : window.scrollY;
  const containerTop = scrollContainer
    ? scrollContainer.getBoundingClientRect().top
    : 0;
  const containerPaddingTop = scrollContainer
    ? parseFloat(getComputedStyle(scrollContainer).paddingTop) || 0
    : 0;
  const stickyTop = parseFloat(getComputedStyle(headerEl).top) || 0;

  isHeaderStuck.value =
    scrollTop > 0 &&
    headerEl.getBoundingClientRect().top <=
      containerTop + containerPaddingTop + stickyTop + 1;
};

const detailTabs = computed(() => {
  const tabs = [];
  const { overview, changelog } = documents.value;
  if (overview?.content || overview?.failed) {
    tabs.push({ value: "overview", label: tm("detail.overview") });
  }
  if (groupedComponentSections.value.length || pluginCapabilities.value.length) {
    tabs.push({ value: "handlers", label: tm("detail.contents") });
  }
  tabs.push({ value: "info", label: tm("detail.info.title") });
  if (changelog?.content || changelog?.failed) {
    tabs.push({ value: "changelog", label: tm("detail.changelogTitle") });
  }
  return tabs;
});

const activeTab = computed(() => {
  if (documents.value.overview?.loading && !selectedTab.value) return null;
  return detailTabs.value.some((tab) => tab.value === selectedTab.value)
    ? selectedTab.value
    : detailTabs.value[0].value;
});

const activeDocument = computed(() => documents.value[activeTab.value]);

watch(
  [() => props.plugin.name, () => props.sourceTab, () => route.hash],
  () => {
    selectedTab.value = route.hash === "#plugin-components" ? "handlers" : "";
    expandedCommandGroups.value = new Set();
    logoLoadFailed.value = false;
    showPermissionIds.value = false;
  },
  { immediate: true },
);

const fetchMarkdown = async (kind, signal) => {
  const plugin = pluginData.value;
  if (!plugin?.name) return "";

  if (isMarketDetail.value) {
    const field = `${kind}_url`;
    const url = String(
      plugin[field] || props.marketPlugin?.[field] || "",
    ).trim();
    if (!url) return "";
    const res = await axios.get(url, {
      signal,
      timeout: 10_000,
      validateStatus: (status) =>
        (status >= 200 && status < 300) || status === 404 || status === 410,
      responseType: "text",
      transformResponse: [(data) => data],
    });
    return [204, 404, 410].includes(res.status) ? "" : res.data;
  }

  if (kind === "readme") {
    for (const source of [plugin, props.marketPlugin]) {
      const content =
        source?.readme ||
        source?.README ||
        source?.readme_content ||
        source?.docs;
      if (typeof content === "string" && content.trim()) return content;
    }
  }
  const res = await pluginApi[kind](plugin.name);
  if (res.data.status === "ok") return res.data.data?.content;
  // The installed README endpoint reports a missing file in its error envelope.
  if (kind === "readme" && res.data.message?.endsWith("没有README文件")) {
    return "";
  }
  throw new Error(res.data.message || "Failed to load plugin document");
};

const loadDocument = async (doc) => {
  doc.loading = true;
  try {
    const text = await fetchMarkdown(doc.kind, doc.signal);
    doc.content = typeof text === "string" && text.trim() ? text : "";
    doc.failed = false;
  } catch (err) {
    if (doc.signal.aborted) return;
    doc.failed = true;
    console.debug(`Failed to fetch plugin ${doc.kind}:`, err);
  } finally {
    doc.loading = false;
  }
};

watch(
  [
    () => props.plugin.name,
    () => props.sourceTab,
    () => isMarketDetail.value && props.marketPlugin?.readme_url,
    () => isMarketDetail.value && props.marketPlugin?.changelog_url,
  ],
  async ([name], _, onCleanup) => {
    const controller = new AbortController();
    const { signal } = controller;
    onCleanup(() => controller.abort());
    pluginDetail.value = null;
    // Give each plugin its own state so late local responses cannot overwrite a new plugin.
    documents.value = {
      overview: { kind: "readme", signal, loading: true },
      changelog: { kind: "changelog", signal, loading: true },
    };

    if (!isMarketDetail.value && name) {
      try {
        const res = await pluginApi.get(name);
        if (signal.aborted) return;
        if (res.data.status === "ok") pluginDetail.value = res.data.data;
      } catch (err) {
        console.debug("Failed to fetch plugin detail:", err);
      }
    }
    if (signal.aborted) return;

    void loadDocument(documents.value.overview);
    void loadDocument(documents.value.changelog);
  },
  { immediate: true },
);

onMounted(() => {
  let node = detailHeaderRef.value.parentElement;
  while (node && node !== document.body && node !== document.documentElement) {
    if (/(auto|scroll|overlay)/.test(getComputedStyle(node).overflowY)) {
      scrollContainer = node;
      break;
    }
    node = node.parentElement;
  }

  updateHeaderStuckState();
  (scrollContainer || window).addEventListener(
    "scroll",
    updateHeaderStuckState,
    { passive: true },
  );
});

onBeforeUnmount(() => {
  (scrollContainer || window).removeEventListener(
    "scroll",
    updateHeaderStuckState,
  );
  scrollContainer = null;
});
</script>

<template>
  <div class="plugin-detail-page">
    <div
      ref="detailHeaderRef"
      class="detail-header"
      :class="{ 'detail-header--stuck': isHeaderStuck }"
    >
      <button class="detail-back" type="button" @click="goBack">
        <v-icon icon="mdi-chevron-left" size="20" />
        {{ backLabel }}
      </button>
    </div>

    <div class="plugin-summary">
      <img
        :src="logoSrc"
        alt=""
        class="plugin-summary__icon"
        @error="logoLoadFailed = true"
      />
      <div>
        <h1 class="plugin-summary__title">{{ displayName }}</h1>
        <p v-if="pluginDesc" class="plugin-summary__desc">
          {{ pluginDesc }}
        </p>
      </div>
    </div>

    <v-tabs
      :key="`${sourceTab}-${plugin.name}`"
      :model-value="activeTab"
      mandatory
      color="primary"
      class="detail-tabs"
      :aria-label="displayName"
      height="44"
      @update:model-value="selectedTab = $event"
    >
      <v-tab
        v-for="tab in detailTabs"
        :id="`plugin-tab-${tab.value}`"
        :key="tab.value"
        :value="tab.value"
        class="detail-tab text-none"
        aria-controls="plugin-detail-panel"
        :ripple="false"
      >
        {{ tab.label }}
      </v-tab>
    </v-tabs>

    <section
      id="plugin-detail-panel"
      role="tabpanel"
      :aria-labelledby="activeTab ? `plugin-tab-${activeTab}` : undefined"
      class="detail-section"
    >
      <v-progress-linear
        v-if="!activeTab || activeDocument?.loading"
        indeterminate
        color="primary"
      />
      <v-alert
        v-else-if="activeDocument?.failed"
        type="warning"
        variant="tonal"
        density="compact"
      >
        {{ tm("detail.documentUnavailable") }}
        <v-btn
          variant="text"
          size="small"
          @click="loadDocument(activeDocument)"
        >
          {{ tm("detail.retry") }}
        </v-btn>
      </v-alert>
      <MarkdownContent
        v-else-if="activeDocument"
        :key="activeTab"
        class="docs-markdown"
        :content="activeDocument.content"
        :base-url="repoUrl"
      />
      <div
        v-else-if="activeTab === 'handlers'"
        id="plugin-components"
        class="handler-groups"
      >
        <section v-for="group in groupedComponentSections" :key="group.key">
          <h3 class="section-title">
            <v-icon :icon="group.icon" size="20" />
            {{ group.title }}
            <span class="section-count">{{ group.count }}</span>
          </h3>
          <ul
            class="handler-list"
            :class="{ 'handler-list--compact': group.compact }"
          >
            <li
              v-for="row in group.rows"
              :key="row.key"
              class="handler-row"
              :style="
                row.depth ? { '--indent': `${row.depth * 20}px` } : undefined
              "
            >
              <button
                v-if="row.childCount"
                type="button"
                class="handler-name command-cell__toggle"
                :aria-expanded="isCommandGroupExpanded(row.key)"
                @click="toggleCommandGroup(row.key)"
              >
                <v-icon
                  :icon="
                    isCommandGroupExpanded(row.key)
                      ? 'mdi-chevron-down'
                      : 'mdi-chevron-right'
                  "
                  size="18"
                />
                {{ row.name }}
                <span class="handler-meta">{{
                  tm("detail.subCommandsCount", { count: row.childCount })
                }}</span>
              </button>
              <span v-else class="handler-name">{{ row.name }}</span>
              <div
                v-if="row.description || row.timing"
                class="handler-description"
              >
                <span v-if="row.timing" class="handler-meta">{{
                  row.timing
                }}</span>
                {{ row.description }}
              </div>
              <v-btn
                v-if="group.key === 'page'"
                color="primary"
                size="small"
                variant="tonal"
                append-icon="mdi-open-in-new"
                class="handler-open"
                @click="openComponentPage(row.component)"
              >
                {{ tm("buttons.openPage") }}
              </v-btn>
            </li>
          </ul>
        </section>

        <section v-if="pluginCapabilities.length" class="permission-section">
          <div class="permission-header">
            <h3 class="section-title permission-title">
              <v-icon icon="mdi-shield-key-outline" size="20" />
              {{ tm("detail.permissions.title") }}
              <span class="section-count">{{ pluginCapabilities.length }}</span>
            </h3>
            <v-btn
              size="small"
              variant="text"
              color="primary"
              :aria-pressed="showPermissionIds"
              @click="showPermissionIds = !showPermissionIds"
            >
              {{
                showPermissionIds
                  ? tm("dialogs.permissions.hideIds")
                  : tm("dialogs.permissions.showIds")
              }}
            </v-btn>
          </div>
          <div
            v-for="section in permissionSections"
            :key="section.type"
            class="permission-group"
          >
            <h4 class="permission-group-title">
              {{ tm(`dialogs.permissions.${section.type}`) }}
            </h4>
            <ul class="handler-list permission-list">
              <li v-for="cap in section.items" :key="cap.id" class="permission-row">
                <v-icon
                  class="permission-icon"
                  :color="section.type === 'special' ? 'warning' : undefined"
                  :icon="cap.icon"
                  size="20"
                />
                <div class="permission-body">
                  <div class="permission-name-line">
                    <strong>{{ cap.title }}</strong>
                    <v-chip
                      v-if="cap.required"
                      size="x-small"
                      variant="tonal"
                      color="primary"
                    >
                      {{ tm("detail.permissions.required") }}
                    </v-chip>
                    <v-chip
                      size="x-small"
                      variant="tonal"
                      :color="cap.granted ? 'success' : 'warning'"
                    >
                      {{
                        cap.granted
                          ? tm("detail.permissions.granted")
                          : tm("detail.permissions.notGranted")
                      }}
                    </v-chip>
                  </div>
                  <code v-if="showPermissionIds" class="permission-id">{{
                    cap.id
                  }}</code>
                  <p class="permission-desc">{{ cap.description }}</p>
                  <p v-if="cap.targets.length" class="permission-meta">
                    {{
                      tm("dialogs.permissions.targets", {
                        targets: cap.targets.join(", "),
                      })
                    }}
                  </p>
                  <p
                    v-else-if="cap.granted && cap.type === 'special'"
                    class="permission-meta"
                  >
                    {{ tm("detail.permissions.noTargets") }}
                  </p>
                  <p
                    v-if="!cap.granted"
                    class="permission-denied"
                    :class="{ 'text-error': cap.required }"
                  >
                    {{
                      cap.required
                        ? tm("detail.permissions.requiredDenied")
                        : tm("dialogs.permissions.denied")
                    }}
                  </p>
                </div>
              </li>
            </ul>
          </div>
          <p class="permission-note">
            {{ tm("dialogs.permissions.notice") }}
          </p>
        </section>
      </div>
      <div v-else class="plugin-info">
        <dl class="plugin-facts">
          <div
            v-for="row in infoRows"
            :key="row.label"
            :class="{
              'fact-tags': row.kind === 'tags',
              'fact-platforms': row.kind === 'platforms',
            }"
          >
            <dt>{{ row.label }}</dt>
            <dd>
              <a
                v-if="row.href"
                class="fact-link"
                :href="row.href"
                :title="row.href"
                target="_blank"
                rel="noopener noreferrer"
              >
                {{ row.host }}
                <v-icon icon="mdi-arrow-top-right" size="16" />
              </a>
              <template v-else-if="row.kind === 'tags'">
                <v-chip
                  v-for="tag in row.value"
                  :key="tag"
                  :color="tag === 'danger' ? 'error' : undefined"
                  size="small"
                  variant="tonal"
                >
                  {{ tag === "danger" ? tm("tags.danger") : tag }}
                </v-chip>
              </template>
              <PluginPlatformChip
                v-else-if="row.kind === 'platforms'"
                :platforms="row.value"
              />
              <template v-else>
                <v-icon
                  v-if="row.kind === 'stars'"
                  icon="mdi-star"
                  size="17"
                  color="warning"
                />
                {{ row.value }}
              </template>
            </dd>
          </div>
        </dl>

        <PluginRuntimeInfo
          v-if="!isMarketDetail && (plugin.root_dir_name || plugin.name)"
          :key="plugin.root_dir_name || plugin.name"
          :plugin-id="plugin.root_dir_name || plugin.name"
        />

        <section v-if="contributorsDisplay.length">
          <h3 class="section-title">
            <v-icon icon="mdi-account-multiple-outline" size="20" />
            {{ tm("detail.info.contributors") }}
            <span class="section-count">{{ contributorsDisplay.length }}</span>
          </h3>
          <ul class="contributors">
            <li v-for="(person, index) in contributorsDisplay" :key="index">
              <component
                :is="person.homepageHref ? 'a' : 'span'"
                class="contributor"
                :href="person.homepageHref || undefined"
                :title="person.homepageHref || undefined"
                :target="person.homepageHref ? '_blank' : undefined"
                :rel="person.homepageHref ? 'noopener noreferrer' : undefined"
              >
                <span class="initial" aria-hidden="true">{{
                  person.initial
                }}</span>
                {{ person.name }}
              </component>
              <a
                v-if="person.emailHref"
                :href="person.emailHref"
                :title="person.email"
                :aria-label="person.email"
                class="email"
              >
                <v-icon icon="mdi-email-outline" size="17" />
              </a>
            </li>
          </ul>
        </section>

        <section v-if="resourceLinks.length > 1" class="resources">
          <h3 class="section-title">
            <v-icon icon="mdi-link-variant" size="20" />
            {{ tm("detail.info.links") }}
          </h3>
          <div class="resource-links">
            <a
              v-for="link in resourceLinks"
              :key="link.label"
              :href="link.href"
              :title="link.href"
              rel="noopener noreferrer"
              target="_blank"
              class="resource-link"
            >
              <v-icon :icon="link.icon" size="18" />
              {{ link.label }}
              <span class="resource-host">{{ link.host }}</span>
              <v-icon icon="mdi-arrow-top-right" size="16" />
            </a>
          </div>
        </section>

        <section v-if="fundingDisplay.length" class="funding">
          <h3 class="section-title">
            <v-icon icon="mdi-heart-outline" size="20" />
            {{ tm("detail.info.funding") }}
          </h3>
          <div class="resource-links">
            <a
              v-for="(link, index) in fundingDisplay"
              :key="index"
              :href="link.href"
              :title="link.href"
              rel="noopener noreferrer"
              target="_blank"
              class="resource-link"
            >
              {{ link.label }}
              <v-icon icon="mdi-arrow-top-right" size="16" />
            </a>
          </div>
        </section>
      </div>
    </section>
  </div>
</template>

<style scoped>
.plugin-detail-page {
  margin: 0 auto;
  max-width: 1200px;
  padding: 16px 24px 32px;
  width: 100%;
}

.detail-header {
  align-items: center;
  display: flex;
  gap: 8px;
  isolation: isolate;
  margin-bottom: 16px;
  padding: 4px 0;
  position: sticky;
  top: 0;
  z-index: 20;
}

.detail-header--stuck::before {
  background: rgb(var(--v-theme-background));
  box-shadow: 0 1px 0 rgba(var(--v-border-color), var(--v-border-opacity));
  content: "";
  inset: -10px calc(50% - 50vw) 0;
  position: absolute;
  z-index: -1;
}

.detail-back {
  display: inline-flex;
  align-items: center;
  min-height: 36px;
  gap: 4px;
  margin-inline-start: -5px;
  font-weight: 500;
  font-size: 0.9375rem;
  color: rgba(var(--v-theme-on-surface), 0.7);
}

.detail-back:hover {
  color: rgb(var(--v-theme-primary));
}

.plugin-summary {
  display: flex;
  align-items: center;
  gap: 18px;
  margin-bottom: 20px;
  overflow-wrap: anywhere;
}

.plugin-summary__icon {
  width: 72px;
  height: 72px;
  flex-shrink: 0;
  object-fit: cover;
  border-radius: var(--astrbot-radius-menu);
}

.plugin-summary__title {
  font-size: 1.5rem;
  font-weight: 700;
  line-height: 1.3;
}

.plugin-summary__desc {
  color: rgba(var(--v-theme-on-surface), 0.64);
  font-size: 0.9rem;
  line-height: 1.6;
  margin-top: 4px;
}

.detail-tabs {
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.1);
}

.detail-tabs .detail-tab {
  min-width: 0;
  padding-inline: 16px;
  font-size: 1rem;
  font-weight: 600;
  letter-spacing: normal;
}

.detail-section {
  margin-top: 20px;
  container-type: inline-size;
}

.plugin-info,
.handler-groups {
  --soft-bg: rgba(var(--v-theme-on-surface), 0.04);
  --muted: rgba(var(--v-theme-on-surface), 0.64);
  display: grid;
  gap: 28px 40px;
  grid-template-columns: minmax(0, 1fr);
  font-size: 0.9375rem;
  overflow-wrap: anywhere;
}

.section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 1rem;
  font-weight: 650;
  margin-bottom: 12px;
}

.section-title .v-icon {
  color: rgb(var(--v-theme-primary));
}

.section-count {
  font-weight: 500;
  font-size: 0.8125rem;
  padding: 1px 7px;
  border-radius: 10px;
  background: var(--soft-bg);
  color: var(--muted);
}

.plugin-facts,
.funding {
  grid-column: 1 / -1;
}

.plugin-facts {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px 20px;
  background: var(--soft-bg);
  border-radius: var(--astrbot-radius-card);
  padding: 16px 20px;
}

.plugin-facts dt {
  font-size: 0.8125rem;
  color: var(--muted);
  margin-bottom: 4px;
}

.plugin-facts dd {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  font-weight: 600;
  min-height: 26px;
  margin: 0;
}

.fact-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: inherit;
  text-decoration: none;
}

.fact-tags {
  grid-column: 1 / -1;
}

.contributors,
.handler-list {
  list-style: none;
  padding: 0;
}

.contributors {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr));
  gap: 14px 12px;
}

.contributors li,
.contributor,
.email {
  display: flex;
  align-items: center;
  gap: 8px;
}

.contributor,
.email,
.resource-link {
  color: inherit;
  font-weight: 500;
  text-decoration: none;
}

.email {
  color: var(--muted);
}

.initial {
  flex: none;
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  font-size: 0.875rem;
  font-weight: 650;
  background: rgba(var(--v-theme-primary), 0.14);
  color: color-mix(in srgb, rgb(var(--v-theme-primary)), currentColor 35%);
}

.contributors li:nth-child(3n + 2) .initial {
  background: rgba(var(--v-theme-success), 0.13);
  color: color-mix(in srgb, rgb(var(--v-theme-success)), currentColor 45%);
}

.contributors li:nth-child(3n) .initial {
  background: rgba(var(--v-theme-warning), 0.14);
  color: color-mix(in srgb, rgb(var(--v-theme-warning)), currentColor 45%);
}

.resource-links {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.resource-link {
  display: flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  padding: 8px 12px;
  border-radius: var(--astrbot-radius-control);
  background: var(--soft-bg);
  font-size: 0.875rem;
}

.resource-host {
  font-size: 0.8125rem;
  color: var(--muted);
  margin-inline-start: auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.fact-link:hover,
a.contributor:hover,
.email:hover,
.command-cell__toggle:hover,
.resource-link:hover {
  color: rgb(var(--v-theme-primary));
}

.resource-link:hover {
  background: rgba(var(--v-theme-primary), 0.08);
}

.handler-list:not(.handler-list--compact),
.handler-list--compact .handler-row {
  background: var(--soft-bg);
  border-radius: var(--astrbot-radius-menu);
}

.handler-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px;
}

.handler-list:not(.handler-list--compact) .handler-row + .handler-row {
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}

.handler-name {
  font-weight: 600;
  min-width: 0;
  flex: 0 0 min(32%, 300px);
  padding-inline-start: min(var(--indent, 0px), 14%);
}

.command-cell__toggle {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  text-align: start;
  color: inherit;
}

.handler-description {
  color: var(--muted);
  font-size: 0.875rem;
}

.handler-meta {
  display: inline-block;
  border-radius: 6px;
  font-size: 0.8125rem;
  padding: 2px 7px;
  font-weight: 500;
  background: rgba(var(--v-theme-primary), 0.09);
  color: color-mix(
    in srgb,
    rgb(var(--v-theme-primary)),
    rgb(var(--v-theme-on-surface)) 35%
  );
}

.handler-open {
  margin-inline-start: auto;
}

.handler-list--compact {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.handler-list--compact .handler-row {
  padding: 9px 14px;
  max-width: 100%;
  border-radius: var(--astrbot-radius-control);
}

.handler-list--compact .handler-name {
  flex: auto;
}

.permission-section {
  min-width: 0;
}

.permission-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.permission-header .section-title {
  margin-bottom: 0;
}

.permission-group + .permission-group {
  margin-top: 16px;
}

.permission-group-title {
  margin: 0 0 8px;
  font-size: 0.8125rem;
  font-weight: 500;
  color: var(--muted);
}

.permission-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 16px;
}

.permission-row + .permission-row {
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}

.permission-icon {
  margin-top: 2px;
  flex-shrink: 0;
}

.permission-body {
  min-width: 0;
  flex: 1;
}

.permission-name-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.permission-id {
  display: inline-block;
  margin-top: 4px;
  font-size: 0.75rem;
  color: var(--muted);
  user-select: all;
}

.permission-desc {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 0.875rem;
}

.permission-meta {
  margin: 4px 0 0;
  font-size: 0.8125rem;
}

.permission-denied {
  margin: 4px 0 0;
  font-size: 0.8125rem;
}

.permission-note {
  margin: 12px 0 0;
  color: var(--muted);
  font-size: 0.8125rem;
}

@container (min-width: 800px) {
  .plugin-info:has(.contributors) .resources .resource-link {
    width: 100%;
  }

  .plugin-info:has(.contributors):has(.resources) {
    grid-template-columns: minmax(0, 3fr) minmax(310px, 2fr);
  }
}

@container (max-width: 760px) {
  .plugin-facts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px 12px;
    padding: 16px;
  }

  .fact-platforms {
    grid-column: 1 / -1;
  }
}

@container (max-width: 550px) {
  .handler-row {
    flex-wrap: wrap;
    gap: 6px 12px;
  }

  .handler-name {
    flex-basis: 100%;
    padding-inline-start: 0;
  }

  .handler-list:not(.handler-list--compact) .handler-row {
    padding-inline-start: calc(16px + min(var(--indent, 0px), 25%));
  }
}

.docs-markdown {
  color: rgba(var(--v-theme-on-surface), 0.9);
}

.docs-markdown :deep(h1),
.docs-markdown :deep(h2),
.docs-markdown :deep(h3),
.docs-markdown :deep(h4),
.docs-markdown :deep(h5),
.docs-markdown :deep(h6) {
  scroll-margin-top: calc(var(--v-layout-top, 64px) + 24px);
}

@media (max-width: 700px) {
  .plugin-detail-page {
    padding-left: 16px;
    padding-right: 16px;
  }

  .plugin-summary {
    gap: 12px;
  }

  .plugin-summary__icon {
    width: 52px;
    height: 52px;
  }

  .plugin-summary__title {
    font-size: 1.25rem;
  }

  .detail-tabs .detail-tab {
    font-size: 0.875rem;
    padding-inline: 8px;
  }
}
</style>
