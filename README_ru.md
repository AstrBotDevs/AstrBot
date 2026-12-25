<p align="center">
  <img src="./docs/public/images/astrbot-banner.webp" alt="AstrBot — компоненты для создания своего ИИ-агента, который работает в любом мессенджере.">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
</p>

<p align="center">
  <a href="#быстрый-старт"><strong>Быстрый старт</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>Документация</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>Каталог&nbsp;плагинов</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>Блог</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="Последняя версия"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Загрузки Docker"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
</p>

---

<p align="center">AstrBot — платформа с открытым исходным кодом для создания и запуска ИИ-агентов в мессенджерах. Подключайте модели ИИ, расширяйте возможности ботов с помощью плагинов и запускайте их в QQ, WeChat, Feishu, Telegram, Discord и других приложениях.</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="./README_zh.md">简体中文</a> ·
  <a href="./README_zh-TW.md">繁體中文</a> ·
  <a href="./README_ja.md">日本語</a> ·
  <a href="./README_fr.md">Français</a> ·
  <a href="./README_es.md">Español</a>
</p>

<p align="center">
  <img src="./docs/public/images/astrbot-dashboard.webp" alt="Панель управления и каталог плагинов AstrBot">
</p>

## Основные возможности

1. 💯 Бесплатно & Открытый исходный код.
2. ✨ Встроенная среда выполнения агентов (Agent Harness).
3. 🧩 [Более 3000 плагинов](https://cloud.astrbot.app/) доступны для установки в один клик.
4. 🌐 Интеграция с QQ, WeChat, Feishu, DingTalk, Telegram, Slack и [другими платформами](#поддерживаемые-платформы-обмена-сообщениями).
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) позволяет безопасно выполнять код и запускать команды оболочки в изолированной среде, а также повторно использовать ресурсы в рамках сеанса.
6. 🌈 Поддержка Web ChatUI.

## Быстрый старт

### Облачное развёртывание в один клик (RainYun)

Пользователям, которые хотят развернуть AstrBot в один клик, обеспечить его круглосуточную работу и не управлять сервером самостоятельно, мы рекомендуем облачный сервис развёртывания в один клик от RainYun ☁️:

[![Deploy on RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### Развёртывание в один клик

macOS / Linux / WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
```

Для последующих обновлений выполните `uv tool upgrade astrbot --python 3.12`.

### Развёртывание Docker

Для тех, кто знаком с контейнерами и ищет более стабильный способ развёртывания в рабочей среде.

См. официальную документацию [Развёртывание AstrBot с Docker](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot).

### Развёртывание десктопного приложения

Для тех, кто хочет использовать AstrBot на компьютере преимущественно через ChatUI.

Перейдите в [AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop), скачайте и установите приложение; этот вариант предназначен для десктопа и не рекомендуется для серверных сценариев.

### Развёртывание через лаунчер

Для тех, кто хочет быстро развернуть AstrBot на компьютере и запускать несколько экземпляров в изолированных окружениях.

Перейдите в [AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher), чтобы скачать и установить.

**Другие способы развёртывания**

Если вам нужна панельная установка или более глубокая кастомизация, смотрите [Развёртывание BT-Panel](https://docs.astrbot.app/deploy/astrbot/btpanel.html) (установка через BT Panel), [Развёртывание 1Panel](https://docs.astrbot.app/deploy/astrbot/1panel.html) (развёртывание через маркетплейс 1Panel), [Развёртывание CasaOS](https://docs.astrbot.app/deploy/astrbot/casaos.html) (визуальный вариант для NAS и домашних серверов) и [Ручное развёртывание](https://docs.astrbot.app/deploy/astrbot/cli.html) (полностью настраиваемая установка из исходников через `uv`).

## ❤️ Спонсоры

Вы можете поддержать нас через [Afdian](https://afdian.com/a/astrbot_team) или [связаться с нами по электронной почте](mailto:community@astrbot.app).

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>

## Поддерживаемые платформы обмена сообщениями

Подключите AstrBot к вашим любимым чат-платформам.

| Платформа | Поддержка |
|---------|---------------|
| QQ | Официальная |
| Реализация протокола OneBot v11 | Официальная |
| Личный WeChat | Официальная |
| Telegram | Официальная |
| Приложение WeChat Work и интеллектуальный бот WeChat Work | Официальная |
| Официальные аккаунты WeChat | Официальная |
| Feishu (Lark) | Официальная |
| DingTalk | Официальная |
| Slack | Официальная |
| Discord | Официальная |
| LINE | Официальная |
| Satori | Официальная |
| KOOK | Официальная |
| Misskey | Официальная |
| Mattermost | Официальная |
| WhatsApp (Скоро) | Официальная |
| [Matrix](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | Сообщество |
| [Rocket.Chat](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | Сообщество |
| [VoceChat](https://github.com/HikariFroya/astrbot_plugin_vocechat) | Сообщество |

## Поддерживаемые сервисы моделей

| Сервис | Тип |
|---------|---------------|
| OpenAI и совместимые сервисы | Сервисы LLM |
| Anthropic | Сервисы LLM |
| Google Gemini | Сервисы LLM |
| Moonshot AI | Сервисы LLM |
| Zhipu AI | Сервисы LLM |
| DeepSeek | Сервисы LLM |
| Ollama (Самостоятельное размещение) | Сервисы LLM |
| LM Studio (Самостоятельное размещение) | Сервисы LLM |
| [MiraRouter](https://mirarouter.com/) | Сервисы LLM (API-шлюз, поддерживает все модели) |
| [ShengSuanYun](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | Сервисы LLM |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | Сервисы LLM (API-шлюз, поддерживает все модели) |
| [CompShare](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | Сервисы LLM |
| [302.AI](https://share.302.ai/rr1M3l) | Сервисы LLM |
| [TokenPony](https://www.tokenpony.cn/3YPyf) | Сервисы LLM |
| [SiliconFlow](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | Сервисы LLM |
| [PPIO Cloud](https://ppio.com/user/register?invited_by=AIOONE) | Сервисы LLM |
| ModelScope | Сервисы LLM |
| OneAPI | Сервисы LLM |
| Dify | Платформы LLMOps |
| Приложения Alibaba Cloud Bailian | Платформы LLMOps |
| Coze | Платформы LLMOps |
| OpenAI Whisper | Сервисы распознавания речи |
| SenseVoice | Сервисы распознавания речи |
| Xiaomi MiMo Omni | Сервисы распознавания речи |
| [DeepSeek STT](https://api-docs.deepseek.com/zh-cn/guides/asr/) | Сервисы распознавания речи |
| OpenAI TTS | Сервисы синтеза речи |
| [DeepSeek TTS](https://api-docs.deepseek.com/zh-cn/guides/tts/) | Сервисы синтеза речи |
| Gemini TTS | Сервисы синтеза речи |
| GPT-Sovits-Inference | Сервисы синтеза речи |
| GPT-Sovits | Сервисы синтеза речи |
| FishAudio | Сервисы синтеза речи |
| Edge TTS | Сервисы синтеза речи |
| Alibaba Cloud Bailian TTS | Сервисы синтеза речи |
| Azure TTS | Сервисы синтеза речи |
| Minimax TTS | Сервисы синтеза речи |
| Xiaomi MiMo TTS | Сервисы синтеза речи |
| Volcano Engine TTS | Сервисы синтеза речи |

## ❤️ Вклад в проект

Issues и Pull Request всегда приветствуются! Не стесняйтесь отправлять свои изменения в этот проект :)

### Как внести вклад

Вы можете внести вклад, просматривая issues или помогая с ревью pull request. Любые issues или PR приветствуются для поощрения участия сообщества. Конечно, это лишь предложения — вы можете вносить вклад любым удобным для вас способом. Для добавления новых функций сначала обсудите это через Issue.

### Среда разработки

AstrBot использует `uv` для управления зависимостями и `ruff` для форматирования и линтинга кода.

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```

## 🌍 Сообщество

### Группы QQ

У нас более 18 групп для общения; подробности см. на странице [Сообщество](https://docs.astrbot.app/community.html).

### Сервер Discord

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Особая благодарность

Особая благодарность всем контрибьюторам и разработчикам плагинов за их вклад в AstrBot ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

Друзья из мира открытого исходного кода ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - Замечательный кошачий фреймворк
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - Мощная «цифровая жизнь» в QQ!

## ⭐ История звёзд

> [!TIP]
> Если этот проект помог вам в жизни или работе, или если вас интересует его будущее развитие, пожалуйста, поставьте проекту звезду. Это движущая сила поддержки этого проекта с открытым исходным кодом <3


<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_Сопровождение и способности никогда не должны быть противоположностями. Мы стремимся создать робота, который сможет как понимать эмоции, оказывать душевную поддержку, так и надёжно выполнять работу._

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

</div>
