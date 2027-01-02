<template>
  <div class="local-permission-matrix">
    <v-alert type="info" variant="tonal" density="compact" class="mb-3">
      {{ tm('workspaceHint') }}
      <div v-if="environment === 'sandbox'" class="mt-1">{{ tm('sandboxHint') }}</div>
    </v-alert>
    <v-progress-linear v-if="local && runtimeLoading && !runtime" indeterminate color="primary" />
    <v-alert v-else-if="local && !runtime" type="warning" variant="tonal" density="compact">
      {{ tm('runtimeUnknown') }}
    </v-alert>

    <v-table class="permission-table">
      <thead>
        <tr>
          <th scope="col">{{ tm('role') }}</th>
          <th scope="col">{{ tm('workspaceAccess') }}</th>
          <th v-if="environment !== 'none'" scope="col" class="text-center">{{ tm('execution') }}</th>
          <th v-if="local" scope="col" class="shell-column text-center">{{ tm('shellCommands') }}</th>
          <th v-if="local" scope="col" class="text-center">{{ tm('network') }}</th>
          <th v-if="local" scope="col" class="text-center">{{ tm('filesystem') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="role in roles" :key="role" :aria-label="tm(`roles.${role}`)">
          <th scope="row">{{ tm(`roles.${role}`) }}</th>
          <td :data-label="tm('workspaceAccess')">
            <v-select
              :model-value="policy(role).workspace_access"
              :items="accessModes"
              :aria-label="`${tm(`roles.${role}`)} · ${tm('workspaceAccess')}`"
              variant="outlined"
              density="compact"
              hide-details
              @update:model-value="updatePermission(role, { workspace_access: $event })"
            />
          </td>
          <td v-if="environment === 'sandbox'" :data-label="tm('execution')">
            <div class="execution-cell">
              <v-checkbox-btn
                :model-value="policy(role).allow_sandbox_execution"
                :disabled="policy(role).workspace_access !== 'read_write' || (requireAdmin && role === 'member')"
                :aria-label="`${tm(`roles.${role}`)} · ${tm('execution')}`"
                color="primary"
                density="compact"
                @update:model-value="updatePermission(role, { allow_sandbox_execution: Boolean($event) })"
              />
            </div>
          </td>
          <td v-if="local" :data-label="tm('execution')">
            <div class="execution-cell">
              <v-tooltip
                v-if="permissionLocks[role].execution && isolationUnavailable && policy(role, false).filesystem_scope === 'workspace'"
                location="top"
                open-on-click
                :max-width="360"
                :text="executionUnavailableHint"
              >
                <template #activator="{ props: helpProps }">
                  <button
                    v-bind="helpProps"
                    type="button"
                    class="permission-note"
                    :aria-label="`${tm(`roles.${role}`)} · ${tm('execution')} · ${tm('requiresIsolation')}`"
                  >
                    <LockKeyhole :size="14" aria-hidden="true" />
                    <span>{{ tm('requiresIsolation') }}</span>
                  </button>
                </template>
              </v-tooltip>
              <div
                v-else-if="executionBlockedRoles.includes(role)"
                class="execution-blocked-pill"
              >
                <v-checkbox-btn
                  :model-value="policy(role, false).allow_execution"
                  :disabled="permissionLocks[role].execution"
                  :aria-label="`${tm(`roles.${role}`)} · ${tm('execution')}`"
                  :aria-describedby="`local-execution-${role}-inactive`"
                  color="warning"
                  density="compact"
                  class="execution-blocked-pill__checkbox"
                  @update:model-value="updatePermission(role, { allow_execution: Boolean($event) })"
                />
                <span class="execution-blocked-pill__divider" aria-hidden="true" />
                <v-tooltip
                  location="top"
                  open-on-click
                  :max-width="480"
                  :text="tm('executionBlocked', {
                    role: tm(`roles.${role}`),
                    reason: isolationFailureReason
                  })"
                >
                  <template #activator="{ props: helpProps }">
                    <button
                      v-bind="helpProps"
                      :id="`local-execution-${role}-inactive`"
                      type="button"
                      class="execution-blocked-pill__info"
                      :aria-label="`${tm(`roles.${role}`)} · ${tm('executionInactive')} · ${tm('executionInactiveHelp')}`"
                    >
                      <span>{{ tm('executionInactive') }}</span>
                      <Info :size="13" aria-hidden="true" />
                    </button>
                  </template>
                </v-tooltip>
              </div>
              <v-checkbox-btn
                v-else
                :model-value="policy(role, false).allow_execution"
                :disabled="permissionLocks[role].execution"
                :aria-label="`${tm(`roles.${role}`)} · ${tm('execution')}`"
                color="primary"
                density="compact"
                @update:model-value="updatePermission(role, { allow_execution: Boolean($event) })"
              />
            </div>
          </td>
          <td v-if="local" :data-label="tm('shellCommands')">
            <div class="shell-controls">
              <v-select
                class="shell-select"
                :model-value="shellFilters[role].mode"
                :items="shellModes"
                :aria-label="`${tm(`roles.${role}`)} · ${tm('shellCommands')}`"
                variant="outlined"
                density="compact"
                hide-details
                @update:model-value="updatePermission(role, { shell_command_mode: $event })"
              />
              <ListConfigItem
                v-if="shellFilters[role].mode !== 'none'"
                :key="shellFilters[role].mode"
                button-only
                :disabled="!shellFilters[role].entries"
                :button-text="tm('shellEdit')"
                :model-value="shellFilters[role].entries"
                :dialog-title="shellFilters[role].title"
                :dialog-hint="tm(`shellHints.${shellFilters[role].mode}`)"
                @update:model-value="updatePermission(role, {
                  shell_command_mode: shellFilters[role].mode,
                  [shellFilters[role].key]: $event
                })"
              />
            </div>
          </td>
          <td v-if="local" :data-label="tm('network')">
            <div class="execution-cell">
              <v-tooltip
                v-if="networkAlwaysOn(role)"
                location="top"
                open-on-click
                :max-width="360"
                :text="networkAlwaysOnHint"
              >
                <template #activator="{ props: helpProps }">
                  <button
                    v-bind="helpProps"
                    type="button"
                    class="permission-note"
                    :aria-label="`${tm(`roles.${role}`)} · ${tm('network')} · ${tm('networkAlwaysOn')}`"
                  >
                    <LockKeyhole :size="14" aria-hidden="true" />
                    <span>{{ tm('networkAlwaysOn') }}</span>
                  </button>
                </template>
              </v-tooltip>
              <v-checkbox-btn
                v-else
                :model-value="policy(role).allow_network"
                :disabled="permissionLocks[role].network"
                :aria-label="`${tm(`roles.${role}`)} · ${tm('network')}`"
                color="primary"
                density="compact"
                @update:model-value="updatePermission(role, { allow_network: Boolean($event) })"
              />
            </div>
          </td>
          <td v-if="local" :data-label="tm('filesystem')">
            <v-select
              :model-value="policy(role).filesystem_scope"
              :items="[
                { title: tm('modes.none'), value: 'none' },
                { title: tm('scopes.workspace'), value: 'workspace' },
                { title: tm('scopes.host'), value: 'host' }
              ]"
              :disabled="!runtime"
              :aria-label="`${tm(`roles.${role}`)} · ${tm('filesystem')}`"
              variant="outlined"
              density="compact"
              hide-details
              :menu-props="{ rounded: 'lg', maxWidth: 420 }"
              @update:model-value="updatePermission(role, { filesystem_scope: $event })"
            >
              <template #item="{ props: itemProps, item }">
                <v-list-item v-bind="itemProps" :lines="false" role="option" :aria-selected="policy(role).filesystem_scope === item.value">
                  <template #subtitle>
                    <div class="scope-hint">
                      {{ tm(`scopeHints.${item.value}`) }}
                      <v-menu
                        v-if="item.value === 'host'"
                        open-on-hover
                        open-on-click
                        open-on-focus
                        :close-on-content-click="false"
                        location="top"
                        :max-width="360"
                      >
                        <template #activator="{ props: helpProps }">
                          <button v-bind="helpProps" type="button" class="scope-help" :aria-label="tm('filesystem')" @click.stop>
                            <Info :size="14" aria-hidden="true" />
                          </button>
                        </template>
                        <v-card class="pa-3 text-body-2">
                          <div>{{ tm('scopeDetails.account') }}</div>
                          <div class="mt-2">{{ tm('scopeDetails.docker') }}</div>
                        </v-card>
                      </v-menu>
                    </div>
                  </template>
                </v-list-item>
              </template>
            </v-select>
          </td>
        </tr>
      </tbody>
    </v-table>

    <template v-for="role in local ? roles : []" :key="role">
      <v-alert v-if="shellFilters[role].invalid" type="warning" variant="tonal" density="compact" class="isolation-alert">
        {{ tm('shellFallback', { role: tm(`roles.${role}`) }) }}
      </v-alert>
      <v-alert
        v-for="list in shellFilters[role].invalidInactiveLists"
        :key="list.key"
        type="warning"
        variant="tonal"
        density="compact"
        class="isolation-alert"
      >
        <div class="d-flex align-center flex-wrap ga-2">
          {{ tm('invalidInactiveList', { role: tm(`roles.${role}`), mode: tm(`shellModes.${list.mode}`) }) }}
          <ListConfigItem
            button-only
            :button-text="tm('shellEdit')"
            :model-value="list.entries"
            :dialog-title="tm('shellTitle', { role: tm(`roles.${role}`), mode: tm(`shellModes.${list.mode}`) })"
            :dialog-hint="tm(`shellHints.${list.mode}`)"
            @update:model-value="updatePermission(role, { [list.key]: $event })"
          />
        </div>
      </v-alert>
    </template>

    <v-alert v-if="local && isolationUnavailable" type="warning" variant="tonal" density="compact" class="isolation-alert">
      <div>{{ isolationUnavailableAlert }}</div>
      <details v-if="runtime.sandbox.error" class="sandbox-diagnostics mt-2">
        <summary>{{ tm('runtime.errorDetails') }}</summary>
        <pre class="mt-2">{{ runtime.sandbox.error }}</pre>
      </details>
    </v-alert>

    <v-alert v-if="local && memberHasElevatedAccess" type="warning" variant="tonal" density="compact" class="isolation-alert">
      {{ tm('memberWarning') }}
    </v-alert>

    <v-alert type="info" variant="tonal" density="compact" class="isolation-alert">
      <div>{{ tm('mcpPluginScopeNotice') }}</div>
      <div class="mt-2 text-body-2">{{ tm('mcpPluginScopeNoticeAction') }}</div>
    </v-alert>
  </div>
