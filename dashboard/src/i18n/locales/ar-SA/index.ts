// Assembled translations for ar-SA (lazy-loaded per locale)
import arSACommon from './core/common.json';
import arSAActions from './core/actions.json';
import arSAStatus from './core/status.json';
import arSANavigation from './core/navigation.json';
import arSAHeader from './core/header.json';
import arSAShared from './core/shared.json';
import arSAChat from './features/chat.json';
import arSAExtension from './features/extension.json';
import arSAConversation from './features/conversation.json';
import arSAToolUse from './features/tool-use.json';
import arSAProvider from './features/provider.json';
import arSAPlatform from './features/platform.json';
import arSAConfig from './features/config.json';
import arSAConfigMetadata from './features/config-metadata.json';
import arSAConsole from './features/console.json';
import arSATrace from './features/trace.json';
import arSAAbout from './features/about.json';
import arSASettings from './features/settings.json';
import arSAAuth from './features/auth.json';
import arSAChart from './features/chart.json';
import arSADashboard from './features/dashboard.json';
import arSACron from './features/cron.json';
import arSAStats from './features/stats.json';
import arSAAlkaidIndex from './features/alkaid/index.json';
import arSAAlkaidKnowledgeBase from './features/alkaid/knowledge-base.json';
import arSAAlkaidMemory from './features/alkaid/memory.json';
import arSAKnowledgeBaseIndex from './features/knowledge-base/index.json';
import arSAKnowledgeBaseDetail from './features/knowledge-base/detail.json';
import arSAKnowledgeBaseDocument from './features/knowledge-base/document.json';
import arSAPersona from './features/persona.json';
import arSACommand from './features/command.json';
import arSASubagent from './features/subagent.json';
import arSAWelcome from './features/welcome.json';
import arSAErrors from './messages/errors.json';
import arSASuccess from './messages/success.json';
import arSAValidation from './messages/validation.json';

export default {
    core: {
      common: arSACommon,
      actions: arSAActions,
      status: arSAStatus,
      navigation: arSANavigation,
      header: arSAHeader,
      shared: arSAShared
    },
    features: {
      chat: arSAChat,
      extension: arSAExtension,
      conversation: arSAConversation,
      tooluse: arSAToolUse,
      provider: arSAProvider,
      platform: arSAPlatform,
      config: arSAConfig,
      'config-metadata': arSAConfigMetadata,
      console: arSAConsole,
      trace: arSATrace,
      about: arSAAbout,
      settings: arSASettings,
      auth: arSAAuth,
      chart: arSAChart,
      dashboard: arSADashboard,
      cron: arSACron,
      stats: arSAStats,
      alkaid: {
        index: arSAAlkaidIndex,
        'knowledge-base': arSAAlkaidKnowledgeBase,
        memory: arSAAlkaidMemory
      },
      'knowledge-base': {
        index: arSAKnowledgeBaseIndex,
        detail: arSAKnowledgeBaseDetail,
        document: arSAKnowledgeBaseDocument
      },
      persona: arSAPersona,
      command: arSACommand,
      subagent: arSASubagent,
      welcome: arSAWelcome
    },
    messages: {
      errors: arSAErrors,
      success: arSASuccess,
      validation: arSAValidation
    }
  };
