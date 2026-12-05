import { reactive } from 'vue';
import { botApi, fileApi } from '@/api/v1';
// ?no-inline keeps the asset URL matchable by the dark mode CSS rules.
import matrixIcon from '@/assets/images/platform_logos/matrix.svg?no-inline';
import mattermostIcon from '@/assets/images/platform_logos/mattermost.svg?no-inline';

/**
 * 平台相关工具函数
 */

const PLATFORM_LOGO_CACHE_TTL_MS = 30 * 60 * 1000;
export const PLATFORM_LOGO_CHECK_INTERVAL_MS = 60_000;
const dynamicPlatformLogos = reactive({});
let platformLogosLoadedAt = 0;
let platformLogosLoading = null;
let nextPlatformLogoRetryAt = 0;

/**
 * Register dynamic platform adapter logo tokens so getPlatformIcon() can resolve them reactively.
 * @param {Record<string, string>|null|undefined} logoTokens - Map of platform adapter type to file token
 * @param {{ replace?: boolean }} [options]
 */
export function setPlatformLogoTokens(logoTokens, { replace = false } = {}) {
  const nextTokens = logoTokens && typeof logoTokens === 'object' ? logoTokens : {};
  if (replace) {
    for (const key of Object.keys(dynamicPlatformLogos)) {
      if (!nextTokens[key]) {
        delete dynamicPlatformLogos[key];
      }
    }
  }
  for (const [name, token] of Object.entries(nextTokens)) {
    if (name && typeof token === 'string' && token) {
      dynamicPlatformLogos[name] = fileApi.tokenUrl(token);
    }
  }
  platformLogosLoadedAt = Date.now();
}

/**
 * Load registered platform adapter logos from the backend if not loaded recently.
 * @param {boolean} [force=false]
 * @returns {Promise<void>}
 */
export async function ensurePlatformLogosLoaded(force = false) {
  if (
    !force &&
    platformLogosLoadedAt > 0 &&
    Date.now() - platformLogosLoadedAt < PLATFORM_LOGO_CACHE_TTL_MS
  ) {
    return;
  }
  if (platformLogosLoading) {
    return platformLogosLoading;
  }
  platformLogosLoading = botApi
    .types()
    .then((response) => {
      const botTypes = response.data?.data?.bot_types || [];
      const tokens = {};
      for (const item of botTypes) {
        if (item?.type && typeof item.logo_token === 'string' && item.logo_token) {
          tokens[item.type] = item.logo_token;
        }
      }
      setPlatformLogoTokens(tokens, { replace: true });
    })
    .catch((error) => {
      console.warn('Failed to load platform logos:', error);
    })
    .finally(() => {
      platformLogosLoading = null;
    });
  return platformLogosLoading;
}

/**
 * Reload the shared tokens when a registered logo fails to load.
 * @param {Event} event
 */
export function refreshPlatformLogosOnError(event) {
  const image = event.target;
  if (
    !(image instanceof HTMLImageElement) ||
    !Object.values(dynamicPlatformLogos).includes(image.getAttribute('src'))
  ) {
    return;
  }

  platformLogosLoadedAt = 0;
  const now = Date.now();
  if (now >= nextPlatformLogoRetryAt) {
    nextPlatformLogoRetryAt = now + PLATFORM_LOGO_CHECK_INTERVAL_MS;
    void ensurePlatformLogosLoaded();
  }
}

/**
 * 获取平台图标
 * @param {string} name - 平台名称或类型
 * @returns {string|undefined} 图标URL
 */
export function getPlatformIcon(name) {
  if (name && dynamicPlatformLogos[name]) {
    return dynamicPlatformLogos[name];
  }
  if (name === 'webchat') {
    return '/favicon.svg'
  } else if (name === 'aiocqhttp') {
    return new URL('@/assets/images/platform_logos/onebot.png', import.meta.url).href
  } else if (name === 'qq_official' || name === 'qq_official_webhook') {
    return new URL('@/assets/images/platform_logos/qq.png', import.meta.url).href
  } else if (name === 'weixin_oc' || name === 'weixin_oc') {
    return new URL('@/assets/images/platform_logos/wechat.png', import.meta.url).href
  } else if (name === 'wecom' || name === 'wecom_ai_bot') {
    return new URL('@/assets/images/platform_logos/wecom.png', import.meta.url).href
  } else if (name === 'weixin_official_account') {
    return new URL('@/assets/images/platform_logos/wechat.png', import.meta.url).href
  } else if (name === 'lark') {
    return new URL('@/assets/images/platform_logos/lark.png', import.meta.url).href
  } else if (name === 'dingtalk') {
    return new URL('@/assets/images/platform_logos/dingtalk.svg', import.meta.url).href
  } else if (name === 'telegram') {
    return new URL('@/assets/images/platform_logos/telegram.svg', import.meta.url).href
  } else if (name === 'discord') {
    return new URL('@/assets/images/platform_logos/discord.svg', import.meta.url).href
  } else if (name === 'slack') {
    return new URL('@/assets/images/platform_logos/slack.svg', import.meta.url).href
  } else if (name === 'kook') {
    return new URL('@/assets/images/platform_logos/kook.png', import.meta.url).href
  } else if (name === 'satori' || name === 'Satori') {
    return new URL('@/assets/images/platform_logos/satori.png', import.meta.url).href
  } else if (name === 'misskey') {
    return new URL('@/assets/images/platform_logos/misskey.png', import.meta.url).href
  } else if (name === 'line') {
    return new URL('@/assets/images/platform_logos/line.png', import.meta.url).href
  } else if (name === 'matrix') {
    return matrixIcon
  } else if (name === 'mattermost') {
    return mattermostIcon
  }
}

