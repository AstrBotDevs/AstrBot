<template>
  <div class="kb-container">
    <div class="page-header">
      <div>
        <h1 class="kb-page-title align-center d-flex flex-wrap">
          <button
            v-if="isDetailRoute"
            class="kb-page-title__parent"
            type="button"
            @click="goToList"
          >
            {{ t('list.title') }}
          </button>
          <template v-else>
            {{ t('list.title') }}
          </template>
          <template v-if="isDetailRoute">
            <v-icon icon="mdi-chevron-right" size="24" class="mx-1" />
            <span class="kb-page-title__current text-truncate">{{ displayDetailTitle }}</span>
          </template>
        </h1>
        <p class="text-body-2 text-medium-emphasis">{{ t('list.subtitle') }}</p>
      </div>
      <v-btn
        icon="mdi-information-outline"
        variant="text"
        size="small"
        color="grey"
        href="https://docs.astrbot.app/use/knowledge-base.html"
        target="_blank"
      />
    </div>

    <router-view @title-change="detailTitle = $event" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useModuleI18n } from '@/i18n/composables'

const { tm: t } = useModuleI18n('features/knowledge-base/index')
const route = useRoute()
const router = useRouter()
const detailTitle = ref('')

const isDetailRoute = computed(() => route.name === 'NativeKBDetail')
const displayDetailTitle = computed(() => detailTitle.value || String(route.params.kbId || ''))

const goToList = () => {
  router.push({ name: 'NativeKBList' })
}
</script>

<style lang="scss" scoped>
.kb-container {
  margin: 0 auto;
  max-width: 1040px;
  padding: var(--astrbot-space-6);
  width: 100%;
  height: 100%;
  position: relative;
}

.page-header {
  align-items: flex-start;
  display: flex;
  justify-content: space-between;
  margin-bottom: var(--astrbot-space-6);
}

.kb-page-title {
  font-size: 1.5rem;
  font-weight: var(--astrbot-weight-bold);
  gap: var(--astrbot-space-0-5);
  letter-spacing: 0;
  line-height: 1.2;
  margin: 0 0 var(--astrbot-space-1);
  min-width: 0;
}

.kb-page-title__parent {
  background: transparent;
  border: 0;
  color: inherit;
  cursor: pointer;
  font: inherit;
  padding: 0;
}

.kb-page-title__parent:hover {
  color: var(--astrbot-color-primary);
}

.kb-page-title__current {
  min-width: 0;
}

@media (max-width: 768px) {
  .kb-container {
    padding: var(--astrbot-space-4);
  }
}
</style>