</template>

<script>
export const localPermissionDefaults = {
  member: { filesystem_scope: 'workspace', allow_execution: false, allow_network: false },
  admin: { filesystem_scope: 'host', allow_execution: true, allow_network: true }
}
</script>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Info, LockKeyhole } from '@lucide/vue'
import { useModuleI18n } from '@/i18n/composables'
import { statsApi } from '@/api/v1'
import ListConfigItem from './ListConfigItem.vue'

const props = defineProps({
  defaultBlocklist: Array,
  environment: { type: String, default: 'none' },
  requireAdmin: { type: Boolean, default: true },
  modelValue: {
    type: Object,
    default: () => ({})
  }
})

const emit = defineEmits(['update:modelValue'])
const { tm } = useModuleI18n('features/config-metadata.ai_group.agent_computer_use.local_permissions')
const runtime = ref(null)
const runtimeLoading = ref(true)
const unsupported = computed(() => runtime.value?.sandbox?.status === 'unsupported')
const sandboxUnavailable = computed(() => ['missing', 'unavailable'].includes(runtime.value?.sandbox?.status))
const isolationUnavailable = computed(() => unsupported.value || sandboxUnavailable.value)
const windowsSandbox = computed(() => runtime.value?.sandbox?.backend === 'appcontainer')
const sandboxBackendLabel = computed(() => ({
  seatbelt: 'Seatbelt',
  bubblewrap: 'bubblewrap',
  appcontainer: 'AppContainer'
}[runtime.value?.sandbox?.backend] ?? runtime.value?.sandbox?.backend ?? ''))
const sandboxDependencyLabel = computed(() => ({
  seatbelt: 'sandbox-exec',
  bubblewrap: 'bwrap',
  appcontainer: 'AppContainer'
}[runtime.value?.sandbox?.backend] ?? runtime.value?.sandbox?.backend ?? ''))
const executionUnavailableHint = computed(() => {
  if (!isolationUnavailable.value) return ''
  if (windowsSandbox.value && sandboxUnavailable.value) return tm('runtime.windowsSetupHint')
  return tm(`runtime.executionUnavailable.${runtime.value.sandbox.status}`, {
    backend: sandboxBackendLabel.value,
    dependency: sandboxDependencyLabel.value
  })
})
const isolationFailureReason = computed(() => {
  if (!isolationUnavailable.value) return ''
  const reason = tm(`runtime.isolationFailure.${runtime.value.sandbox.status}`, {
    backend: sandboxBackendLabel.value,
    dependency: sandboxDependencyLabel.value
  })
  return runtime.value.sandbox.error ? `${reason} ${runtime.value.sandbox.error}` : reason
})
const isolationUnavailableAlert = computed(() => {
  if (!isolationUnavailable.value) return ''
  if (windowsSandbox.value && sandboxUnavailable.value) return tm('runtime.windowsSetupHint')
  const reason = tm(`runtime.isolationFailure.${runtime.value.sandbox.status}`, {
    backend: sandboxBackendLabel.value,
    dependency: sandboxDependencyLabel.value
  })
  return tm('runtime.isolationUnavailableNotice', { reason })
})
const local = computed(() => props.environment === 'local')
const accessModes = computed(() => ['off', 'read_only', 'read_write'].map(value => ({
  title: tm(`workspaceModes.${value}`), value
})))
const roles = ['member', 'admin']
const defaults = computed(() => localPermissionDefaults)
const shellModeValues = ['blocklist', 'allowlist', 'none']
const shellModes = computed(() => shellModeValues.map(value => ({
  title: tm(`shellModes.${value}`), value
})))
const shellFilters = computed(() => Object.fromEntries(roles.map(role => {
  const current = policy(role, false)
  const { shell_command_mode: selected = 'blocklist' } = current
  const listDefaults = { blocklist: props.defaultBlocklist, allowlist: [] }
  const validMode = shellModeValues.includes(selected)
  const invalidInactiveLists = []
  const repairs = {}
  for (const [name, fallback] of Object.entries(listDefaults)) {
    const key = `shell_command_${name}`
    const list = current[key]
    if (list === undefined) continue
    const entries = Array.isArray(list) ? list.filter(item => typeof item === 'string' && item.trim()) : []
    if (Array.isArray(list) && entries.length === list.length) continue
    if (name === selected || (!validMode && name === 'blocklist')) {
      repairs[key] = fallback
    } else {
      invalidInactiveLists.push({ key, mode: name, entries: entries.length ? entries : fallback })
    }
  }
  const invalid = !validMode || `shell_command_${selected}` in repairs
  const mode = invalid ? 'blocklist' : selected
  const key = `shell_command_${mode}`
  return [role, {
    mode, key, invalid,
    repairs, invalidInactiveLists,
    entries: invalid ? props.defaultBlocklist : current[key] ?? listDefaults[mode],
    title: tm('shellTitle', { role: tm(`roles.${role}`), mode: tm(`shellModes.${mode}`) })
  }]
})))
const executionBlockedRoles = computed(() => roles.filter(role =>
  isolationUnavailable.value && policy(role, false).allow_execution && !policy(role).allow_execution
))

