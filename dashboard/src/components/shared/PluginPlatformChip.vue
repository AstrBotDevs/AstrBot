<script setup lang="ts">
import { ref, computed } from "vue";
import { getPlatformDisplayName, getPlatformIcon } from "@/utils/platformUtils";
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps({
  platforms: {
    type: Array,
    default: () => [],
  },
  size: {
    type: String,
    default: "small",
  },
});

const { tm } = useModuleI18n("features/extension");

const showMenu = ref(false);

const platformDetails = computed(() => {
  if (!Array.isArray(props.platforms)) return [];
  return props.platforms
    .filter((item) => typeof item === "string")
    .map((platformId) => ({
      name: getPlatformDisplayName(platformId as string),
      icon: getPlatformIcon(platformId as string),
    }));
});
</script>

<template>
  <div class="d-inline-block">
    <v-chip
      v-if="platformDetails.length"
      :color="size === 'x-small' ? undefined : 'info'"
      :variant="size === 'x-small' ? 'tonal' : 'outlined'"
      :aria-label="tm('card.status.supportPlatformsCount', { count: platformDetails.length })"
      label
      :size="size"
      class="plugin-platform-chip"
      @click.stop="showMenu = !showMenu"
    >
      <template v-if="size === 'x-small'">
        <v-icon icon="mdi-cellphone-link" size="14" class="mr-1" />
        {{ platformDetails.length }}
      </template>
      <div v-else class="d-flex align-center" style="gap: 2px">
        <!-- 显示图标，最多 5 个 -->
        <div class="d-flex align-center mr-1" v-if="platformDetails.some(p => p.icon)">
          <span
            v-for="(platform, index) in platformDetails.slice(0, 5)"
            :key="index"
            class="platform-mini-icon"
            :style="{ marginLeft: index > 0 ? '-4px' : '0', zIndex: 10 - index }"
          >
            <img v-if="platform.icon" :src="platform.icon" alt="" />
            <v-icon v-else icon="mdi-circle-small" size="10"></v-icon>
          </span>
        </div>

        <span class="text-caption font-weight-bold">
          {{
            tm("card.status.supportPlatformsCount", {
              count: platformDetails.length,
            })
          }}
        </span>

        <v-icon
          :icon="showMenu ? 'mdi-chevron-up' : 'mdi-chevron-down'"
          size="16"
          class="ml-n1"
        ></v-icon>
      </div>

      <v-menu
        v-model="showMenu"
        activator="parent"
        location="top"
        :close-on-content-click="false"
        transition="scale-transition"
        open-on-hover
      >
        <v-list density="compact" border elevation="12" class="rounded-lg pa-1">
          <v-list-item
            v-for="platform in platformDetails"
            :key="platform.name"
            min-height="24"
            class="px-2"
          >
            <template v-slot:prepend>
              <span class="platform-mini-icon platform-mini-icon--list mr-2" v-if="platform.icon">
                <img :src="platform.icon" alt="" />
              </span>
              <v-icon v-else icon="mdi-circle-off-outline" size="12" class="mr-2"></v-icon>
            </template>
            <v-list-item-title class="text-caption font-weight-bold" style="font-size: 0.75rem !important">
              {{ platform.name }}
            </v-list-item-title>
          </v-list-item>
        </v-list>
      </v-menu>
    </v-chip>
  </div>
</template>

<style scoped>
.plugin-platform-chip {
  cursor: pointer;
  padding-left: 6px !important;
  padding-right: 4px !important;
  transition: all 0.2s ease;
}

.platform-mini-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 12px;
  height: 12px;
}

.platform-mini-icon--list {
  width: 15px;
  height: 15px;
}

/* Keep the whole logo visible: platform logos are not square, cropping them to the
   icon box cuts off edges, so scale to fit instead of filling. */
.platform-mini-icon img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.plugin-platform-chip:hover {
  background: rgba(var(--v-theme-info), 0.08);
}
</style>
