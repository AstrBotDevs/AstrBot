<p align="center">
  <img src="./docs/public/images/astrbot-banner-zh-TW.webp" alt="AstrBot – 在聊天工具中打造你想要的 AI Agent。">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
  <a href="https://hellogithub.com/repository/AstrBotDevs/AstrBot">
    <img src="https://api.hellogithub.com/v1/widgets/recommend.svg?rid=d127d50cd5e54c5382328acc3bb25483&claim_uid=ZO9by7qCXgSd6Lp&t=2" alt="AstrBot | HelloGitHub" width="250">
  </a>
</p>

<p align="center">
  <a href="#快速開始"><strong>快速開始</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>文件</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>外掛市集</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>部落格</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="最新版本"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Docker 下載次數"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
  <a href="https://zread.ai/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-Zread-00b0aa" alt="Ask Zread"></a>
  <a href="https://gitcode.com/AstrBotDevs/AstrBot"><img src="https://gitcode.com/AstrBotDevs/AstrBot/star/badge.svg" alt="G-Star"></a>
</p>

---

<p align="center">AstrBot 是一個用於建立和部署聊天機器人的開源 AI 智慧體平台。你可以串接 AI 模型，透過外掛擴充機器人的功能，讓它在 QQ、微信、飛書、Telegram、Discord 等通訊軟體中運作。</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="./README_zh.md">简体中文</a> ·
  <a href="./README_ja.md">日本語</a> ·
  <a href="./README_fr.md">Français</a> ·
  <a href="./README_es.md">Español</a> ·
  <a href="./README_ru.md">Русский</a>
</p>

<p align="center">
  <img src="./docs/public/images/astrbot-dashboard-zh-TW.webp" alt="AstrBot 控制面板與外掛市集">
</p>

## 主要功能