onMounted(async () => {
  try {
    const response = await statsApi.version()
    runtime.value = response.data?.data?.runtime ?? null
  } catch (error) {
    console.warn('Failed to load runtime information:', error)
  } finally {
    runtimeLoading.value = false
  }
})

function workspaceWritable(policy) {
  // Profiles predating workspace grants inherited file access only in Local mode.
  return policy.workspace_access === 'read_write' ||
    (policy.workspace_access === undefined && (props.environment ?? 'local') === 'local' && policy.filesystem_scope !== 'none')
}

function policy(role, applyRuntime = true) {
  const resolved = {
    ...defaults.value[role],
    ...(props.modelValue?.[role] || {})
  }
  if (!['none', 'workspace', 'host'].includes(resolved.filesystem_scope)) {
    resolved.filesystem_scope = defaults.value[role].filesystem_scope
  }
  if ('allow_sandbox_execution' in resolved) {
    resolved.allow_sandbox_execution = resolved.workspace_access === 'read_write' && resolved.allow_sandbox_execution === true
  }
  resolved.allow_execution = workspaceWritable(resolved) && resolved.filesystem_scope !== 'none' && resolved.allow_execution === true
  resolved.allow_network = resolved.allow_execution && resolved.allow_network === true
  if (applyRuntime && isolationUnavailable.value && resolved.allow_execution &&
      (resolved.filesystem_scope !== 'host' || !resolved.allow_network)) {
    return { ...resolved, allow_execution: false, allow_network: false }
  }
  return resolved
}

