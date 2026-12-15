<script setup>
import MarketPluginCard from "@/components/extension/MarketPluginCard.vue";
import PluginSortControl from "@/components/extension/PluginSortControl.vue";
import { computed, ref, watch } from "vue";
import { normalizeTextInput } from "@/utils/inputValue";
import {
  DEFAULT_MARKET_UPDATED_WITHIN_DAYS,
  MARKET_WINDOW_CUSTOM_INPUT,
  MS_PER_DAY,
} from "@/utils/pluginFreshness.mjs";

const props = defineProps({
  state: {
    type: Object,
    required: true,
  },
});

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
  validTabs,
  isValidTab,
  getLocationHash,
  extractTabFromHash,
  syncTabFromHash,
  extension_data,
  getInitialShowReserved,
  showReserved,
  snack_message,
  snack_show,
  snack_success,
  configDialog,
  extension_config,
  pluginMarketData,
  curr_namespace,
  updatingAll,
  readmeDialog,
  updateAllConfirmDialog,
  changelogDialog,
  getInitialListViewMode,
  isListView,
  pluginSearch,
  loading_,
  currentPage,
  dangerConfirmDialog,
  selectedDangerPlugin,
  selectedMarketInstallPlugin,
  showUninstallDialog,
  uninstallTarget,
  showSourceDialog,
  showSourceManagerDialog,
  sourceName,
  sourceUrl,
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
  marketCategoryFilter,
  marketCategoryItems,
  marketUpdatedWithin,
  marketUpdatedWithinOptions,
  marketCustomDate,
  hiddenMarketPlugins,
  getMarketPluginKey,
  normalizeStr,
  toPinyinText,
  toInitials,
  pluginHeaders,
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
  toggleShowReserved,
  toast,
  getExtensions,
  checkUpdate,
  uninstallExtension,
  handleUninstallConfirm,
  updateExtension,
  pluginOn,
  pluginOff,
  openExtensionConfig,
  updateConfig,
  showPluginInfo,
  reloadPlugin,
  viewReadme,
  viewChangelog,
  openInstallDialog,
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
  saveCustomSource,
  trimExtensionName,
  checkAlreadyInstalled,
  newExtension,
  normalizePlatformList,
  getPlatformDisplayList,
  resolveSelectedInstallPlugin,
  selectedInstallPlugin,
  refreshPluginMarket,
  handleLocaleChange,
  searchDebounceTimer,
} = props.state;

const currentSourceName = computed(() => {
  if (!selectedSource.value) {
    return tm("market.defaultSource");
  }
  const matched = customSources.value.find(
    (s) => s.url === selectedSource.value,
  );
  return matched?.name || tm("market.defaultSource");
});

const marketSortItems = computed(() => [
  { title: tm("sort.default"), value: "default" },
  { title: tm("sort.stars"), value: "stars" },
  { title: tm("sort.downloads"), value: "downloads" },
  { title: tm("sort.author"), value: "author" },
  { title: tm("sort.updated"), value: "updated" },
]);

// One explicit label per preset keeps each locale's wording natural; 0 is the
// "all time" escape hatch that turns the filter off. The preset order still
// comes from the shared list so the two never drift apart. The hidden count is
// rendered next to the drawer trigger instead of inside the selected option.
const updatedWithinItems = computed(() => {
  const titles = {
    30: tm("market.updatedWithin.m1"),
    90: tm("market.updatedWithin.m3"),
    182: tm("market.updatedWithin.m6"),
    365: tm("market.updatedWithin.y1"),
    730: tm("market.updatedWithin.y2"),
  };
  const customDate = marketCustomDate.value;
  const presets = marketUpdatedWithinOptions.filter((days) => days > 0);
  return [
    {
      title: customDate
        ? tm("market.updatedWithin.customWithDate", { date: customDate })
        : tm("market.updatedWithin.custom"),
      value: MARKET_WINDOW_CUSTOM_INPUT,
    },
    ...presets.map((days) => ({
      title: titles[days],
      value: days,
    })),
    { title: tm("market.updatedWithin.all"), value: 0 },
  ];
});

