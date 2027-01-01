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
  savingUpdateReminder: {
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
  "toggle-update-reminder",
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

const updateReminderIgnored = computed(
  () => props.extension.update_reminder_ignored === true,
);

const canUpdateExtension = computed(() => {
  return (
    !props.extension?.reserved &&
    (hasKnownInstallSource.value || hasUsableRepo.value)
  );
});

// Legacy plugins can match a market update by name without a repository URL.
const canToggleUpdateReminder = computed(
  () =>
    !props.extension.reserved &&
    (canUpdateExtension.value || props.extension.has_update || updateReminderIgnored.value),
);

const canChangePluginSource = computed(() => {
  return (
    !(loadFailed.value && props.extension?.reserved) && hasUsableRepo.value
  );
});

const showUninstallDialog = ref(false);

const updateLabel = computed(
  () => `${tm("card.actions.updateTo")} ${props.extension.online_version}`,
);

const updateExtension = () => {
  if (!canUpdateExtension.value || updateReminderIgnored.value || props.savingUpdateReminder) return;
  emit("update", props.extension);
};

const changePluginSource = () => {
  if (canChangePluginSource.value) emit("change-source", props.extension);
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
        v-if="extension.has_update && !updateReminderIgnored"
        class="update-chip"
        size="small"
        label
        prepend-icon="mdi-arrow-up-circle-outline"
        :title="updateLabel"
        :disabled="!canUpdateExtension || savingUpdateReminder"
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
          v-if="!updateReminderIgnored"
          location="left"
          :disabled="canUpdateExtension"
          :text="updateDisabledReason"
        >
          <template v-slot:activator="{ props: tooltipProps }">
            <div v-bind="tooltipProps">
              <v-list-item
                class="styled-menu-item"
                prepend-icon="mdi-update"
                :disabled="!canUpdateExtension || savingUpdateReminder"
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

        <v-list-item
          v-if="canToggleUpdateReminder"
          class="styled-menu-item"
          :prepend-icon="updateReminderIgnored ? 'mdi-bell-outline' : 'mdi-bell-off-outline'"
          :disabled="savingUpdateReminder"
          @click.stop="emit('toggle-update-reminder', extension)"
        >
          <v-list-item-title>{{
            tm(
              updateReminderIgnored
                ? "card.actions.restoreUpdateReminder"
                : "card.actions.ignoreUpdateReminder",
            )
          }}</v-list-item-title>
        </v-list-item>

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

        <v-list-item
          class="styled-menu-item"
          prepend-icon="mdi-delete"
          :disabled="loadFailed && extension.reserved"
          @click.stop="showUninstallDialog = true"
        >
          <v-list-item-title class="text-error">{{
            tm("card.actions.uninstallPlugin")
          }}</v-list-item-title>
        </v-list-item>
      </StyledMenu>
    </template>
  </PluginCard>
  <UninstallConfirmDialog
    v-model="showUninstallDialog"
    :external="extension.external"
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