function updatePermission(role, changes) {
  const updatedRole = {
    ...policy(role, false),
    // Repair malformed lists only when the user confirms a Shell filter change.
    ...('shell_command_mode' in changes ? shellFilters.value[role].repairs : {}),
    ...changes
  }
  if (!workspaceWritable(updatedRole)) {
    updatedRole.allow_execution = false
    if ('allow_sandbox_execution' in updatedRole) updatedRole.allow_sandbox_execution = false
  }
  if (updatedRole.filesystem_scope === 'none') {
    updatedRole.allow_execution = false
  }
  if (isolationUnavailable.value && changes.allow_execution === true) {
    // Explicitly enabling direct execution also grants its required network access.
    updatedRole.allow_execution = updatedRole.filesystem_scope === 'host'
    updatedRole.allow_network = updatedRole.allow_execution
  }
  if (runtime.value?.os === 'windows' && updatedRole.filesystem_scope === 'host' && updatedRole.allow_execution) {
    updatedRole.allow_network = true
  }
  if (!updatedRole.allow_execution) {
    updatedRole.allow_network = false
  }
  emit('update:modelValue', {
    ...(props.modelValue || {}),
    [role]: updatedRole
  })
}

const networkAlwaysOnHint = computed(() => (
  isolationUnavailable.value
    ? tm('isolationUnavailableNetworkHint')
    : tm('windowsHostNetworkHint')
))
function networkAlwaysOn(role) {
  const effective = policy(role)
  if (!effective.allow_execution || !effective.allow_network) return false
  return isolationUnavailable.value ||
    (runtime.value?.os === 'windows' && effective.filesystem_scope === 'host')
}
const permissionLocks = computed(() => Object.fromEntries(roles.map(role => {
  const current = policy(role, false)
  return [role, {
    execution: !runtime.value || !workspaceWritable(current) || current.filesystem_scope === 'none' ||
      (isolationUnavailable.value && current.filesystem_scope === 'workspace' && !current.allow_execution),
    network: !runtime.value || !current.allow_execution || isolationUnavailable.value ||
      (runtime.value.os === 'windows' && current.filesystem_scope === 'host')
  }]
})))
const memberHasElevatedAccess = computed(() => {
  const member = policy('member')
  return member.allow_network || member.filesystem_scope === 'host'
})
</script>

