import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { renderMermaidSVG } from "beautiful-mermaid";
import { defineConfig } from "vitepress";
import llmstxt from "vitepress-plugin-llms";
import { head } from "./config/head";
import { guideApi, guideBase, pluginSidebar } from "./pluginGuides.mjs";

const docsSrcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function resolveSidebarLink(link, base) {
  if (!link || /^https?:\/\//i.test(link)) return undefined;
  const cleanLink = link.split(/[?#]/)[0];
  if (!base) return cleanLink.startsWith("/") ? cleanLink : `/${cleanLink}`;
  const normBase = base.endsWith("/") ? base.slice(0, -1) : base;
  if (cleanLink === "/") return `${normBase}/`;
  return cleanLink.startsWith("/") ? `${normBase}${cleanLink}` : `${normBase}/${cleanLink}`;
}

function normalizeSidebarForLlms(items, parentBase = "") {
  const result = [];
  for (const item of items ?? []) {
    const currentBase = item.base ?? parentBase;
    const normalized = { text: item.text };
    if (typeof item.link === "string") {
      const resolvedLink = resolveSidebarLink(item.link, currentBase);
      if (resolvedLink) normalized.link = resolvedLink;
    }
    if (Array.isArray(item.items) && item.items.length > 0) {
      normalized.items = normalizeSidebarForLlms(item.items, currentBase);
    }
    if (normalized.link || normalized.items?.length) {
      result.push(normalized);
    }
  }
  return result;
}

function createLlmsPlugins(options) {
  const [tagsPlugin, buildPlugin] = llmstxt(options);
  const originalGenerateBundle = buildPlugin.generateBundle;
  buildPlugin.generateBundle = async function patchedGenerateBundle(outputOptions, bundle) {
    // zh/index.md is in srcExclude so static redirects in public/ stay intact;
    // seed index metadata for vitepress-plugin-llms without emitting index.html or index.md.
    await tagsPlugin.transform("# AstrBot\n", path.resolve(docsSrcDir, "zh/index.md"));
    return originalGenerateBundle.call(this, outputOptions, bundle);
  };
  // In dev, VitePress rewrites `/<path>.md` to `/zh/<path>.md` before vitepress-plugin-llms (enforce: "post") runs;
  // serve generated `.md` files from outDir with UTF-8 charset while leaving Vite module requests (`?...`) untouched.
  tagsPlugin.configureServer = (server) => {
    const outDir = path.resolve(server.config.vitepress?.outDir ?? path.join(docsSrcDir, ".vitepress/dist"));
    server.middlewares.use((req, res, next) => {
      const url = req.url ?? "";
      if ((req.method !== "GET" && req.method !== "HEAD") || url.includes("?") || req.headers["sec-fetch-dest"] === "script") return next();
      const pathname = url.split("#")[0];
      if (!pathname.endsWith(".md")) return next();
      let decoded;
      try { decoded = decodeURIComponent(pathname); } catch { return next(); }
      const rel = path.posix.normalize(decoded).replace(/^\/(?:zh\/)?/, "");
      const candidate = path.resolve(outDir, rel);
      if (!candidate.startsWith(outDir + path.sep) || !fs.existsSync(candidate) || !fs.statSync(candidate).isFile()) return next();
      res.setHeader("Content-Type", "text/markdown; charset=utf-8");
      res.end(req.method === "HEAD" ? undefined : fs.readFileSync(candidate, "utf-8"));
    });
  };
  return [tagsPlugin, buildPlugin];
}

// Redirect entry pages in dev and preview. Production uses the host rules or the static HTML redirects in public/.
const homepageRedirects = {
  "/": "/what-is-astrbot",
  "/index": "/what-is-astrbot",
  "/index.html": "/what-is-astrbot",
  "/en": "/en/what-is-astrbot",
  "/en/": "/en/what-is-astrbot",
  "/en/index": "/en/what-is-astrbot",
  "/en/index.html": "/en/what-is-astrbot",
};

function homepageRedirectPlugin() {
  const middleware = (req, res, next) => {
    const url = req.url ?? "";
    const pathname = url.split(/[?#]/)[0];
    const target = homepageRedirects[pathname];
    if (target) {
      res.statusCode = 308;
      // keep the original query string and hash in the redirect target
      res.setHeader("Location", target + url.slice(pathname.length));
      res.end();
    } else {
      next();
    }
  };
  return {
    name: "homepage-redirect",
    configureServer: (server) => {
      server.middlewares.use(middleware);
    },
    configurePreviewServer: (server) => {
      server.middlewares.use(middleware);
    },
  };
}

// https://vitepress.dev/reference/site-config
const siteConfig = defineConfig({
  title: "AstrBot",
  description: "AstrBot",
  head: head,
  // The entry pages are static redirects. Shared guide fragments have no public route.
  srcExclude: ["zh/index.md", "en/index.md", "**/dev/_shared/**"],
  markdown: {
    // In dev, VitePress caches pages by rewritten path but invalidates includes by source path.
    cache: false,
    lineNumbers: true,
    theme: {
      light: "light-plus",
      dark: "dark-plus",
    },
    config(md) {
      // Keep Mermaid source in the wiki and Markdown exports. Serve static SVG to readers.
      const fence = md.renderer.rules.fence;
      md.renderer.rules.fence = (tokens, index, ...args) => {
        const { info, content } = tokens[index];
        if (info.trim() !== "mermaid") return fence(tokens, index, ...args);
        const description = /^\s*accDescr:\s*(.+)$/m;
        const alt = md.utils.escapeHtml(content.match(description)?.[1] ?? "");
        const svg = renderMermaidSVG(content.replace(description, ""), {
          font: "system-ui",
          transparent: true,
          bg: "light-dark(#fff, #1b1b1f)",
          fg: "light-dark(#1c293b, #e2e8f0)",
          muted: "light-dark(#334155, #cbd5e1)",
          accent: "light-dark(#2563eb, #93c5fd)",
        }).replace(/^\s*@import .+$/gm, "svg { color-scheme: light dark }");
        const src = Buffer.from(svg).toString("base64");
        return `<div class="doc-diagram" tabindex="0"><img src="data:image/svg+xml;base64,${src}" alt="${alt}"></div>\n`;
      };
      md.renderer.rules.table_open = (tokens, index, options, _env, renderer) =>
        '<div class="doc-table" tabindex="0">' + renderer.renderToken(tokens, index, options);
      md.renderer.rules.table_close = (tokens, index, options, _env, renderer) =>
        renderer.renderToken(tokens, index, options) + '</div>\n';
    },
  },
  vite: {
    plugins: [
      homepageRedirectPlugin(),
      ...createLlmsPlugins({
        domain: "https://docs.astrbot.app",
        title: "AstrBot Documentation",
        description:
          "Official bilingual (Chinese & English) documentation for AstrBot. Every page is also available as raw Markdown at the same URL with `.md` instead of `.html`.",
        ignoreFiles: [
          "README.md",
          "scripts/**",
          "**/dev/_shared/**",
          "{zh,en}/dev/plugin.md",
          "{zh,en}/dev/star/guides/chatui-views.md",
          "{zh,en}/dev/star/guides/plugin-pages.md",
          "{zh,en}/providers/coze.md",
          "{zh,en}/providers/dashscope.md",
          "{zh,en}/providers/dify.md",
          "{zh,en}/use/astrbot-sandbox.md",
          "{zh,en}/use/computer.md",
        ],
        sidebar: () => [
          {
            text: "简体中文文档",
            items: normalizeSidebarForLlms(pluginSidebar(siteConfig.locales?.root?.themeConfig?.sidebar, "both")),
          },
          {
            text: "English Documentation",
            items: normalizeSidebarForLlms(pluginSidebar(siteConfig.locales?.en?.themeConfig?.sidebar, "both")),
          },
        ],
      }),
    ],
  },

  // Use a function rewrite so both VitePress and vitepress-plugin-llms preserve directory slashes.
  rewrites: (id) => id.replace(/^zh\//, ""),

  sitemap: {
    hostname: "https://docs.astrbot.app",
  },

  lastUpdated: true,
  ignoreDeadLinks: true,

  locales: {
    root: {
      label: "简体中文",
      lang: "zh-Hans",
      themeConfig: {
        nav: [
          { text: "主页", link: "https://astrbot.app" },
          { text: "博客", link: "https://blog.astrbot.app" },
          { text: "HTTP API", link: "https://docs.astrbot.app/scalar.html" },
        ],
        sidebar: [
          {
            text: "简介",
            items: [
              { text: "关于 AstrBot", link: "/what-is-astrbot" },
              { text: "社区", link: "/community" },
              { text: "常见问题", link: "/faq" },
            ],
          },
          {
            text: "部署",
            base: "/deploy",
            collapsed: false,
            items: [
              { text: "脚本部署", link: "/astrbot/package" },
              { text: "雨云一键云部署", link: "/astrbot/rainyun" },
              { text: "桌面客户端部署", link: "/astrbot/desktop" },
              { text: "启动器一键部署", link: "/astrbot/launcher" },
              { text: "Docker 部署", link: "/astrbot/docker" },
              { text: "Kubernetes 部署", link: "/astrbot/kubernetes" },
              { text: "宝塔面板部署", link: "/astrbot/btpanel" },
              { text: "1Panel 部署", link: "/astrbot/1panel" },
              { text: "源码部署", link: "/astrbot/cli" },
              { text: "更新项目", link: "/update" },
              {
                text: "其他部署方式",
                link: "/astrbot/other-deployments",
                collapsed: true,
                items: [
                  { text: "CasaOS 部署", link: "/astrbot/casaos" },
                  { text: "优云智算 GPU 部署", link: "/astrbot/compshare" },
                  { text: "社区提供的部署方式", link: "/astrbot/community-deployment" },
                ],
              },
              {
                text: "支持我们",
                link: "/when-deployed",
              },
            ],
          },
          {
            text: "接入消息平台",
            base: "/platform",
            items: [
              {
                text: "快速接入指南",
                link: "/start",
              },
              {
                text: "QQ 官方机器人",
                link: "/qqofficial",
                collapsed: true,
                items: [
                  { text: "Websockets 方式(推荐)", link: "/qqofficial/websockets" },
                  { text: "Webhook 方式", link: "/qqofficial/webhook" },
                ],
              },
              {
                text: "OneBot v11",
                link: "/aiocqhttp"
              },
              { text: "企微应用", link: "/wecom" },
              { text: "企微智能机器人", link: "/wecom_ai_bot" },
              { text: "微信公众号", link: "/weixin-official-account" },
              { text: "个人微信", link: "/weixin_oc" },
              { text: "飞书", link: "/lark" },
              { text: "钉钉", link: "/dingtalk" },
              { text: "Telegram", link: "/telegram" },
              { text: "LINE", link: "/line" },
              { text: "Slack", link: "/slack" },
              { text: "Mattermost", link: "/mattermost" },
              { text: "Misskey", link: "/misskey" },
              { text: "Discord", link: "/discord" },
              { text: "KOOK", link: "/kook" },
              {
                text: "Satori",
                base: "/platform/satori",
                collapsed: true,
                items: [
                  { text: "接入 Satori", link: "/guide" },
                  { text: "使用 server-satori", link: "/server-satori" },
                ],
              },
              {
                text: "社区提供",
                collapsed: false,
                items: [
                  { text: "Matrix", link: "/matrix" },
                  { text: "VoceChat", link: "/vocechat" },
                ],
              },
            ],
          },
          {
            text: "接入 AI",
            base: "/providers",
            items: [
              {
                text: "✨ 接入模型服务",
                link: "/start",
                collapsed: true,
                items: [
                  { text: "大语言模型提供商", link: "/llm" },
                  { text: "模型参数配置", base: "/config", link: "/model-config" },
                  { text: "模型输入图片处理", link: "/image-formats" },
                  { text: "MiraRouter", link: "/mirarouter" },
                  { text: "NewAPI", link: "/newapi" },
                  { text: "胜算云", link: "/shengsuanyun" },
                  { text: "AIHubMix", link: "/aihubmix" },
                  { text: "PPIO 派欧云", link: "/ppio" },
                  { text: "硅基流动", link: "/siliconflow" },
                  { text: "小马算力", link: "/tokenpony" },
                  { text: "302.AI", link: "/302ai" },
                  { text: "DeepSeek TTS", link: "/deepseek-tts" },
                  { text: "DeepSeek STT", link: "/deepseek-stt" },
                  { text: "OpenAI Realtime TTS", link: "/openai-realtime-tts" },
                  { text: "OpenRouter", link: "/openrouter" },
                  { text: "Ollama", link: "/provider-ollama" },
                  { text: "LMStudio", link: "/provider-lmstudio" },
                ]
              },
              {
                text: "⚙️ Agent 执行器",
                link: "/agent-runners",
                collapsed: false,
                items: [
                  { text: "内置 Agent 执行器", link: "/agent-runners/astrbot-agent-runner" },
                  { text: "Dify", link: "/agent-runners/dify" },
                  { text: "扣子 Coze", link: "/agent-runners/coze" },
                  { text: "阿里云百炼应用", link: "/agent-runners/dashscope" },
                  { text: "DeerFlow", link: "/agent-runners/deerflow" },
                ]
              },
            ],
          },
          {
            text: "使用",
            base: "/use",
            items: [
              { text: "WebUI", link: "/webui" },
              { text: "AstrBot CLI", link: "/cli" },
              { text: "人格设定", link: "/persona" },
              { text: "内置指令", link: "/command" },
              {
                text: "插件",
                collapsed: false,
                items: [
                  { text: "插件", link: "/plugin" },
                  { text: "MCP", link: "/mcp" },
                  { text: "技能 Skills", link: "/skills" },
                ],
              },
              {
                text: "AstrBot 内置 AI",
                collapsed: false,
                items: [
                  { text: "Agent 沙盒环境", link: "/astrbot-agent-sandbox" },
                  { text: "子代理", link: "/subagent" },
                  { text: "主动型能力", link: "/proactive-agent" },
                  {
                    text: "网页搜索",
                    link: "/websearch",
                    collapsed: true,
                    items: [
                      { text: "SerpApi", link: "/websearch/serpapi" },
                      { text: "DeepSeek Search API", link: "/websearch/deepseek" },
                    ],
                  },
                  { text: "知识库", link: "/knowledge-base" },
                  { text: "上下文压缩", link: "/context-compress" },
                ],
              },
              { text: "会话配置映射", link: "/custom-rules" },
              { text: "Agent 执行方式", link: "/agent-runner" },
              { text: "统一 Webhook 模式", link: "/unified-webhook" },
            ],
          },
          {
            text: "开发",
            base: "/dev",
            collapsed: true,
            items: [
              {
                text: "插件开发",
                base: guideBase.sdk,
                collapsed: true,
                items: [
                  { text: "简介", link: "/introduction" },
                  { text: "开始", link: "/plugin-new" },
                  { text: "最小实例", link: "/guides/simple" },
                  { text: "插件元数据", link: "/guides/plugin-metadata" },
                  {
                    text: "事件处理",
                    link: "/guides/listen-message-event",
                    collapsed: false,
                    items: [
                      { text: "指令", link: "/guides/commands" },
                      { text: "监听器", link: "/guides/listeners" },
                      { text: "事件钩子", link: "/guides/hooks" },
                    ],
                  },
                  { text: "发送消息", link: "/guides/send-message" },
                  { text: "插件配置", link: "/guides/plugin-config" },
                  { text: "插件间服务调用", link: "/guides/plugin-services" },
                  {
                    text: "插件可视化视图",
                    collapsed: true,
                    items: [
                      { text: "概览", link: "/guides/plugin-views/" },
                      { text: "独立插件页面", link: "/guides/plugin-views/plugin-page" },
                      { text: "消息交互组件", link: "/guides/plugin-views/chat-message" },
                      { text: "工作台页面", link: "/guides/plugin-views/workbench" },
                      { text: "共享 Bridge API", link: "/guides/plugin-views/bridge" },
                      { text: "后端 Web API", link: "/guides/plugin-views/web-api" },
                    ],
                  },
                  { text: "插件国际化", link: "/guides/plugin-i18n" },
                  {
                    text: "AI",
                    link: "/guides/ai",
                    collapsed: true,
                    items: [
                      { text: "模型", link: "/guides/ai/models" },
                      { text: "Agent", link: "/guides/ai/agent" },
                      { text: "工具", link: "/guides/ai/tools" },
                      { text: "Skill", link: "/guides/ai/skill" },
                      { text: "会话与对话", link: "/guides/ai/conversations" },
                      { text: "其他", link: "/guides/ai/other" },
                    ],
                  },
                  { text: "存储", link: "/guides/storage" },
                  { text: "文转图", link: "/guides/html-to-pic" },
                  { text: "会话控制器", link: "/guides/session-control" },
                  { text: "平台和插件信息", link: "/guides/other" },
                  { text: "发布插件", link: "/plugin-publish" },
                ],
              },
              {
                text: "插件市场规范",
                base: "/dev/plugin-market",
                collapsed: true,
                items: [
                  { text: "版本列表", link: "/" },
                  { text: "2026-11-25", link: "/2026-11-25" },
                  { text: "2026-06-27", link: "/2026-06-27" },
                ],
              },
              {
                text: "AstrBot HTTP API",
                link: "/openapi",
              },
              {
                text: "API Scope 与接口对照",
                link: "/openapi-scopes",
              },
              {
                text: "AstrBot 配置文件",
                link: "/astrbot-config",
              },
            ],
          },
          {
            text: "其他",
            base: "/others",
            collapsed: true,
            items: [
              { text: "异常诊断", link: "/diagnostics" },
              { text: "自部署文转图", link: "/self-host-t2i" },
              { text: "插件下载不了?试试自建 GitHub 加速服务", link: "/github-proxy" },
            ],
          },
          {
            text: "社区活动",
            base: "/community-events",
            collapsed: false,
            items: [
              { text: "开源之夏 2025", link: "/ospp-2025" },
            ],
          },
        ],
        outline: {
          level: 'deep',
          label: '目录',
        },
        darkModeSwitchLabel: '切换日光/暗黑模式',
        sidebarMenuLabel: '文章',
        returnToTopLabel: '返回顶部',
        docFooter: {
          prev: '上一篇',
          next: '下一篇'
        },
        editLink: {
          pattern: 'https://github.com/AstrBotdevs/AstrBot/edit/master/docs/:path',
          text: '发现文档有问题？在 GitHub 上编辑此页',
        },
        logo: '/favicon.svg',
        logoLink: '/what-is-astrbot',
        socialLinks: [
          { icon: "github", link: "https://github.com/AstrBotDevs/AstrBot" },
        ],
        footer: {
          message: 'Deployed on&nbsp' +
            '<a href="https://www.rainyun.com/NjY3OTQ5_" class="deployment-link" style="display: inline-flex; align-items: center;">' +
            '<img src="https://www.rainyun.com/img/logo.d193755d.png" width="50" alt="Rainyun Logo">' +
            '</a>',
        }
      }
    },
    en: {
      label: "English",
      lang: "en-US",
      themeConfig: {
        nav: [
          { text: "Home", link: "https://astrbot.app" },
          { text: "Blog", link: "https://blog.astrbot.app" },
          { text: "HTTP API", link: "https://docs.astrbot.app/scalar.html" },
        ],
        sidebar: [
          {
            text: "Introduction",
            items: [
              { text: "What is AstrBot", link: "/en/what-is-astrbot" },
              { text: "Community", link: "/en/community" },
              { text: "FAQ", link: "/en/faq" },
            ],
          },
          {
            text: "Deployment",
            base: "/en/deploy",
            collapsed: false,
            items: [
              { text: "Script Deployment", link: "/astrbot/package" },
              { text: "Desktop Client", link: "/astrbot/desktop" },
              { text: "One-click Launcher", link: "/astrbot/launcher" },
              { text: "Docker", link: "/astrbot/docker" },
              { text: "Kubernetes", link: "/astrbot/kubernetes" },
              { text: "BT Panel", link: "/astrbot/btpanel" },
              { text: "1Panel", link: "/astrbot/1panel" },
              { text: "Source Deployment", link: "/astrbot/cli" },
              { text: "Update AstrBot", link: "/update" },
              {
                text: "Other Deployments",
                link: "/astrbot/other-deployments",
                collapsed: true,
                items: [
                  { text: "CasaOS", link: "/astrbot/casaos" },
                  { text: "Compshare GPU", link: "/astrbot/compshare" },
                  { text: "Community-provided Deployment", link: "/astrbot/community-deployment" },
                ],
              },
              {
                text: "Support Us",
                link: "/when-deployed",
              },
            ],
          },
          {
            text: "Messaging Platforms",
            base: "/en/platform",
            collapsed: false,
            items: [
              {
                text: "Quick Start",
                link: "/start",
              },
              {
                text: "QQ Official Bot",
                link: "/qqofficial",
                collapsed: true,
                items: [
                  { text: "Websockets", link: "/qqofficial/websockets" },
                  { text: "Webhook", link: "/qqofficial/webhook" },
                ],
              },
              {
                text: "OneBot v11",
                link: "/aiocqhttp",
              },
              { text: "WeCom Application", link: "/wecom" },
              { text: "WeCom AI Bot", link: "/wecom_ai_bot" },
              { text: "WeChat Official Account", link: "/weixin-official-account" },
              { text: "Personal WeChat", link: "/weixin_oc" },
              { text: "Lark", link: "/lark" },
              { text: "DingTalk", link: "/dingtalk" },
              { text: "Telegram", link: "/telegram" },
              { text: "LINE", link: "/line" },
              { text: "Slack", link: "/slack" },
              { text: "Mattermost", link: "/mattermost" },
              { text: "Misskey", link: "/misskey" },
              { text: "Discord", link: "/discord" },
              { text: "KOOK", link: "/kook" },
              {
                text: "Satori",
                base: "/en/platform/satori",
                collapsed: true,
                items: [
                  { text: "Connect Satori", link: "/guide" },
                  { text: "Using server-satori", link: "/server-satori" },
                ],
              },
              {
                text: "Community-provided",
                collapsed: false,
                items: [
                  { text: "Matrix", link: "/matrix" },
                  { text: "VoceChat", link: "/vocechat" },
                ],
              },
            ],
          },
          {
            text: "AI Integration",
            base: "/en/providers",
            collapsed: false,
            items: [
              {
                text: "✨ Model Providers",
                link: "/start",
                collapsed: true,
                items: [
                  { text: "Large Language Model Providers", link: "/llm" },
                  { text: "Model Parameters", base: "/en/config", link: "/model-config" },
                  { text: "Model Input Images", link: "/image-formats" },
                  { text: "MiraRouter", link: "/mirarouter" },
                  { text: "NewAPI", link: "/newapi" },
                  { text: "ShengSuanYun", link: "/shengsuanyun" },
                  { text: "AIHubMix", link: "/aihubmix" },
                  { text: "PPIO Cloud", link: "/ppio" },
                  { text: "SiliconFlow", link: "/siliconflow" },
                  { text: "TokenPony", link: "/tokenpony" },
                  { text: "302.AI", link: "/302ai" },
                  { text: "DeepSeek TTS", link: "/deepseek-tts" },
                  { text: "DeepSeek STT", link: "/deepseek-stt" },
                  { text: "OpenAI Realtime TTS", link: "/openai-realtime-tts" },
                  { text: "OpenRouter", link: "/openrouter" },
                  { text: "Ollama", link: "/provider-ollama" },
                  { text: "LMStudio", link: "/provider-lmstudio" },
                ],
              },
              {
                text: "⚙️ Agent Runners",
                link: "/agent-runners",
                collapsed: false,
                items: [
                  { text: "Built-in Agent Runner", link: "/agent-runners/astrbot-agent-runner" },
                  { text: "Dify", link: "/agent-runners/dify" },
                  { text: "Coze", link: "/agent-runners/coze" },
                  { text: "Alibaba Bailian", link: "/agent-runners/dashscope" },
                  { text: "DeerFlow", link: "/agent-runners/deerflow" },
                ],
              },
            ],
          },
          {
            text: "Usage",
            base: "/en/use",
            collapsed: true,
            items: [
              { text: "WebUI", link: "/webui" },
              { text: "AstrBot CLI", link: "/cli" },
              { text: "Persona Management", link: "/persona" },
              { text: "Built-in Commands", link: "/command" },
              {
                text: "Plugins",
                collapsed: false,
                items: [
                  { text: "Plugins", link: "/plugin" },
                  { text: "MCP", link: "/mcp" },
                  { text: "Skills", link: "/skills" },
                ],
              },
              {
                text: "AstrBot Built-in AI",
                collapsed: false,
                items: [
                  { text: "Agent Sandbox", link: "/astrbot-agent-sandbox" },
                  { text: "Subagents", link: "/subagent" },
                  { text: "Proactive Capabilities", link: "/proactive-agent" },
                  {
                    text: "Web Search",
                    link: "/websearch",
                    collapsed: true,
                    items: [
                      { text: "SerpApi", link: "/websearch/serpapi" },
                      { text: "DeepSeek Search API", link: "/websearch/deepseek" },
                    ],
                  },
                  { text: "Knowledge Base", link: "/knowledge-base" },
                  { text: "Context Compression", link: "/context-compress" },
                ],
              },
              { text: "Session Configuration Mappings", link: "/custom-rules" },
              { text: "Agent Execution Mode", link: "/agent-runner" },
              { text: "Unified Webhook Mode", link: "/unified-webhook" },
            ],
          },
          {
            text: "Development",
            base: "/en/dev",
            collapsed: true,
            items: [
              {
                text: "Plugin Development",
                base: `/en${guideBase.sdk}`,
                collapsed: true,
                items: [
                  { text: "Introduction", link: "/introduction" },
                  { text: "Getting Started", link: "/plugin-new" },
                  { text: "Minimal Example", link: "/guides/simple" },
                  { text: "Plugin Metadata", link: "/guides/plugin-metadata" },
                  {
                    text: "Handling Events",
                    link: "/guides/listen-message-event",
                    collapsed: false,
                    items: [
                      { text: "Commands", link: "/guides/commands" },
                      { text: "Listeners", link: "/guides/listeners" },
                      { text: "Event Hooks", link: "/guides/hooks" },
                    ],
                  },
                  { text: "Send Messages", link: "/guides/send-message" },
                  { text: "Plugin Configuration", link: "/guides/plugin-config" },
                  { text: "Inter-plugin Service Calls", link: "/guides/plugin-services" },
                  {
                    text: "Plugin Views",
                    collapsed: true,
                    items: [
                      { text: "Overview", link: "/guides/plugin-views/" },
                      { text: "Standalone plugin page", link: "/guides/plugin-views/plugin-page" },
                      { text: "Interactive message component", link: "/guides/plugin-views/chat-message" },
                      { text: "Workbench page", link: "/guides/plugin-views/workbench" },
                      { text: "Shared Bridge API", link: "/guides/plugin-views/bridge" },
                      { text: "Backend Web APIs", link: "/guides/plugin-views/web-api" },
                    ],
                  },
                  { text: "Plugin Internationalization", link: "/guides/plugin-i18n" },
                  {
                    text: "AI",
                    link: "/guides/ai",
                    collapsed: true,
                    items: [
                      { text: "Models", link: "/guides/ai/models" },
                      { text: "Agents", link: "/guides/ai/agent" },
                      { text: "Tools", link: "/guides/ai/tools" },
                      { text: "Skill", link: "/guides/ai/skill" },
                      { text: "Sessions and Conversations", link: "/guides/ai/conversations" },
                      { text: "Other APIs", link: "/guides/ai/other" },
                    ],
                  },
                  { text: "Storage", link: "/guides/storage" },
                  { text: "HTML to Image", link: "/guides/html-to-pic" },
                  { text: "Session Control", link: "/guides/session-control" },
                  { text: "Platform and Plugin Information", link: "/guides/other" },
                  { text: "Publish Plugin", link: "/plugin-publish" },
                ],
              },
              {
                text: "Plugin Market Specification",
                base: "/en/dev/plugin-market",
                collapsed: true,
                items: [
                  { text: "Versions", link: "/" },
                  { text: "2026-11-25", link: "/2026-11-25" },
                  { text: "2026-06-27", link: "/2026-06-27" },
                ],
              },
              {
                text: "AstrBot HTTP API",
                link: "/openapi",
              },
              {
                text: "API Scope–Endpoint Reference",
                link: "/openapi-scopes",
              },
              {
                text: "AstrBot Configuration File",
                link: "/astrbot-config",
              },
            ],
          },
          {
            text: "Others",
            base: "/en/others",
            collapsed: true,
            items: [
              { text: "Diagnostics", link: "/diagnostics" },
              { text: "Self-hosted HTML to Image", link: "/self-host-t2i" },
            ],
          },
          {
            text: "Open Source Summer",
            base: "/en/ospp",
            collapsed: true,
            items: [{ text: "OSPP 2025", link: "/2025" }],
          },
        ],
        outline: {
          level: 'deep',
          label: 'On this page',
        },
        darkModeSwitchLabel: 'Toggle dark mode',
        sidebarMenuLabel: 'Menu',
        returnToTopLabel: 'Return to top',
        docFooter: {
          prev: 'Previous',
          next: 'Next'
        },
        editLink: {
          pattern: 'https://github.com/AstrBotdevs/AstrBot/edit/master/docs/:path',
          text: 'Edit this page on GitHub',
        },
        logo: '/favicon.svg',
        logoLink: '/en/what-is-astrbot',
        socialLinks: [
          { icon: "github", link: "https://github.com/AstrBotDevs/AstrBot" },
        ],
        footer: {
          message: 'Deployed on&nbsp' +
            '<a href="https://www.rainyun.com/NjY3OTQ5_" class="deployment-link" style="display: inline-flex; align-items: center;">' +
            '<img src="https://www.rainyun.com/img/logo.d193755d.png" width="50" alt="Rainyun Logo">' +
            '</a>',
        }
      }
    },
  },

  themeConfig: {
    search: {
      provider: "local",
      options: {
        // Disambiguate matching topics without changing the original heading IDs.
        _render(src, env, md) {
          const html = md.render(src, env);
          if (env.frontmatter?.search === false) return "";
          const mode = guideApi(env.relativePath);
          if (!mode) return html;
          const label = mode === "sdk" ? "SDK" : "In-Process";
          return html.replace(/(<h1\b[^>]*>)/, `$1${label} · `);
        },
        locales: {
          root: {
            translations: {
              button: {
                buttonText: "搜索文档",
                buttonAriaLabel: "搜索文档",
              },
              modal: {
                noResultsText: "无法找到相关结果",
                resetButtonTitle: "清除查询条件",
                footer: {
                  selectText: "选择",
                  navigateText: "切换",
                  closeText: "关闭",
                },
              },
            },
          },
        },
      },
    },
  }
});

export default siteConfig;
