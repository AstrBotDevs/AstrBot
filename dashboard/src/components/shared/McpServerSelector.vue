<template>
  <p class="text-body-2 text-medium-emphasis mb-4">
    {{ fixedListCoversAll ? tm('mcpServers.profile.fixedList') : metadataTm(metadata.hint) }}
  </p>
  <v-checkbox-btn
    v-if="!items.length"
    v-model="includeFutureServers"
    :label="sharedTm('pluginSetSelector.selectAll')"
    class="justify-end"
    color="primary"
    density="compact"
  />
  <ProfileResourceList
    v-model="selected"
    :items="items"
    :all-selected="includeFutureServers"
    :placeholder="tm('mcpServers.searchPlaceholder')"
    :empty-text="tm('mcpServers.profile.empty')"
    :no-results="tm('mcpServers.noSearchResult')"
    empty-icon="mdi-server-network-outline"
  />
</template>

<script setup>
import { computed } from 'vue'
import { useModuleI18n } from '@/i18n/composables'
import ProfileResourceList from './ProfileResourceList.vue'

const props = defineProps({
  modelValue: { type: Object, default: undefined },
  metadata: { type: Object, required: true }
})
const emit = defineEmits(['update:modelValue'])
const { tm } = useModuleI18n('features/tooluse')
const { tm: sharedTm } = useModuleI18n('core.shared')
const { tm: metadataTm } = useModuleI18n('features/config-metadata')

// With no rows, both the default and disabled modes have an empty selection.
const includeFutureServers = computed({
  get: () => !props.modelValue || props.modelValue.mode === 'inherit',
  set: enabled => emit('update:modelValue', { mode: enabled ? 'inherit' : 'disabled', servers: [] })
})

const selected = computed({
  get() {
    const config = props.modelValue
    if (includeFutureServers.value) return props.metadata.options
    return config.mode === 'selected' && Array.isArray(config.servers) ? config.servers : []
  },
  set(servers) {
    if (!servers.length || servers.length === items.value.length) {
      includeFutureServers.value = servers.length > 0
    } else {
      emit('update:modelValue', { mode: 'selected', servers })
    }
  }
})

const items = computed(() => {
  const servers = new Set(props.metadata.options)
  const rows = [...servers].map(name => ({ name, title: name }))
  // Let the user deselect previously saved servers that no longer exist.
  for (const name of selected.value) {
    if (!servers.has(name)) {
      rows.push({ name, title: name, badge: tm('mcpServers.profile.missing') })
    }
  }
  return rows
})

const fixedListCoversAll = computed(() =>
  !includeFutureServers.value && items.value.length > 0 && selected.value.length === items.value.length
)
</script>