<style scoped>
.scope-hint {
  padding-top: 4px;
  white-space: normal;
  overflow-wrap: anywhere;
  font-size: 0.75rem;
  line-height: 1.5;
}

.scope-help {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  color: rgba(var(--v-theme-on-surface), 0.65);
  background: rgba(var(--v-theme-on-surface), 0.04);
  vertical-align: middle;
}

.scope-help,
.permission-note {
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.scope-help:hover,
.permission-note:hover {
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.1);
}

.scope-help:focus-visible,
.permission-note:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: 3px;
}

.permission-note {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 6px;
  min-height: 30px;
  padding: 4px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.1);
  border-radius: 8px;
  color: rgba(var(--v-theme-on-surface), 0.7);
  background: rgba(var(--v-theme-on-surface), 0.035);
  font-size: 0.75rem;
  font-weight: 500;
  line-height: 1.4;
}

.permission-note svg {
  flex-shrink: 0;
}

.execution-blocked-pill {
  --warning-readable: color-mix(in srgb, rgb(var(--v-theme-warning)) 50%, rgb(var(--v-theme-on-surface)));
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  min-height: 30px;
  padding: 2px;
  border: 1px solid rgba(var(--v-theme-warning), 0.35);
  border-radius: 8px;
  background: rgba(var(--v-theme-warning), 0.12);
  color: var(--warning-readable);
}

