<template>
  <transition name="chat-panel">
    <div v-if="isOpen" class="refs-sidebar chat-side-panel d-flex flex-column">
      <div class="sidebar-header d-flex justify-space-between align-center">
        <h3 class="sidebar-title">{{ tm("refs.title") }}</h3>
        <v-btn
          icon="mdi-close"
          size="small"
          variant="text"
          @click="close"
        ></v-btn>
      </div>

      <div class="refs-list">
        <div
          v-for="(ref, index) in normalizedRefs"
          :key="ref.index || index"
          class="ref-item d-flex align-start ga-3"
          @click="openLink(ref.url)"
        >
          <div class="ref-item-icon d-flex align-center justify-center">
            <img
              v-if="ref.favicon"
              :src="ref.favicon"
              class="ref-item-favicon"
              @error="(e) => (e.target.style.display = 'none')"
            />
            <div v-else class="ref-item-initial">
              {{ getRefInitial(ref.title) }}
            </div>
          </div>
          <div class="ref-item-content">
            <div class="ref-item-title">{{ ref.title }}</div>
            <div class="ref-item-url text-truncate">{{ formatUrl(ref.url) }}</div>
            <div v-if="ref.snippet" class="ref-item-snippet">
              {{ ref.snippet }}
            </div>
          </div>
          <v-icon size="small" class="ref-item-arrow">mdi-open-in-new</v-icon>
        </div>
      </div>
    </div>
  </transition>
</template>

<script>
import { useModuleI18n } from "@/i18n/composables";

export default {
  name: "RefsSidebar",
  props: {
    modelValue: {
      type: Boolean,
      default: false,
    },
    refs: {
      type: Object,
      default: null,
    },
  },
  emits: ["update:modelValue"],
  setup() {
    const { tm } = useModuleI18n("features/chat");
    return { tm };
  },
  computed: {
    isOpen: {
      get() {
        return this.modelValue;
      },
      set(value) {
        this.$emit("update:modelValue", value);
      },
    },

    normalizedRefs() {
      const used = Array.isArray(this.refs?.used)
        ? this.refs.used
        : Array.isArray(this.refs)
        ? this.refs
        : [];

      return used
        .map((ref) => ({
          index: ref?.index,
          title: ref?.title || ref?.url || "Reference",
          url: ref?.url,
          snippet: ref?.snippet,
          favicon: ref?.favicon,
        }))
        .filter((ref) => ref.url);
    },
  },
  methods: {
    close() {
      this.isOpen = false;
    },

    getRefInitial(title) {
      if (!title) return "?";
      return title.charAt(0).toUpperCase();
    },

    formatUrl(url) {
      if (!url) return "";
      try {
        const urlObj = new URL(url);
        return urlObj.hostname;
      } catch {
        return url;
      }
    },

    openLink(url) {
      if (url) {
        window.open(url, "_blank");
      }
    },
  },
};
</script>

<style lang="scss" scoped>
.refs-sidebar {
  --chat-side-panel-width: 360px;
  width: var(--chat-side-panel-width);
  height: calc(100% - var(--chat-panel-top-offset, 0px));
  margin-top: var(--chat-panel-top-offset, 0px);
  background: var(--chat-page-bg, var(--astrbot-color-surface));
  border-left: 1px solid var(--chat-border, rgba(var(--v-border-color), 0.16));
  flex-shrink: 0;
  color: var(--astrbot-color-on-surface);
}

.sidebar-header {
  padding: var(--astrbot-space-3-5) var(--astrbot-space-4) var(--astrbot-space-2);
  flex-shrink: 0;
}

.sidebar-title {
  font-size: var(--astrbot-font-size-lg);
  font-weight: var(--astrbot-weight-semibold);
  color: var(--astrbot-color-on-surface);
  line-height: 1.4;
  margin: 0;
}

.refs-list {
  padding: var(--astrbot-space-3);
  padding-top: 0;
  overflow-y: auto;
  flex: 1;
}

.ref-item {
  padding: var(--astrbot-space-3);
  margin-bottom: var(--astrbot-space-2);
  border-radius: var(--astrbot-radius-md);
  border: 1px solid var(--astrbot-color-border);
  cursor: pointer;
  transition: all 0.2s ease;
}

.ref-item:hover {
  background-color: rgba(103, 58, 183, 0.05);
  border-color: rgba(103, 58, 183, 0.3);
}

.ref-item-icon {
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  overflow: hidden;
}

.ref-item-favicon {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.ref-item-initial {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-semibold);
  color: white;
}

.ref-item-content {
  flex: 1;
  min-width: 0;
}

.ref-item-title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-medium);
  color: var(--astrbot-color-text);
  margin-bottom: var(--astrbot-space-1);
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.ref-item-url {
  font-size: var(--astrbot-font-size-sm);
  color: var(--astrbot-color-text-secondary);
  opacity: 0.7;
  margin-bottom: var(--astrbot-space-1-5);
}

.ref-item-snippet {
  font-size: var(--astrbot-font-size-sm);
  color: var(--astrbot-color-text-secondary);
  opacity: 0.8;
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
}

.ref-item-arrow {
  flex-shrink: 0;
  margin-top: var(--astrbot-space-1);
  color: var(--astrbot-color-text-secondary);
  opacity: 0.5;
  transition: opacity 0.2s ease;
}

.ref-item:hover .ref-item-arrow {
  opacity: 1;
}

@media (max-width: 760px) {
  .refs-sidebar {
    position: fixed;
    inset: 0;
    z-index: 1300;
    width: 100vw;
    height: 100dvh;
    margin-top: 0;
    border-left: 0;
  }
}
</style>
