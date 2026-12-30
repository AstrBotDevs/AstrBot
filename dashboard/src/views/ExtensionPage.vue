<script setup>
import AstrBotConfig from "@/components/shared/AstrBotConfig.vue";
import ReadmeDialog from "@/components/shared/ReadmeDialog.vue";
import ProxySelector from "@/components/shared/ProxySelector.vue";
import UninstallConfirmDialog from "@/components/shared/UninstallConfirmDialog.vue";
import PluginInstallReview from "@/components/extension/PluginInstallReview.vue";
import RemotePluginInstall from "@/components/extension/RemotePluginInstall.vue";
import PluginUpdateChangelog from "./extension/PluginUpdateChangelog.vue";
import { useExtensionPage } from "./extension/useExtensionPage";
import { computed, defineAsyncComponent, ref, watch } from "vue";
import defaultPluginIcon from "/favicon.svg";
import { usePluginI18n } from "@/utils/pluginI18n";

const props = defineProps({
  initialTab: {
    type: String,
    default: "installed",
  },
});

const InstalledPluginsTab = defineAsyncComponent(
  () => import("./extension/InstalledPluginsTab.vue"),
);
const MarketPluginsTab = defineAsyncComponent(
  () => import("./extension/MarketPluginsTab.vue"),
);
const PluginDetailPage = defineAsyncComponent(
  () => import("./extension/PluginDetailPage.vue"),
);

const pageState = useExtensionPage(props.initialTab);
const remoteInstall = ref(null);
const { pluginName, pluginDesc } = usePluginI18n();

const {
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
  extension_data,
  getInitialShowReserved,
  showReserved,
  snack_message,
  snack_show,
  snack_success,
  configDialog,
  configLoading,
  configLoadError,
  configSubmitting,
  canSaveConfig,
  extension_config,
  pluginMarketData,
  curr_namespace,
  updatingAll,
  readmeDialog,
  updateConfirmDialog,
  updateSubmitting,
  updateAllConfirmDialog,
  updateAllError,
  changelogDialog,
  getInitialListViewMode,
  isListView,
  pluginSearch,
  loading_,
  currentPage,
  dangerConfirmDialog,
  selectedDangerPlugin,
  selectedMarketInstallPlugin,
  marketInstallLink,
  installSubmitting,
  installReview,
  discardInstallReview,
  confirmInstall,
  resolveMarketInstallLink,
  installUrlError,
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
  toInitials,
  pluginHeaders,
  filteredExtensions,
  filteredPlugins,
  filteredMarketPlugins,
  getMarketPluginKey,
  sortedPlugins,
  RANDOM_PLUGINS_COUNT,
  randomPlugins,
  shufflePlugins,
  refreshRandomPlugins,
  displayItemsPerPage,
  totalPages,
  paginatedPlugins,
  updatableExtensions,
  toggleShowReserved,
  toast,
  getExtensions,
  checkUpdate,
  uninstallExtension,
  handleUninstallConfirm,
  updateExtension,
  confirmUpdatePlugin,
  updateAllExtensions,
  pluginOn,
  pluginOff,
  openExtensionConfig,
  pluginConfigForm,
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
} = pageState;

const logLevelItems = computed(() => [
  { title: tm("dialogs.config.coreSettings.followGlobal"), value: null },
  { title: "DEBUG", value: "DEBUG" },
  { title: "INFO", value: "INFO" },
  { title: "WARNING", value: "WARNING" },
  { title: "ERROR", value: "ERROR" },
  { title: "CRITICAL", value: "CRITICAL" },
]);

const selectedPluginId = computed(() => {
  const pluginId = route.params.pluginId;
  return Array.isArray(pluginId) ? pluginId[0] : pluginId || "";
});

const selectedDetailTab = computed(() =>
  props.initialTab === "market" ? "market" : "installed",
);

const selectedInstalledPlugin = computed(() => {
  if (!selectedPluginId.value) return null;
  const data = Array.isArray(extension_data?.data) ? extension_data.data : [];
  return data.find((plugin) => plugin.name === selectedPluginId.value) || null;
});

// The config response may only carry config-scoped translations, while the
// plugin list carries metadata translations. Merge them per locale so the
// declared display name is used without dropping config strings.
const configDialogTitle = computed(() => {
  const data = Array.isArray(extension_data?.data) ? extension_data.data : [];
  const plugin = data.find((item) => item.name === curr_namespace.value) || null;
  const pluginI18n = plugin?.i18n || {};
  const configI18n = extension_config.i18n || {};
  const i18n = {};
  for (const locale of new Set([
    ...Object.keys(pluginI18n),
    ...Object.keys(configI18n),
  ])) {
    i18n[locale] = {
      ...(pluginI18n[locale] || {}),
      ...(configI18n[locale] || {}),
      metadata: {
        ...(pluginI18n[locale]?.metadata || {}),
        ...(configI18n[locale]?.metadata || {}),
      },
    };
  }
  const name =
    pluginName({
      name: curr_namespace.value,
      display_name: plugin?.display_name,
      i18n,
    }) || curr_namespace.value;
  return tm("dialogs.config.title", { name });
});