.execution-blocked-pill__checkbox {
  flex: 0 0 auto;
}

.execution-blocked-pill__checkbox :deep(.v-selection-control__wrapper) {
  width: 24px;
  height: 24px;
}

.execution-blocked-pill__divider {
  width: 80%;
  height: 1px;
  background: rgba(var(--v-theme-warning), 0.3);
}

.execution-blocked-pill__info {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 2px;
  border-radius: 6px;
  color: var(--warning-readable);
  font-size: 0.75rem;
  font-weight: 500;
  line-height: 1.4;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.execution-blocked-pill__info:hover {
  background: rgba(var(--v-theme-warning), 0.16);
}

.execution-blocked-pill__info:focus-visible {
  outline: 2px solid rgb(var(--v-theme-warning));
  outline-offset: 2px;
}

.isolation-alert :deep(.v-alert__content) {
  color: color-mix(in srgb, rgb(var(--v-theme-warning)) 45%, rgb(var(--v-theme-on-surface)));
}

.local-permission-matrix {
  container-type: inline-size;
  display: grid;
  gap: 12px;
  width: 100%;
  min-width: 0;
  padding-top: 12px;
}

.sandbox-diagnostics {
  font-size: 0.8125rem;
}

.sandbox-diagnostics summary {
  cursor: pointer;
  user-select: none;
  font-weight: 500;
}

.sandbox-diagnostics pre {
  margin: 8px 0 0;
  padding: 8px 10px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.12);
  border-radius: 6px;
  background: rgba(var(--v-theme-on-surface), 0.04);
  color: rgba(var(--v-theme-on-surface), 0.87);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.75rem;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}


.permission-table {
  min-width: 0;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.16);
  border-radius: 8px;
}

.permission-table :deep(table) {
  table-layout: fixed;
}

.permission-table :deep(.v-table__wrapper :is(th, td)) {
  padding: 8px 6px;
  overflow-wrap: break-word;
  text-align: center;
}

.permission-table :deep(thead th) {
  background: rgba(var(--v-theme-on-surface), 0.035);
  font-size: 0.8125rem;
  line-height: 1.35;
  text-wrap: balance;
}

.permission-table :deep(th:first-child) {
  width: 19%;
  text-align: left;
}

.permission-table .shell-column {
  width: 28%;
}

.permission-table :deep(thead th:last-child) {
  width: 23%;
}

.shell-controls {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}

.shell-select {
  flex: 1 1 auto;
  min-width: 0;
}

.permission-table :deep(.v-select .v-field) {
  --v-field-padding-start: 8px;
  --v-field-padding-end: 0px;
}

.permission-table :deep(.v-select .v-field--appended) {
  padding-inline-end: 4px;
}

.permission-table :deep(.v-select .v-select__menu-icon) {
  margin-inline-start: 0;
}

.permission-table :deep(.v-select__selection-text) {
  font-size: 0.8125rem;
  line-height: 1.35;
  letter-spacing: normal;
  white-space: normal;
  overflow-wrap: break-word;
}

.permission-table :deep(.v-selection-control) {
  justify-content: center;
}

.execution-cell {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 4px;
}

@container (max-width: 615px) {
  .permission-table thead {
    display: none;
  }

  .permission-table tbody tr {
    display: grid;
  }

  .permission-table :deep(.v-table__wrapper th) {
    display: flex;
    align-items: center;
    width: 100%;
    background: rgba(var(--v-theme-on-surface), 0.035);
  }

  .permission-table :deep(.v-table__wrapper td) {
    display: grid;
    grid-template-columns: 1fr minmax(0, 64%);
    align-items: center;
    gap: 8px;
    height: auto;
    text-align: left;
  }

  .permission-table td::before {
    content: attr(data-label);
  }

  .shell-controls {
    gap: 8px;
  }
}
</style>
