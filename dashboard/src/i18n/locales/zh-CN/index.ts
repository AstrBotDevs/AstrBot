// Assembled translations for zh-CN (lazy-loaded per locale)
import zhCNCommon from './core/common.json';
import zhCNActions from './core/actions.json';
import zhCNNavigation from './core/navigation.json';
import zhCNHeader from './core/header.json';
import zhCNShared from './core/shared.json';
import zhCNChat from './features/chat.json';
import zhCNExtension from './features/extension.json';
import zhCNConversation from './features/conversation.json';
import zhCNToolUse from './features/tool-use.json';
import zhCNProvider from './features/provider.json';
import zhCNPlatform from './features/platform.json';
import zhCNConfig from './features/config.json';
import zhCNConfigMetadata from './features/config-metadata.json';
import zhCNConsole from './features/console.json';
import zhCNTrace from './features/trace.json';
import zhCNAbout from './features/about.json';
import zhCNSettings from './features/settings.json';
import zhCNAuth from './features/auth.json';
import zhCNCron from './features/cron.json';
import zhCNStats from './features/stats.json';
import zhCNKnowledgeBaseIndex from './features/knowledge-base/index.json';
import zhCNKnowledgeBaseDetail from './features/knowledge-base/detail.json';
import zhCNKnowledgeBaseDocument from './features/knowledge-base/document.json';
import zhCNPersona from './features/persona.json';
import zhCNCommand from './features/command.json';
import zhCNSubagent from './features/subagent.json';
import zhCNWelcome from './features/welcome.json';
import zhCNSuccess from './messages/success.json';
import zhCNValidation from './messages/validation.json';

export default {
    core: {
      common: zhCNCommon,
      actions: zhCNActions,
      navigation: zhCNNavigation,
      header: zhCNHeader,
      shared: zhCNShared
    },
    features: {
      chat: zhCNChat,
      extension: zhCNExtension,
      conversation: zhCNConversation,
      tooluse: zhCNToolUse,
      provider: zhCNProvider,
      platform: zhCNPlatform,
      config: zhCNConfig,
      'config-metadata': zhCNConfigMetadata,
      console: zhCNConsole,
      trace: zhCNTrace,
      about: zhCNAbout,
      settings: zhCNSettings,
      auth: zhCNAuth,
      cron: zhCNCron,
      stats: zhCNStats,
      'knowledge-base': {
        index: zhCNKnowledgeBaseIndex,
        detail: zhCNKnowledgeBaseDetail,
        document: zhCNKnowledgeBaseDocument
      },
      persona: zhCNPersona,
      command: zhCNCommand,
      subagent: zhCNSubagent,
      welcome: zhCNWelcome
    },
    messages: {
      success: zhCNSuccess,
      validation: zhCNValidation
    }
  };
