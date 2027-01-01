// Preserve shared links to sections that moved off the original event page.
export const movedEventSections = {
  "commands#register": ["commands", "指令"],
  "commands#arguments": ["arguments", "commands-with-arguments", "commands-with-parameters", "带参指令", "带参数的指令"],
  "commands#groups": ["groups", "command-groups", "指令组"],
  "commands#aliases": ["aliases", "command-aliases", "指令别名"],
  "commands#filters": ["admin-commands", "管理员指令"],
  "listeners#messages": ["messages", "listen-for-ordinary-messages", "监听普通消息"],
  "listeners#filters": ["event-type-filtering", "receive-all", "group-chat-and-private-chat", "messaging-platform", "事件类型过滤", "接收所有", "群聊和私聊", "消息平台"],
  "listeners#combine": ["multiple-filters", "多个过滤器"],
  "hooks#hooks": ["hooks", "event-hooks", "事件钩子"],
  "hooks#lifecycle": ["on-bot-initialization-complete", "bot-初始化完成时"],
  "hooks#model": ["on-waiting-for-llm-request", "on-llm-request", "on-llm-stream-chunk", "on-llm-response-complete", "等待-llm-请求时", "llm-请求时", "llm-流式输出时", "llm-请求完成时"],
  "hooks#agent": ["on-agent-begin", "before-llm-tool-call", "after-llm-tool-call", "on-agent-done", "agent-开始运行时", "llm-工具调用前", "llm-工具调用后", "agent-运行完成时"],
  "hooks#delivery": ["before-sending-message", "after-message-sent", "发送消息前", "发送消息后"],
}

export const guideBase = { sdk: '/dev/sdk-star', star: '/dev/star' }

// Match both source paths (zh/dev/...) and public routes (/dev/..., /en/dev/...).
export function guideApi(path) {
  const route = path.replace(/^\/?(?:zh|en)\//, '/')
  return Object.keys(guideBase).find(api =>
    route === guideBase[api] || route.startsWith(guideBase[api] + '/')
  )
}

// The two guide trees share topic slugs. VitePress uses the same sidebar
// for its navigation, active links and previous/next buttons.
export function pluginSidebar(sidebar, mode) {
  if (mode === 'sdk') return sidebar

  return sidebar.map(section => {
    if (!section.base?.endsWith('/dev')) return section
    const items = section.items.flatMap(group => {
      if (!group.base || guideApi(group.base) !== 'sdk') return [group]
      const legacy = { ...group, base: group.base.replace(guideBase.sdk, guideBase.star) }
      if (mode === 'star') return [legacy]
      // Include both link sets in llms.txt, independently of browser preferences.
      return [
        { ...group, text: group.text + ' · SDK' },
        { ...legacy, text: group.text + ' · In-Process' }
      ]
    })
    return { ...section, items }
  })
}