// Sort and freshness controls live in a right-side drawer so the filter row
// keeps room for the category chips as more filters are added.
const filterSidebarOpen = ref(false);

// Format a timestamp as the `YYYY-MM-DD` value a native date field expects,
// in the browser's time zone so the picked day matches the displayed one.
const toDateInput = (timestamp) => {
  const date = new Date(timestamp);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
};

const todayDate = () => toDateInput(Date.now());

// Remembered so a custom range starts where the previous preset left off.
const lastPresetDays = ref(DEFAULT_MARKET_UPDATED_WITHIN_DAYS);

// Store whatever the field emits, including an empty value: clearing the field
// has to drop the cutoff instead of silently keeping the previous date active.
const applyCustomDate = (value) => {
  marketCustomDate.value = typeof value === "string" ? value.trim() : "";
};

// Selecting the custom entry reveals its date field inside the panel; it seeds
// the field from the previous preset so the picker never opens empty.
const onUpdatedWithinChange = (value) => {
  if (typeof value === "number") {
    lastPresetDays.value = value;
  }
  marketUpdatedWithin.value = value;
  if (value === MARKET_WINDOW_CUSTOM_INPUT && !marketCustomDate.value) {
    const days =
      lastPresetDays.value > 0
        ? lastPresetDays.value
        : DEFAULT_MARKET_UPDATED_WITHIN_DAYS;
    marketCustomDate.value = toDateInput(Date.now() - days * MS_PER_DAY);
  }
};

// Restores the panel controls only; search and category stay as the user left
// them because they are not part of the panel.
const resetMarketFilters = () => {
  sortBy.value = "default";
  sortOrder.value = "desc";
  marketUpdatedWithin.value = DEFAULT_MARKET_UPDATED_WITHIN_DAYS;
  marketCustomDate.value = "";
  lastPresetDays.value = DEFAULT_MARKET_UPDATED_WITHIN_DAYS;
};

// One scrollable chip row at every width; a toggle expands it into wrapped rows
// when the categories do not fit on a single line.
const categoryChipsExpanded = ref(false);
const categoryChipsOverflow = ref(false);
const chipsRowEl = ref(null);

const measureCategoryChips = () => {
  const el = chipsRowEl.value;
  if (!el || marketCategoryItems.value.length === 1) {
    categoryChipsExpanded.value = false;
    categoryChipsOverflow.value = false;
    return;
  }
  // Only the collapsed row can overflow; keep the toggle visible while expanded.
  if (categoryChipsExpanded.value) return;
  // Use the full row width so the toggle's own width cannot keep it visible.
  categoryChipsOverflow.value = el.scrollWidth > el.parentElement.clientWidth;
};

const chipsToggleVisible = computed(
  () => categoryChipsOverflow.value || categoryChipsExpanded.value,
);

