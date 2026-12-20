<template>
  <div class="inline-resource-selector">
    <v-progress-linear v-if="loading" indeterminate color="primary" />
    <template v-else-if="items.length">
      <div class="inline-resource-selector__toolbar">
        <v-text-field
          v-model="query"
          class="inline-resource-selector__search"
          :placeholder="placeholder"
          :aria-label="placeholder"
          prepend-inner-icon="mdi-magnify"
          variant="outlined"
          density="compact"
          hide-details
          clearable
        />
        <v-checkbox-btn
          :model-value="selectAllChecked"
          :indeterminate="selectedCount > 0 && !selectAllChecked"
          :label="tm('pluginSetSelector.selectAll')"
          color="primary"
          density="compact"
          @update:model-value="toggleAll"
        />
      </div>
      <div v-if="visibleItems.length" class="inline-resource-selector__list">
        <div
          v-for="item in visibleItems"
          :key="item.name"
          class="inline-resource-card"
          @click="toggle(item.name)"
        >
          <div class="inline-resource-card__body">
            <div class="inline-resource-card__title-row">
              <span class="inline-resource-card__title" :title="item.title">{{ item.title }}</span>
              <span v-if="item.badge" class="inline-resource-card__preset">{{ item.badge }}</span>
            </div>
            <div v-if="item.description" class="inline-resource-card__description" :title="item.description">
              {{ item.description }}
            </div>
          </div>
          <v-checkbox-btn
            :model-value="selected.has(item.name)"
            :aria-label="item.title"
            color="primary"
            density="compact"
            @click.stop
            @update:model-value="toggle(item.name)"
          />
        </div>
      </div>
      <div v-else class="inline-resource-selector__empty inline-resource-selector__empty--search">
        <v-icon size="38">mdi-magnify-close</v-icon>
        <span>{{ noResults }}</span>
      </div>
    </template>
    <div v-else class="inline-resource-selector__empty">
      <v-icon size="38">{{ emptyIcon }}</v-icon>
      <span>{{ emptyText }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useModuleI18n } from '@/i18n/composables'

const props = defineProps({
  items: { type: Array, required: true },
  modelValue: { type: Array, default: () => [] },
  allSelected: { type: Boolean, default: undefined },
  loading: Boolean,
  searchKeyword: { type: String, default: '' },
  placeholder: { type: String, required: true },
  noResults: { type: String, required: true },
  emptyText: { type: String, required: true },
  emptyIcon: { type: String, required: true }
})
const emit = defineEmits(['update:modelValue'])
const { tm } = useModuleI18n('core.shared')
const query = ref('')
const selected = computed(() => new Set(props.modelValue))
const selectedCount = computed(() => props.items.filter(item => selected.value.has(item.name)).length)
// A fixed list can cover every current row without including future additions.
const selectAllChecked = computed(() => props.allSelected ?? selectedCount.value === props.items.length)
const visibleItems = computed(() => {
  const keywords = [props.searchKeyword, query.value]
    .map(keyword => String(keyword || '').trim().toLowerCase())
    .filter(Boolean)
  if (!keywords.length) return props.items
  return props.items.filter(item => {
    const text = [item.name, item.title, item.description].join(' ').toLowerCase()
    return keywords.every(keyword => text.includes(keyword))
  })
})

function toggle(name) {
  const next = new Set(selected.value)
  if (next.has(name)) next.delete(name)
  else next.add(name)
  emit('update:modelValue', props.items.map(item => item.name).filter(key => next.has(key)))
}

function toggleAll() {
  emit('update:modelValue', selectAllChecked.value ? [] : props.items.map(item => item.name))
}
</script>

<style scoped>
.inline-resource-selector__list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.inline-resource-selector__toolbar {
  display: flex;
  min-height: 34px;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 8px;
}

.inline-resource-selector__search {
  min-width: 0;
  max-width: 240px;
}

.inline-resource-selector__search :deep(.v-field) {
  min-height: 36px;
  border-radius: 9px;
}

.inline-resource-selector__search :deep(.v-field__input) {
  min-height: 36px;
  padding-top: 6px;
  padding-bottom: 6px;
  font-size: 0.78rem;
}

.inline-resource-selector__toolbar :deep(.v-label) {
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-size: 0.8rem;
  font-weight: 650;
}

.inline-resource-card {
  display: flex;
  min-height: 76px;
  align-items: center;
  gap: 18px;
  padding: 13px 14px 13px 16px;
  border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.045);
  cursor: pointer;
  transition: background-color 120ms ease;
}

.inline-resource-card:hover {
  background: rgba(var(--v-theme-on-surface), 0.065);
}

.inline-resource-card__body {
  min-width: 0;
  flex: 1;
}

.inline-resource-card__title-row {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
}

.inline-resource-card__title {
  overflow: hidden;
  color: rgb(var(--v-theme-on-surface));
  font-size: 0.94rem;
  font-weight: 740;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.inline-resource-card__preset {
  flex: 0 0 auto;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(var(--v-theme-primary), 0.1);
  color: rgb(var(--v-theme-primary));
  font-size: 0.68rem;
  font-weight: 650;
  line-height: 1.45;
}

.inline-resource-card__description {
  overflow: hidden;
  margin-top: 5px;
  color: rgba(var(--v-theme-on-surface), 0.54);
  font-size: 0.76rem;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.inline-resource-card :deep(.v-selection-control) {
  min-height: 32px;
}

.inline-resource-selector__empty {
  display: flex;
  min-height: 180px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: rgba(var(--v-theme-on-surface), 0.5);
  font-size: 0.82rem;
}

.inline-resource-selector__empty--search {
  min-height: 150px;
}

@media (max-width: 600px) {
  .inline-resource-selector__toolbar {
    gap: 10px;
  }

  .inline-resource-selector__search {
    max-width: none;
  }

  .inline-resource-card {
    min-height: 70px;
    padding: 11px 10px 11px 13px;
  }
}
</style>
