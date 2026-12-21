<template>
  <div
    class="umo-display"
    :class="{
      'umo-display--compact': compact,
      'umo-display--two-line': twoLineTitle,
    }"
  >
    <div class="umo-display__main d-flex flex-column ga-1">
      <div
        class="umo-display__line"
        :title="showRawTitle ? displayNameTitle : displayName"
      >
        <span
          class="umo-display__name"
          :class="{ 'umo-display__name--umo': !hasReadableName }"
          :title="showRawTitle ? displayNameTitle : displayName"
        >
          {{ displayName }}
        </span>
        <span
          v-if="showMeta && hasReadableName"
          class="umo-display__umo"
          :title="umo"
          >({{ umo }})</span
        >
      </div>

      <div v-if="showPlatform && resolvedPlatform" class="umo-display__meta d-flex align-center ga-1">
        <PlatformLogo :platform-type="platformType || resolvedPlatform" />
        <span class="umo-display__platform">{{ resolvedPlatform }}</span>
        <v-chip
          v-if="
            resolvedMessageType === 'GroupMessage' ||
            resolvedMessageType === 'FriendMessage'
          "
          size="x-small"
          variant="flat"
          :color="
            resolvedMessageType === 'GroupMessage' ? '#1976D2' : '#2E7D32'
          "
        >
          {{
            t(
              resolvedMessageType === "GroupMessage"
                ? "core.common.umoSelector.group"
                : "core.common.umoSelector.private",
            )
          }}
        </v-chip>
      </div>
    </div>

    <div v-if="editable || showInfo" class="umo-display__actions d-flex align-center">
      <v-btn
        v-if="editable"
        icon
        size="x-small"
        variant="text"
        class="umo-display__edit"
        @click.stop="$emit('edit')"
      >
        <v-icon size="small" color="grey">mdi-pencil-outline</v-icon>
        <v-tooltip v-if="editTooltip" activator="parent" location="top">
          {{ editTooltip }}
        </v-tooltip>
      </v-btn>
      <v-tooltip v-if="showInfo" location="top">
        <template v-slot:activator="{ props }">
          <v-icon v-bind="props" size="small" class="umo-display__info">
            mdi-information-outline
          </v-icon>
        </template>
        <div>
          <p>UMO: {{ umo }}</p>
        </div>
      </v-tooltip>
    </div>
  </div>
</template>

<script>
import { useI18n } from "@/i18n/composables";
import PlatformLogo from "./PlatformLogo.vue";

export default {
  name: "UmoDisplay",
  components: { PlatformLogo },
  setup() {
    const { t } = useI18n();
    return { t };
  },
  props: {
    umo: {
      type: String,
      required: true,
    },
    platform: {
      type: String,
      default: "",
    },
    platformType: {
      type: String,
      default: "",
    },
    messageType: {
      type: String,
      default: "",
    },
    sessionId: {
      type: String,
      default: "",
    },
    autoName: {
      type: String,
      default: "",
    },
    userAlias: {
      type: String,
      default: "",
    },
    customName: {
      type: String,
      default: "",
    },
    compact: {
      type: Boolean,
      default: false,
    },
    twoLineTitle: {
      type: Boolean,
      default: false,
    },
    showPlatform: {
      type: Boolean,
      default: true,
    },
    showInfo: {
      type: Boolean,
      default: true,
    },
    showMeta: {
      type: Boolean,
      default: true,
    },
    showRawTitle: {
      type: Boolean,
      default: true,
    },
    editable: {
      type: Boolean,
      default: false,
    },
    editTooltip: {
      type: String,
      default: "",
    },
  },
  emits: ["edit"],
  computed: {
    umoParts() {
      return this.umo.split(":");
    },
    resolvedPlatform() {
      return this.platform || this.umoParts[0] || "";
    },
    resolvedMessageType() {
      return this.messageType || this.umoParts[1] || "";
    },
    resolvedSessionId() {
      return this.sessionId || this.umoParts.slice(2).join(":") || this.umo;
    },
    aliasName() {
      return this.userAlias || this.customName || "";
    },
    displayName() {
      if (this.aliasName && this.autoName && this.aliasName !== this.autoName) {
        return `${this.aliasName}（${this.autoName}）`;
      }
      return this.aliasName || this.autoName || this.umo;
    },
    displayNameTitle() {
      return this.hasReadableName
        ? `${this.displayName} / UMO: ${this.umo}`
        : this.umo;
    },
    hasReadableName() {
      return Boolean(this.aliasName || this.autoName);
    },
  },
};
</script>

<style lang="scss" scoped>
.umo-display {
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-2);
  min-width: 0;
  width: 100%;
}

.umo-display__main {
  flex: 1 1 auto;
  min-width: 0;
}

.umo-display__line {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.umo-display--two-line .umo-display__line {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  white-space: normal;
  overflow-wrap: anywhere;
}

.umo-display__platform {
  min-width: 0;
  overflow-wrap: anywhere;
}

.umo-display__name {
  font-weight: var(--astrbot-weight-medium);
  font-size: var(--astrbot-font-size-body);
  line-height: 1.3;
}

.umo-display__name--umo {
  color: rgba(var(--v-theme-on-surface), 0.78);
  font-size: var(--astrbot-font-size-sm);
}

.umo-display__actions {
  flex: 0 0 auto;
  gap: var(--astrbot-space-0-5);
}

.umo-display__edit,
.umo-display__info {
  flex: 0 0 auto;
}

.umo-display__meta {
  flex-wrap: wrap;
  min-width: 0;
  color: var(--astrbot-color-muted);
  font-size: var(--astrbot-font-size-sm);
  line-height: 1.25;
}

.umo-display__umo {
  margin-left: var(--astrbot-space-1);
  color: rgba(var(--v-theme-on-surface), var(--v-medium-emphasis-opacity));
  font-size: var(--astrbot-font-size-sm);
}

.umo-display__meta :deep(.v-chip) {
  flex: 0 0 auto;
}

.umo-display--compact .umo-display__name {
  font-size: var(--astrbot-font-size-md);
}

.umo-display--compact .umo-display__name--umo,
.umo-display--compact .umo-display__meta {
  font-size: var(--astrbot-font-size-sm);
}

.umo-display--compact .umo-display__meta {
  line-height: 1.2;
}
</style>
