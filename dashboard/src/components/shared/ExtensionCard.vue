<script setup lang="ts">
import { ref, computed } from "vue";
import { useModuleI18n } from "@/i18n/composables";
import UninstallConfirmDialog from "./UninstallConfirmDialog.vue";
import PluginCard from "@/components/extension/PluginCard.vue";
import StyledMenu from "./StyledMenu.vue";
import { usePluginI18n } from "@/utils/pluginI18n";

const props = defineProps({
  extension: {
    type: Object,
    required: true,
  },
  isPinned: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits([
  "configure",
  "update",
  "reload",
  "uninstall",
  "toggle-activation",
  "view-handlers",
  "toggle-pin",
  "open-view",
  "change-source",
  "set-runtime",
]);

const loadFailed = computed(() => Boolean(props.extension?.failed));

const { tm } = useModuleI18n("features/extension");
const { pluginName, pluginDesc } = usePluginI18n();

const hasPages = computed(() => {
  return (
    Array.isArray(props.extension?.pages) && props.extension.pages.length > 0
  );
});

const updateDisabledReason = computed(() => {
  return (
    props.extension?.update_disabled_reason || tm("messages.updateDisabled")
  );
});

const hasKnownInstallSource = computed(() => {
  const source = props.extension?.install_source;
  const installMethod = String(source?.install_method || "")
    .trim()
    .toLowerCase();
  return Boolean(
    source &&
      source.implicit !== true &&
      ["market", "repository"].includes(installMethod),
  );
});

const hasUsableRepo = computed(() => {
  const source = props.extension?.install_source;
  return Boolean(String(props.extension?.repo || source?.repo || "").trim());
});

const canUpdateExtension = computed(() => {
  return (
    !props.extension?.reserved &&
    (hasKnownInstallSource.value || hasUsableRepo.value)
  );
});

const canChangePluginSource = computed(() => {
  return (
    !(loadFailed.value && props.extension?.reserved) && hasUsableRepo.value
  );
});

const showUninstallDialog = ref(false);

const canSwitchRuntime = computed(() => {
  return props.extension?.runtime_switchable === true;
});

const showRuntimeDialog = ref(false);
const selectedRuntime = ref("in-process");

const supportPlatforms = computed(() => {
  const platforms = props.extension?.support_platforms;
  if (!Array.isArray(platforms)) {
    return [];
  }
  return platforms.filter((item) => typeof item === "string");
});

const astrbotVersionRequirement = computed(() => {
  const versionSpec = props.extension?.astrbot_version;
  return typeof versionSpec === "string" && versionSpec.trim().length
    ? versionSpec.trim()
    : "";
});

const logoLoadFailed = ref(false);

const logoSrc = computed(() => {
  const logo = props.extension?.logo;
  if (logoLoadFailed.value) {
    return defaultPluginIcon;
  }
  return typeof logo === "string" && logo.trim().length
    ? logo
    : defaultPluginIcon;
});

const localizedName = computed(() => pluginName(props.extension));

const localizedDesc = computed(() => pluginDesc(props.extension));

watch(
  () => props.extension?.logo,
  () => {
    logoLoadFailed.value = false;
  },
);

const updateExtension = () => {
  if (canUpdateExtension.value) emit("update", props.extension);
};

const changePluginSource = () => {
  if (!canChangePluginSource.value) return;
  emit("change-source", props.extension);
};

const openRuntimeDialog = () => {
  if (!canSwitchRuntime.value) return;
  selectedRuntime.value =
    props.extension?.runtime === "isolated" ? "isolated" : "in-process";
  showRuntimeDialog.value = true;
};

const confirmRuntime = () => {
  showRuntimeDialog.value = false;
  if (selectedRuntime.value !== props.extension?.runtime) {
    emit("set-runtime", props.extension, selectedRuntime.value);
  }
};

const uninstallExtension = async () => {
  showUninstallDialog.value = true;
};

const handleUninstallConfirm = (options: {
  deleteConfig: boolean;
  deleteData: boolean;
}) => {
  emit("uninstall", props.extension, options);
};

const toggleActivation = () => {
  emit("toggle-activation", props.extension);
};

const viewHandlers = () => {
  emit("view-handlers", props.extension);
};

const viewReadme = () => {
  emit("view-readme", props.extension);
};

const viewChangelog = () => {
  emit("view-changelog", props.extension);
};

const togglePin = () => {
  emit("toggle-pin", props.extension);
};

const openView = () => {
  emit("open-view", props.extension);
};
</script>

<template>
  <PluginCard
    v-bind="$attrs"
    class="installed"
    :plugin="extension"
    :name="pluginName(extension)"
    :description="pluginDesc(extension)"
  >
    <template v-if="extension.reserved" #badge>
      <v-chip color="primary" size="x-small" label>{{
        tm("status.system")
      }}</v-chip>
    </template>

    <template #controls>
      <v-tooltip
        location="top"
        :text="isPinned ? tm('buttons.unpin') : tm('buttons.pin')"
      >
        <template #activator="{ props: pinProps }">
          <v-btn
            v-bind="pinProps"
            :aria-label="isPinned ? tm('buttons.unpin') : tm('buttons.pin')"
            :aria-pressed="isPinned"
            :color="isPinned ? 'primary' : undefined"
            :icon="isPinned ? 'mdi-pin' : 'mdi-pin-outline'"
            variant="text"
            @click.stop="emit('toggle-pin', extension)"
          />
        </template>
      </v-tooltip>
      <v-chip
        v-if="loadFailed"
        color="error"
        size="small"
        prepend-icon="mdi-alert-circle-outline"
        label
      >
        {{ tm("status.loadFailed") }}
      </v-chip>
      <v-switch
        v-else
        :model-value="extension.activated"
        :aria-label="
          extension.activated ? tm('buttons.stop') : tm('buttons.load')
        "
        :title="extension.activated ? tm('buttons.stop') : tm('buttons.load')"
        color="primary"
        density="compact"
        hide-details
        inset
        @update:model-value="emit('toggle-activation', extension)"
      />
    </template>

    <template v-if="loadFailed" #message>
      <div class="text-error load-error" :title="extension.error">
        {{ extension.error || tm("status.unknown") }}
      </div>
    </template>

    <template #metadata>
      <span v-if="extension.version" class="version" :title="extension.version">
        {{ extension.version }}
      </span>
      <v-chip
        v-if="extension.has_update"
        class="update-chip"
        size="small"
        label
        prepend-icon="mdi-arrow-up-circle-outline"
        :title="updateLabel"
        :disabled="!canUpdateExtension"
        @click.stop="updateExtension"
      >
        {{ updateLabel }}
      </v-chip>
    </template>

    <template #actions>
      <v-btn
        v-if="hasPages"
        icon="mdi-monitor-dashboard"
        variant="text"
        :disabled="!extension.activated"
        :title="tm('buttons.openView')"
        :aria-label="tm('buttons.openView')"
        @click="emit('open-view', extension)"
      />
      <v-btn
        v-if="loadFailed"
        class="primary-action"
        variant="flat"
        prepend-icon="mdi-refresh"
        @click="emit('reload', extension)"
      >
        {{ tm("buttons.reload") }}
      </v-btn>
      <template v-else>
        <v-btn
          icon="mdi-refresh"
          variant="text"
          :title="tm('card.actions.reloadPlugin')"
          :aria-label="tm('card.actions.reloadPlugin')"
          @click="emit('reload', extension)"
        />
        <v-btn
          class="primary-action"
          variant="flat"
          @click="emit('configure', extension)"
        >
          {{ tm("buttons.configure") }}
        </v-btn>
      </template>
      <StyledMenu location="top end" offset="8">
        <template #activator="{ props: menuProps }">
          <v-btn
            v-bind="menuProps"
            icon="mdi-dots-horizontal"
            size="small"
            variant="text"
            :aria-label="tm('buttons.actions')"
            @click.stop
          ></v-btn>
        </template>

        <v-list-item
          v-if="!loadFailed"
          class="styled-menu-item"
          prepend-icon="mdi-information"
          @click.stop="emit('view-handlers', extension)"
        >
          <v-list-item-title>{{ tm("buttons.viewInfo") }}</v-list-item-title>
        </v-list-item>

        <v-tooltip
          location="left"
          :disabled="canUpdateExtension"
          :text="updateDisabledReason"
        >
          <template v-slot:activator="{ props: tooltipProps }">
            <div v-bind="tooltipProps">
              <v-list-item
                class="styled-menu-item"
                prepend-icon="mdi-update"
                :disabled="!canUpdateExtension"
                @click.stop="updateExtension"
              >
                <v-list-item-title>{{
                  extension.has_update
                    ? updateLabel
                    : tm("card.actions.reinstall")
                }}</v-list-item-title>
              </v-list-item>
            </div>
          </template>
        </v-tooltip>

        <v-tooltip
          location="left"
          :disabled="canChangePluginSource"
          :text="tm('messages.changeSourceDisabled')"
        >
          <template v-slot:activator="{ props: tooltipProps }">
            <div v-bind="tooltipProps">
              <v-list-item
                class="styled-menu-item"
                prepend-icon="mdi-source-branch"
                :disabled="!canChangePluginSource"
                @click.stop="changePluginSource"
              >
                <v-list-item-title>{{
                  tm("card.actions.changeSource")
                }}</v-list-item-title>
              </v-list-item>
            </div>
          </template>
        </v-tooltip>

        <v-tooltip location="top" :text="tm('card.actions.pluginConfig')">
          <template v-slot:activator="{ props: actionProps }">
            <v-btn
              v-bind="actionProps"
              icon="mdi-cog"
              size="small"
              variant="tonal"
              color="primary"
              @click.stop="configure"
            ></v-btn>
          </template>
        </v-tooltip>

        <v-tooltip location="top" :text="tm('card.actions.reloadPlugin')">
          <template v-slot:activator="{ props: actionProps }">
            <v-btn
              v-bind="actionProps"
              icon="mdi-refresh"
              size="small"
              variant="tonal"
              color="primary"
              @click.stop="reloadExtension"
            ></v-btn>
          </template>
        </v-tooltip>

        <StyledMenu location="top end" offset="8">
          <template #activator="{ props: menuProps }">
            <v-btn
              v-bind="menuProps"
              icon="mdi-dots-horizontal"
              size="small"
              variant="tonal"
              color="secondary"
              @click.stop
            ></v-btn>
          </template>

          <v-list-item
            class="styled-menu-item"
            prepend-icon="mdi-information"
            @click.stop="viewHandlers"
          >
            <v-list-item-title>{{ tm("buttons.viewInfo") }}</v-list-item-title>
          </v-list-item>

          <v-tooltip
            location="left"
            :disabled="canUpdateExtension"
            :text="updateDisabledReason"
          >
            <template v-slot:activator="{ props: tooltipProps }">
              <div v-bind="tooltipProps">
                <v-list-item
                  class="styled-menu-item"
                  prepend-icon="mdi-update"
                  :disabled="!canUpdateExtension"
                  @click.stop="updateExtension"
                >
                  <v-list-item-title>{{
                    extension.has_update
                      ? tm("card.actions.updateTo") +
                        " " +
                        extension.online_version
                      : tm("card.actions.reinstall")
                  }}</v-list-item-title>
                </v-list-item>
              </div>
            </template>
          </v-tooltip>

          <v-tooltip
            location="left"
            :disabled="canChangePluginSource"
            :text="tm('messages.changeSourceDisabled')"
          >
            <template v-slot:activator="{ props: tooltipProps }">
              <div v-bind="tooltipProps">
                <v-list-item
                  class="styled-menu-item"
                  prepend-icon="mdi-source-branch"
                  :disabled="!canChangePluginSource"
                  @click.stop="changePluginSource"
                >
                  <v-list-item-title>{{
                    tm("card.actions.changeSource")
                  }}</v-list-item-title>
                </v-list-item>
              </div>
            </template>
          </v-tooltip>

          <v-tooltip
            location="left"
            :disabled="canSwitchRuntime"
            :text="tm('messages.runtimeSwitchDisabled')"
          >
            <template v-slot:activator="{ props: tooltipProps }">
              <div v-bind="tooltipProps">
                <v-list-item
                  class="styled-menu-item"
                  prepend-icon="mdi-cog-box"
                  :disabled="!canSwitchRuntime"
                  @click.stop="openRuntimeDialog"
                >
                  <v-list-item-title>{{
                    tm("card.actions.runtimeEnvironment")
                  }}</v-list-item-title>
                </v-list-item>
              </div>
            </template>
          </v-tooltip>

          <v-list-item
            class="styled-menu-item"
            prepend-icon="mdi-delete"
            @click.stop="uninstallExtension"
          >
            <v-list-item-title class="text-error">{{
              tm("card.actions.uninstallPlugin")
            }}</v-list-item-title>
          </v-list-item>
        </StyledMenu>
      </template>
      <template v-else>
        <v-btn color="primary" size="small" @click.stop="viewReadme">
          {{ tm("buttons.viewDocs") }}
        </v-btn>
      </template>
    </v-card-actions>
  </v-card>

  <!-- 运行环境切换对话框 -->
  <v-dialog v-model="showRuntimeDialog" max-width="480">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">
        {{ tm("card.runtime.title") }}
      </v-card-title>
      <v-card-text class="pa-4 pl-6">
        <v-radio-group v-model="selectedRuntime" hide-details>
          <v-radio value="in-process">
            <template #label>
              <div>
                <div>{{ tm("card.runtime.inProcess") }}</div>
                <div class="text-caption text-medium-emphasis">
                  {{ tm("card.runtime.inProcessDesc") }}
                </div>
              </div>
            </template>
          </v-radio>
          <v-radio value="isolated" class="mt-2">
            <template #label>
              <div>
                <div>{{ tm("card.runtime.isolated") }}</div>
                <div class="text-caption text-medium-emphasis">
                  {{ tm("card.runtime.isolatedDesc") }}
                </div>
              </div>
            </template>
          </v-radio>
        </v-radio-group>
        <v-alert class="mt-3" type="warning" variant="tonal" density="compact">
          {{ tm("card.runtime.switchWarning") }}
        </v-alert>
      </v-card-text>
      <v-card-actions class="pa-4 pt-0">
        <v-spacer />
        <v-btn variant="text" @click="showRuntimeDialog = false">
          {{ tm("buttons.cancel") }}
        </v-btn>
        <v-btn variant="tonal" color="primary" @click.stop="confirmRuntime">
          {{ tm("buttons.save") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 卸载确认对话框 -->
  <UninstallConfirmDialog
    v-model="showUninstallDialog"
    :extension="extension"
    @confirm="emit('uninstall', extension, $event)"
  />
</template>

<style scoped>
.update-chip {
  color: #965015;
}

.v-theme--PurpleThemeDark .update-chip {
  color: rgb(var(--v-theme-warning));
}

.version:has(+ .update-chip) {
  flex-shrink: 0;
  /* Reserve space for the update icon, ellipsis and gap. */
  max-width: calc(100% - 60px);
}

.update-chip :deep(.v-chip__content) {
  display: block;
}

.update-chip :deep(.v-chip__content),
.version,
.load-error {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.load-error {
  font-size: 0.8125rem;
  line-height: 21px;
}

.installed :deep(.v-switch .v-selection-control) {
  min-height: 32px;
}

.installed :deep(.v-switch__track) {
  min-width: 42px;
  height: 22px;
}

.installed :deep(.v-selection-control--dirty .v-switch__track) {
  opacity: 1;
}

.installed :deep(.v-switch__thumb) {
  background: white;
  width: 18px;
  height: 18px;
  transform: none;
}
</style>
