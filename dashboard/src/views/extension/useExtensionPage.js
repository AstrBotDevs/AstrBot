import { commandApi, pluginApi } from "@/api/v1";
import { pluginSidebarState } from "@/composables/usePluginSidebarItems";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { useCommonStore } from "@/stores/common";
import { resolveErrorMessage } from "@/utils/errorUtils";
import { getValidHashTab, replaceTabRoute } from "@/utils/hashRouteTabs.mjs";
import { getPlatformDisplayName } from "@/utils/platformUtils";
import { usePluginI18n } from "@/utils/pluginI18n";
import {
  hasPluginInstallLink,
  parsePluginInstallLink,
  PLUGIN_INSTALL_QUERY_KEYS,
} from "@/utils/pluginInstallLink.mjs";
import {
  DEFAULT_MARKET_UPDATED_WITHIN_DAYS,
  MARKET_UPDATED_WITHIN_PRESETS,
  MARKET_WINDOW_CUSTOM_INPUT,
  MS_PER_DAY,
  isMarketPluginReleasedBefore,
} from "@/utils/pluginFreshness.mjs";
import {
  buildSearchQuery,
  matchesPluginSearch,
  normalizeStr,
  toInitials,
  toPinyinText,
} from "@/utils/pluginSearch";
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

export const useExtensionPage = (initialTab = "installed") => {
  const commonStore = useCommonStore();
  const { t } = useI18n();
  const { tm } = useModuleI18n("features/extension");
  const { categoryName } = usePluginI18n();
  const router = useRouter();
  const route = useRoute();

  const getSelectedGitHubProxy = () => {
    if (typeof window === "undefined" || !window.localStorage) return "";
    return localStorage.getItem("githubProxyRadioValue") === "1"
      ? localStorage.getItem("selectedGitHubProxy") || ""
      : "";
  };

  // 检查指令冲突并提示
  const conflictDialog = reactive({
    show: false,
    count: 0,
  });
  const checkAndPromptConflicts = async () => {
    try {
      const res = await commandApi.list();
      if (res.data.status === "ok") {
        const conflicts = res.data.data.summary?.conflicts || 0;
        if (conflicts > 0) {
          conflictDialog.count = conflicts;
          conflictDialog.show = true;
        }
      }
    } catch (err) {
      console.debug("Failed to check command conflicts:", err);
    }
  };
  const handleConflictConfirm = () => {
    conflictDialog.show = false;
    void router.push({ name: "ExtensionComponents" });
  };

  const fileInput = ref(null);
  const validTabs = ["installed", "market", "mcp", "skills", "components"];
  const activeTab = ref(
    validTabs.includes(initialTab) ? initialTab : "installed",
  );
  const isValidTab = (tab) => validTabs.includes(tab);
  const getLocationHash = () => route.hash || "";
  const extractTabFromHash = (hash) => getValidHashTab(hash, validTabs);
  const syncTabFromHash = (hash) => {
    const tab = extractTabFromHash(hash);
    if (tab) {
      activeTab.value = tab;
      return true;
    }
    return false;
  };
  const extension_data = reactive({
    data: [],
    message: "",
  });

  const snack_message = ref("");
  const snack_show = ref(false);
  const snack_success = ref("success");
  const configDialog = ref(false);
  const configLoading = ref(false);
  const configLoadError = ref("");
  const configSubmitting = ref(false);
  const pluginConfigForm = ref(null);
  let configLoadGeneration = 0;
  const extension_config = reactive({
    metadata: null,
    config: {},
    i18n: {},
    log_level: null,
  });
  const canSaveConfig = computed(
    () =>
      configDialog.value &&
      !configLoading.value &&
      !configLoadError.value &&
      !!extension_config.metadata &&
      !configSubmitting.value,
  );
  const pluginLogLevelSaving = ref(false);
  const pluginMarketData = ref([]);
  const updateCheckGeneration = ref(0);
  const curr_namespace = ref("");
  const currentConfigPlugin = ref("");
  const updatingAll = ref(false);
  const updateAllError = ref("");
  const updateSubmitting = ref(false);

  const readmeDialog = reactive({
    show: false,
    pluginName: "",
    repoUrl: null,
  });

  const updateConfirmDialog = reactive({
    show: false,
    extensionName: "",
    failedDirName: null,
    force: false,
  });

  // 更新全部插件确认对话框
  const updateAllConfirmDialog = reactive({
    show: false,
  });

  // 插件更新日志对话框（复用 ReadmeDialog）
  const changelogDialog = reactive({
    show: false,
    pluginName: "",
    repoUrl: null,
  });

  const pluginSearch = ref("");
  const loading_ = ref(false);

  // 分页相关
  const currentPage = ref(1);

  // 危险插件确认对话框
  const dangerConfirmDialog = ref(false);
  const selectedDangerPlugin = ref(null);
  const selectedMarketInstallPlugin = ref(null);
  const marketInstallLink = ref(null);
  const installSubmitting = ref(false);
  const installUrlValidation = reactive({
    validating: false,
    status: "idle",
    message: "",
    version: "",
  });

  // 卸载插件确认对话框（列表模式用）
  const showUninstallDialog = ref(false);
  const uninstallTarget = ref(null);

  // 自定义插件源相关
  const showSourceDialog = ref(false);
  const showSourceManagerDialog = ref(false);
  const sourceName = ref("");
  const sourceUrl = ref("");
  const sourceResolving = ref(false);
  const sourceResolvedUrl = ref("");
  const sourceResolveVisible = ref(false);
  const sourceMarketMeta = ref(null);
  const customSources = ref([]);
  const selectedSource = ref(null);
  const showRemoveSourceDialog = ref(false);
  const sourceToRemove = ref(null);
  const editingSource = ref(false);
  const originalSourceUrl = ref("");
  const sourceBindingDialog = reactive({
    show: false,
    loading: false,
    saving: false,
    extension: null,
    candidates: [],
    selectedKey: "",
    pendingUpdate: null,
    validationSerial: 0,
  });

  // 插件市场相关
  const extension_url = ref("");
  const dialog = ref(false);
  const upload_file = ref(null);
  const uploadTab = ref("file");
  const showPluginFullName = ref(false);
  const marketSearch = ref("");
  const debouncedMarketSearch = ref("");
  const refreshingMarket = ref(false);
  const sortBy = ref("default"); // default, stars, downloads, author, updated
  const sortOrder = ref("desc"); // desc (降序) or asc (升序)
  const randomPluginNames = ref([]);
  const marketCategoryFilter = ref("");
  // Market entries older than this many days are hidden; 0 means all time.
  // The custom option switches the window to a user-picked start date.
  const marketUpdatedWithin = ref(DEFAULT_MARKET_UPDATED_WITHIN_DAYS);
  const marketUpdatedWithinOptions = MARKET_UPDATED_WITHIN_PRESETS;
  const marketCustomDate = ref("");

  // A ticking reference time keeps the preset cutoffs moving while the page
  // stays open; a computed alone would cache the moment it was first read.
  const marketNow = ref(Date.now());
  const marketNowTimer = setInterval(() => {
    marketNow.value = Date.now();
  }, 60 * 1000);

  // Entries matching the search box before the staleness filter runs, so the
  // category chips still report the size of the full result set.
  const searchedMarketPlugins = computed(() => {
    const query = buildSearchQuery(debouncedMarketSearch.value);
    if (!query) return pluginMarketData.value;

    return pluginMarketData.value.filter((plugin) =>
      matchesPluginSearch(plugin, query),
    );
  });

  // Absolute cutoff for the current filter; null when nothing is filtered.
  // The custom option reads the picked day directly, so it never drifts. A
  // future day cannot exclude anything, so it disables the filter instead of
  // being clamped to now (which would hide every plugin released before now).
  const marketCutoffAt = computed(() => {
    if (marketUpdatedWithin.value === MARKET_WINDOW_CUSTOM_INPUT) {
      const pickedAt = new Date(`${marketCustomDate.value}T00:00:00`).getTime();
      if (Number.isNaN(pickedAt)) return null;
      return pickedAt > marketNow.value ? null : pickedAt;
    }

    return marketUpdatedWithin.value > 0
      ? marketNow.value - marketUpdatedWithin.value * MS_PER_DAY
      : null;
  });

  const isOutsideMarketWindow = (plugin) =>
    isMarketPluginReleasedBefore(plugin, marketCutoffAt.value);

  // Pool for the random section: it follows the same rule as the list so a
  // filtered-out plugin cannot resurface there.
  const eligibleMarketPlugins = computed(() =>
    pluginMarketData.value.filter((plugin) => !isOutsideMarketWindow(plugin)),
  );

  const visibleMarketPlugins = computed(() =>
    searchedMarketPlugins.value.filter(
      (plugin) => !isOutsideMarketWindow(plugin),
    ),
  );

  // Entries the current window hides. The count follows the active search and
  // category so it matches the gap between the filter and the visible list.
  const hiddenMarketPlugins = computed(() => {
    const targetCategory = marketCategoryFilter.value;
    return searchedMarketPlugins.value.filter(
      (plugin) =>
        isOutsideMarketWindow(plugin) &&
        (!targetCategory || plugin.market_category?.id === targetCategory),
    );
  });

  const marketCategoryItems = computed(() => {
    const categories = new Map();

    for (const plugin of pluginMarketData.value) {
      const category = plugin.market_category;
      if (!category) continue;
      const item = categories.get(category.id);
      if (!item) {
        categories.set(category.id, {
          value: category.id,
          label: categoryName(category),
          order: category.order,
          count: 0,
        });
      }
    }

    for (const plugin of visibleMarketPlugins.value) {
      const category = plugin.market_category;
      const item = category && categories.get(category.id);
      if (item) item.count += 1;
    }

    return [
      {
        value: "",
        label: tm("market.categories.all"),
        count: visibleMarketPlugins.value.length,
      },
      ...[...categories.values()].sort((left, right) => left.order - right.order),
    ];
  });

  // 过滤要显示的插件
  const filteredExtensions = computed(() => {
    return Array.isArray(extension_data.data) ? extension_data.data : [];
  });

  const compareInstalledPluginNames = (left, right) =>
    normalizeStr(left?.name ?? "").localeCompare(
      normalizeStr(right?.name ?? ""),
      undefined,
      {
        sensitivity: "base",
      },
    );

  const compareInstalledFallback = (left, right) => {
    const reservedDiff =
      Number(!!left.plugin?.reserved) - Number(!!right.plugin?.reserved);
    if (reservedDiff !== 0) {
      return reservedDiff;
    }

    const nameCompare = compareInstalledPluginNames(left.plugin, right.plugin);
    return nameCompare !== 0 ? nameCompare : left.index - right.index;
  };

  const sortInstalledPlugins = (plugins) => {
    return plugins
      .map((plugin, index) => ({
        plugin,
        index,
      }))
      .sort(compareInstalledFallback)
      .map((item) => item.plugin);
  };

  // 通过搜索过滤插件
  const filteredPlugins = computed(() => {
    const query = buildSearchQuery(pluginSearch.value);
    const filtered = query
      ? filteredExtensions.value.filter((plugin) =>
          matchesPluginSearch(plugin, query),
        )
      : filteredExtensions.value;

    return sortInstalledPlugins(filtered);
  });

  // 过滤后的插件市场数据（带搜索）
  const filteredMarketPlugins = computed(() => {
    const targetCategory = marketCategoryFilter.value;
    if (!targetCategory) return visibleMarketPlugins.value;

    return visibleMarketPlugins.value.filter(
      (plugin) => plugin.market_category?.id === targetCategory,
    );
  });

  // 所有插件列表，推荐插件排在前面
  const sortedPlugins = computed(() => {
    let plugins = [...filteredMarketPlugins.value];

    // 根据排序选项排序
    if (sortBy.value === "stars") {
      // 按 star 数排序
      plugins.sort((a, b) => {
        const starsA = a.stars ?? 0;
        const starsB = b.stars ?? 0;
        return sortOrder.value === "desc" ? starsB - starsA : starsA - starsB;
      });
    } else if (sortBy.value === "downloads") {
      // 按下载量排序
      plugins.sort((a, b) => {
        const downloadsA = a.download_count ?? 0;
        const downloadsB = b.download_count ?? 0;
        return sortOrder.value === "desc"
          ? downloadsB - downloadsA
          : downloadsA - downloadsB;
      });
    } else if (sortBy.value === "author") {
      // 按作者名字典序排序
      plugins.sort((a, b) => {
        const authorA = (a.author ?? "").toLowerCase();
        const authorB = (b.author ?? "").toLowerCase();
        const result = authorA.localeCompare(authorB);
        return sortOrder.value === "desc" ? -result : result;
      });
    } else if (sortBy.value === "updated") {
      // 按更新时间排序
      plugins.sort((a, b) => {
        const dateA = a.updated_at ? new Date(a.updated_at).getTime() : 0;
        const dateB = b.updated_at ? new Date(b.updated_at).getTime() : 0;
        return sortOrder.value === "desc" ? dateB - dateA : dateA - dateB;
      });
    } else {
      // default: 推荐插件排在前面
      const pinned = plugins.filter((plugin) => plugin?.pinned);
      const notPinned = plugins.filter((plugin) => !plugin?.pinned);
      return [...pinned, ...notPinned];
    }

    return plugins;
  });

  const RANDOM_PLUGINS_COUNT = 3;

  const randomPlugins = computed(() => {
    const allPlugins = eligibleMarketPlugins.value;
    if (allPlugins.length === 0) return [];

    // Key by the unique market plugin key: metadata `name` is not unique and
    // would collapse same-named plugins into one entry.
    const pluginsByKey = new Map(
      allPlugins.map((plugin) => [getMarketPluginKey(plugin), plugin]),
    );
    const selected = randomPluginNames.value
      .map((key) => pluginsByKey.get(key))
      .filter(Boolean);

    if (selected.length > 0) {
      // A cutoff change can drop some saved picks; top the row back up from the
      // remaining eligible plugins so it never shrinks below the usual count.
      const selectedKeys = new Set(selected.map(getMarketPluginKey));
      const fillers = allPlugins
        .filter((plugin) => !selectedKeys.has(getMarketPluginKey(plugin)))
        .slice(0, Math.max(0, RANDOM_PLUGINS_COUNT - selected.length));
      return [...selected, ...fillers];
    }

    return allPlugins.slice(
      0,
      Math.min(RANDOM_PLUGINS_COUNT, allPlugins.length),
    );
  });

  const shufflePlugins = (plugins) => {
    const shuffled = [...plugins];
    for (let i = shuffled.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1));
      [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
    }
    return shuffled;
  };

  const refreshRandomPlugins = () => {
    const shuffled = shufflePlugins(eligibleMarketPlugins.value);
    randomPluginNames.value = shuffled
      .slice(0, Math.min(RANDOM_PLUGINS_COUNT, shuffled.length))
      .map((plugin) => getMarketPluginKey(plugin));
  };

  // 分页计算属性
  const displayItemsPerPage = 9; // 固定每页显示9个卡片（3行）

  const totalPages = computed(() => {
    return Math.ceil(sortedPlugins.value.length / displayItemsPerPage);
  });

  const paginatedPlugins = computed(() => {
    const start = (currentPage.value - 1) * displayItemsPerPage;
    const end = start + displayItemsPerPage;
    return sortedPlugins.value.slice(start, end);
  });

  const updatableExtensions = computed(() =>
    filteredExtensions.value.filter(
      (ext) => ext.has_update && !(ext.failed && ext.install_source?.implicit),
    ),
  );

  // 方法
  const toast = (message, success) => {
    snack_message.value = message;
    snack_show.value = true;
    snack_success.value = success;
  };

  const getExtensions = async ({ withLoading = true } = {}) => {
    if (withLoading) {
      loading_.value = true;
    }
    try {
      const res = await pluginApi.list();
      Object.assign(extension_data, res.data);

      // 同步插件数据到侧边栏共享状态
      pluginSidebarState.plugins = res.data?.data || [];

      if (pluginMarketData.value.length > 0) {
        checkAlreadyInstalled();
        await checkUpdate();
      }
    } catch (err) {
      toast(err, "error");
    } finally {
      if (withLoading) {
        loading_.value = false;
      }
    }
  };

  const reloadFailedPlugin = async (dirName) => {
    if (!dirName) return;

    try {
      const res = await pluginApi.reloadFailed(dirName);
      if (res.data.status === "error") {
        toast(res.data.message || tm("messages.reloadFailed"), "error");
        await getExtensions({ withLoading: false });
        return;
      }
      toast(res.data.message || tm("messages.reloadSuccess"), "success");
      await getExtensions();
    } catch (err) {
      toast(resolveErrorMessage(err, tm("messages.reloadFailed")), "error");
    }
  };

  const requestUninstall = (target) => {
    if (!target?.id || !target?.kind) return;
    uninstallTarget.value = target;
    showUninstallDialog.value = true;
  };

  const uninstall = async (
    target,
    { deleteConfig = false, deleteData = false, skipConfirm = false } = {},
  ) => {
    if (!target?.id || !target?.kind) return;

    if (!skipConfirm) {
      requestUninstall(target);
      return;
    }

    const isFailed = target.kind === "failed";
    const options = {
      delete_config: deleteConfig,
      delete_data: deleteData,
    };

    toast(`${tm("messages.uninstalling")} ${target.id}`, "primary");

    try {
      const res = isFailed
        ? await pluginApi.uninstallFailed(target.id, options)
        : await pluginApi.uninstall(target.id, options);
      if (res.data.status === "error") {
        toast(res.data.message, "error");
        return;
      }
      if (!isFailed) {
        Object.assign(extension_data, res.data);
      }
      toast(res.data.message, "success");
      await getExtensions();
    } catch (err) {
      toast(resolveErrorMessage(err, tm("messages.operationFailed")), "error");
    }
  };

  const requestUninstallPlugin = (name) => {
    if (!name) return;
    uninstall({ kind: "normal", id: name }, { skipConfirm: false });
  };

  const normalizeInstallUrl = (value) =>
    String(value || "")
      .trim()
      .replace(/\/+$/, "");

  const isGithubArchiveUrl = (value) => {
    const url = normalizeInstallUrl(value);
    return (
      /^(?:https?:\/\/(?:www\.)?)?github\.com\/[^/\s]+\/[^/\s]+(?:\.git)?(?:\/tree\/[^\s]+)?$/i.test(
        url,
      ) || /^[^/:\s]+\/[^/\s]+(?:\.git)?$/i.test(url)
    );
  };

  const isGitCloneUrl = (value) => {
    const url = normalizeInstallUrl(value);
    if (/^git@[A-Za-z0-9.-]+:[^?#\s]+$/i.test(url)) return true;
    let parsed;
    try {
      parsed = new URL(
        /^(?:https?|ssh):\/\//i.test(url) ? url : `https://${url}`,
      );
    } catch {
      return false;
    }
    if (!["http:", "https:", "ssh:"].includes(parsed.protocol)) return false;
    if (!parsed.hostname || parsed.search || parsed.hash) return false;
    if (
      ["github.com", "www.github.com"].includes(parsed.hostname.toLowerCase()) &&
      ["http:", "https:"].includes(parsed.protocol)
    ) {
      return false;
    }
    if (["http:", "https:"].includes(parsed.protocol) && parsed.username) {
      return false;
    }
    const parts = parsed.pathname.split("/").filter(Boolean);
    return parts.length >= 2 && !parts.at(-1).toLowerCase().endsWith(".zip");
  };

  const isRepositoryUrl = (value) =>
    isGithubArchiveUrl(value) || isGitCloneUrl(value);

  const getRepositoryProxy = (value) =>
    isGithubArchiveUrl(value) ? getSelectedGitHubProxy() : "";

  const normalizeRegistryUrl = (value) =>
    String(value || "")
      .trim()
      .replace(/\/+$/, "");

  const getMarketPluginId = (plugin) => {
    return String(plugin?.market_plugin_id || "").trim();
  };

  // Unique identity for a market entry. Metadata `name` alone is not unique —
  // different authors can publish plugins with the same name — so fall back to
  // repo and finally name for legacy registry entries without an explicit id.
  const getMarketPluginKey = (plugin) => {
    return (
      getMarketPluginId(plugin) ||
      String(plugin?.repo || "").trim() ||
      String(plugin?.name || "").trim()
    );
  };

  const getMarketInstallSourcePayload = () => {
    const plugin = selectedMarketInstallPlugin.value;
    if (
      !plugin ||
      normalizeInstallUrl(plugin.repo) !==
        normalizeInstallUrl(extension_url.value)
    ) {
      return {};
    }

    return {
      install_method: "market",
      registry_url: marketInstallLink.value
        ? marketInstallLink.value.registryUrl
        : selectedSource.value || null,
      market_plugin_id: getMarketPluginId(plugin),
    };
  };

  const getInstalledExtension = (extensionName, failedDirName = null) =>
    filteredExtensions.value.find((extension) =>
      failedDirName
        ? extension.failed && extension.root_dir_name === failedDirName
        : !extension.failed && extension.name === extensionName,
    ) || null;

  const findMarketPluginForExtension = (extension) => {
    if (!extension) return null;
    const source = extension.install_source || {};
    // Implicit records (legacy plugins installed before source persistence)
    // still carry the plugin repo, so resolve them against the default market
    // instead of treating them as unmatchable.
    if (source.install_method !== "market") {
      return null;
    }
    if (extension.update_market_plugin) {
      return extension.update_market_plugin;
    }
    const repo = normalizeInstallUrl(extension.repo).toLowerCase();

    if (repo) {
      return (
        pluginMarketData.value.find(
          (plugin) => normalizeInstallUrl(plugin?.repo).toLowerCase() === repo,
        ) || null
      );
    }

    return (
      pluginMarketData.value.find((plugin) => plugin.name === extension.name) ||
      null
    );
  };

  const getUpdateDownloadUrl = (extension) =>
    String(findMarketPluginForExtension(extension)?.download_url || "").trim();

  const buildMarketPluginLookup = (plugins) => {
    const byIdentifier = new Map();
    const byRepo = new Map();
    const byName = new Map();

    plugins.forEach((plugin) => {
      const identifier = getMarketPluginId(plugin);
      if (identifier) {
        byIdentifier.set(identifier, plugin);
      }
      if (plugin.repo) {
        byRepo.set(normalizeInstallUrl(plugin.repo).toLowerCase(), plugin);
      }
      byName.set(normalizeStr(plugin.name), plugin);
    });

    return { byIdentifier, byRepo, byName };
  };

  const checkUpdate = async () => {
    // Overlapping checks are possible (market refresh, source switch, plugin
    // operations). A newer check supersedes this one, and applying this one's
    // older market snapshot afterwards would restore stale update flags.
    updateCheckGeneration.value += 1;
    const generation = updateCheckGeneration.value;
    const sourcePlugins = new Map();

    filteredExtensions.value.forEach((extension) => {
      extension.online_version = "";
      extension.has_update = false;
      extension.update_market_plugin = null;

      const source = extension.install_source;
      // Implicit records (legacy plugins with no persisted install source)
      // resolve to the default registry, so keep them in the update check
      // instead of skipping them entirely.
      if (
        !extension.updates_enabled ||
        !source ||
        source.install_method !== "market"
      ) {
        return;
      }

      const registryUrl = normalizeRegistryUrl(source.registry_url);
      if (!sourcePlugins.has(registryUrl)) {
        sourcePlugins.set(registryUrl, []);
      }
      sourcePlugins.get(registryUrl).push(extension);
    });

    await Promise.all(
      [...sourcePlugins.entries()].map(async ([registryUrl, extensions]) => {
        let marketPlugins = [];
        try {
          marketPlugins =
            registryUrl === normalizeRegistryUrl(selectedSource.value)
              ? pluginMarketData.value
              : await commonStore.getPluginCollections(
                  false,
                  registryUrl || null,
                );
        } catch (error) {
          console.warn("Failed to load plugin source for update check:", error);
          return;
        }

        // Drop checks that were superseded while the market data was loading.
        if (generation !== updateCheckGeneration.value) {
          return;
        }

        const lookup = buildMarketPluginLookup(marketPlugins);
        extensions.forEach((extension) => {
          const source = extension.install_source || {};
          const sourceIdentifier = String(source.market_plugin_id || "").trim();
          const sourceRepo = normalizeInstallUrl(source.repo).toLowerCase();
          const normalizedExtensionName = normalizeStr(
            extension.marketplace_name,
          );
          const matchedPlugin =
            (sourceIdentifier && lookup.byIdentifier.get(sourceIdentifier)) ||
            (sourceRepo && lookup.byRepo.get(sourceRepo)) ||
            lookup.byName.get(normalizedExtensionName);

          if (!matchedPlugin) {
            return;
          }

          extension.update_market_plugin = matchedPlugin;
          const localVersion = String(extension.version || "").trim();
          const onlineVersion = String(matchedPlugin.version || "").trim();
          const isKnownVersion =
            /^v?\d+/.test(localVersion) &&
            /^v?\d+/.test(onlineVersion) &&
            onlineVersion !== tm("status.unknown");
          const versionCompare = isKnownVersion
            ? compareVersions(localVersion, onlineVersion)
            : 0;

          extension.online_version = onlineVersion;
          extension.has_update =
            isKnownVersion &&
            (versionCompare < 0 ||
              (versionCompare === 0 &&
                localVersion.includes("-") &&
                !onlineVersion.includes("-")));
        });
      }),
    );
  };

  const uninstallExtension = async (
    extensionName,
    optionsOrSkipConfirm = false,
    failedDirName = null,
  ) => {
    if (!extensionName) return;

    return uninstall(
      {
        kind: failedDirName ? "failed" : "normal",
        id: failedDirName || extensionName,
      },
      typeof optionsOrSkipConfirm === "boolean"
        ? { skipConfirm: optionsOrSkipConfirm }
        : { ...optionsOrSkipConfirm, skipConfirm: true },
    );
  };

  // 处理卸载确认对话框的确认事件
  const handleUninstallConfirm = async (options) => {
    const target = uninstallTarget.value;
    if (!target) return;

    try {
      await uninstall(target, { ...(options || {}), skipConfirm: true });
    } finally {
      uninstallTarget.value = null;
      showUninstallDialog.value = false;
    }
  };

  const buildUpdateContext = (ext) => {
    const source = ext?.install_source || null;
    const installMethod = String(source?.install_method || "")
      .trim()
      .toLowerCase();
    const repoUrl = normalizeInstallUrl(ext?.repo || source?.repo);
    const needsSourceSelection =
      Boolean(ext) &&
      (!source ||
        source.implicit === true ||
        !["market", "repository"].includes(installMethod));

    return { source, installMethod, repoUrl, needsSourceSelection };
  };

  const updateExtension = async (extensionName, options = {}) => {
    if (updatingAll.value || updateSubmitting.value) return;
    const ext = getInstalledExtension(extensionName, options.failedDirName);
    if (!ext) return;

    const failedDirName = ext.failed ? ext.root_dir_name : null;
    const { repoUrl, needsSourceSelection } = buildUpdateContext(ext);
    if (needsSourceSelection && !options.skipSourceCheck) {
      if (!repoUrl) {
        toast(tm("messages.updateDisabled"), "info");
        return;
      }
      await openPluginSourceBindingDialog(ext, {
        pendingUpdate: { extensionName, failedDirName },
      });
      return;
    }

    if (ext.updates_enabled === false && !repoUrl) {
      toast(
        ext.update_disabled_reason || tm("messages.updateDisabled"),
        "info",
      );
      return;
    }

    updateConfirmDialog.extensionName = extensionName;
    updateConfirmDialog.failedDirName = failedDirName;
    updateConfirmDialog.force = !ext.has_update;
    updateConfirmDialog.show = true;
  };

  const confirmUpdatePlugin = async () => {
    const ext = selectedUpdateExtension.value;
    if (
      !updateConfirmDialog.show ||
      updateSubmitting.value ||
      updatingAll.value ||
      !ext
    ) return;

    updateSubmitting.value = true;
    try {
      const res = await pluginApi.update(ext.failed ? ext.root_dir_name : ext.name, {
        proxy: getUpdateDownloadUrl(ext)
          ? ""
          : getRepositoryProxy(ext.repo || ext.install_source?.repo),
      });

      if (res.data.status === "error") {
        toast(res.data.message || tm("messages.operationFailed"), "error");
        await getExtensions({ withLoading: false });
        return;
      }

      toast(res.data.message || tm("messages.updateSuccess"), "success");
      updateConfirmDialog.show = false;
      await getExtensions({ withLoading: false });
    } catch (err) {
      toast(resolveErrorMessage(err, tm("messages.operationFailed")), "error");
    } finally {
      updateSubmitting.value = false;
    }
  };

  const showUpdateAllConfirm = () => {
    if (updatingAll.value || updateSubmitting.value) return;
    if (updatableExtensions.value.length === 0) {
      toast(tm("messages.noUpdatesAvailable"), "info");
      return;
    }
    updateAllError.value = "";
    updateAllConfirmDialog.show = true;
  };

  const updateAllExtensions = async () => {
    if (
      !updateAllConfirmDialog.show ||
      updatingAll.value ||
      updateSubmitting.value
    ) return;
    const targets = updatableExtensions.value;
    if (targets.length === 0) return;

    updatingAll.value = true;
    updateAllError.value = "";
    try {
      const res = await pluginApi.updateMany({
        plugin_ids: targets.map((ext) => ext.failed ? ext.root_dir_name : ext.name),
        proxy: getSelectedGitHubProxy(),
      });

      if (res.data.status === "error") {
        updateAllError.value = res.data.message ||
          tm("messages.updateAllFailed", {
            failed: targets.length,
            total: targets.length,
          });
        return;
      }

      const results = res.data.data?.results || [];
      const failures = results.filter((result) => result.status !== "ok");
      if (failures.length === 0) {
        toast(tm("messages.updateAllSuccess"), "success");
        updateAllConfirmDialog.show = false;
      } else {
        const summary = tm("messages.updateAllFailed", {
          failed: failures.length,
          total: targets.length,
        });
        const details = failures.map(
          (failure) => `${failure.name}: ${failure.message}`,
        );
        updateAllError.value = [summary, ...details].join("\n");
      }
      await getExtensions({ withLoading: false });
    } catch (err) {
      updateAllError.value = resolveErrorMessage(
        err,
        tm("messages.operationFailed"),
      );
    } finally {
      updatingAll.value = false;
    }
  };

  const pluginOn = async (extension) => {
    const previousActivated = extension.activated;
    extension.activated = true;
    try {
      const res = await pluginApi.setEnabled(extension.name, true);
      if (res.data.status === "error") {
        extension.activated = previousActivated;
        toast(res.data.message, "error");
        await getExtensions({ withLoading: false });
        return;
      }
      toast(res.data.message, "success");
      await getExtensions();

      await checkAndPromptConflicts();
    } catch (err) {
      extension.activated = previousActivated;
      toast(err, "error");
    }
  };

  const pluginOff = async (extension) => {
    const previousActivated = extension.activated;
    extension.activated = false;
    try {
      const res = await pluginApi.setEnabled(extension.name, false);
      if (res.data.status === "error") {
        extension.activated = previousActivated;
        toast(res.data.message, "error");
        return;
      }
      toast(res.data.message, "success");
      await getExtensions();
    } catch (err) {
      extension.activated = previousActivated;
      toast(err, "error");
    }
  };

  const openExtensionConfig = async (extension_name) => {
    if (configSubmitting.value) return;
    // A plugin can be reopened or reloaded for a locale change before its last read finishes.
    const generation = ++configLoadGeneration;
    configLoading.value = true;
    configLoadError.value = "";
    curr_namespace.value = extension_name;
    currentConfigPlugin.value = extension_name;
    extension_config.metadata = null;
    extension_config.config = {};
    extension_config.i18n = {};
    extension_config.log_level = null;
    configDialog.value = true;
    try {
      const res = await pluginApi.config(extension_name);
      if (generation !== configLoadGeneration || !configDialog.value) return;
      if (res.data.status !== "ok") {
        configLoadError.value =
          res.data.message || tm("messages.operationFailed");
        return;
      }
      extension_config.metadata = res.data.data.metadata;
      extension_config.config = res.data.data.config;
      extension_config.i18n = res.data.data.i18n || {};
      extension_config.log_level = res.data.data.log_level ?? null;
    } catch (err) {
      if (generation === configLoadGeneration && configDialog.value) {
        configLoadError.value = resolveErrorMessage(
          err,
          tm("messages.operationFailed"),
        );
      }
    } finally {
      if (generation === configLoadGeneration) configLoading.value = false;
    }
  };

  const updatePluginLogLevel = async (level) => {
    if (pluginLogLevelSaving.value) return;
    const pluginName = curr_namespace.value;
    const previous = extension_config.log_level;
    extension_config.log_level = level;
    pluginLogLevelSaving.value = true;
    try {
      const res = await pluginApi.updateLogLevel(pluginName, level);
      if (res.data.status === "ok") {
        const serverLevel = res.data.data?.log_level;
        // Preserve null as "follow global" and only skip synchronization
        // when an older server does not return the field.
        if (
          curr_namespace.value === pluginName &&
          serverLevel !== undefined
        ) {
          extension_config.log_level = serverLevel;
        }
        toast(tm("messages.logLevelUpdated"), "success");
      } else {
        // Roll back the optimistic update, unless the dialog has already
        // been switched to another plugin.
        if (curr_namespace.value === pluginName) {
          extension_config.log_level = previous;
        }
        toast(res.data.message || tm("messages.operationFailed"), "error");
      }
    } catch (err) {
      if (curr_namespace.value === pluginName) {
        extension_config.log_level = previous;
      }
      toast(err, "error");
    } finally {
      pluginLogLevelSaving.value = false;
    }
  };

  const updateConfig = async () => {
    if (!canSaveConfig.value) return;
    configSubmitting.value = true;
    try {
      if (pluginConfigForm.value && !(await pluginConfigForm.value.validate()).valid) return;
      const res = await pluginApi.updateConfig(
        curr_namespace.value,
        extension_config.config,
      );
      if (res.data.status !== "ok") {
        toast(res.data.message || tm("messages.operationFailed"), "error");
        return;
      }

      toast(res.data.message, "success");
      configDialog.value = false;
      currentConfigPlugin.value = "";
      extension_config.metadata = null;
      extension_config.config = {};
      extension_config.i18n = {};
      extension_config.log_level = null;
      await getExtensions({ withLoading: false });
    } catch (err) {
      const errMsg = resolveErrorMessage(err, tm("messages.operationFailed"));
      toast(errMsg, "error");
    } finally {
      configSubmitting.value = false;
    }
  };

  const showPluginInfo = (plugin) => {
    if (!plugin?.name) return;
    router.push({
      name: "ExtensionDetails",
      params: { pluginId: plugin.name },
      hash: "#plugin-components",
    });
  };

  const reloadPlugin = async (plugin_name) => {
    try {
      const res = await pluginApi.reload(plugin_name);
      if (res.data.status === "error") {
        toast(res.data.message || tm("messages.reloadFailed"), "error");
        await getExtensions({ withLoading: false });
        return;
      }
      toast(tm("messages.reloadSuccess"), "success");
      await getExtensions();
    } catch (err) {
      toast(resolveErrorMessage(err, tm("messages.reloadFailed")), "error");
    }
  };

  const viewReadme = (plugin) => {
    readmeDialog.pluginName = plugin.name;
    readmeDialog.repoUrl = plugin.repo;
    readmeDialog.show = true;
  };

  // 查看更新日志
  const viewChangelog = (plugin) => {
    changelogDialog.pluginName = plugin.name;
    changelogDialog.repoUrl = plugin.repo;
    changelogDialog.show = true;
  };

  const resetInstallDialogState = () => {
    marketInstallLink.value = null;
    selectedMarketInstallPlugin.value = null;
    extension_url.value = "";
    upload_file.value = null;
    uploadTab.value = "file";
  };

  const openInstallDialog = () => {
    resetInstallDialogState();
    dialog.value = true;
  };

  const closeInstallDialog = () => {
    dialog.value = false;
    resetInstallDialogState();
  };

  const selectedInstallDownloadUrl = computed(() => {
    const plugin = selectedMarketInstallPlugin.value;
    const downloadUrl = String(plugin?.download_url || "").trim();
    if (!downloadUrl) return "";
    if (
      normalizeInstallUrl(plugin?.repo) !==
      normalizeInstallUrl(extension_url.value)
    ) {
      return "";
    }
    return downloadUrl;
  });

  const selectedInstallSourceUrl = computed(
    () =>
      selectedInstallDownloadUrl.value ||
      String(extension_url.value || "").trim(),
  );

  const installUsesRepositorySource = computed(
    () =>
      !selectedInstallDownloadUrl.value && isRepositoryUrl(extension_url.value),
  );

  const installUsesGithubArchiveSource = computed(
    () =>
      !selectedInstallDownloadUrl.value &&
      isGithubArchiveUrl(extension_url.value),
  );

  const resetInstallUrlValidation = () => {
    installUrlValidation.validating = false;
    installUrlValidation.status = "idle";
    installUrlValidation.message = "";
    installUrlValidation.version = "";
  };

  const validatePluginRepo = async (payload) => {
    const res = await pluginApi.validateRepo(payload);
    if (res.data.status === "error") {
      throw new Error(res.data.message || tm("messages.pluginValidateFailed"));
    }
    return {
      data: res.data.data || {},
      message: res.data.message || tm("messages.pluginValidateSuccess"),
    };
  };

  const buildInstallRepoValidationPayload = () => {
    const url = String(extension_url.value || "").trim();
    if (!url) {
      return null;
    }
    return {
      url,
      proxy: getRepositoryProxy(url),
    };
  };

  // 为表格视图创建一个处理安装插件的函数
  const handleInstallPlugin = async (plugin) => {
    if (
      plugin.astrbot_version_supported !== false &&
      plugin.tags?.includes("danger")
    ) {
      dialog.value = false;
      selectedDangerPlugin.value = plugin;
      dangerConfirmDialog.value = true;
    } else {
      selectedMarketInstallPlugin.value = plugin;
      extension_url.value = plugin.repo;
      upload_file.value = null;
      dialog.value = true;
      uploadTab.value = "url";
    }
  };

  // 确认安装危险插件
  const confirmDangerInstall = () => {
    if (selectedDangerPlugin.value) {
      selectedMarketInstallPlugin.value = selectedDangerPlugin.value;
      extension_url.value = selectedDangerPlugin.value.repo;
      upload_file.value = null;
      dialog.value = true;
      uploadTab.value = "url";
    }
    dangerConfirmDialog.value = false;
    selectedDangerPlugin.value = null;
  };

  // 取消安装危险插件
  const cancelDangerInstall = () => {
    dangerConfirmDialog.value = false;
    selectedDangerPlugin.value = null;
    if (marketInstallLink.value) closeInstallDialog();
  };

  const resolveMarketInstallLink = async (addSource = false) => {
    const request = marketInstallLink.value;
    if (!request || request.loading) return;

    const { pluginId } = request;
    let registryUrl = request.registryUrl;
    const fallback = tm("messages.sourceResolveFailed");
    request.loading = true;
    request.error = "";

    try {
      if (registryUrl) {
        const { data } = await pluginApi.sources();
        if (data.status !== "ok") throw new Error(data.message || fallback);
        if (marketInstallLink.value !== request) return;
        customSources.value = data.data?.sources || [];
        if (normalizeRegistryUrl(data.data?.default_registry_url) === registryUrl) {
          registryUrl = null;
          request.registryUrl = null;
          request.needsSource = false;
        } else {
          request.needsSource = !customSources.value.some(
            (source) => normalizeRegistryUrl(source?.url || source) === registryUrl,
          );
          if (request.needsSource && !addSource) return;
        }
      }

      const plugins = await commonStore.getPluginCollections(true, registryUrl);
      if (marketInstallLink.value !== request) return;
      const plugin = plugins.find((item) => getMarketPluginId(item) === pluginId);
      if (!plugin?.repo) throw new Error(tm("dialogs.install.marketPluginNotFound"));

      let logo = plugin.logo;
      if (registryUrl && logo) {
        try {
          const logoUrl = new URL(logo, registryUrl);
          logo = logoUrl.protocol === "https:" ? logoUrl.href : "";
        } catch {
          logo = "";
        }
      }

      if (request.needsSource) {
        request.saving = true;
        const { data } = await pluginApi.createSource({
          name: new URL(registryUrl).hostname,
          url: registryUrl,
        });
        if (data.status !== "ok") throw new Error(data.message || fallback);
        if (marketInstallLink.value !== request) return;
        customSources.value = data.data?.sources || [];
        request.needsSource = false;
        toast(tm("market.sourceAdded"), "success");
      }

      await handleInstallPlugin({ ...plugin, logo });
    } catch (error) {
      request.error = resolveErrorMessage(error, fallback);
    } finally {
      request.loading = false;
      request.saving = false;
    }
  };

  watch(
    [() => route.fullPath, installSubmitting],
    async () => {
      if (installSubmitting.value || !hasPluginInstallLink(route)) return;
      const { path, hash } = route;
      const link = parsePluginInstallLink(route.query);
      const query = { ...route.query };
      for (const key of PLUGIN_INSTALL_QUERY_KEYS) delete query[key];
      if (await router.replace({ path, query, hash }) || route.path !== path) return;
      if (link.error) {
        closeInstallDialog();
        toast(tm(link.error), "error");
        return;
      }

      resetInstallDialogState();
      resetInstallUrlValidation();
      cancelDangerInstall();
      if (link.repository) {
        extension_url.value = link.repository;
        uploadTab.value = "url";
      } else {
        marketInstallLink.value = {
          pluginId: link.pluginId,
          registryUrl: link.registryUrl,
          needsSource: false,
          loading: false,
          saving: false,
          error: "",
        };
      }
      dialog.value = true;
      if (marketInstallLink.value) await resolveMarketInstallLink();
    },
    { immediate: true },
  );

  // 自定义插件源管理方法
  const loadCustomSources = async () => {
    try {
      const res = await pluginApi.sources();
      if (res.data.status === "ok") {
        customSources.value = res.data.data?.sources || res.data.data || [];
      } else {
        toast(res.data.message, "error");
      }
    } catch (e) {
      console.warn("Failed to load custom sources:", e);
      customSources.value = [];
    }

    // 加载当前选中的插件源
    const currentSource = localStorage.getItem("selectedPluginSource");
    if (currentSource) {
      selectedSource.value = currentSource;
    }
  };

  const saveCustomSources = async () => {
    try {
      const res = await pluginApi.replaceSources(customSources.value);
      if (res.data.status !== "ok") {
        toast(res.data.message, "error");
      }
    } catch (e) {
      toast(e, "error");
    }
  };

  const addCustomSource = () => {
    showSourceManagerDialog.value = false;
    editingSource.value = false;
    originalSourceUrl.value = "";
    sourceName.value = "";
    sourceUrl.value = "";
    sourceResolvedUrl.value = "";
    sourceResolveVisible.value = false;
    sourceMarketMeta.value = null;
    sourceResolving.value = false;
    showSourceDialog.value = true;
  };

  const openSourceManagerDialog = async () => {
    await loadCustomSources();
    showSourceManagerDialog.value = true;
  };

  const selectPluginSource = (sourceUrl) => {
    selectedSource.value = sourceUrl;
    if (sourceUrl) {
      localStorage.setItem("selectedPluginSource", sourceUrl);
    } else {
      localStorage.removeItem("selectedPluginSource");
    }
    // 重新加载插件市场数据
    refreshPluginMarket();
  };

  const sourceResolveCurrent = computed(
    () =>
      Boolean(sourceResolvedUrl.value) &&
      normalizeRegistryUrl(sourceResolvedUrl.value) ===
        normalizeRegistryUrl(sourceUrl.value),
  );

  const validateSourceBindingRepoCandidate = async (candidate) => {
    if (!candidate || candidate.install_method !== "repository") {
      return;
    }
    if (candidate.validation_status === "loading") {
      return;
    }

    const serial = ++sourceBindingDialog.validationSerial;
    candidate.validation_status = "loading";
    candidate.validation_message = "";
    candidate.version = "";
    try {
      const { data, message } = await validatePluginRepo({
        url: candidate.repo,
        proxy: getRepositoryProxy(candidate.repo),
      });
      if (serial !== sourceBindingDialog.validationSerial) {
        return;
      }
      candidate.version = data.version || tm("status.unknown");
      candidate.validation_status = "valid";
      candidate.validation_message = message;
      candidate.metadata = data;
    } catch (error) {
      if (serial !== sourceBindingDialog.validationSerial) {
        return;
      }
      candidate.version = tm("status.unknown");
      candidate.validation_status = "error";
      candidate.validation_message = resolveErrorMessage(
        error,
        tm("messages.pluginValidateFailed"),
      );
    }
  };

  const resolvePluginSourceCandidates = async (extension) => {
    const extensionRepo = normalizeInstallUrl(
      extension.repo || extension.install_source?.repo,
    ).toLowerCase();
    if (!extensionRepo) {
      return { candidates: [], selectedKey: "" };
    }

    await loadCustomSources();
    const sources = [
      { name: tm("market.defaultSource"), url: null },
      ...customSources.value.map((source) => ({
        name: source.name,
        url: source.url,
      })),
    ];
    const currentMarketPluginId = String(
      extension.install_source?.market_plugin_id || "",
    ).trim();
    const currentRegistryUrl = normalizeRegistryUrl(
      extension.install_source?.registry_url,
    );
    const currentInstallMethod = String(
      extension.install_source?.install_method || "",
    )
      .trim()
      .toLowerCase();
    const seen = new Set();
    const candidates = [];

    for (const source of sources) {
      let marketPlugins = [];
      try {
        marketPlugins = await commonStore.getPluginCollections(
          false,
          source.url || null,
        );
      } catch (error) {
        console.warn("Failed to load plugin source for binding:", error);
        continue;
      }

      marketPlugins.forEach((plugin) => {
        const marketPluginId = getMarketPluginId(plugin);
        const pluginRepo = normalizeInstallUrl(plugin.repo).toLowerCase();
        if (!marketPluginId || !pluginRepo || pluginRepo !== extensionRepo) {
          return;
        }
        if (
          currentMarketPluginId &&
          marketPluginId !== currentMarketPluginId
        ) {
          return;
        }

        const registryUrl = normalizeRegistryUrl(source.url);
        const key = `${registryUrl}|${marketPluginId}|${pluginRepo}`;
        if (seen.has(key)) {
          return;
        }
        seen.add(key);
        candidates.push({
          key,
          install_method: "market",
          registry_url: registryUrl || null,
          registry_name: source.name,
          market_plugin_id: marketPluginId,
          repo: plugin.repo,
          download_url: plugin.download_url || "",
          version: plugin.version || tm("status.unknown"),
          validation_status: "valid",
          validation_message: "",
        });
      });
    }

    candidates.push({
      key: `repository||${extensionRepo}`,
      install_method: "repository",
      registry_url: null,
      registry_name: tm("dialogs.sourceBinding.repoOption"),
      market_plugin_id: "",
      repo: extension.repo || extension.install_source?.repo,
      download_url: "",
      version: "",
      validation_status: "idle",
      validation_message: "",
    });

    const currentCandidate =
      currentInstallMethod === "repository"
        ? candidates.find(
            (candidate) =>
              candidate.install_method === "repository" &&
              normalizeInstallUrl(candidate.repo).toLowerCase() === extensionRepo,
          )
        : candidates.find((candidate) => {
            return (
              candidate.install_method === "market" &&
              normalizeRegistryUrl(candidate.registry_url) ===
                currentRegistryUrl &&
              (!currentMarketPluginId ||
                candidate.market_plugin_id === currentMarketPluginId) &&
              normalizeInstallUrl(candidate.repo).toLowerCase() === extensionRepo
            );
          });

    return {
      candidates,
      selectedKey: currentCandidate?.key || candidates[0]?.key || "",
    };
  };

  const openPluginSourceBindingDialog = async (extension, options = {}) => {
    if (!extension) return;
    sourceBindingDialog.show = true;
    sourceBindingDialog.loading = true;
    sourceBindingDialog.saving = false;
    sourceBindingDialog.extension = extension;
    sourceBindingDialog.candidates = [];
    sourceBindingDialog.selectedKey = "";
    sourceBindingDialog.pendingUpdate = options.pendingUpdate || null;

    try {
      const { candidates, selectedKey } =
        await resolvePluginSourceCandidates(extension);
      sourceBindingDialog.candidates = candidates;
      sourceBindingDialog.selectedKey = selectedKey;
    } finally {
      sourceBindingDialog.loading = false;
    }
    const selectedCandidate = sourceBindingDialog.candidates.find(
      (item) => item.key === sourceBindingDialog.selectedKey,
    );
    if (selectedCandidate?.install_method === "repository") {
      void validateSourceBindingRepoCandidate(selectedCandidate);
    }
  };

  const closePluginSourceBindingDialog = () => {
    sourceBindingDialog.validationSerial += 1;
    sourceBindingDialog.show = false;
    sourceBindingDialog.loading = false;
    sourceBindingDialog.saving = false;
    sourceBindingDialog.extension = null;
    sourceBindingDialog.candidates = [];
    sourceBindingDialog.selectedKey = "";
    sourceBindingDialog.pendingUpdate = null;
  };

  const continuePendingUpdateAfterBinding = async (pendingUpdate) => {
    if (!pendingUpdate) {
      return;
    }

    await updateExtension(pendingUpdate.extensionName, {
      skipSourceCheck: true,
      failedDirName: pendingUpdate.failedDirName,
    });
  };

  const confirmPluginSourceBinding = async () => {
    const extension = sourceBindingDialog.extension;
    const candidate = sourceBindingDialog.candidates.find(
      (item) => item.key === sourceBindingDialog.selectedKey,
    );
    if (!extension || !candidate || sourceBindingDialog.saving) {
      return;
    }

    sourceBindingDialog.saving = true;
    try {
      const pendingUpdate = sourceBindingDialog.pendingUpdate;
      const payload =
        candidate.install_method === "repository"
          ? { install_method: "repository" }
          : {
              install_method: "market",
              registry_url: candidate.registry_url,
              market_plugin_id: candidate.market_plugin_id,
            };
      const res = await pluginApi.bindSource(
        extension.failed ? extension.root_dir_name : extension.name,
        payload,
      );
      if (res.data.status === "error") {
        toast(res.data.message, "error");
        return;
      }

      toast(res.data.message || tm("messages.sourceBindSuccess"), "success");
      closePluginSourceBindingDialog();
      await getExtensions();
      checkAlreadyInstalled();
      await checkUpdate();
      await continuePendingUpdateAfterBinding(pendingUpdate);
    } catch (error) {
      const errorMsg =
        error.response?.data?.message || error.message || String(error);
      toast(errorMsg, "error");
    } finally {
      sourceBindingDialog.saving = false;
    }
  };

  const editCustomSource = (source) => {
    if (!source) return;
    showSourceManagerDialog.value = false;
    editingSource.value = true;
    originalSourceUrl.value = source.url;
    sourceName.value = source.name;
    sourceUrl.value = source.url;
    sourceResolvedUrl.value = source.url;
    sourceResolveVisible.value = false;
    sourceMarketMeta.value = null;
    sourceResolving.value = false;
    showSourceDialog.value = true;
  };

  const removeCustomSource = (source) => {
    if (!source) return;
    showSourceManagerDialog.value = false;
    sourceToRemove.value = source;
    showRemoveSourceDialog.value = true;
  };

  const confirmRemoveSource = () => {
    if (sourceToRemove.value) {
      customSources.value = customSources.value.filter(
        (s) => s.url !== sourceToRemove.value.url,
      );
      saveCustomSources();

      // 如果删除的是当前选中的源，切换到默认源
      if (selectedSource.value === sourceToRemove.value.url) {
        selectedSource.value = null;
        localStorage.removeItem("selectedPluginSource");
        // 重新加载插件市场数据
        refreshPluginMarket();
      }

      toast(tm("market.sourceRemoved"), "success");
      showRemoveSourceDialog.value = false;
      sourceToRemove.value = null;
    }
  };

  const resolveCustomSource = async () => {
    const normalizedUrl = sourceUrl.value.trim();

    if (!normalizedUrl) {
      toast(tm("messages.fillSourceUrl"), "error");
      return;
    }

    try {
      new URL(normalizedUrl);
    } catch (e) {
      toast(tm("messages.invalidUrl"), "error");
      return;
    }

    const normalizedRegistryUrl = normalizeRegistryUrl(normalizedUrl);
    const originalRegistryUrl = normalizeRegistryUrl(originalSourceUrl.value);
    if (
      (!editingSource.value || normalizedRegistryUrl !== originalRegistryUrl) &&
      customSources.value.some(
        (source) => normalizeRegistryUrl(source.url) === normalizedRegistryUrl,
      )
    ) {
      toast(tm("market.sourceExists"), "error");
      return;
    }

    sourceResolving.value = true;
    try {
      const res = await pluginApi.market({
        custom_registry: normalizedRegistryUrl,
        force_refresh: true,
      });
      if (res.data.status !== "ok") {
        toast(res.data.message || tm("messages.sourceResolveFailed"), "error");
        return;
      }

      const meta = res.data.data?.$meta;
      sourceMarketMeta.value =
        meta && typeof meta === "object" && !Array.isArray(meta) ? meta : null;

      const metaName = String(sourceMarketMeta.value?.name || "").trim();
      if (metaName && !sourceName.value.trim()) {
        sourceName.value = metaName;
      }
      sourceResolvedUrl.value = normalizedRegistryUrl;
      sourceResolveVisible.value = true;
      toast(tm("market.sourceResolved"), "success");
    } catch (error) {
      toast(
        resolveErrorMessage(error, tm("messages.sourceResolveFailed")),
        "error",
      );
    } finally {
      sourceResolving.value = false;
    }
  };

  const saveCustomSource = () => {
    const normalizedUrl = sourceUrl.value.trim();

    if (!normalizedUrl) {
      toast(tm("messages.fillSourceUrl"), "error");
      return;
    }

    try {
      new URL(normalizedUrl);
    } catch (e) {
      toast(tm("messages.invalidUrl"), "error");
      return;
    }

    if (!sourceResolveCurrent.value) {
      toast(tm("messages.resolveSourceFirst"), "error");
      return;
    }

    if (!sourceName.value.trim()) {
      toast(tm("messages.fillSourceName"), "error");
      return;
    }

    const normalizedRegistryUrl = normalizeRegistryUrl(normalizedUrl);
    const originalRegistryUrl = normalizeRegistryUrl(originalSourceUrl.value);

    if (editingSource.value) {
      const index = customSources.value.findIndex(
        (s) => normalizeRegistryUrl(s.url) === originalRegistryUrl,
      );
      if (index !== -1) {
        customSources.value[index] = {
          name: sourceName.value.trim(),
          url: normalizedRegistryUrl,
        };

        if (
          normalizeRegistryUrl(selectedSource.value) === originalRegistryUrl
        ) {
          selectedSource.value = normalizedRegistryUrl;
          localStorage.setItem("selectedPluginSource", selectedSource.value);
          refreshPluginMarket();
        }
      }
    } else {
      if (
        customSources.value.some(
          (source) =>
            normalizeRegistryUrl(source.url) === normalizedRegistryUrl,
        )
      ) {
        toast(tm("market.sourceExists"), "error");
        return;
      }

      customSources.value.push({
        name: sourceName.value.trim(),
        url: normalizedRegistryUrl,
      });
    }

    saveCustomSources();
    toast(
      editingSource.value
        ? tm("market.sourceUpdated")
        : tm("market.sourceAdded"),
      "success",
    );

    // 重置表单
    sourceName.value = "";
    sourceUrl.value = "";
    sourceResolvedUrl.value = "";
    sourceResolveVisible.value = false;
    sourceMarketMeta.value = null;
    sourceResolving.value = false;
    editingSource.value = false;
    originalSourceUrl.value = "";
    showSourceDialog.value = false;
  };

  // 插件市场显示完整插件名称
  const trimExtensionName = () => {
    pluginMarketData.value.forEach((plugin) => {
      if (plugin.name) {
        let name = plugin.name.trim().toLowerCase();
        if (name.startsWith("astrbot_plugin_")) {
          plugin.trimmedName = name.substring(15);
        } else if (name.startsWith("astrbot_") || name.startsWith("astrbot-")) {
          plugin.trimmedName = name.substring(8);
        } else plugin.trimmedName = plugin.name;
      }
    });
  };

  const checkAlreadyInstalled = () => {
    const currentRegistryUrl = normalizeRegistryUrl(selectedSource.value);
    const installedByIdentifier = new Map();
    const installedByRepo = new Map();
    const installedByName = new Map();

    filteredExtensions.value.forEach((ext) => {
      const source = ext.install_source || {};
      const isCurrentMarketInstall =
        source.install_method === "market" &&
        normalizeRegistryUrl(source.registry_url) === currentRegistryUrl;
      const identifier = String(source.market_plugin_id || "").trim();
      if (isCurrentMarketInstall && identifier) {
        installedByIdentifier.set(identifier, ext);
      }

      const repo = normalizeInstallUrl(ext.repo || source.repo).toLowerCase();
      if (repo) {
        installedByRepo.set(repo, ext);
      } else {
        installedByName.set(
          normalizeStr(ext.marketplace_name || ext.name),
          ext,
        );
      }
    });

    for (let i = 0; i < pluginMarketData.value.length; i++) {
      const plugin = pluginMarketData.value[i];
      const pluginIdentifier = getMarketPluginId(plugin);
      const pluginRepo = normalizeInstallUrl(plugin.repo).toLowerCase();
      const matchedInstalled =
        (pluginIdentifier && installedByIdentifier.get(pluginIdentifier)) ||
        (pluginRepo && installedByRepo.get(pluginRepo)) ||
        installedByName.get(normalizeStr(plugin.name));

      // 兜底：市场源未提供字段时，回填本地已安装插件中的元数据，便于在市场页直接展示
      if (matchedInstalled) {
        if (
          (!Array.isArray(plugin.support_platforms) ||
            plugin.support_platforms.length === 0) &&
          Array.isArray(matchedInstalled.support_platforms)
        ) {
          plugin.support_platforms = matchedInstalled.support_platforms;
        }
        if (!plugin.astrbot_version && matchedInstalled.astrbot_version) {
          plugin.astrbot_version = matchedInstalled.astrbot_version;
        }
      }

      plugin.installed = !!matchedInstalled;
    }

    let installed = [];
    let notInstalled = [];
    for (let i = 0; i < pluginMarketData.value.length; i++) {
      if (pluginMarketData.value[i].installed) {
        installed.push(pluginMarketData.value[i]);
      } else {
        notInstalled.push(pluginMarketData.value[i]);
      }
    }
    pluginMarketData.value = notInstalled.concat(installed);
  };

  const normalizeVersionParts = (value) => {
    const version = String(value || "")
      .trim()
      .replace(/^v/i, "")
      .split(/[+-]/)[0];
    const parts = version.split(".").map((part) => {
      const match = part.match(/^\d+/);
      return match ? Number.parseInt(match[0], 10) : 0;
    });
    return parts.length ? parts : [0];
  };

  const compareVersions = (left, right) => {
    const leftParts = normalizeVersionParts(left);
    const rightParts = normalizeVersionParts(right);
    const length = Math.max(leftParts.length, rightParts.length, 3);
    for (let i = 0; i < length; i += 1) {
      const leftPart = leftParts[i] || 0;
      const rightPart = rightParts[i] || 0;
      if (leftPart > rightPart) return 1;
      if (leftPart < rightPart) return -1;
    }
    return 0;
  };

  const refreshExtensionsAfterInstallFailure = async () => {
    try {
      await getExtensions();
    } catch (error) {
      console.debug(
        "Failed to refresh extensions after install failure:",
        error,
      );
    }
  };

  const performInstallRequest = async (source) => {
    if (source === "file") {
      const formData = new FormData();
      formData.append("file", upload_file.value);
      return pluginApi.installUpload(formData);
    }

    const payload = {
      url: extension_url.value,
      download_url: selectedInstallDownloadUrl.value,
      proxy: selectedInstallDownloadUrl.value
        ? ""
        : getRepositoryProxy(extension_url.value),
      ...getMarketInstallSourcePayload(),
    };

    if (!installUsesRepositorySource.value) {
      return pluginApi.installUrl(payload);
    }
    return isGithubArchiveUrl(extension_url.value)
      ? pluginApi.installGithub(payload)
      : pluginApi.installGit(payload);
  };

  const finalizeSuccessfulInstall = async (resData) => {
    toast(resData.message, "success");
    closeInstallDialog();
    await getExtensions();
    checkAlreadyInstalled();
    await checkUpdate();

    viewReadme({
      name: resData.data.name,
      repo: resData.data.repo || null,
    });

    await checkAndPromptConflicts();
  };

  const newExtension = async () => {
    if (
      installSubmitting.value ||
      selectedMarketInstallPlugin.value?.astrbot_version_supported === false ||
      (marketInstallLink.value && !selectedMarketInstallPlugin.value)
    ) {
      return;
    }
    if (extension_url.value === "" && upload_file.value === null) {
      toast(tm("messages.fillUrlOrFile"), "error");
      return;
    }

    if (extension_url.value !== "" && upload_file.value !== null) {
      toast(tm("messages.dontFillBoth"), "error");
      return;
    }
    const source = upload_file.value !== null ? "file" : "url";
    installSubmitting.value = true;

    try {
      if (source === "url" && !selectedMarketInstallPlugin.value) {
        if (!installUsesRepositorySource.value) {
          toast(tm("messages.invalidRepositoryUrl"), "error");
          return;
        }

        const validationPayload = buildInstallRepoValidationPayload();
        if (!validationPayload) {
          toast(tm("messages.fillUrlOrFile"), "error");
          return;
        }
        installUrlValidation.validating = true;
        installUrlValidation.status = "loading";
        installUrlValidation.message = tm("messages.validatingPlugin");
        installUrlValidation.version = "";
        try {
          const { data, message } = await validatePluginRepo(validationPayload);
          if (data.astrbot_version_supported === false) {
            installUrlValidation.status = "incompatible";
            installUrlValidation.message = data.astrbot_support_message || "";
            return;
          }
          installUrlValidation.status = "valid";
          installUrlValidation.message = message;
          installUrlValidation.version = data.version || "";
        } catch (error) {
          const message = resolveErrorMessage(
            error,
            tm("messages.pluginValidateFailed"),
          );
          installUrlValidation.status = "error";
          installUrlValidation.message = message;
          toast(message, "error");
          return;
        } finally {
          installUrlValidation.validating = false;
        }
      }

      const res = await performInstallRequest(source);
      if (res.data.status !== "ok") {
        toast(res.data.message, "error");
        await refreshExtensionsAfterInstallFailure();
        return;
      }

      await finalizeSuccessfulInstall(res.data);
    } catch (err) {
      const message = resolveErrorMessage(err, tm("messages.installFailed"));
      toast(message, "error");
      await refreshExtensionsAfterInstallFailure();
    } finally {
      installSubmitting.value = false;
    }
  };

  const normalizePlatformList = (platforms) => {
    if (!Array.isArray(platforms)) return [];
    return platforms.filter((item) => typeof item === "string");
  };

  const getPlatformDisplayList = (platforms) => {
    return normalizePlatformList(platforms).map((platformId) =>
      getPlatformDisplayName(platformId),
    );
  };

  const resolveSelectedInstallPlugin = () => {
    if (
      selectedMarketInstallPlugin.value &&
      selectedMarketInstallPlugin.value.repo === extension_url.value
    ) {
      return selectedMarketInstallPlugin.value;
    }
    return (
      pluginMarketData.value.find(
        (plugin) => plugin.repo === extension_url.value,
      ) || null
    );
  };

  const selectedInstallPlugin = computed(() => resolveSelectedInstallPlugin());

  const selectedUpdateExtension = computed(() =>
    getInstalledExtension(
      updateConfirmDialog.extensionName,
      updateConfirmDialog.failedDirName,
    ),
  );

  const selectedUpdateMarketPlugin = computed(() =>
    findMarketPluginForExtension(selectedUpdateExtension.value),
  );

  const selectedSourceBindingCandidate = computed(
    () =>
      sourceBindingDialog.candidates.find(
        (item) => item.key === sourceBindingDialog.selectedKey,
      ) || null,
  );

  const selectedUpdateDownloadUrl = computed(() =>
    String(selectedUpdateMarketPlugin.value?.download_url || "").trim(),
  );

  const selectedUpdateSourceUrl = computed(
    () =>
      selectedUpdateDownloadUrl.value ||
      String(
        selectedUpdateExtension.value?.repo ||
          selectedUpdateExtension.value?.install_source?.repo || "",
      ).trim(),
  );

  const updateUsesRepositorySource = computed(
    () =>
      !selectedUpdateDownloadUrl.value &&
      isRepositoryUrl(selectedUpdateSourceUrl.value),
  );

  const updateUsesGithubArchiveSource = computed(
    () =>
      !selectedUpdateDownloadUrl.value &&
      isGithubArchiveUrl(selectedUpdateSourceUrl.value),
  );

  const loadMarketPlugins = async (forceRefresh = false) => {
    const source = selectedSource.value;
    const data = await commonStore.getPluginCollections(forceRefresh, source);
    if (source !== selectedSource.value) return false;

    pluginMarketData.value = data;
    trimExtensionName();
    checkAlreadyInstalled();
    await checkUpdate();
    refreshRandomPlugins();
    return source === selectedSource.value;
  };

  // 刷新插件市场数据
  const refreshPluginMarket = async () => {
    refreshingMarket.value = true;
    loading_.value = true;
    try {
      if (!(await loadMarketPlugins(true))) return;
      currentPage.value = 1; // 重置到第一页

      toast(tm("messages.refreshSuccess"), "success");
    } catch (err) {
      toast(tm("messages.refreshFailed") + " " + err, "error");
    } finally {
      refreshingMarket.value = false;
      loading_.value = false;
    }
  };

  // 生命周期
  onMounted(async () => {
    const hasRouteTab = isValidTab(route.meta.extensionTab);
    if (!hasRouteTab && !syncTabFromHash(getLocationHash())) {
      await replaceTabRoute(router, route, activeTab.value);
    }
    loading_.value = true;
    try {
      await getExtensions({ withLoading: false });

      // 检查是否有 open_config 参数
      const plugin_name = Array.isArray(route.query.open_config)
        ? route.query.open_config[0]
        : route.query.open_config;
      if (plugin_name) {
        console.log(`Opening config for plugin: ${plugin_name}`);
        openExtensionConfig(plugin_name);
      }

      if (activeTab.value === "market") {
        await loadCustomSources();
        await loadMarketPlugins();
      }
    } catch (err) {
      toast(tm("messages.getMarketDataFailed") + " " + err, "error");
    } finally {
      loading_.value = false;
    }

    if (activeTab.value === "installed") {
      void (async () => {
        try {
          await loadCustomSources();
          await loadMarketPlugins();
        } catch (err) {
          console.debug("Failed to load plugin update metadata:", err);
        }
      })();
    }
  });

  // 处理语言切换事件，重新加载插件配置以获取插件的 i18n 数据
  const handleLocaleChange = () => {
    // 如果配置对话框是打开的，重新加载当前插件的配置
    if (configDialog.value && currentConfigPlugin.value) {
      openExtensionConfig(currentConfigPlugin.value);
    }
  };

  // 监听语言切换事件
  window.addEventListener("astrbot-locale-changed", handleLocaleChange);

  // 清理事件监听器
  onUnmounted(() => {
    window.removeEventListener("astrbot-locale-changed", handleLocaleChange);
    marketInstallLink.value = null;
    clearInterval(marketNowTimer);
  });

  // 搜索防抖处理
  let searchDebounceTimer = null;
  watch(marketSearch, (newVal) => {
    if (searchDebounceTimer) {
      clearTimeout(searchDebounceTimer);
    }

    searchDebounceTimer = setTimeout(() => {
      debouncedMarketSearch.value = newVal;
      // 搜索时重置到第一页
      currentPage.value = 1;
    }, 300); // 300ms 防抖延迟
  });

  watch(
    [() => dialog.value, () => extension_url.value, () => uploadTab.value],
    ([dialogOpen]) => {
      resetInstallUrlValidation();
      if (!dialogOpen) {
        selectedMarketInstallPlugin.value = null;
      }
    },
  );

  watch(
    [() => sourceBindingDialog.show, () => sourceBindingDialog.selectedKey],
    ([dialogOpen]) => {
      if (!dialogOpen || sourceBindingDialog.loading) {
        return;
      }
      const candidate = sourceBindingDialog.candidates.find(
        (item) => item.key === sourceBindingDialog.selectedKey,
      );
      if (
        candidate?.install_method === "repository" &&
        candidate.validation_status !== "valid"
      ) {
        void validateSourceBindingRepoCandidate(candidate);
      }
    },
  );

  watch(
    () => route.hash,
    (newHash) => {
      if (isValidTab(route.meta.extensionTab)) return;
      const tab = extractTabFromHash(newHash);
      if (tab && tab !== activeTab.value) {
        activeTab.value = tab;
      }
    },
  );

  watch(activeTab, (newTab) => {
    if (isValidTab(route.meta.extensionTab)) return;
    if (!isValidTab(newTab)) return;
    if (route.hash === `#${newTab}`) return;
    void replaceTabRoute(router, route, newTab);
  });

  watch(selectedSource, () => {
    marketCategoryFilter.value = "";
    pluginMarketData.value = [];
  });

  watch(marketCategoryFilter, () => {
    if (activeTab.value === "market") {
      currentPage.value = 1;
    }
  });

  watch([marketUpdatedWithin, marketCustomDate], () => {
    if (activeTab.value === "market") {
      currentPage.value = 1;
    }
    refreshRandomPlugins();
  });

  // The cutoff moves with the clock, so a page can fall past the last result
  // without any user action; clamp it instead of showing an empty page while
  // earlier pages still have matches.
  watch(totalPages, (pages) => {
    if (pages > 0 && currentPage.value > pages) {
      currentPage.value = pages;
    }
  });

  watch(marketCategoryItems, (newItems) => {
    if (!newItems.some((item) => item.value === marketCategoryFilter.value)) {
      marketCategoryFilter.value = "";
    }
  });

  return {
    commonStore,
    t,
    tm,
    router,
    route,
    getSelectedGitHubProxy,
    conflictDialog,
    checkAndPromptConflicts,
    handleConflictConfirm,
    fileInput,
    activeTab,
    validTabs,
    isValidTab,
    getLocationHash,
    extractTabFromHash,
    syncTabFromHash,
    extension_data,
    snack_message,
    snack_show,
    snack_success,
    configDialog,
    configLoading,
    configLoadError,
    configSubmitting,
    pluginConfigForm,
    canSaveConfig,
    extension_config,
    pluginMarketData,
    curr_namespace,
    updatingAll,
    updateSubmitting,
    readmeDialog,
    updateConfirmDialog,
    updateAllConfirmDialog,
    updateAllError,
    changelogDialog,
    pluginSearch,
    loading_,
    currentPage,
    marketCategoryFilter,
    marketCategoryItems,
    marketUpdatedWithin,
    marketUpdatedWithinOptions,
    marketCustomDate,
    hiddenMarketPlugins,
    dangerConfirmDialog,
    selectedDangerPlugin,
    selectedMarketInstallPlugin,
    marketInstallLink,
    installSubmitting,
    resolveMarketInstallLink,
    installUrlValidation,
    showUninstallDialog,
    uninstallTarget,
    showSourceDialog,
    showSourceManagerDialog,
    sourceName,
    sourceUrl,
    sourceResolving,
    sourceResolveVisible,
    sourceMarketMeta,
    sourceResolveCurrent,
    customSources,
    selectedSource,
    showRemoveSourceDialog,
    sourceToRemove,
    editingSource,
    originalSourceUrl,
    sourceBindingDialog,
    selectedSourceBindingCandidate,
    extension_url,
    dialog,
    upload_file,
    uploadTab,
    showPluginFullName,
    marketSearch,
    debouncedMarketSearch,
    refreshingMarket,
    sortBy,
    sortOrder,
    randomPluginNames,
    normalizeStr,
    toPinyinText,
    getMarketPluginId,
    getMarketPluginKey,
    toInitials,
    filteredExtensions,
    filteredPlugins,
    filteredMarketPlugins,
    sortedPlugins,
    RANDOM_PLUGINS_COUNT,
    randomPlugins,
    shufflePlugins,
    refreshRandomPlugins,
    displayItemsPerPage,
    totalPages,
    paginatedPlugins,
    updatableExtensions,
    toast,
    getExtensions,
    reloadFailedPlugin,
    checkUpdate,
    uninstallExtension,
    requestUninstallPlugin,
    handleUninstallConfirm,
    updateExtension,
    confirmUpdatePlugin,
    showUpdateAllConfirm,
    updateAllExtensions,
    pluginOn,
    pluginOff,
    openExtensionConfig,
    updateConfig,
    updatePluginLogLevel,
    pluginLogLevelSaving,
    showPluginInfo,
    reloadPlugin,
    viewReadme,
    viewChangelog,
    openInstallDialog,
    closeInstallDialog,
    handleInstallPlugin,
    confirmDangerInstall,
    cancelDangerInstall,
    loadCustomSources,
    saveCustomSources,
    addCustomSource,
    openSourceManagerDialog,
    selectPluginSource,
    editCustomSource,
    removeCustomSource,
    confirmRemoveSource,
    resolveCustomSource,
    saveCustomSource,
    openPluginSourceBindingDialog,
    closePluginSourceBindingDialog,
    confirmPluginSourceBinding,
    trimExtensionName,
    checkAlreadyInstalled,
    newExtension,
    normalizePlatformList,
    getPlatformDisplayList,
    resolveSelectedInstallPlugin,
    selectedInstallPlugin,
    selectedInstallDownloadUrl,
    selectedInstallSourceUrl,
    installUsesRepositorySource,
    installUsesGithubArchiveSource,
    selectedUpdateExtension,
    selectedUpdateMarketPlugin,
    selectedUpdateSourceUrl,
    updateUsesRepositorySource,
    updateUsesGithubArchiveSource,
    refreshPluginMarket,
    handleLocaleChange,
    searchDebounceTimer,
  };
};
