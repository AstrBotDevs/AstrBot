// Assembled translations for sv-SE (lazy-loaded per locale)
import svSECommon from './core/common.json';
import svSEActions from './core/actions.json';
import svSEStatus from './core/status.json';
import svSENavigation from './core/navigation.json';
import svSEHeader from './core/header.json';
import svSEShared from './core/shared.json';
import svSEChat from './features/chat.json';
import svSEExtension from './features/extension.json';
import svSEConversation from './features/conversation.json';
import svSEToolUse from './features/tool-use.json';
import svSEProvider from './features/provider.json';
import svSEPlatform from './features/platform.json';
import svSEConfig from './features/config.json';
import svSEConfigMetadata from './features/config-metadata.json';
import svSEConsole from './features/console.json';
import svSETrace from './features/trace.json';
import svSEAbout from './features/about.json';
import svSESettings from './features/settings.json';
import svSEAuth from './features/auth.json';
import svSEChart from './features/chart.json';
import svSEDashboard from './features/dashboard.json';
import svSECron from './features/cron.json';
import svSEStats from './features/stats.json';
import svSEAlkaidIndex from './features/alkaid/index.json';
import svSEAlkaidKnowledgeBase from './features/alkaid/knowledge-base.json';
import svSEAlkaidMemory from './features/alkaid/memory.json';
import svSEKnowledgeBaseIndex from './features/knowledge-base/index.json';
import svSEKnowledgeBaseDetail from './features/knowledge-base/detail.json';
import svSEKnowledgeBaseDocument from './features/knowledge-base/document.json';
import svSEPersona from './features/persona.json';
import svSECommand from './features/command.json';
import svSESubagent from './features/subagent.json';
import svSEWelcome from './features/welcome.json';
import svSEErrors from './messages/errors.json';
import svSESuccess from './messages/success.json';
import svSEValidation from './messages/validation.json';

export default {
    core: {
      common: svSECommon,
      actions: svSEActions,
      status: svSEStatus,
      navigation: svSENavigation,
      header: svSEHeader,
      shared: svSEShared
    },
    features: {
      chat: svSEChat,
      extension: svSEExtension,
      conversation: svSEConversation,
      tooluse: svSEToolUse,
      provider: svSEProvider,
      platform: svSEPlatform,
      config: svSEConfig,
      'config-metadata': svSEConfigMetadata,
      console: svSEConsole,
      trace: svSETrace,
      about: svSEAbout,
      settings: svSESettings,
      auth: svSEAuth,
      chart: svSEChart,
      dashboard: svSEDashboard,
      cron: svSECron,
      stats: svSEStats,
      alkaid: {
        index: svSEAlkaidIndex,
        'knowledge-base': svSEAlkaidKnowledgeBase,
        memory: svSEAlkaidMemory
      },
      'knowledge-base': {
        index: svSEKnowledgeBaseIndex,
        detail: svSEKnowledgeBaseDetail,
        document: svSEKnowledgeBaseDocument
      },
      persona: svSEPersona,
      command: svSECommand,
      subagent: svSESubagent,
      welcome: svSEWelcome
    },
    messages: {
      errors: svSEErrors,
      success: svSESuccess,
      validation: svSEValidation
    }
  };