// The chip row hides its scrollbar, so a vertical wheel over it scrolls the row
// horizontally. While the row can scroll it also swallows the wheel, so reaching
// the end does not suddenly scroll the whole page; moving the pointer away gives
// the wheel back to the page.
const onCategoryChipsWheel = (event) => {
  const el = chipsRowEl.value;
  if (!el || categoryChipsExpanded.value) return;
  const maxScroll = el.scrollWidth - el.clientWidth;
  if (maxScroll <= 0) return;
  if (Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;

  const delta = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
  el.scrollLeft = Math.max(0, Math.min(maxScroll, el.scrollLeft + delta));
  event.preventDefault();
};

watch(selectedSource, () => {
  categoryChipsExpanded.value = false;
});

watch(
  [marketCategoryItems, activeTab, categoryChipsExpanded],
  measureCategoryChips,
  { flush: "post" },
);

watch(chipsRowEl, (el, _, onCleanup) => {
  if (!el) return;
  const observer = new ResizeObserver(measureCategoryChips);
  observer.observe(el);
  onCleanup(() => observer.disconnect());
});

// Navigate with the unique market plugin key instead of the metadata name —
// two market entries can share the same `name`.
const openMarketPluginDetail = (plugin) => {
  const pluginKey = getMarketPluginKey(plugin);
  if (!pluginKey) return;
  router.push({
    name: "ExtensionMarketDetails",
    params: { pluginId: pluginKey },
  });
};
</script>

<template>
  <v-tab-item v-show="activeTab === 'market'">
    <div class="mb-6 pt-4 pb-4">
      <div class="market-header-row d-flex align-center">
        <div class="market-header-primary d-flex align-center">
          <v-tabs
            model-value="market"
            bg-color="transparent"
            class="plugin-view-tabs"
            height="42"
          >
            <v-tab
              value="installed"
              :to="{ name: 'Extensions' }"
              class="plugin-view-tab text-none"
              :ripple="false"
            >
              {{ tm("titles.installedAstrBotPlugins") }}
            </v-tab>
            <v-tab
              value="market"
              :to="{ name: 'ExtensionMarketplace' }"
              class="plugin-view-tab text-none"
              :ripple="false"
            >
              {{ tm("tabs.market") }}
            </v-tab>
          </v-tabs>

          <v-tooltip location="top" :text="tm('market.sourceManagement')">
            <template v-slot:activator="{ props }">
              <v-btn
                v-bind="props"
                variant="tonal"
                rounded="md"
                color="primary"
                class="market-source-button text-none px-2"
                @click="openSourceManagerDialog"
              >
                <v-icon size="18" class="mr-1">mdi-source-branch</v-icon>
                <span class="text-truncate" style="max-width: 180px">
                  {{ currentSourceName }}
                </span>
              </v-btn>
            </template>
          </v-tooltip>

          <v-tooltip location="top" :text="tm('market.refresh')">
            <template v-slot:activator="{ props }">
              <v-btn
                v-bind="props"
                icon
                variant="text"
                size="small"
                :loading="loading_ || refreshingMarket"
                :disabled="loading_ || refreshingMarket"
                :aria-label="tm('market.refresh')"
                @click="refreshPluginMarket"
              >
                <v-icon>mdi-refresh</v-icon>
              </v-btn>
            </template>
          </v-tooltip>
        </div>

        <v-text-field
          :model-value="marketSearch"
          @update:model-value="marketSearch = normalizeTextInput($event)"
          class="market-search-field ml-auto"
          density="compact"
          :label="tm('search.marketPlaceholder')"
          prepend-inner-icon="mdi-magnify"
          clearable
          variant="solo-filled"
          flat
          hide-details
          single-line
        >
        </v-text-field>
      </div>

      <div
        class="d-flex align-center text-caption text-medium-emphasis mt-2"
        style="color: grey; line-height: 1.4"
      >
        <v-icon size="16" class="mr-1">mdi-alert-outline</v-icon>
        <span>{{ tm("market.sourceSafetyWarning") }}</span>
      </div>
    </div>

    <!-- <small style="color: var(--v-theme-secondaryText);">每个插件都是作者无偿提供的的劳动成果。如果您喜欢某个插件，请 Star！</small> -->

    <!-- FAB Button -->
    <v-tooltip :text="tm('market.installPlugin')" location="left">
      <template v-slot:activator="{ props }">
        <button
          v-bind="props"
          type="button"
          class="v-btn v-btn--elevated v-btn--icon v-theme--PurpleThemeDark bg-darkprimary v-btn--density-default v-btn--size-x-large v-btn--variant-elevated fab-button"
          style="
            position: fixed;
            right: 52px;
            bottom: 52px;
            z-index: 10000;
            border-radius: 16px;
          "
          @click="openInstallDialog"
        >
          <span class="v-btn__overlay"></span>
          <span class="v-btn__underlay"></span>
          <span class="v-btn__content" data-no-activator="">
            <i
              class="mdi-plus mdi v-icon notranslate v-theme--PurpleThemeDark v-icon--size-default"
              aria-hidden="true"
              style="font-size: 32px"
            ></i>
          </span>
        </button>
      </template>
    </v-tooltip>

    <div class="mt-4">
      <div class="market-category-row">
        <div
          class="market-category-chips"
          :class="{ 'is-expanded': categoryChipsExpanded }"
        >
          <div
            id="market-category-filters"
            ref="chipsRowEl"
            class="market-category-chips-scroll"
            role="group"
            :aria-label="tm('market.category')"
            @wheel="onCategoryChipsWheel"
          >
            <button
              v-for="item in marketCategoryItems"
              :key="item.value"
              type="button"
              class="market-category-chip"
              :class="{ 'is-active': marketCategoryFilter === item.value }"
              :aria-pressed="marketCategoryFilter === item.value"
              @click="marketCategoryFilter = item.value"
            >
              {{ item.label }}
              <span class="market-category-chip-count">{{ item.count }}</span>
            </button>
          </div>
          <v-btn
            v-if="chipsToggleVisible"
            icon
            size="x-small"
            variant="text"
            class="market-category-chips-toggle"
            aria-controls="market-category-filters"
            :aria-expanded="categoryChipsExpanded"
            :aria-label="
              categoryChipsExpanded
                ? tm('market.collapseCategories')
                : tm('market.expandCategories')
            "
            @click="categoryChipsExpanded = !categoryChipsExpanded"
          >
            <v-icon size="18">
              {{
                categoryChipsExpanded ? "mdi-chevron-up" : "mdi-chevron-down"
              }}
            </v-icon>
          </v-btn>
        </div>

        <div class="market-category-row-actions">
          <v-btn
            class="market-filter-trigger text-none"
            :variant="filterSidebarOpen ? 'flat' : 'tonal'"
            rounded="md"
            color="primary"
            prepend-icon="mdi-tune-variant"
            :aria-expanded="filterSidebarOpen"
            aria-controls="market-filter-panel"
            @click="filterSidebarOpen = !filterSidebarOpen"
          >
            {{ tm("market.filter.open") }}
          </v-btn>
        </div>
      </div>

      <!-- The panel floats over the grid inside the market card. Its height
           follows the list, so it grows with the cards and stops at the last
           row instead of running on into the area below. -->
      <div class="market-content">
        <div class="market-content-main">
          <div
            v-if="paginatedPlugins.length === 0"
            class="market-empty text-center"
          >
            <v-icon size="64" color="info" class="mb-4"
              >mdi-puzzle-outline</v-icon
            >
            <div class="text-h5 mb-2">{{ tm("empty.noPlugins") }}</div>
            <div class="text-body-1">{{ tm("empty.noPluginsDesc") }}</div>
          </div>

          <v-row v-else style="min-height: 26rem" dense>
            <v-col
              v-for="plugin in paginatedPlugins"
              :key="getMarketPluginKey(plugin)"
              cols="12"
              md="6"
              lg="4"
              class="pb-2"
            >
              <MarketPluginCard
                :plugin="plugin"
                :show-plugin-full-name="showPluginFullName"
                @install="handleInstallPlugin"
                @open="openMarketPluginDetail"
              />
            </v-col>
          </v-row>

          <div class="d-flex justify-center mt-4" v-if="totalPages > 1">
            <v-pagination
              v-model="currentPage"
              :length="totalPages"
              :total-visible="7"
              size="small"
            ></v-pagination>
          </div>

          <aside
            v-show="filterSidebarOpen"
            id="market-filter-panel"
            class="market-filter-panel"
            :aria-label="tm('market.filter.title')"
          >
            <div class="market-filter-panel__header">
              <span class="market-filter-panel__title">
                {{ tm("market.filter.title") }}
              </span>
              <v-btn
                icon
                variant="text"
                size="small"
                :aria-label="tm('market.filter.close')"
                @click="filterSidebarOpen = false"
              >
                <v-icon>mdi-close</v-icon>
              </v-btn>
            </div>
            <v-divider />

            <div class="market-filter-panel__body">
              <section class="market-filter-section">
                <div class="market-filter-section__title">
                  {{ tm("market.filter.sortSection") }}
                </div>
                <PluginSortControl
                  class="market-sort-control"
                  v-model="sortBy"
                  :items="marketSortItems"
                  :label="tm('sort.by')"
                  :order="sortOrder"
                  :ascending-label="tm('sort.ascending')"
                  :descending-label="tm('sort.descending')"
                  :show-order="sortBy !== 'default'"
                  @update:order="sortOrder = $event"
                />
              </section>

              <v-divider class="my-5" />

              <section class="market-filter-section">
                <div class="market-filter-section__title">
                  {{ tm("market.filter.updatedSection") }}
                </div>
                <v-select
                  :model-value="marketUpdatedWithin"
                  :items="updatedWithinItems"
                  density="compact"
                  variant="outlined"
                  hide-details
                  :label="tm('market.updatedWithin.label')"
                  class="market-filter-select"
                  @update:model-value="onUpdatedWithinChange"
                >
                  <template #prepend-inner>
                    <v-icon size="small">mdi-clock-outline</v-icon>
                  </template>
                </v-select>

                <v-text-field
                  v-if="marketUpdatedWithin === MARKET_WINDOW_CUSTOM_INPUT"
                  :model-value="marketCustomDate"
                  type="date"
                  :max="todayDate()"
                  :label="tm('market.updatedWithin.pickDate')"
                  variant="outlined"
                  density="comfortable"
                  hide-details
                  class="mt-3"
                  @update:model-value="applyCustomDate"
                />

                <div class="market-filter-note">
                  <v-icon size="15">mdi-eye-off-outline</v-icon>
                  {{
                    tm("market.filter.hiddenCount", {
                      count: hiddenMarketPlugins.length,
                    })
                  }}
                </div>
              </section>

              <v-btn
                class="market-filter-reset mt-6 text-none"
                variant="text"
                block
                @click="resetMarketFilters"
              >
                {{ tm("market.filter.reset") }}
              </v-btn>
            </div>
          </aside>

          <v-expand-transition>
            <div v-if="randomPlugins.length > 0">
              <div
                class="d-flex align-center mb-2 mt-4"
                style="
                  justify-content: space-between;
                  flex-wrap: wrap;
                  gap: 8px;
                "
              >
                <h2>
                  {{ tm("market.randomPlugins") }}
                </h2>
                <v-btn
                  color="primary"
                  variant="tonal"
                  prepend-icon="mdi-shuffle-variant"
                  :disabled="pluginMarketData.length === 0"
                  @click="refreshRandomPlugins"
                >
                  {{ tm("buttons.reshuffle") }}
                </v-btn>
              </div>

              <v-row class="mb-6" dense>
                <v-col
                  v-for="plugin in randomPlugins"
                  :key="getMarketPluginKey(plugin)"
                  cols="12"
                  md="6"
                  lg="4"
                  class="pb-2"
                >
                  <MarketPluginCard
                    :plugin="plugin"
                    :show-plugin-full-name="showPluginFullName"
                    @install="handleInstallPlugin"
                    @open="openMarketPluginDetail"
                  />
                </v-col>
              </v-row>
            </div>
          </v-expand-transition>
        </div>
      </div>
    </div>
  </v-tab-item>
</template>

<style scoped>
.plugin-view-tabs {
  background: transparent;
  flex: 0 0 auto;
}

.plugin-view-tab {
  color: rgba(var(--v-theme-on-surface), 0.54);
  font-size: 1.25rem;
  font-weight: 650;
  min-width: 0;
  padding: 0 10px;
}

.plugin-view-tab:first-child {
  padding-left: 0;
}

.plugin-view-tab.v-tab--selected {
  color: rgba(var(--v-theme-on-surface), 0.92);
}

.plugin-view-tabs :deep(.v-tabs-slider) {
  background: rgba(var(--v-theme-on-surface), 0.5);
  height: 2px;
}

.market-header-row,
.market-header-primary {
  gap: 12px;
}

.market-header-primary {
  min-width: 0;
}

/* The filter trigger keeps a fixed width so the button never jumps between
   "排序与筛选" labels or between locales; the source picker keeps its natural
   size and is deliberately left untouched. */
.market-filter-trigger {
  width: 132px;
}

.market-source-button {
  max-width: 220px;
}

.market-search-field {
  flex: 0 1 340px;
  max-width: 340px;
  min-width: 220px;
}

.market-category-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.market-empty {
  padding: 48px 0;
  color: rgba(var(--v-theme-on-surface), 0.7);
}

.market-category-row-actions {
  flex: 0 0 auto;
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 10px;
}

.market-content {
  position: relative;
}

.market-content-main {
  min-width: 0;
}

/* The panel opens inside the market card and floats over the grid: it is as
   tall as the card, inset from the edges like the list, and only covers the
   right part of the cards instead of pushing them around. */
.market-filter-panel {
  position: absolute;
  top: 0;
  right: 0;
  bottom: calc(var(--market-pager-height) + 16px);
  z-index: 2;
  display: flex;
  flex-direction: column;
  width: clamp(236px, 30%, 320px);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.12);
  border-radius: 12px;
  background: rgb(var(--v-theme-surface));
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.16);
  overflow: hidden;
}