const normalizeRepoUrl = (value) =>
  String(value || "")
    .trim()
    .replace(/\/+$/, "")
    .toLowerCase()
    .replace(/\.git$/, "");

const selectedMarketPlugin = computed(() => {
  const market = Array.isArray(pluginMarketData.value)
    ? pluginMarketData.value
    : [];
  const installedPlugin = selectedInstalledPlugin.value;
  // Resolve by the unique market plugin key first; the `name` match is a
  // fallback for legacy deep links, since multiple market entries can share
  // the same metadata name.
  const marketKeyMatch =
    market.find((item) => getMarketPluginKey(item) === selectedPluginId.value) ||
      null;
  const marketNameMatch =
    market.find((item) => item.name === selectedPluginId.value) || null;
  const marketMatch = marketKeyMatch || marketNameMatch;

  if (selectedDetailTab.value === "market" || !installedPlugin) {
    return marketMatch;
  }

  const repo = normalizeRepoUrl(installedPlugin.repo);
  if (!repo) return null;

  return (
    market.find((item) => normalizeRepoUrl(item?.repo) === repo) || null
  );
});

const selectedDetailPlugin = computed(() => {
  if (selectedDetailTab.value === "market" && selectedMarketPlugin.value) {
    return selectedMarketPlugin.value;
  }
  return selectedInstalledPlugin.value || selectedMarketPlugin.value;
});

const installDialogPluginName = computed(() =>
  selectedInstallPlugin.value ? pluginName(selectedInstallPlugin.value) : "",
);

const installDialogPluginDesc = computed(() =>
  String(
    selectedInstallPlugin.value
      ? pluginDesc(
          selectedInstallPlugin.value,
          selectedInstallPlugin.value.desc ||
            selectedInstallPlugin.value.description ||
            "",
        )
      : "",
  ).trim(),
);

const installDialogPluginAuthor = computed(() => {
  const author = selectedInstallPlugin.value?.author;
  if (Array.isArray(author)) return author.join(", ");
  if (author && typeof author === "object") return author.name || "";
  return typeof author === "string" ? author.trim() : "";
});

const installDialogPluginLogo = computed(() => {
  const logo = selectedInstallPlugin.value?.logo;
  return typeof logo === "string" && logo.trim() ? logo : defaultPluginIcon;
});

const updateDialogPlugin = computed(
  () => selectedUpdateMarketPlugin.value || selectedUpdateExtension.value,
);

const updateDialogPluginName = computed(() =>
  updateDialogPlugin.value ? pluginName(updateDialogPlugin.value) : "",
);

const updateDialogCurrentVersion = computed(() =>
  String(selectedUpdateExtension.value?.version || "").trim(),
);

const updateDialogTargetVersion = computed(() =>
  String(selectedUpdateMarketPlugin.value?.version || "").trim(),
);

const updateDialogChangelogUrl = computed(() => {
  const value = selectedUpdateExtension.value?.update_market_plugin?.changelog_url;
  if (typeof value !== "string") return "";

  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password) {
      return url.href;
    }
  } catch {
    return "";
  }
  return "";
});

const updateChangelogKey = computed(() =>
  JSON.stringify([
    updateConfirmDialog.extensionName,
    updateConfirmDialog.failedDirName,
    updateDialogTargetVersion.value,
    updateDialogChangelogUrl.value,
  ]),
);
const updateChangelogMissing = ref(false);
const showUpdateChangelog = computed(
  () =>
    !updateConfirmDialog.force &&
    Boolean(updateDialogTargetVersion.value && updateDialogChangelogUrl.value) &&
    !updateChangelogMissing.value,
);

watch([() => updateConfirmDialog.show, updateChangelogKey], () => {
  updateChangelogMissing.value = false;
});

const updateDialogPluginLogo = computed(() => {
  const logo =
    selectedUpdateMarketPlugin.value?.logo || selectedUpdateExtension.value?.logo;
  return typeof logo === "string" && logo.trim() ? logo : defaultPluginIcon;
});
</script>

