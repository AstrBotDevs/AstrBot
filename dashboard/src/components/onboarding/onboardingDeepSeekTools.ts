import type { OpenConfig } from '@/api/v1';

export function readDeepSeekKeys(value: unknown): string[] {
  const keys = Array.isArray(value) ? value : [value];
  return [...new Set(keys.flatMap(key => typeof key === 'string' && key.trim() ? [key.trim()] : []))];
}

function isOfficialDeepSeekApi(value: unknown): boolean {
  if (typeof value !== 'string') return false;
  try {
    const url = new URL(value);
    return url.origin === 'https://api.deepseek.com' && !url.username && !url.password;
  } catch {
    return false;
  }
}

export function getDeepSeekChatKeys(profile: OpenConfig, selectedId: string): string[] {
  const agent = profile.agent as { runtime?: string; config?: { model?: { provider_id?: string } } } | undefined;
  const legacy = profile.agent_runner as { config?: { model?: { provider_id?: string } } } | undefined;
  if (!selectedId && agent?.runtime && agent.runtime !== 'astrbot') return [];
  const preferredId = selectedId || agent?.config?.model?.provider_id || legacy?.config?.model?.provider_id;
  const providers = (profile.provider ?? []) as OpenConfig[];
  const sources = (profile.provider_sources ?? []) as OpenConfig[];
  const chatProviders = providers.flatMap(provider => {
    const source = sources.find(item => item.id === provider.provider_source_id);
    const merged = { ...source, ...provider };
    return merged.enable === true && source?.enable !== false && merged.provider_type === 'chat_completion'
      ? [merged]
      : [];
  });
  const preferred = chatProviders.find(provider => provider.id === preferredId);
  const chat = preferred || (selectedId ? undefined : chatProviders[0]);
  return chat && isOfficialDeepSeekApi(chat.api_base)
    ? readDeepSeekKeys(chat.key).filter(key => !key.startsWith('$'))
    : [];
}

export function isOfficialDeepSeekStt(provider: OpenConfig): boolean {
  return provider.type === 'deepseek_stt_api' &&
    isOfficialDeepSeekApi(provider.api_base ||
      (provider.provider_source_id ? undefined : 'https://api.deepseek.com/v1'));
}

export function getDeepSeekToolsState(profile: OpenConfig) {
  const providers = (profile.provider ?? []) as OpenConfig[];
  const search = (profile.provider_settings ?? {}) as OpenConfig;
  const stt = (profile.provider_stt_settings ?? {}) as OpenConfig;
  const currentStt = providers.find(provider => provider.id === stt.provider_id);
  const deepSeekStt = currentStt && isOfficialDeepSeekStt(currentStt) ? currentStt : undefined;

  return {
    providers,
    search,
    stt,
    deepSeekStt,
    searchEnabled: search.web_search === true && search.websearch_provider === 'deepseek' &&
      readDeepSeekKeys(search.websearch_deepseek_key).length > 0,
    sttEnabled: stt.enable === true && deepSeekStt?.enable === true &&
      readDeepSeekKeys(deepSeekStt.api_key).length > 0,
    otherSearch: search.web_search === true && search.websearch_provider !== 'deepseek',
    otherStt: stt.enable === true && Boolean(currentStt) && !deepSeekStt,
  };
}
