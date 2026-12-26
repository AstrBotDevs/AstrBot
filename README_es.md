<p align="center">
  <img src="./docs/public/images/astrbot-banner.webp" alt="AstrBot – Bloques para crear tu agente de IA y usarlo en todas tus aplicaciones de mensajería.">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
</p>

<p align="center">
  <a href="#inicio-rápido"><strong>Inicio rápido</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>Documentación</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>Catálogo&nbsp;de&nbsp;plugins</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>Blog</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="Última versión"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Descargas de Docker"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
</p>

---

<p align="center">AstrBot es una plataforma de código abierto para crear y desplegar agentes de IA en tus aplicaciones de mensajería. Conecta tus modelos de IA, amplía las funciones de tus bots con plugins y úsalos en QQ, WeChat, Feishu, Telegram, Discord y otras plataformas.</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="./README_zh.md">简体中文</a> ·
  <a href="./README_zh-TW.md">繁體中文</a> ·
  <a href="./README_ja.md">日本語</a> ·
  <a href="./README_fr.md">Français</a> ·
  <a href="./README_ru.md">Русский</a>
</p>

<p align="center">
  <img src="./docs/public/images/astrbot-dashboard.webp" alt="Panel de control y catálogo de plugins de AstrBot">
</p>

## Características principales

