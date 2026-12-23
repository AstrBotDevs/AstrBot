<template>
  <div class="provider-select-menu" :class="`provider-select-menu--${variant}`">
    <v-menu
      v-model="menuOpen"
      :close-on-content-click="false"
      :location="menuLocation"
      offset="10"
      transition="none"
      @update:model-value="handleMenuToggle"
    >
      <template #activator="{ props: menuProps }">
        <button
          v-bind="menuProps"
          class="provider-trigger"
          :class="`provider-trigger--${variant}`"
          type="button"
          :title="modelOnly ? (modelValue as string) || undefined : undefined"
        >
          <span class="provider-trigger-copy d-inline-flex align-baseline">
            <span class="provider-trigger-title">{{ triggerTitle }}</span>
          </span>
          <v-icon class="provider-trigger-chevron flex-0-0" size="18">
            mdi-chevron-down
          </v-icon>
        </button>
      </template>

      <v-card class="provider-menu-card" elevation="0">
        <div class="provider-menu-body">
          <div class="d-flex align-center ga-2 mb-2">
            <v-menu
              v-if="providerSources.length > 1"
              v-model="sourceMenuOpen"
              :close-on-content-click="false"
              offset="6"
              transition="none"
            >
              <template #activator="{ props: sourceMenuProps }">
                <button
                  v-bind="sourceMenuProps"
                  type="button"
                  class="provider-source-trigger"
                  :title="sharedTm('providerSelector.filterSource')"
                >
                  <span>{{
                    selectedSourceId || sharedTm("providerSelector.allSources")
                  }}</span>
                  <v-icon size="16">mdi-chevron-down</v-icon>
                </button>
              </template>
              <v-card class="provider-source-menu" elevation="0">
                <v-list density="compact" nav>
                  <v-list-item
                    :active="!selectedSourceId"
                    @click="
                      selectedSourceId = '';
                      sourceMenuOpen = false;
                    "
                  >
                    <v-list-item-title>{{
                      sharedTm("providerSelector.allSources")
                    }}</v-list-item-title>
                  </v-list-item>
                  <v-list-item
                    v-for="source in providerSources"
                    :key="source.id"
                    :active="selectedSourceId === source.id"
                    @click="
                      selectedSourceId = source.id;
                      sourceMenuOpen = false;
                    "
                  >
                    <v-list-item-title>{{ source.id }}</v-list-item-title>
                    <v-list-item-subtitle
                      v-if="source.apiBase"
                      :title="source.apiBase"
                      >{{ source.apiBase }}</v-list-item-subtitle
                    >
                  </v-list-item>
                </v-list>
              </v-card>
            </v-menu>
            <v-text-field
              v-model="searchQuery"
              :placeholder="sharedTm('providerSelector.searchPlaceholder')"
              hide-details
              variant="outlined"
              density="compact"
              prepend-inner-icon="mdi-magnify"
              class="provider-search"
              clearable
            />
          </div>

          <v-progress-linear
            v-if="loadingProviders"
            indeterminate
            color="primary"
            class="provider-loading"
          />

          <div
            v-if="multiple && selectedProviderIds.length > 0"
            class="selected-provider-section"
          >
            <div class="selected-provider-label">
              {{
                sharedTm("providerSelector.selectedModelCount", {
                  count: selectedProviderIds.length,
                })
              }}
            </div>
            <v-list density="compact" class="selected-provider-list">
              <v-list-item
                v-for="(providerId, index) in selectedProviderIds"
                :key="`selected-${providerId}`"
                rounded="lg"
                class="selected-provider-item"
              >
                <v-list-item-title class="provider-item-title">
                  {{ providerId }}
                </v-list-item-title>
                <template #append>
                  <div class="selected-provider-actions d-inline-flex align-center">
                    <v-btn
                      icon="mdi-arrow-up"
                      size="x-small"
                      variant="text"
                      :disabled="index === 0"
                      @click.stop="moveSelected(index, -1)"
                    />
                    <v-btn
                      icon="mdi-arrow-down"
                      size="x-small"
                      variant="text"
                      :disabled="index === selectedProviderIds.length - 1"
                      @click.stop="moveSelected(index, 1)"
                    />
                    <v-btn
                      icon="mdi-close"
                      size="x-small"
                      variant="text"
                      @click.stop="removeSelected(providerId)"
                    />
                  </div>
                </template>
              </v-list-item>
            </v-list>
            <v-divider class="provider-menu-divider" />
          </div>

          <v-list
            v-if="providersLoaded || !loadingProviders"
            ref="providerListRef"
            density="compact"
            nav
            class="provider-menu-list"
            @scroll.passive="providerScrollTop = $event.target.scrollTop"
          >
            <v-list-item
              v-if="!multiple && allowEmpty && !searchQuery"
              :active="!modelValue"
              rounded="lg"
              class="provider-menu-item"
              @click="clearSelection"
            >
              <v-list-item-title class="provider-item-title">
                {{
                  variant === "config"
                    ? sharedTm("providerSelector.clearSelection")
                    : sharedTm("providerSelector.defaultModel")
                }}
              </v-list-item-title>
              <v-list-item-subtitle class="provider-subtitle d-flex align-center">
                {{
                  variant === "config"
                    ? sharedTm("providerSelector.clearSelectionSubtitle")
                    : sharedTm("providerSelector.defaultModelSubtitle")
                }}
              </v-list-item-subtitle>
              <template #append>
                <v-icon
                  v-if="!modelValue"
                  class="provider-selected-icon"
                  size="18"
                >
                  mdi-check
                </v-icon>
              </template>
            </v-list-item>

            <div
              :style="{ height: `${visibleProviderGroups[0]?.top || 0}px` }"
              aria-hidden="true"
            />
            <div
              v-for="group in visibleProviderGroups"
              :key="group.id"
              class="provider-source-group"
            >
              <v-list-subheader class="provider-source-header">
                {{ group.id }}
              </v-list-subheader>
              <div
                :style="{ height: `${group.paddingTop}px` }"
                aria-hidden="true"
              />
              <v-list-item
                v-for="provider in group.providers"
                :key="provider.id"
                :data-selected="isProviderSelected(provider.id) || undefined"
                :active="isProviderSelected(provider.id)"
                rounded="lg"
                class="provider-menu-item"
                @click="selectProvider(provider)"
              >
                <v-list-item-title class="provider-item-title">
                  {{ provider.id }}
                </v-list-item-title>
                <v-list-item-subtitle class="provider-subtitle d-flex align-center">
                  <span class="model-name text-truncate">
                    {{
                      provider.model || provider.type || provider.provider_type
                    }}
                  </span>
                  <span
                    v-if="
                      capabilityBadges(provider).length ||
                      formatContextLimit(
                        provider,
                        metadataForProvider(provider),
                      )
                    "
                    class="meta-icons d-flex align-center ga-1 flex-0-0"
                  >
                    <v-tooltip
                      v-for="item in capabilityBadges(provider)"
                      :key="item.key"
                      location="top"
                      max-width="320"
                    >
                      <template #activator="{ props: badgeTooltipProps }">
                        <span
                          v-bind="badgeTooltipProps"
                          class="meta-icon-badge"
                          :class="{
                            'meta-icon-badge--disabled': !item.enabled,
                          }"
                          @click.stop
                        >
                          <v-icon size="13">{{ item.icon }}</v-icon>
                        </span>
                      </template>
                      <span>{{ item.tooltip }}</span>
                    </v-tooltip>
                    <v-tooltip
                      v-if="
                        formatContextLimit(
                          provider,
                          metadataForProvider(provider),
                        )
                      "
                      location="top"
                      max-width="320"
                    >
                      <template #activator="{ props: contextTooltipProps }">
                        <span
                          v-bind="contextTooltipProps"
                          class="meta-context-badge"
                          @click.stop
                        >
                          {{
                            formatContextLimit(
                              provider,
                              metadataForProvider(provider),
                            )
                          }}
                        </span>
                      </template>
                      <span>{{
                        providerTm("models.metadata.context", {
                          tokens: formatContextLimit(
                            provider,
                            metadataForProvider(provider),
                          ),
                        })
                      }}</span>
                    </v-tooltip>
                  </span>
                </v-list-item-subtitle>
                <template #append>
                  <div class="provider-menu-actions d-inline-flex align-center" @click.stop>
                    <v-tooltip location="top">
                      <template #activator="{ props: testTooltipProps }">
                        <v-btn
                          v-bind="testTooltipProps"
                          icon="mdi-connection"
                          size="x-small"
                          variant="text"
                          :loading="testingProviderIds.includes(provider.id)"
                          :disabled="testingProviderIds.includes(provider.id)"
                          @click.stop="testProvider(provider)"
                        />
                      </template>
                      <span>{{ providerTm("models.testButton") }}</span>
                    </v-tooltip>
                    <v-tooltip v-if="variant === 'config'" location="top">
                      <template #activator="{ props: editTooltipProps }">
                        <v-btn
                          v-bind="editTooltipProps"
                          icon="mdi-cog-outline"
                          size="x-small"
                          variant="text"
                          :aria-label="`${providerTm(
                            'dialogs.config.editTitle',
                          )} ${provider.id}`"
                          :loading="editingProviderId === provider.id"
                          :disabled="Boolean(editingProviderId)"
                          @click.stop="editProvider(provider)"
                        />
                      </template>
                      <span>{{ providerTm("dialogs.config.editTitle") }}</span>
                    </v-tooltip>
                    <v-icon
                      v-if="isProviderSelected(provider.id)"
                      class="provider-selected-icon"
                      size="18"
                    >
                      mdi-check
                    </v-icon>
                  </div>
                </template>
              </v-list-item>
              <div
                :style="{ height: `${group.paddingBottom}px` }"
                aria-hidden="true"
              />
            </div>
            <div
              :style="{
                height: `${
                  (providerGroups[providerGroups.length - 1]?.bottom || 0) -
                  (visibleProviderGroups[visibleProviderGroups.length - 1]
                    ?.bottom || 0)
                }px`,
              }"
              aria-hidden="true"
            />
          </v-list>

          <div
            v-if="!loadingProviders && filteredProviders.length === 0"
            class="empty-hint text-center"
          >
            {{ sharedTm("providerSelector.noProviders") }}
          </div>

          <v-divider class="provider-menu-divider" />
          <v-btn
            block
            prepend-icon="mdi-plus"
            variant="text"
            class="provider-create-button"
            @click="openProviderDrawer"
          >
            {{ sharedTm("providerSelector.createProvider") }}
          </v-btn>
        </div>
      </v-card>
    </v-menu>
    <v-tooltip
      v-if="
        variant === 'config' &&
        !multiple &&
        typeof modelValue === 'string' &&
        modelValue
      "
      location="top"
    >
      <template #activator="{ props: editTooltipProps }">
        <v-btn
          v-bind="editTooltipProps"
          icon="mdi-cog-outline"
          size="x-small"
          variant="text"
          :aria-label="`${providerTm(
            'dialogs.config.editTitle',
          )} ${modelValue}`"
          :loading="editingProviderId === modelValue"
          :disabled="Boolean(editingProviderId)"
          @click.stop="editProvider({ id: modelValue })"
        />
      </template>
      <span>{{ providerTm("dialogs.config.editTitle") }}</span>
    </v-tooltip>
  </div>

  <v-overlay
    v-model="providerDrawer"
    class="provider-drawer-overlay"
    location="right"
    transition="slide-x-reverse-transition"
    :scrim="true"
    @click:outside="closeProviderDrawer"
  >
    <v-card class="provider-drawer-card" elevation="12">
      <div class="provider-drawer-header d-flex align-center justify-space-between">
        <v-btn icon variant="text" @click="closeProviderDrawer">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </div>
      <div class="provider-drawer-content">
        <ProviderChatCompletionPanel
          v-if="providerType === 'chat_completion'"
        />
        <ProviderPage v-else :default-tab="providerType" />
      </div>
    </v-card>
  </v-overlay>

  <v-dialog v-model="showProviderEditDialog" width="700">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">
        {{ providerEditDialogTitle }}
      </v-card-title>
      <v-card-text class="py-4 config-form">
        <v-form ref="providerEditForm" @submit.prevent="saveEditedProvider">
          <AstrBotConfig
            v-if="providerEditData"
            :iterable="providerEditData"
            :metadata="providerModelConfigSchema"
            metadata-key="provider"
            :is-editing="true"
          />
        </v-form>
      </v-card-text>
      <v-card-actions class="pa-4">
        <v-spacer />
        <v-btn
          variant="text"
          :disabled="savingProviders.includes(providerEditData?.id)"
          @click="showProviderEditDialog = false"
        >
          {{ providerTm("dialogs.config.cancel") }}
        </v-btn>
        <v-btn
          color="primary"
          variant="tonal"
          :loading="savingProviders.includes(providerEditData?.id)"
          @click="saveEditedProvider"
        >
          {{ providerTm("dialogs.config.save") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from "vue";
import { useDisplay } from "vuetify";
import { providerApi } from "@/api/v1";
import AstrBotConfig from "@/components/shared/AstrBotConfig.vue";
import { useProviderModelConfigDialog } from "@/composables/useProviderModelConfigDialog";
import ProviderChatCompletionPanel from "@/components/provider/ProviderChatCompletionPanel.vue";
import ProviderPage from "@/views/ProviderPage.vue";
import { useModuleI18n } from "@/i18n/composables";
import { useToast } from "@/utils/toast";
import {
  formatContextLimit,
  providerCapabilityBadges,
  type ProviderModelMetadata,
  type ProviderMetadataSource,
} from "@/utils/providerMetadata";

interface ProviderConfig extends ProviderMetadataSource {
  id: string;
  model?: string;
  type?: string;
  provider_type?: string;
  provider_source_id?: string;
  enable?: boolean;
  api_base?: string;
  embedding_api_base?: string;
  rerank_api_base?: string;
  gemini_tts_api_base?: string;
}

const props = withDefaults(
  defineProps<{
    modelValue?: string | string[];
    fallbackModel?: string;
    providerType?: string;
    variant?: "config" | "input" | "header";
    allowEmpty?: boolean;
    multiple?: boolean;
    // The trigger shows only the model name, with the provider ID as its tooltip.
    modelOnly?: boolean;
  }>(),
  {
    modelValue: "",
    fallbackModel: "",
    providerType: "chat_completion",
    variant: "config",
    allowEmpty: true,
    multiple: false,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: string | string[]];
  select: [provider: ProviderConfig | null];
}>();

const { tm: sharedTm } = useModuleI18n("core.shared");
const { tm: providerTm } = useModuleI18n("features/provider");
const { success: toastSuccess, error: toastError } = useToast();

const providerConfigs = shallowRef<ProviderConfig[]>([]);
const modelMetadata = shallowRef<Record<string, ProviderModelMetadata>>({});
const testingProviderIds = ref<string[]>([]);
const searchQuery = ref("");
const menuOpen = ref(false);
const sourceMenuOpen = ref(false);
const selectedSourceId = ref("");
const providerScrollTop = ref(0);
const { height: displayHeight } = useDisplay();
const providerListHeight = computed(() =>
  Math.min(360, displayHeight.value * 0.58),
);
// Keep these sizes in sync with the model rows and sticky source headers below.
const PROVIDER_ROW_HEIGHT = 56;
const SOURCE_HEADER_HEIGHT = 32;
let scrollToSelectionPending = false;
const providerListRef = ref<{ $el: HTMLElement } | null>(null);
const providerDrawer = ref(false);
const loadingProviders = ref(false);
const providersLoaded = ref(false);
const editingProviderId = ref("");
const configSchema = ref<Record<string, any>>({});
const selectedProviderSource = ref<any | null>(null);
const {
  providerEditForm,
  showProviderEditDialog,
  providerEditData,
  savingProviders,
  providerModelConfigSchema,
  providerEditDialogTitle,
  openProviderEdit,
  saveEditedProvider,
} = useProviderModelConfigDialog({
  selectedProviderSource,
  configSchema,
  getModelMetadata: (modelId) => modelMetadata.value[modelId],
  loadConfig: () => loadProviderConfigs(true),
  tm: providerTm,
  showMessage: (message, color) =>
    color === "error" ? toastError(message) : toastSuccess(message),
});

const selectedProviderIds = computed(() =>
  props.multiple && Array.isArray(props.modelValue)
    ? props.modelValue.filter((value): value is string => Boolean(value))
    : [],
);

const selectedProvider = computed(() =>
  providerConfigs.value.find(
    (provider) =>
      !Array.isArray(props.modelValue) && provider.id === props.modelValue,
  ),
);

const triggerTitle = computed(() => {
  if (props.multiple) {
    return selectedProviderIds.value.length > 0
      ? sharedTm("providerSelector.selectedModelCount", {
          count: selectedProviderIds.value.length,
        })
      : sharedTm("providerSelector.notSelected");
  }
  // Providers load when the menu opens; the saved model name covers until then.
  // Once loaded, a provider without a model name (or no longer listed) shows its ID.
  const modelName = providersLoaded.value
    ? selectedProvider.value?.model
    : props.fallbackModel;
  if (props.modelOnly && props.modelValue && modelName) return modelName;
  if (selectedProvider.value?.id) return selectedProvider.value.id;
  if (typeof props.modelValue === "string" && props.modelValue) {
    return props.modelValue;
  }
  if (props.variant === "header")
    return sharedTm("providerSelector.defaultModel");
  if (props.variant === "input") return sharedTm("providerSelector.model");
  return sharedTm("providerSelector.notSelected");
});

const menuLocation = computed(() => {
  if (props.variant === "input") return "top";
  return props.variant === "header" ? "bottom start" : "bottom end";
});

const filteredProviders = computed(() => {
  const query = (searchQuery.value || "").trim().toLowerCase();
  return providerConfigs.value.filter(
    (provider) =>
      (!selectedSourceId.value ||
        (provider.provider_source_id || provider.type || provider.id) ===
          selectedSourceId.value) &&
      (!query ||
        provider.id.toLowerCase().includes(query) ||
        (provider.provider_source_id || "").toLowerCase().includes(query) ||
        String(provider.model || "")
          .toLowerCase()
          .includes(query)),
  );
});

const providerSources = computed(() => {
  const sources = new Map<string, { id: string; apiBase: string }>();
  for (const provider of providerConfigs.value) {
    const id = provider.provider_source_id || provider.type || provider.id;
    if (!sources.has(id))
      sources.set(id, {
        id,
        apiBase:
          provider.api_base ||
          provider.embedding_api_base ||
          provider.rerank_api_base ||
          provider.gemini_tts_api_base ||
          "",
      });
  }
  return [...sources.values()];
});

const providerGroups = computed(() => {
  const groups = new Map<string, ProviderConfig[]>();
  for (const provider of filteredProviders.value) {
    const sourceId =
      provider.provider_source_id || provider.type || provider.id;
    const group = groups.get(sourceId);
    if (group) group.push(provider);
    else groups.set(sourceId, [provider]);
  }
  let offset = 0;
  return Array.from(groups, ([id, providers]) => {
    const top = offset;
    offset += SOURCE_HEADER_HEIGHT + providers.length * PROVIDER_ROW_HEIGHT;
    return { id, providers, top, bottom: offset };
  });
});

const visibleProviderGroups = computed(() => {
  // Spacers preserve full group heights for sticky headers while only nearby rows mount.
  const clearHeight =
    !props.multiple && props.allowEmpty && !searchQuery.value
      ? PROVIDER_ROW_HEIGHT
      : 0;
  const scrollTop = providerScrollTop.value - clearHeight;
  const start = Math.max(0, scrollTop - PROVIDER_ROW_HEIGHT * 3);
  const end = scrollTop + providerListHeight.value + PROVIDER_ROW_HEIGHT * 3;
  return providerGroups.value
    .filter((group) => group.bottom >= start && group.top <= end)
    .map((group) => {
      const first = Math.max(
        0,
        Math.min(
          group.providers.length,
          Math.floor(
            (start - group.top - SOURCE_HEADER_HEIGHT) / PROVIDER_ROW_HEIGHT,
          ),
        ),
      );
      const last = Math.max(
        first,
        Math.min(
          group.providers.length,
          Math.ceil(
            (end - group.top - SOURCE_HEADER_HEIGHT) / PROVIDER_ROW_HEIGHT,
          ),
        ),
      );
      return {
        ...group,
        providers: group.providers.slice(first, last),
        paddingTop: first * PROVIDER_ROW_HEIGHT,
        paddingBottom: (group.providers.length - last) * PROVIDER_ROW_HEIGHT,
      };
    });
});

async function loadProviderConfigs(force = false) {
  if (loadingProviders.value || (providersLoaded.value && !force)) return;
  loadingProviders.value = true;
  try {
    const response = await providerApi.listByProviderType(props.providerType);
    if (response.data.status === "ok") {
      modelMetadata.value = (response.data.model_metadata || {}) as Record<
        string,
        ProviderModelMetadata
      >;
      providerConfigs.value = (
        (response.data.data || []) as unknown as ProviderConfig[]
      ).filter((provider) => provider.enable !== false);
      providersLoaded.value = true;
      if (
        selectedSourceId.value &&
        !providerSources.value.some(
          (source) => source.id === selectedSourceId.value,
        )
      ) {
        selectedSourceId.value = "";
      }
    }
  } catch (error) {
    console.error("Failed to load provider list:", error);
    if (!providersLoaded.value) providerConfigs.value = [];
  } finally {
    loadingProviders.value = false;
  }
}

function selectProvider(provider: ProviderConfig) {
  if (props.multiple) {
    const selected = [...selectedProviderIds.value];
    const index = selected.indexOf(provider.id);
    if (index >= 0) {
      selected.splice(index, 1);
    } else {
      selected.push(provider.id);
    }
    emit("update:modelValue", selected);
    return;
  }
  emit("update:modelValue", provider.id);
  emit("select", provider);
  menuOpen.value = false;
}

function clearSelection() {
  emit("update:modelValue", "");
  emit("select", null);
  menuOpen.value = false;
}

function isProviderSelected(providerId: string) {
  return props.multiple
    ? selectedProviderIds.value.includes(providerId)
    : props.modelValue === providerId;
}

function removeSelected(providerId: string) {
  emit(
    "update:modelValue",
    selectedProviderIds.value.filter((value) => value !== providerId),
  );
}

function moveSelected(index: number, delta: number) {
  const targetIndex = index + delta;
  if (targetIndex < 0 || targetIndex >= selectedProviderIds.value.length) {
    return;
  }
  const selected = [...selectedProviderIds.value];
  const [providerId] = selected.splice(index, 1);
  selected.splice(targetIndex, 0, providerId);
  emit("update:modelValue", selected);
}

function capabilityBadges(provider: ProviderConfig) {
  return providerCapabilityBadges(
    provider,
    metadataForProvider(provider),
    providerTm,
  );
}

function metadataForProvider(provider: ProviderConfig) {
  return provider.model ? modelMetadata.value[provider.model] || null : null;
}

async function testProvider(provider: ProviderConfig) {
  if (testingProviderIds.value.includes(provider.id)) return;
  testingProviderIds.value.push(provider.id);
  try {
    const startTime = performance.now();
    const response = await providerApi.test(provider.id);
    if (response.data.status === "ok" && response.data.data.error === null) {
      const latency = Math.max(0, Math.round(performance.now() - startTime));
      toastSuccess(
        providerTm("models.testSuccessWithLatency", {
          id: provider.id,
          latency,
        }),
      );
    } else {
      throw new Error(
        response.data.data.error || providerTm("models.testError"),
      );
    }
  } catch (error: any) {
    toastError(
      error.response?.data?.message ||
        error.message ||
        providerTm("models.testError"),
    );
  } finally {
    testingProviderIds.value = testingProviderIds.value.filter(
      (providerId) => providerId !== provider.id,
    );
  }
}

async function editProvider(provider: ProviderConfig) {
  if (editingProviderId.value) return;
  editingProviderId.value = provider.id;
  try {
    // The selector list may include inherited fields; edit the stored model config.
    const response = await providerApi.schema();
    if (response.data.status === "error") {
      throw new Error(
        response.data.message || providerTm("providerSources.saveError"),
      );
    }
    const data = response.data.data;
    const storedProvider = data.providers?.find(
      (item) => item.id === provider.id,
    );
    if (!storedProvider) {
      throw new Error(providerTm("providerSources.saveError"));
    }
    configSchema.value = data.config_schema || {};
    modelMetadata.value = {
      ...modelMetadata.value,
      ...(data.model_metadata as Record<string, ProviderModelMetadata> | undefined),
    };
    selectedProviderSource.value =
      data.provider_sources?.find(
        (source) => source.id === storedProvider.provider_source_id,
      ) || storedProvider;
    openProviderEdit(storedProvider);
    menuOpen.value = false;
  } catch (error: any) {
    toastError(
      error.response?.data?.message ||
        error.message ||
        providerTm("providerSources.saveError"),
    );
  } finally {
    editingProviderId.value = "";
  }
}

function handleMenuToggle(isOpen: boolean) {
  if (isOpen) {
    scrollToSelectionPending = true;
    searchQuery.value = "";
    selectedSourceId.value = "";
    loadProviderConfigs(true);
  }
}

watch(
  [menuOpen, loadingProviders, searchQuery, selectedSourceId],
  async ([isOpen, loading, query, source], [, , oldQuery, oldSource]) => {
    if (!isOpen || (loading && !providersLoaded.value)) return;
    await nextTick();
    const list = providerListRef.value?.$el;
    if (!list) return;
    if (scrollToSelectionPending) {
      scrollToSelectionPending = false;
      let target = 0;
      for (const group of providerGroups.value) {
        const index = group.providers.findIndex((provider) =>
          isProviderSelected(provider.id),
        );
        if (index < 0) continue;
        const clearHeight =
          !props.multiple && props.allowEmpty && !query
            ? PROVIDER_ROW_HEIGHT
            : 0;
        target = Math.max(
          0,
          clearHeight +
            group.top +
            SOURCE_HEADER_HEIGHT +
            index * PROVIDER_ROW_HEIGHT -
            (list.clientHeight - PROVIDER_ROW_HEIGHT) / 2,
        );
        break;
      }
      list.scrollTop = target;
      providerScrollTop.value = list.scrollTop;
    } else if (query !== oldQuery || source !== oldSource) {
      list.scrollTop = 0;
      providerScrollTop.value = 0;
    }
  },
);

function openProviderDrawer() {
  menuOpen.value = false;
  providerDrawer.value = true;
}

function closeProviderDrawer() {
  providerDrawer.value = false;
}

function getCurrentSelection() {
  return {
    providerId: Array.isArray(props.modelValue) ? "" : props.modelValue,
    modelName: selectedProvider.value?.model || props.fallbackModel || "",
  };
}

watch(providerDrawer, (isOpen, wasOpen) => {
  if (!isOpen && wasOpen) loadProviderConfigs(true);
});

defineExpose({ getCurrentSelection });
</script>

<style lang="scss" scoped>
.provider-select-menu {
  max-width: 100%;
}

.provider-select-menu--config {
  display: flex;
  align-items: center;
  width: 100%;
  justify-content: flex-end;
}

.provider-trigger {
  display: inline-flex;
  max-width: 100%;
  min-width: 0;
  align-items: center;
  justify-content: flex-start;
  gap: var(--astrbot-space-1-5);
  border: 0;
  background: transparent;
  color: var(--astrbot-color-on-surface);
  cursor: pointer;
  font: inherit;
  letter-spacing: 0;
  text-align: left;
}

.provider-trigger-copy {
  min-width: 0;
  gap: var(--astrbot-space-2-5);
}

.provider-trigger-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.provider-trigger--config {
  width: fit-content;
  min-height: 36px;
  justify-content: space-between;
  margin-left: auto;
  padding: var(--astrbot-space-1-5) var(--astrbot-space-2);
  border-radius: var(--astrbot-radius-md);
}

.provider-trigger--config:hover {
  background: rgba(var(--v-theme-on-surface), 0.045);
}

.provider-trigger--config .provider-trigger-title {
  font-size: 0.88rem;
  font-weight: var(--astrbot-weight-medium);
}

/* The header selector shares a narrow toolbar with the conversation title. */
.provider-select-menu--header {
  display: flex;
  height: 20px;
}

.provider-trigger--header {
  height: 100%;
  padding: 0;
}

.provider-trigger--header .provider-trigger-title {
  font-size: 0.8125rem;
  font-weight: 620;
  line-height: 20px;
}

.provider-trigger--input {
  height: 40px;
  max-width: min(280px, 42vw);
  padding: 0 var(--astrbot-space-3);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.18);
  border-radius: var(--astrbot-radius-pill);
}

.provider-trigger--input:hover {
  border-color: rgba(var(--v-theme-on-surface), 0.34);
  background: rgba(var(--v-theme-on-surface), 0.04);
}

.provider-trigger--input .provider-trigger-title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-medium);
}

.provider-trigger-chevron {
  opacity: 0.64;
}

.provider-menu-card,
.provider-source-menu {
  --astrbot-menu-shadow: var(--astrbot-menu-shadow-compact);
}

.provider-menu-card {
  width: min(420px, calc(100vw - 24px));
  overflow: hidden;
  background: var(--astrbot-color-surface);
}

.v-overlay.v-menu .v-overlay__content > .provider-menu-card {
  border: 1px solid var(--astrbot-color-divider) !important;
}

.provider-menu-body {
  padding: var(--astrbot-space-2-5);
}

.provider-search {
  flex: 1;
  min-width: 0;
}

.provider-source-trigger {
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-1);
  max-width: 135px;
  height: 40px;
  padding: 0 var(--astrbot-space-2);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.16);
  border-radius: 10px;
  color: var(--astrbot-color-on-surface);
  font-size: var(--astrbot-font-size-sm);
}

.provider-source-trigger span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.provider-source-menu {
  width: min(360px, calc(100vw - 24px));
  max-height: 320px;
  overflow-y: auto;
  border: 1px solid var(--astrbot-color-divider);
  border-radius: var(--astrbot-radius-lg) !important;
}

.provider-search :deep(.v-field) {
  border-radius: 10px;
  box-shadow: none;
}

.provider-search :deep(.v-field .v-field__outline) {
  --v-field-border-opacity: 1;
  color: rgba(var(--v-theme-on-surface), 0.16);
}

.provider-loading {
  margin: var(--astrbot-space-1-5) 0;
}

.selected-provider-section {
  margin-bottom: var(--astrbot-space-0-5);
}

.selected-provider-label {
  padding: var(--astrbot-space-0-5) var(--astrbot-space-2) var(--astrbot-space-1-5);
  color: rgba(var(--v-theme-on-surface), 0.55);
  font-size: var(--astrbot-font-size-sm);
}

.selected-provider-list {
  max-height: 184px;
  overflow-y: auto;
  padding: 0;
  background: rgba(var(--v-theme-on-surface), 0.025);
  border-radius: 10px;
}

.selected-provider-item {
  min-height: 42px !important;
}

.selected-provider-actions {
  gap: 1px;
}

.provider-menu-list {
  max-height: min(360px, 58vh);
  overflow-y: auto;
  padding: 0;
}

.provider-menu-item {
  /* Keep the selected fill from accumulating a second state overlay. */
  --v-hover-opacity: 0;
  --v-activated-opacity: 0;
  height: 54px;
  min-height: 54px !important;
  margin: 0 0 var(--astrbot-space-0-5) !important;
  border-radius: 10px !important;
}

.provider-source-group {
  display: flow-root;
}

.provider-source-header {
  position: sticky;
  top: 0;
  z-index: 1;
  height: 32px;
  min-height: 32px;
  background: var(--astrbot-color-surface);
  font-size: var(--astrbot-font-size-sm);
  font-weight: var(--astrbot-weight-semibold);
}

.provider-menu-item:hover {
  background: rgba(var(--v-theme-on-surface), 0.05);
}

.provider-menu-item.v-list-item--active {
  background: var(--astrbot-color-hover);
  color: var(--astrbot-color-on-surface);
}

.provider-menu-item.v-list-item--active:hover {
  background: rgba(var(--v-theme-on-surface), 0.09);
}

.provider-item-title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-semibold);
  line-height: 18px;
}

.provider-subtitle {
  min-width: 0;
  gap: var(--astrbot-space-2);
}

.model-name {
  min-width: 0;
  color: var(--astrbot-color-subtle);
  font-size: var(--astrbot-font-size-sm);
  line-height: 16px;
}

.meta-icons {
  color: rgba(var(--v-theme-on-surface), 0.5);
}

.meta-icon-badge {
  display: inline-flex;
  align-items: center;
  color: rgba(var(--v-theme-on-surface), 0.72);
}

.meta-icon-badge--disabled {
  color: rgba(var(--v-theme-on-surface), 0.34);
}

.meta-context-badge {
  display: inline-flex;
  align-items: center;
  height: 16px;
  padding: 0 5px;
  border-radius: var(--astrbot-radius-pill);
  background: var(--astrbot-color-hover);
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-size: var(--astrbot-font-size-xxs);
  font-weight: 650;
  line-height: 16px;
}

.provider-menu-actions {
  gap: var(--astrbot-space-0-5);
}

.provider-selected-icon {
  color: rgba(var(--v-theme-on-surface), 0.72);
}

.empty-hint {
  padding: var(--astrbot-space-4);
  color: rgba(var(--v-theme-on-surface), 0.5);
  font-size: var(--astrbot-font-size-sm);
}

.provider-menu-divider {
  margin: var(--astrbot-space-1-5) 0;
}

.provider-create-button {
  justify-content: flex-start;
  border-radius: 9px;
  text-transform: none;
}

.provider-drawer-overlay {
  align-items: stretch;
  justify-content: flex-end;
}

.provider-drawer-card {
  display: flex;
  width: clamp(360px, 70vw, 1200px);
  height: calc(100vh - 32px);
  flex-direction: column;
  margin: var(--astrbot-space-4);
  overflow: hidden;
}

.provider-drawer-header {
  padding: var(--astrbot-space-4) var(--astrbot-space-5) var(--astrbot-space-3);
}

.provider-drawer-content {
  flex: 1;
  overflow: hidden;
}

.provider-drawer-content > * {
  height: 100%;
  overflow: auto;
}

@media (max-width: 960px) {
  .provider-drawer-card {
    width: calc(100dvw - 24px);
    height: calc(100dvh - 24px);
    margin: var(--astrbot-space-3);
  }
}

@media (max-width: 768px) {
  .provider-trigger--input {
    height: 38px;
    max-width: 48vw;
  }
}

@media (max-width: 600px) {
  .provider-drawer-overlay {
    align-items: stretch;
    justify-content: stretch;
  }

  .provider-drawer-card {
    width: 100dvw;
    height: 100dvh;
    margin: 0;
    border-radius: 0;
  }

  .provider-drawer-header {
    padding: var(--astrbot-space-2) var(--astrbot-space-3);
  }

  .provider-drawer-content {
    overflow: auto;
  }

  :deep(.v-overlay__content) {
    width: 100dvw;
    max-width: 100dvw;
    margin: 0;
  }
}
</style>

<style lang="scss" scoped src="@/styles/config-form.scss"></style>
