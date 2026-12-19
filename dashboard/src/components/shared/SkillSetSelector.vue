<template>
  <p class="text-body-2 text-medium-emphasis mb-4">{{ metadataTm(metadata.hint) }}</p>
  <v-checkbox-btn
    v-if="!loading && !loadFailed && !items.length"
    v-model="includeFutureSkills"
    :label="tm('pluginSetSelector.selectAll')"
    class="justify-end"
    color="primary"
    density="compact"
  />
  <v-alert v-if="loadFailed" type="warning" variant="tonal">{{ extensionTm('skills.loadFailed') }}</v-alert>
  <ProfileResourceList
    v-else
    v-model="selected"
    :items="items"
    :loading="loading"
    :placeholder="extensionTm('skills.searchPlaceholder')"
    :empty-text="extensionTm('skills.empty')"
    :no-results="extensionTm('skills.noSearchResult')"
    empty-icon="mdi-book-open-page-variant-outline"
  />
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { skillApi } from '@/api/v1'
import { useModuleI18n } from '@/i18n/composables'
import ProfileResourceList from './ProfileResourceList.vue'

const props = defineProps({
  modelValue: { type: Array, default: () => ['*'] },
  pluginSet: { type: Array, default: () => ['*'] },
  disabledPlugins: { type: Array, default: () => [] },
  metadata: { type: Object, required: true }
})
const emit = defineEmits(['update:modelValue'])
const { tm } = useModuleI18n('core.shared')
const { tm: extensionTm } = useModuleI18n('features/extension')
const { tm: metadataTm } = useModuleI18n('features/config-metadata')
const skills = ref([])
const loading = ref(true)
const loadFailed = ref(false)

onMounted(async () => {
  try {
    const { data } = await skillApi.list()
    const entries = Array.isArray(data.data) ? data.data : data.data?.skills
    if (data.status !== 'ok' || !Array.isArray(entries)) {
      loadFailed.value = true
      return
    }
    skills.value = entries.filter(skill => ['local', 'plugin'].includes(skill.resource?.source))
  } catch {
    loadFailed.value = true
  } finally {
    loading.value = false
  }
})

// With no rows, the visible selection is empty for both ["*"] and [].
const includeFutureSkills = computed({
  get: () => props.modelValue?.length === 1 && props.modelValue[0] === '*',
  set: enabled => emit('update:modelValue', enabled ? ['*'] : [])
})

const selected = computed({
  get: () => includeFutureSkills.value ? skills.value.map(skill => skill.resource.key) : props.modelValue,
  set(keys) {
    const all = keys.length > 0 && keys.length === items.value.length
    emit('update:modelValue', all ? ['*'] : keys)
  }
})

const items = computed(() => {
  const rows = skills.value.map(skill => {
    const { source, source_id, key, name } = skill.resource
    const owner = skill.plugin_config_name
    const excluded = owner && (props.disabledPlugins.includes(owner) ||
      (!props.pluginSet.includes('*') && !props.pluginSet.includes(owner)))
    const unavailable = !skill.active || skill.plugin_active === false || excluded
    const origin = source === 'plugin' ? skill.plugin_display_name || source_id : ''
    return {
      name: key,
      title: origin ? name + ' · ' + origin : name,
      badge: tm(source === 'plugin' ? 'personaQuickPreview.pluginSource' : 'personaQuickPreview.localSource'),
      description: [unavailable && tm('skillSetSelector.inactive'), source_id, skill.description].filter(Boolean).join(' · ')
    }
  })
  // Preserve saved keys across a temporary uninstall until the user removes them.
  const known = new Set(rows.map(row => row.name))
  for (const key of selected.value) {
    if (!known.has(key)) rows.push({ name: key, title: key, badge: tm('skillSetSelector.missing') })
  }
  return rows
})
</script>