1. 💯 Gratis y de código abierto.
2. ✨ Excelente entorno integrado de ejecución de agentes (Agent Harness).
3. 🧩 [Más de 3000 plugins](https://cloud.astrbot.app/) disponibles para instalar en un clic.
4. 🌐 Integración con QQ, WeChat, Feishu, DingTalk, Telegram, Slack y [más plataformas](#plataformas-de-mensajería-soportadas).
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) para ejecutar código y llamar a la shell de forma segura en un entorno aislado, con reutilización de recursos dentro de la sesión.
6. 🌈 Compatibilidad con Web ChatUI.

## Inicio rápido

### Despliegue en la nube con un clic (RainYun)

Para usuarios que desean desplegar AstrBot con un clic, mantenerlo en línea las 24 horas y no quieren administrar servidores por sí mismos, recomendamos el servicio de despliegue en la nube con un clic de RainYun ☁️:

[![Desplegar en RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### Despliegue en un clic

macOS / Linux / WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
```

Para futuras actualizaciones, ejecuta `uv tool upgrade astrbot --python 3.12`.

### Despliegue con Docker

Para quienes ya trabajan con contenedores y buscan un despliegue más estable y apto para producción.

Consulta la documentación oficial: [Desplegar AstrBot con Docker](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot).

### Despliegue como aplicación de escritorio

Para quienes quieren usar AstrBot en el escritorio principalmente a través de ChatUI.

Visita [AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop) para descargar e instalar; este método está diseñado para uso en escritorio y no se recomienda para escenarios de servidor.

### Despliegue con Launcher

Para quienes quieren un despliegue rápido en el escritorio y ejecutar varias instancias en entornos aislados.

Visita [AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher) para descargar e instalar.

**Más métodos de despliegue**

Si necesitas gestión basada en panel o una personalización más profunda, consulta [Despliegue con BT-Panel](https://docs.astrbot.app/deploy/astrbot/btpanel.html) para la configuración desde la tienda de aplicaciones de BT Panel, [Despliegue con 1Panel](https://docs.astrbot.app/deploy/astrbot/1panel.html) para el despliegue desde el mercado de aplicaciones de 1Panel, [Despliegue con CasaOS](https://docs.astrbot.app/deploy/astrbot/casaos.html) para despliegue visual en NAS/servidor doméstico, y [Despliegue manual](https://docs.astrbot.app/deploy/astrbot/cli.html) para una instalación completamente personalizada desde el código fuente con `uv`.

## ❤️ Patrocinadores

Puedes patrocinarnos a través de [Afdian](https://afdian.com/a/astrbot_team) o [contactarnos por correo](mailto:community@astrbot.app).

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>

## Plataformas de mensajería soportadas

Conecta AstrBot a tu plataforma de chat favorita.

| Plataforma | Mantenedor |
|---------|---------------|
| QQ | Oficial |
| Implementación del protocolo OneBot v11 | Oficial |
| WeChat personal | Oficial |
| Telegram | Oficial |
| Wecom y Wecom AI Bot | Oficial |
| Cuentas oficiales de WeChat | Oficial |
| Feishu (Lark) | Oficial |
| DingTalk | Oficial |
| Slack | Oficial |
| Discord | Oficial |
| LINE | Oficial |
| Satori | Oficial |
| KOOK | Oficial |
| Misskey | Oficial |
| Mattermost | Oficial |
| WhatsApp (Próximamente) | Oficial |
| [Matrix](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | Comunidad |
| [Rocket.Chat](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | Comunidad |
| [VoceChat](https://github.com/HikariFroya/astrbot_plugin_vocechat) | Comunidad |

## Servicios de modelo soportados

| Servicio | Tipo |
|---------|---------------|
| OpenAI y servicios compatibles | Servicios LLM |
| Anthropic | Servicios LLM |
| Google Gemini | Servicios LLM |
| Moonshot AI | Servicios LLM |
| Zhipu AI | Servicios LLM |
| DeepSeek | Servicios LLM |
| Ollama (Autoalojado) | Servicios LLM |
| LM Studio (Autoalojado) | Servicios LLM |
| [MiraRouter](https://mirarouter.com/) | Servicios LLM (API Gateway, soporta todos los modelos) |
| [ShengSuanYun](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | Servicios LLM |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | Servicios LLM (API Gateway, soporta todos los modelos) |
| [CompShare](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | Servicios LLM |
| [302.AI](https://share.302.ai/rr1M3l) | Servicios LLM |
| [TokenPony](https://www.tokenpony.cn/3YPyf) | Servicios LLM |
| [SiliconFlow](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | Servicios LLM |
| [PPIO Cloud](https://ppio.com/user/register?invited_by=AIOONE) | Servicios LLM |
| ModelScope | Servicios LLM |
| OneAPI | Servicios LLM |
| Dify | Plataformas LLMOps |
| Aplicaciones de Alibaba Cloud Bailian | Plataformas LLMOps |
| Coze | Plataformas LLMOps |
| OpenAI Whisper | Servicios de voz a texto |
| SenseVoice | Servicios de voz a texto |
| Xiaomi MiMo Omni | Servicios de voz a texto |
| OpenAI TTS | Servicios de texto a voz |
| Gemini TTS | Servicios de texto a voz |
| GPT-Sovits-Inference | Servicios de texto a voz |
| GPT-Sovits | Servicios de texto a voz |
| FishAudio | Servicios de texto a voz |
| Edge TTS | Servicios de texto a voz |
| Alibaba Cloud Bailian TTS | Servicios de texto a voz |
| Azure TTS | Servicios de texto a voz |
| Minimax TTS | Servicios de texto a voz |
| Xiaomi MiMo TTS | Servicios de texto a voz |
| Volcano Engine TTS | Servicios de texto a voz |

## ❤️ Contribuir

¡Issues y Pull Requests son siempre bienvenidos! No dudes en enviar tus cambios a este proyecto :)

### Cómo contribuir

Puedes contribuir revisando issues o ayudando con la revisión de pull requests. Cualquier issue o PR es bienvenido para fomentar la participación de la comunidad. Por supuesto, estas son solo sugerencias: puedes contribuir de la manera que prefieras. Para agregar nuevas funcionalidades, por favor discútelo primero a través de un Issue.

### Entorno de desarrollo

AstrBot usa `uv` para gestionar dependencias y `ruff` para el formateo y linting de código.

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```


## 🌍 Comunidad

### Grupos de QQ

Tenemos más de 18 grupos de chat; consulta la [comunidad](https://docs.astrbot.app/community.html) para obtener más información.

### Servidor de Discord

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Agradecimientos especiales

Un agradecimiento especial a todos los contribuidores y desarrolladores de plugins por sus contribuciones a AstrBot ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

Amigos del código abierto ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - El increíble framework felino
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - ¡La poderosa «vida digital» en QQ!

## ⭐ Historial de estrellas

> [!TIP]
> Si este proyecto te ha ayudado en tu vida o trabajo, o si estás interesado en su desarrollo futuro, por favor dale una estrella al proyecto. Es la fuerza impulsora detrás del mantenimiento de este proyecto de código abierto <3

<div align="center">

[![Gráfico de historial de estrellas](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_La compañía y la capacidad nunca deberían estar en conflicto. Lo que aspiramos a crear es un robot que pueda entender emociones, proporcionar compañía genuina y realizar tareas de manera confiable._

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>
</div>
