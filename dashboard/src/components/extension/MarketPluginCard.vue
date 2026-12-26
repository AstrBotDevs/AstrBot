<script setup>
import { computed } from "vue";
import { useModuleI18n } from "@/i18n/composables";
import PluginPlatformChip from "@/components/shared/PluginPlatformChip.vue";
import { usePluginI18n } from "@/utils/pluginI18n";
import PluginCard from "./PluginCard.vue";

const { tm } = useModuleI18n("features/extension");
const { pluginShortDesc } = usePluginI18n();
const props = defineProps({
  plugin: { type: Object, required: true },
  showPluginFullName: Boolean,
  sourceNames: { type: Array, required: true },
});

const emit = defineEmits(["install", "open"]);

const pluginTitle = computed(
  () =>
    props.plugin.display_name ||
    (!props.showPluginFullName && props.plugin.trimmedName) ||
    props.plugin.name,
);

const unsupported = computed(
  () => props.plugin.astrbot_version_supported === false,
);
const canInstall = computed(
  () => Boolean(props.plugin.market_plugin_id) && !unsupported.value,
);
const counts = new Intl.NumberFormat("en", {
  notation: "compact",
  maximumFractionDigits: 1,
});
</script>

<template>
  <PluginCard
    :plugin="plugin"
    :name="pluginTitle"
    :description="pluginShortDesc(plugin)"
    :author-link="plugin.social_link"
    @click="emit('open', plugin)"
  >
    <template v-if="plugin.pinned" #badge>
      <v-chip class="notice" size="x-small" label>
        {{ tm("market.recommended") }}
      </v-chip>
    </template>

    <template
      v-if="
        Array.isArray(plugin.support_platforms) &&
        plugin.support_platforms.length
      "
      #platforms
    >
      <PluginPlatformChip
        :platforms="plugin.support_platforms"
        size="x-small"
      />
    </template>

    <template #metadata>
      <v-chip
        size="x-small"
        label
        :title="sourceNames.join(', ')"
        style="max-width: 150px"
      >
        <span class="text-truncate">
          {{
            sourceNames.length === 1
              ? sourceNames[0]
              : tm("market.sourceCount", { count: sourceNames.length })
          }}
        </span>
      </v-chip>
      <span
        v-if="plugin.download_count != null"
        class="stat"
        :title="`${tm('sort.downloads')} · ${plugin.download_count}`"
      >
        <v-icon icon="mdi-download" size="16" />
        {{ counts.format(plugin.download_count).replace("K", "k") }}
      </span>
      <span
        v-if="plugin.stars != null"
        class="stat"
        :title="`${tm('sort.stars')} · ${plugin.stars}`"
      >
        <v-icon icon="mdi-star" size="16" />
        {{ counts.format(plugin.stars).replace("K", "k") }}
      </span>
    </template>

    <template #actions>
      <v-btn
        v-if="plugin.repo"
        icon="mdi-github"
        variant="text"
        :aria-label="tm('buttons.viewRepo')"
        :title="tm('buttons.viewRepo')"
        :href="plugin.repo"
        target="_blank"
        rel="noopener noreferrer"
      />
      <v-chip
        v-if="plugin.installed"
        class="installed-status"
        label
        prepend-icon="mdi-check"
      >
        {{ tm("status.installed") }}
      </v-chip>
      <v-tooltip
        v-else
        location="top"
        :disabled="canInstall"
        :text="
          unsupported
            ? plugin.astrbot_support_message ||
              tm('messages.incompatibleAstrbotVersion')
            : tm('messages.missingMarketPluginId')
        "
      >
        <template #activator="{ props: tooltipProps }">
          <span v-bind="tooltipProps">
            <v-chip
              v-if="unsupported"
              class="notice"
              label
              prepend-icon="mdi-alert-circle-outline"
            >
              {{ tm("status.unsupported") }}
            </v-chip>
            <v-btn
              v-else
              class="primary-action"
              variant="text"
              :disabled="!canInstall"
              @click="emit('install', plugin)"
            >
              {{ tm("buttons.install") }}
            </v-btn>
          </span>
        </template>
      </v-tooltip>
    </template>
  </PluginCard>
</template>

<style scoped>
.notice {
  color: #965015;
}

.installed-status {
  color: #217455;
}

.v-theme--PurpleThemeDark .notice {
  color: rgb(var(--v-theme-warning));
}

.v-theme--PurpleThemeDark .installed-status {
  color: #83cfaa;
}

.stat {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>