.market-filter-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 12px 10px 16px;
}

.market-filter-panel__title {
  font-size: 0.9375rem;
  font-weight: 600;
}

.market-filter-panel__body {
  flex: 0 1 auto;
  min-height: 0;
  padding: 16px;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.market-filter-section__title {
  margin-bottom: 10px;
  color: rgba(var(--v-theme-on-surface), 0.7);
  font-size: 0.8125rem;
  font-weight: 600;
}

.market-filter-select :deep(.v-field__input),
.market-filter-select :deep(.v-field-label),
.market-filter-select :deep(.v-select__selection-text) {
  font-size: 0.875rem;
}

.market-filter-note {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 12px;
  color: rgba(var(--v-theme-on-surface), 0.6);
  font-size: 0.8125rem;
}

.market-filter-reset {
  color: rgba(var(--v-theme-on-surface), 0.7);
}

.market-category-chips {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.market-category-chips-scroll {
  flex: 1 1 auto;
  display: flex;
  gap: 6px;
  min-width: 0;
  overflow-x: auto;
  /* Pointer scrolling works through the wheel handler, so no scrollbar. */
  scrollbar-width: none;
  -ms-overflow-style: none;
}

.market-category-chips-scroll::-webkit-scrollbar {
  display: none;
}

.market-category-chips.is-expanded .market-category-chips-scroll {
  flex-wrap: wrap;
  overflow: visible;
}

.market-category-chips.is-expanded .market-category-chip {
  max-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
}

.market-category-chip {
  flex: 0 0 auto;
  padding: 4px 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.16);
  border-radius: 999px;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.75);
  font-size: 0.8125rem;
  white-space: nowrap;
  cursor: pointer;
}