<template>
  <PluginDetailPage
    v-if="selectedPluginId && selectedDetailPlugin"
    :plugin="selectedDetailPlugin"
    :market-plugin="selectedMarketPlugin"
    :source-tab="selectedDetailTab"
    :state="pageState"
  />

  <div v-else-if="selectedPluginId && loading_" class="pa-4">
    <v-progress-linear indeterminate color="primary" />
  </div>

  <div v-else-if="selectedPluginId" class="pa-4">
    <div class="d-flex align-center mb-6">
      <v-btn
        icon="mdi-arrow-left"
        variant="text"
        density="comfortable"
        @click="
          router.push({
            name:
              selectedDetailTab === 'market'
                ? 'ExtensionMarketplace'
                : 'Extensions',
          })
        "
      />
      <h2 class="text-h3 mb-0 ml-2">
        {{
          selectedDetailTab === "market"
            ? tm("tabs.market")
            : tm("titles.installedAstrBotPlugins")
        }}
        <v-icon icon="mdi-chevron-right" size="24" class="mx-1" />
        {{ selectedPluginId }}
      </h2>
    </div>
    <v-alert type="warning" variant="tonal">
      {{ tm("detail.notFound") }}
    </v-alert>
  </div>

  <v-row v-else class="extension-page">
    <v-col cols="12" md="12">
      <v-card variant="flat" style="background-color: transparent">
        <!-- 标签页 -->
        <v-card-text style="padding: 0px 12px">
          <InstalledPluginsTab
            v-if="activeTab === 'installed'"
            :state="pageState"
          />
          <MarketPluginsTab v-else :state="pageState" />
        </v-card-text>
      </v-card>
    </v-col>

    <v-col v-if="activeTab === 'market'" cols="12" md="12">
      <div class="d-flex align-center justify-center mt-4 mb-4 gap-4">
        <v-btn
          variant="text"
          prepend-icon="mdi-book-open-variant"
          href="https://docs.astrbot.app/dev/star/plugin-new.html"
          rel="noopener noreferrer"
          target="_blank"
          color="primary"
          class="text-none"
        >
          {{ tm("market.devDocs") }}
        </v-btn>
        <div
          style="
            height: 24px;
            width: 1px;
            background-color: rgba(var(--v-theme-on-surface), 0.12);
          "
        ></div>
        <v-btn
          variant="text"
          prepend-icon="mdi-upload"
          href="https://cloud.astrbot.app/publish"
          target="_blank"
          color="primary"
          class="text-none"
        >
          {{ tm("market.submitRepo") }}
        </v-btn>
      </div>
    </v-col>
  </v-row>

  <!-- 配置对话框 -->
  <v-dialog
    v-model="configDialog"
    :persistent="configSubmitting"
    max-width="900"
    scrollable
  >
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{
        configDialogTitle
      }}</v-card-title>
    <v-card-text
      class="config-form plugin-config-form"
      :inert="configSubmitting"
    >
        <v-row class="config-row">
          <v-col cols="12" sm="6" class="property-info">
            <v-list-item density="compact">
              <v-list-item-title class="property-name">
                {{ tm("dialogs.config.coreSettings.logLevel") }}
              </v-list-item-title>
              <v-list-item-subtitle class="property-hint">
                {{ tm("dialogs.config.coreSettings.logLevelHint") }}
              </v-list-item-subtitle>
            </v-list-item>
          </v-col>
          <v-col cols="12" sm="6" class="config-input">
            <v-select
              :model-value="extension_config.log_level"
              :items="logLevelItems"
              :loading="pluginLogLevelSaving"
              density="compact"
              variant="outlined"
              hide-details
              @update:model-value="updatePluginLogLevel"
            ></v-select>
          </v-col>
        </v-row>
        <v-divider
          v-if="Object.keys(extension_config.metadata?.[curr_namespace]?.items || {}).length"
          class="config-divider"
        ></v-divider>
        <v-progress-linear v-if="configLoading" indeterminate color="primary" />
        <p v-else-if="configLoadError" class="text-error" role="alert">
          {{ configLoadError }}
        </p>
        <v-form v-else-if="extension_config.metadata" ref="pluginConfigForm" @submit.prevent>
          <AstrBotConfig
            :metadata="extension_config.metadata"
            :iterable="extension_config.config"
            :metadataKey="curr_namespace"
            :pluginName="curr_namespace"
            :pluginI18n="extension_config.i18n"
            :show-section-header="false"
            enable-default-reset
            foldable
          />
        </v-form>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn
          v-if="configLoading || configLoadError || extension_config.metadata"
          color="blue-darken-1"
          variant="text"
          :loading="configSubmitting"
          :disabled="!canSaveConfig"
          @click="updateConfig"
          >{{ tm("buttons.saveAndClose") }}</v-btn
        >
        <v-btn
          color="blue-darken-1"
          variant="text"
          :disabled="configSubmitting"
          @click="configDialog = false"
          >{{ tm("buttons.close") }}</v-btn
        >
      </v-card-actions>
    </v-card>
  </v-dialog>

  <v-snackbar
    :timeout="2000"
    elevation="6"
    :color="snack_success"
    v-model="snack_show"
    location="bottom center"
  >
    {{ snack_message }}
  </v-snackbar>

  <ReadmeDialog
    v-model:show="readmeDialog.show"
    :plugin-name="readmeDialog.pluginName"
    :repo-url="readmeDialog.repoUrl"
  />

  <!-- 插件更新日志对话框（复用 ReadmeDialog） -->
  <ReadmeDialog
    v-model:show="changelogDialog.show"
    :plugin-name="changelogDialog.pluginName"
    :repo-url="changelogDialog.repoUrl"
    mode="changelog"
  />

  <!-- 卸载插件确认对话框（列表模式用） -->
  <UninstallConfirmDialog
    v-model="showUninstallDialog"
    :external="uninstallTarget?.external"
    @confirm="handleUninstallConfirm"
  />

  <!-- 更新全部插件确认对话框 -->
  <v-dialog
    v-model="updateAllConfirmDialog.show"
    :persistent="updatingAll"
    max-width="420"
    scrollable
  >
    <v-card class="rounded-lg">
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
        <v-icon color="warning" class="mr-2">mdi-update</v-icon>
        {{ tm("dialogs.updateAllConfirm.title") }}
      </v-card-title>
      <v-card-text>
        <v-alert
          v-if="updateAllError"
          type="error"
          variant="tonal"
          style="white-space: pre-wrap; overflow-wrap: anywhere"
        >
          {{ updateAllError }}
        </v-alert>
        <p v-else class="text-body-1">
          {{
            tm("dialogs.updateAllConfirm.message", {
              count: updatableExtensions.length,
            })
          }}
        </p>
      </v-card-text>
      <v-card-actions class="pa-4">
        <v-spacer></v-spacer>
        <v-btn
          variant="text"
          :disabled="updatingAll"
          @click="updateAllConfirmDialog.show = false"
        >{{
          tm("buttons.cancel")
        }}</v-btn>
        <v-btn
          color="warning"
          variant="tonal"
          :loading="updatingAll"
          :disabled="updatingAll || updatableExtensions.length === 0"
          @click="updateAllExtensions"
        >{{
          tm("dialogs.updateAllConfirm.confirm")
        }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 指令冲突提示对话框 -->
  <v-dialog v-model="conflictDialog.show" max-width="420">
    <v-card class="rounded-lg">
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
        <v-icon color="warning" class="mr-2">mdi-alert-circle</v-icon>
        {{ tm("conflicts.title") }}
      </v-card-title>
      <v-card-text class="px-4 pb-2">
        <div class="d-flex align-center mb-3">
          <v-chip
            color="warning"
            variant="tonal"
            size="large"
            class="font-weight-bold"
          >
            {{ conflictDialog.count }}
          </v-chip>
          <span class="ml-2 text-body-1">{{ tm("conflicts.pairs") }}</span>
        </div>
        <p
          class="text-body-2"
          style="color: rgba(var(--v-theme-on-surface), 0.7)"
        >
          {{ tm("conflicts.message") }}
        </p>
      </v-card-text>
      <v-card-actions class="pa-4 pt-2">
        <v-spacer></v-spacer>
        <v-btn variant="text" @click="conflictDialog.show = false">{{
          tm("conflicts.later")
        }}</v-btn>
        <v-btn color="warning" variant="tonal" @click="handleConflictConfirm">
          {{ tm("conflicts.goToManage") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 危险插件确认对话框 -->
  <v-dialog v-model="dangerConfirmDialog" width="500" persistent>
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
        <v-icon color="warning" class="mr-2">mdi-alert-circle</v-icon>
        {{ tm("dialogs.danger_warning.title") }}
      </v-card-title>
      <v-card-text>
        <div>{{ tm("dialogs.danger_warning.message") }}</div>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn color="grey" variant="text" @click="cancelDangerInstall">
          {{ tm("dialogs.danger_warning.cancel") }}
        </v-btn>
        <v-btn color="warning" variant="tonal" @click="confirmDangerInstall">
          {{ tm("dialogs.danger_warning.confirm") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- Keep both installation steps in the same dialog. -->
  <v-dialog
    :model-value="dialog"
    :persistent="installSubmitting || marketInstallLink?.saving"
    max-width="540"
    scrollable
    aria-labelledby="install-title"
    @update:model-value="!$event && closeInstallDialog()"
  >
    <PluginInstallReview
      v-if="installReview"
      :review="installReview"
      :submitting="installSubmitting"
      install-step
      :remote="uploadTab === 'remote'"
      @back="discardInstallReview"
      @decide="$event ? confirmInstall() : closeInstallDialog()"
    />
    <v-card v-else>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 text-wrap">
        <span id="install-title">
          {{ tm(marketInstallLink?.needsSource ? "market.addSource" : "dialogs.install.title") }}
        </span>
      </v-card-title>

      <v-card-text>
        <div v-if="marketInstallLink && !selectedMarketInstallPlugin">
          <template v-if="marketInstallLink.needsSource">
            <p>{{ tm("dialogs.install.sourceRequired") }}</p>
            <p class="market-install-source__url text-medium-emphasis mt-2">
              {{ marketInstallLink.registryUrl }}
            </p>
          </template>
          <div
            v-if="marketInstallLink.loading"
            class="d-flex align-center ga-3 mt-4"
            role="status"
          >
            <v-progress-circular indeterminate color="primary" size="24" />
            <span v-if="marketInstallLink.saving">{{ tm("dialogs.install.savingSource") }}</span>
            <span v-else-if="marketInstallLink.needsSource">{{ tm("dialogs.install.validatingSource") }}</span>
            <span v-else>{{ tm("dialogs.install.loadingPlugin") }}</span>
          </div>
          <v-alert v-if="marketInstallLink.error" type="error" variant="tonal" class="mt-4">
            {{ marketInstallLink.error }}
          </v-alert>
        </div>

        <div v-else-if="selectedMarketInstallPlugin" class="market-install-confirm">
          <div class="market-install-confirm__header">
            <img
              :src="installDialogPluginLogo"
              :alt="installDialogPluginName"
              class="market-install-confirm__logo"
              @error="$event.target.getAttribute('src') !== defaultPluginIcon && ($event.target.src = defaultPluginIcon)"
            />
            <div class="market-install-confirm__meta">
              <div class="market-install-confirm__name">
                {{ installDialogPluginName }}
              </div>
              <div
                v-if="installDialogPluginAuthor"
                class="market-install-confirm__author"
              >
                {{ tm("detail.info.author") }}: {{ installDialogPluginAuthor }}
              </div>
            </div>
          </div>

          <v-divider class="my-4" />

          <div
            v-if="installDialogPluginDesc"
            class="market-install-confirm__section"
          >
            <div class="market-install-confirm__section-title">
              {{ tm("table.headers.description") }}
            </div>
            <div class="market-install-confirm__desc">
              {{ installDialogPluginDesc }}
            </div>
          </div>

          <div v-if="selectedInstallPlugin" class="mt-4">
            <v-chip
              v-if="selectedInstallPlugin.version"
              size="small"
              variant="outlined"
              class="mr-2 mb-2"
            >
              {{ tm("table.headers.version") }} {{ selectedInstallPlugin.version }}
            </v-chip>
            <v-chip
              v-if="selectedInstallPlugin.astrbot_version"
              size="small"
              color="secondary"
              variant="outlined"
              class="mr-2 mb-2"
            >
              {{ tm("card.status.astrbotVersion") }}:
              {{ selectedInstallPlugin.astrbot_version }}
            </v-chip>
            <v-chip
              v-if="
                normalizePlatformList(selectedInstallPlugin.support_platforms)
                  .length
              "
              size="small"
              color="info"
              variant="outlined"
              class="mb-2"
            >
              {{ tm("card.status.supportPlatform") }}:
              {{
                getPlatformDisplayList(
                  selectedInstallPlugin.support_platforms,
                ).join(", ")
              }}
            </v-chip>
            <v-alert
              v-if="selectedInstallPlugin.astrbot_version_supported === false"
              type="error"
              variant="tonal"
              density="comfortable"
              class="market-install-alert mt-2 mb-3"
              :title="tm('messages.incompatibleAstrbotVersion')"
            >
              {{ selectedInstallPlugin.astrbot_support_message }}
            </v-alert>
          </div>

          <div
            v-if="selectedInstallSourceUrl"
            class="market-install-confirm__section-title mt-4"
          >
            {{ tm("dialogs.install.sectionTitle") }}
          </div>
          <div
            v-if="selectedInstallSourceUrl"
            class="market-install-source text-caption text-medium-emphasis mb-3"
          >
            <div>{{ tm("dialogs.install.downloadSource") }}</div>
            <div class="market-install-source__url">
              {{ selectedInstallSourceUrl }}
            </div>
          </div>

          <v-alert
            v-if="marketInstallLink && selectedMarketInstallPlugin.tags?.includes('danger')"
            type="warning"
            variant="tonal"
            class="mt-4"
          >
            {{ tm("dialogs.danger_warning.message") }}
          </v-alert>

          <v-alert
            v-if="installUsesRepositorySource"
            type="warning"
            variant="tonal"
            density="comfortable"
            class="market-install-alert mt-4 mb-4"
          >
            {{ tm("dialogs.install.repositorySecurityWarning") }}
          </v-alert>

          <ProxySelector
            v-if="installUsesGithubArchiveSource"
            class="mt-4"
          />
        </div>

        <template v-else>
          <v-tabs
            v-model="uploadTab"
            color="primary"
            class="install-tabs"
            :disabled="installSubmitting"
          >
            <v-tab value="file">{{ tm("dialogs.install.fromFile") }}</v-tab>
            <v-tab value="url">{{ tm("dialogs.install.fromUrl") }}</v-tab>
            <v-tab value="remote">{{ tm("dialogs.remote.title") }}</v-tab>
          </v-tabs>

          <v-window v-model="uploadTab" class="mt-4" :disabled="installSubmitting">
            <v-window-item value="file">
              <div class="d-flex flex-column align-center justify-center pa-4">
                <v-file-input
                  ref="fileInput"
                  v-model="upload_file"
                  :label="tm('upload.selectFile')"
                  accept=".zip"
                  hide-details
                  hide-input
                  class="d-none"
                ></v-file-input>

                <v-btn
                  color="primary"
                  variant="tonal"
                  size="large"
                  :disabled="installSubmitting"
                  prepend-icon="mdi-upload"
                  @click="$refs.fileInput.click()"
                >
                  {{ tm("buttons.selectFile") }}
                </v-btn>

                <div class="text-body-2 text-medium-emphasis mt-2">
                  {{ tm("messages.supportedFormats") }}
                </div>

                <div v-if="upload_file" class="mt-4 text-center">
                  <v-chip
                    color="primary"
                    size="large"
                    :closable="!installSubmitting"
                    @click:close="upload_file = null"
                  >
                    {{ upload_file.name }}
                    <template v-slot:append>
                      <span class="text-caption ml-2"
                        >({{ (upload_file.size / 1024).toFixed(1) }}KB)</span
                      >
                    </template>
                  </v-chip>
                </div>
              </div>
            </v-window-item>

            <v-window-item value="url">
              <div class="pa-4">
                <v-text-field
                  v-model="extension_url"
                  :label="tm('upload.enterUrl')"
                  :readonly="installSubmitting"
                  variant="outlined"
                  prepend-inner-icon="mdi-link"
                  hide-details
                  class="rounded-lg mb-4"
                  placeholder="https://github.com/owner/repo or git@host:owner/repo.git"
                ></v-text-field>

                <div v-if="selectedInstallPlugin" class="mb-3">
                  <v-chip
                    v-if="selectedInstallPlugin.astrbot_version"
                    size="small"
                    color="secondary"
                    variant="outlined"
                    class="mr-2 mb-2"
                  >
                    {{ tm("card.status.astrbotVersion") }}:
                    {{ selectedInstallPlugin.astrbot_version }}
                  </v-chip>
                  <v-chip
                    v-if="
                      normalizePlatformList(
                        selectedInstallPlugin.support_platforms,
                      ).length
                    "
                    size="small"
                    color="info"
                    variant="outlined"
                    class="mb-2"
                  >
                    {{ tm("card.status.supportPlatform") }}:
                    {{
                      getPlatformDisplayList(
                        selectedInstallPlugin.support_platforms,
                      ).join(", ")
                    }}
                  </v-chip>
                </div>

                <div
                  v-if="selectedInstallSourceUrl"
                  class="market-install-confirm__section-title mt-4"
                >
                  {{ tm("dialogs.install.sectionTitle") }}
                </div>
                <div
                  v-if="selectedInstallSourceUrl"
                  class="market-install-source text-caption text-medium-emphasis mb-3"
                >
                  <div>{{ tm("dialogs.install.downloadSource") }}</div>
                  <div class="market-install-source__url">
                    {{ selectedInstallSourceUrl }}
                  </div>
                </div>

                <v-alert
                  v-if="installUrlError"
                  type="error"
                  variant="tonal"
                  density="comfortable"
                  class="market-install-alert mb-4"
                >
                  {{ installUrlError }}
                </v-alert>
                <div
                  v-else-if="installSubmitting"
                  class="d-flex align-center text-caption text-medium-emphasis mb-4"
                  style="gap: 8px"
                >
                  <v-progress-circular
                    indeterminate
                    size="16"
                    width="2"
                    color="primary"
                  />
                  {{ tm("messages.validatingPlugin") }}
                </div>

                <v-alert
                  v-if="installUsesRepositorySource"
                  type="warning"
                  variant="tonal"
                  density="comfortable"
                  class="market-install-alert mb-4"
                >
                  {{ tm("dialogs.install.repositorySecurityWarning") }}
                </v-alert>

                <ProxySelector
                  v-if="installUsesGithubArchiveSource"
                ></ProxySelector>
              </div>
            </v-window-item>
            <v-window-item value="remote">
              <RemotePluginInstall
                v-if="dialog && uploadTab === 'remote'"
                ref="remoteInstall"
                v-model:submitting="installSubmitting"
                @review="installReview = $event"
              />
            </v-window-item>
          </v-window>
        </template>
      </v-card-text>

      <v-card-actions class="pa-4 pt-2">
        <v-spacer></v-spacer>
        <v-btn
          color="grey"
          variant="text"
          :disabled="installSubmitting || marketInstallLink?.saving"
          @click="closeInstallDialog"
        >
          {{ tm("buttons.cancel") }}
        </v-btn>
        <v-btn
          v-if="uploadTab === 'remote'"
          v-show="!remoteInstall?.pending"
          type="submit"
          form="connect-remote-plugin"
          color="primary"
          variant="tonal"
          :loading="installSubmitting"
          :disabled="!remoteInstall?.canConnect"
        >
          {{ tm(remoteInstall?.mode === "reverse" ? "dialogs.remote.generate" : "dialogs.remote.connect") }}
        </v-btn>
        <v-btn
          v-else-if="marketInstallLink && !selectedMarketInstallPlugin"
          v-show="!marketInstallLink.loading && (marketInstallLink.needsSource || marketInstallLink.error)"
          color="primary"
          variant="tonal"
          @click="resolveMarketInstallLink(marketInstallLink.needsSource)"
        >
          {{ tm(marketInstallLink.needsSource ? "dialogs.install.addSourceAndContinue" : "dialogs.install.retryPreview") }}
        </v-btn>
        <v-btn
          v-else
          color="primary"
          variant="tonal"
          :loading="installSubmitting"
          :disabled="
            loading_ ||
            installSubmitting ||
            (!upload_file && !extension_url?.trim()) ||
            selectedMarketInstallPlugin?.astrbot_version_supported === false
          "
          @click="newExtension()"
        >
          {{ tm("buttons.next") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 插件源管理对话框 -->
  <v-dialog v-model="showSourceManagerDialog" width="640">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{
        tm("market.sourceManagement")
      }}</v-card-title>
      <v-card-text>
        <div class="d-flex align-center justify-space-between mb-2">
          <div class="text-subtitle-2">{{ tm("market.availableSources") }}</div>
          <v-btn
            size="small"
            color="primary"
            variant="tonal"
            prepend-icon="mdi-plus"
            @click="addCustomSource"
          >
            {{ tm("market.addSource") }}
          </v-btn>
        </div>

        <v-list density="compact" nav class="pa-0">
          <v-list-item
            rounded="md"
            color="primary"
            :active="selectedSource === null"
            @click="selectPluginSource(null)"
          >
            <template v-slot:prepend>
              <v-icon
                icon="mdi-shield-check"
                size="small"
                class="mr-2"
              ></v-icon>
            </template>
            <v-list-item-title>{{
              tm("market.defaultSource")
            }}</v-list-item-title>
          </v-list-item>

          <v-list-item
            v-for="source in customSources"
            :key="source.url"
            rounded="md"
            color="primary"
            :active="selectedSource === source.url"
            @click="selectPluginSource(source.url)"
          >
            <template v-slot:prepend>
              <v-icon
                icon="mdi-link-variant"
                size="small"
                class="mr-2"
              ></v-icon>
            </template>
            <v-list-item-title>{{ source.name }}</v-list-item-title>
            <v-list-item-subtitle class="text-caption">{{
              source.url
            }}</v-list-item-subtitle>
            <template v-slot:append>
              <v-btn
                icon="mdi-pencil-outline"
                size="small"
                variant="text"
                color="medium-emphasis"
                @click.stop="editCustomSource(source)"
              ></v-btn>
              <v-btn
                icon="mdi-trash-can-outline"
                size="small"
                variant="text"
                color="error"
                @click.stop="removeCustomSource(source)"
              ></v-btn>
            </template>
          </v-list-item>
        </v-list>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn
          color="primary"
          variant="text"
          @click="showSourceManagerDialog = false"
          >{{ tm("buttons.close") }}</v-btn
        >
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 添加/编辑自定义插件源对话框 -->
  <v-dialog v-model="showSourceDialog" width="500">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{
        editingSource ? tm("market.editSource") : tm("market.addSource")
      }}</v-card-title>
      <v-card-text>
        <div class="pa-2">
          <v-text-field
            v-model="sourceUrl"
            :label="tm('market.sourceUrl')"
            variant="outlined"
            prepend-inner-icon="mdi-link"
            hide-details
            placeholder="https://example.com/plugins.json"
          ></v-text-field>

          <div class="text-caption text-medium-emphasis mt-2">
            {{ tm("messages.enterJsonUrl") }}
          </div>

          <v-alert
            v-if="sourceResolveVisible && sourceResolveCurrent"
            type="success"
            variant="tonal"
            density="compact"
            class="mt-4"
          >
            <div class="text-body-2">{{ tm("market.sourceResolved") }}</div>
            <div
              v-if="sourceMarketMeta?.name || sourceMarketMeta?.version"
              class="text-caption mt-1"
            >
              <span v-if="sourceMarketMeta?.name">{{
                sourceMarketMeta.name
              }}</span>
              <span v-if="sourceMarketMeta?.version">
                v{{ sourceMarketMeta.version }}
              </span>
            </div>
          </v-alert>

          <v-text-field
            v-if="editingSource || sourceResolveCurrent"
            v-model="sourceName"
            :label="tm('market.sourceName')"
            variant="outlined"
            prepend-inner-icon="mdi-rename-box"
            hide-details
            class="mt-4"
            placeholder="我的插件源"
          ></v-text-field>
        </div>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn color="grey" variant="text" @click="showSourceDialog = false">{{
          tm("buttons.cancel")
        }}</v-btn>
        <v-btn
          color="primary"
          variant="tonal"
          :loading="sourceResolving"
          :disabled="
            sourceResolving || (!sourceResolveCurrent && !sourceUrl.trim())
          "
          @click="
            sourceResolveCurrent ? saveCustomSource() : resolveCustomSource()
          "
          >{{
            sourceResolveCurrent ? tm("buttons.save") : tm("buttons.next")
          }}</v-btn
        >
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 删除插件源确认对话框 -->
  <v-dialog v-model="showRemoveSourceDialog" width="400">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
        <v-icon color="warning" class="mr-2">mdi-alert-circle</v-icon>
        {{ tm("dialogs.uninstall.title") }}
      </v-card-title>
      <v-card-text>
        <div>{{ tm("market.confirmRemoveSource") }}</div>
        <div v-if="sourceToRemove" class="mt-2">
          <strong>{{ sourceToRemove.name }}</strong>
          <div class="text-caption">{{ sourceToRemove.url }}</div>
        </div>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn
          color="grey"
          variant="text"
          @click="showRemoveSourceDialog = false"
          >{{ tm("buttons.cancel") }}</v-btn
        >
        <v-btn color="error" variant="tonal" @click="confirmRemoveSource">{{
          tm("buttons.deleteSource")
        }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- Update plugin confirmation dialog -->
  <v-dialog
    v-model="updateConfirmDialog.show"
    :width="showUpdateChangelog ? 720 : 500"
    :persistent="updateSubmitting"
    :scrollable="showUpdateChangelog"
  >
    <v-card class="rounded-lg">
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
        <v-icon v-if="updateConfirmDialog.force" color="info" class="mr-2">
          mdi-information-outline
        </v-icon>
        {{
          tm(updateConfirmDialog.force ? "dialogs.forceUpdate.title" : "dialogs.update.title")
        }}
      </v-card-title>
      <v-card-text>
        <div class="market-install-confirm">
          <div class="market-install-confirm__header">
            <img
              :src="updateDialogPluginLogo"
              :alt="updateDialogPluginName"
              class="market-install-confirm__logo"
            />
            <div class="market-install-confirm__meta">
              <div class="market-install-confirm__name">
                {{ updateDialogPluginName }}
              </div>
              <div
                v-if="updateDialogCurrentVersion || updateDialogTargetVersion"
                class="market-install-confirm__author"
              >
                <template v-if="updateDialogTargetVersion">
                  {{ updateDialogCurrentVersion || tm("status.unknown") }}
                  <v-icon icon="mdi-arrow-right" size="14" class="mx-1" />
                  {{ updateDialogTargetVersion }}
                </template>
                <template v-else>
                  {{ tm("detail.info.version") }}:
                  {{ updateDialogCurrentVersion || tm("status.unknown") }}
                </template>
              </div>
            </div>
          </div>

          <p v-if="updateConfirmDialog.force" class="mt-4">
            {{ tm("dialogs.forceUpdate.message") }}
          </p>

          <template v-if="updateConfirmDialog.show && showUpdateChangelog">
            <v-divider class="my-4" />
            <div class="market-install-confirm__section-title">
              {{ tm("detail.changelogTitle") }}
            </div>
            <PluginUpdateChangelog
              :key="updateChangelogKey"
              :url="updateDialogChangelogUrl"
              @missing="updateChangelogMissing = true"
            />
          </template>

          <v-divider class="my-4" />

          <div
            v-if="selectedUpdateSourceUrl"
            class="market-install-confirm__section-title"
          >
            {{ tm("dialogs.update.sectionTitle") }}
          </div>
          <div
            v-if="selectedUpdateSourceUrl"
            class="market-install-source text-caption text-medium-emphasis mb-3"
          >
            <div>{{ tm("dialogs.update.downloadSource") }}</div>
            <div class="market-install-source__url">
              {{ selectedUpdateSourceUrl }}
            </div>
          </div>

          <v-alert
            v-if="updateUsesRepositorySource"
            type="warning"
            variant="tonal"
            density="comfortable"
            class="market-install-alert mt-4 mb-4"
          >
            {{ tm("dialogs.install.repositorySecurityWarning") }}
          </v-alert>

          <ProxySelector
            v-if="updateUsesGithubArchiveSource"
            class="mt-4"
          />
        </div>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn
          color="grey"
          variant="text"
          :disabled="updateSubmitting"
          @click="updateConfirmDialog.show = false"
        >
          {{ tm("buttons.cancel") }}
        </v-btn>
        <v-btn
          color="primary"
          variant="tonal"
          :loading="updateSubmitting"
          :disabled="updateSubmitting || !selectedUpdateExtension"
          @click="confirmUpdatePlugin"
        >
          {{
            tm(updateConfirmDialog.force ? "dialogs.forceUpdate.confirm" : "dialogs.update.confirm")
          }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
#install-title {
  font-size: 1.0625rem;
}

.install-tabs :deep(.v-slide-group__content) {
  flex-basis: 100%;
}

.install-tabs .v-tab {
  flex-shrink: 1;
  min-width: 0;
  padding-inline: 10px;
}

.install-tabs :deep(.v-btn__content) {
  white-space: normal;
  text-wrap: balance;
  line-height: 1.25;
}

@media (max-width: 500px) {
  .install-tabs .v-tab {
    font-size: 0.75rem;
    padding-inline: 5px;
    flex-grow: 1;
  }
}

.plugin-config-form {
  /* v-card-text padding, published for the fold headers so their hover highlight
     reaches the card edges. */
  --config-group-inset: 16px;
}

.extension-page {
  margin: 0 auto;
  max-width: 1200px;
  width: 100%;
}

.plugin-handler-item {
  margin-bottom: 10px;
  padding: 5px;
  border-radius: 5px;
  background-color: #f5f5f5;
}

.fab-button {
  transition: all 0.3s cubic-bezier(0.25, 0.8, 0.25, 1);
  box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1);
}

.fab-button:hover {
  transform: translateY(-4px) scale(1.05);
  box-shadow: 0 12px 20px rgba(var(--v-theme-primary), 0.4);
}

.market-install-confirm {
  padding: 8px;
}

.market-install-confirm__header {
  align-items: center;
  display: flex;
  gap: 16px;
}

.market-install-confirm__logo {
  border-radius: 14px;
  height: 64px;
  object-fit: cover;
  width: 64px;
}

.market-install-confirm__meta {
  min-width: 0;
}

.market-install-confirm__name {
  color: rgba(var(--v-theme-on-surface), 0.92);
  font-size: 1.25rem;
  font-weight: 700;
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-install-confirm__author,
.market-install-confirm__desc {
  color: rgba(var(--v-theme-on-surface), 0.64);
  line-height: 1.55;
  font-size: 0.875rem;
}

.market-install-confirm__section-title {
  color: rgba(var(--v-theme-on-surface), 0.92);
  font-weight: 700;
  margin-bottom: 8px;
}

.market-install-alert {
  font-size: 0.8125rem;
  line-height: 1.45;
}

.market-install-source {
  min-width: 0;
}

.market-install-source__url {
  overflow-x: auto;
  white-space: nowrap;
}
</style>

<style>
.v-theme--PurpleThemeDark .extension-page .plugin-handler-item {
  background-color: rgb(var(--v-theme-mcpCardBg));
}
</style>

<style scoped src="@/styles/config-form.css"></style>