/**
 * 获取平台教程链接
 * @param {string} platformType - 平台类型
 * @returns {string} 教程链接
 */
export function getTutorialLink(platformType) {
  const tutorialMap = {
    "qq_official_webhook": "https://docs.astrbot.app/platform/qqofficial/webhook.html",
    "qq_official": "https://docs.astrbot.app/platform/qqofficial/websockets.html",
    "aiocqhttp": "https://docs.astrbot.app/platform/aiocqhttp.html",
    "wecom": "https://docs.astrbot.app/platform/wecom.html",
    "weixin_oc": "https://docs.astrbot.app/platform/weixin_oc.html",
    "wecom_ai_bot": "https://docs.astrbot.app/platform/wecom_ai_bot.html",
    "lark": "https://docs.astrbot.app/platform/lark.html",
    "telegram": "https://docs.astrbot.app/platform/telegram.html",
    "dingtalk": "https://docs.astrbot.app/platform/dingtalk.html",
    "weixin_official_account": "https://docs.astrbot.app/platform/weixin-official-account.html",
    "discord": "https://docs.astrbot.app/platform/discord.html",
    "slack": "https://docs.astrbot.app/platform/slack.html",
    "kook": "https://docs.astrbot.app/platform/kook.html",
    "vocechat": "https://docs.astrbot.app/platform/vocechat.html",
    "satori": "https://docs.astrbot.app/platform/satori/guide.html",
    "misskey": "https://docs.astrbot.app/platform/misskey.html",
    "line": "https://docs.astrbot.app/platform/line.html",
    "matrix": "https://docs.astrbot.app/platform/matrix.html",
    "mattermost": "https://docs.astrbot.app/platform/mattermost.html",
  }
  return tutorialMap[platformType] || "https://docs.astrbot.app";
}

/**
 * 获取平台描述
 * @param {Object} template - 平台模板
 * @param {string} name - 平台名称
 * @returns {string} 平台描述
 */
export function getPlatformDescription(template, name) {
  // special judge for community platforms
  if (name.includes('vocechat')) {
    return "由 @HikariFroya 提供。";
  } else if (name.includes('kook')) {
    return "由 @wuyan1003 提供。"
  }
  return '';
}

/**
 * 获取平台展示名（用于插件支持平台显示）
 * @param {string} platformId - 平台适配器 ID
 * @returns {string}
 */
export function getPlatformDisplayName(platformId) {
  const displayNameMap = {
    aiocqhttp: 'aiocqhttp (OneBot v11)',
    qq_official: 'qq_official (QQ 官方机器人平台)',
    qq_official_webhook: 'qq_official_webhook (QQ 官方机器人 Webhook)',
    weixin_official_account: 'weixin_official_account (微信公众号)',
    weixin_oc: 'weixin_oc (个人微信)',
    wecom: 'wecom (企业微信应用)',
    wecom_ai_bot: 'wecom_ai_bot (企业微信智能机器人)',
    lark: 'lark (飞书)',
    dingtalk: 'dingtalk (钉钉)',
    telegram: 'telegram (Telegram)',
    discord: 'discord (Discord)',
    misskey: 'misskey (Misskey)',
    mattermost: 'mattermost (Mattermost)',
    slack: 'slack (Slack)',
    kook: 'kook (KOOK)',
    vocechat: 'vocechat (VoceChat)',
    satori: 'satori (Satori)',
    line: 'line (LINE)',
    matrix: 'matrix (Matrix)',
  };
  return displayNameMap[platformId] || platformId;
}