.market-category-chip:hover {
  background: rgba(var(--v-theme-on-surface), 0.05);
}

.market-category-chip:focus-visible {
  outline: 2px solid rgb(var(--v-theme-on-surface));
  outline-offset: -2px;
}

.market-category-chip.is-active {
  border-color: rgb(var(--v-theme-primary));
  background: rgb(var(--v-theme-primary));
  color: rgb(var(--v-theme-on-primary));
  font-weight: 600;
}

.market-category-chip-count {
  margin-left: 2px;
  opacity: 0.7;
}

.market-category-chips-toggle {
  flex: 0 0 auto;
}

@media (max-width: 700px) {
  .market-header-row {
    align-items: stretch !important;
    flex-direction: column;
  }

  .market-header-primary {
    flex-wrap: wrap;
    gap: 8px;
  }

  .market-search-field {
    flex: none;
    margin-left: 0 !important;
    max-width: none;
    min-width: 0;
    width: 100%;
  }

  /* Small screens: categories keep the first line to themselves and the filter
     trigger drops to a second line, right-aligned. */
  .market-category-row {
    align-items: center;
    flex-wrap: wrap;
    column-gap: 6px;
    row-gap: 12px;
  }

  .market-category-chips {
    flex: 1 1 100%;
  }

  .market-category-row-actions {
    flex: 1 1 100%;
    margin-left: 0;
    justify-content: flex-end;
  }

  /* A phone is too narrow for a side panel: the panel takes the full card
     width and sits above the list in normal flow, so nothing can be painted
     underneath it. */
  .market-filter-panel {
    position: static;
    width: auto;
    max-height: none;
    margin-bottom: 12px;
  }

  .plugin-view-tab {
    font-size: 1.125rem;
    padding-inline: 8px;
  }
}
</style>