1. 💯 免費 & 開源。
2. ✨ 內建出色的智慧體執行框架（Agent Harness）。
3. 🧩 [3000+ 個插件](https://cloud.astrbot.app/)可一鍵安裝。
4. 🌐 支援串接 QQ、微信、飛書、釘釘、Telegram、Slack 以及[更多平台](#支援的訊息平台)。
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) 支援在隔離環境中安全地執行程式碼、呼叫 Shell，並在工作階段內重複使用資源。
6. 🌈 支援 Web ChatUI。

## 快速開始

### 雨雲一鍵雲端部署

對於希望一鍵部署並讓 AstrBot 24 小時在線、且不想自行管理伺服器的使用者，我們推薦使用雨雲的一鍵雲端部署服務 ☁️：

[![Deploy on RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### 一鍵部署

macOS / Linux / WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
```

後續升級請執行 `uv tool upgrade astrbot --python 3.12`。

### Docker 部署

適合熟悉容器、需要更穩定的正式環境部署方式的使用者。

請參考官方文件 [使用 Docker 部署 AstrBot](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot)。

### 桌面客戶端部署

適合在桌面端使用 AstrBot、並以 ChatUI 為主要入口的使用者。

前往 [AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop) 下載並安裝；此方式面向桌面使用，不建議伺服器場景。

### 啟動器部署

適合希望快速部署、讓多個執行個體在獨立環境中運作的桌面使用者。

前往 [AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher) 下載並安裝。

**更多部署方式**

若你需要面板化或更高自訂程度的部署，可參考 [寶塔面板](https://docs.astrbot.app/deploy/astrbot/btpanel.html)、[1Panel](https://docs.astrbot.app/deploy/astrbot/1panel.html)、[CasaOS](https://docs.astrbot.app/deploy/astrbot/casaos.html) 或 [原始碼部署](https://docs.astrbot.app/deploy/astrbot/cli.html)。

## ❤️ 贊助商

歡迎透過 [Afdian](https://afdian.com/a/astrbot_team) 或[電子郵件聯絡我們](mailto:community@astrbot.app)贊助。

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>

## 支援的訊息平台

將 AstrBot 連接到你常用的聊天平台。

| 平台 | 維護方 |
|---------|---------------|
| QQ | 官方維護 |
| OneBot v11 協議實作 | 官方維護 |
| 個人微信 | 官方維護 |
| Telegram | 官方維護 |
| 企微應用 & 企微智慧機器人 | 官方維護 |
| 微信公眾號 | 官方維護 |
| 飛書 | 官方維護 |
| 釘釘 | 官方維護 |
| Slack | 官方維護 |
| Discord | 官方維護 |
| LINE | 官方維護 |
| Satori | 官方維護 |
| KOOK | 官方維護 |
| Misskey | 官方維護 |
| Mattermost | 官方維護 |
| WhatsApp（即將支援） | 官方維護 |
| [Matrix](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | 社群維護 |
| [Rocket.Chat](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | 社群維護 |
| [VoceChat](https://github.com/HikariFroya/astrbot_plugin_vocechat) | 社群維護 |

## 支援的模型服務

| 服務 | 類型 |
|---------|---------------|
| OpenAI 及相容服務 | 大型模型服務 |
| Anthropic | 大型模型服務 |
| Google Gemini | 大型模型服務 |
| Moonshot AI | 大型模型服務 |
| 智譜 AI | 大型模型服務 |
| DeepSeek | 大型模型服務 |
| Ollama（本機部署） | 大型模型服務 |
| LM Studio（本機部署） | 大型模型服務 |
| [MiraRouter](https://mirarouter.com/) | 大型模型服務（API 閘道，支援所有模型） |
| [勝算雲](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | 大型模型服務 |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | 大型模型服務（API 閘道，支援所有模型） |
| [優雲智算](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | 大型模型服務 |
| [302.AI](https://share.302.ai/rr1M3l) | 大型模型服務 |
| [小馬算力](https://www.tokenpony.cn/3YPyf) | 大型模型服務 |
| [矽基流動](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | 大型模型服務 |
| [PPIO 派歐雲](https://ppio.com/user/register?invited_by=AIOONE) | 大型模型服務 |
| ModelScope | 大型模型服務 |
| OneAPI | 大型模型服務 |
| Dify | LLMOps 平台 |
| 阿里雲百煉應用 | LLMOps 平台 |
| Coze | LLMOps 平台 |
| OpenAI Whisper | 語音轉文字服務 |
| SenseVoice | 語音轉文字服務 |
| Xiaomi MiMo Omni | 語音轉文字服務 |
| [DeepSeek STT](https://api-docs.deepseek.com/zh-cn/guides/asr/) | 語音轉文字服務 |
| OpenAI TTS | 文字轉語音服務 |
| [DeepSeek TTS](https://api-docs.deepseek.com/zh-cn/guides/tts/) | 文字轉語音服務 |
| Gemini TTS | 文字轉語音服務 |
| GPT-Sovits-Inference | 文字轉語音服務 |
| GPT-Sovits | 文字轉語音服務 |
| FishAudio | 文字轉語音服務 |
| Edge TTS | 文字轉語音服務 |
| 阿里雲百煉 TTS | 文字轉語音服務 |
| Azure TTS | 文字轉語音服務 |
| Minimax TTS | 文字轉語音服務 |
| Xiaomi MiMo TTS | 文字轉語音服務 |
| 火山引擎 TTS | 文字轉語音服務 |

## ❤️ 貢獻

歡迎任何 Issues/Pull Requests！只需要將您的變更提交到此專案 ：)

### 如何貢獻

您可以透過檢視問題或協助審核 PR（拉取請求）來貢獻。任何問題或 PR 都歡迎參與，以促進社群貢獻。當然，這些只是建議，您可以以任何方式進行貢獻。對於新功能的新增，請先透過 Issue 討論。

### 開發環境

AstrBot 使用 `uv` 管理相依套件，並使用 `ruff` 進行程式碼格式化和檢查。

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```

## 🌍 社群

### QQ 群組

我們有 18 個以上的交流群，詳情請參閱[社群](https://docs.astrbot.app/community.html)。

### Discord 群組

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Special Thanks

特別感謝所有 Contributors 和外掛開發者對 AstrBot 的貢獻 ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

開源夥伴 ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - 出色的貓貓框架
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - QQ 中強大的「數位生命」！

## ⭐ Star History

> [!TIP]
> 如果本專案對您的生活 / 工作產生了幫助，或者您關注本專案的未來發展，請給專案 Star，這是我們維護這個開源專案的動力 <3

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_陪伴與能力從來不應該是對立面。我們希望創造的是一個既能理解情緒、給予陪伴，也能可靠完成工作的機器人。_

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

</div>
