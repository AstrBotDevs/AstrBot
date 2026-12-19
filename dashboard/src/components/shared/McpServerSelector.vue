<template>
  <p class="text-body-2 text-medium-emphasis mb-4">{{ metadataTm(metadata.hint) }}</p>
  <ProfileResourceList
    v-model="selected"
    :items="items"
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
const { tm: metadataTm } = useModuleI18n('features/config-metadata')

const selected = computed({
  get() {
    const config = props.modelValue
    if (!config || config.mode === 'inherit') return props.metadata.options
    return config.mode === 'selected' && Array.isArray(config.servers) ? config.servers : []
  },
  set(servers) {
    const all = servers.length > 0 && servers.length === items.value.length
    emit('update:modelValue', all
      ? { mode: 'inherit', servers: [] }
      : { mode: servers.length ? 'selected' : 'disabled', servers })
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
</script>
