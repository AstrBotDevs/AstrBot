<p align="center">
  <img src="./docs/public/images/astrbot-banner.webp" alt="AstrBot – Les briques pour créer votre agent IA et l’utiliser dans toutes vos applications de messagerie.">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
</p>

<p align="center">
  <a href="#démarrage-rapide"><strong>Démarrage rapide</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>Documentation</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>Catalogue&nbsp;de&nbsp;plugins</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>Blog</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="Dernière version"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Téléchargements Docker"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
</p>

---

<p align="center">AstrBot est une plateforme open source pour créer et déployer des agents IA dans vos applications de messagerie. Connectez vos modèles d’IA, ajoutez des plugins et déployez vos bots sur QQ, WeChat, Feishu, Telegram, Discord et bien d’autres services.</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="./README_zh.md">简体中文</a> ·
  <a href="./README_zh-TW.md">繁體中文</a> ·
  <a href="./README_ja.md">日本語</a> ·
  <a href="./README_es.md">Español</a> ·
  <a href="./README_ru.md">Русский</a>
</p>

<p align="center">
  <img src="./docs/public/images/astrbot-dashboard.webp" alt="Tableau de bord et catalogue de plugins d’AstrBot">
</p>

## Fonctionnalités principales

1. 💯 Gratuit & Open Source.
2. ✨ Excellent environnement d'exécution intégré pour les agents (Agent Harness).
3. 🧩 [Plus de 3 000 plugins](https://cloud.astrbot.app/) disponibles à l'installation en un clic.
4. 🌐 Intégration avec QQ, WeChat, Feishu, DingTalk, Telegram, Slack et [d'autres plateformes](#plateformes-de-messagerie-prises-en-charge).
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) permet d'exécuter du code et de lancer des commandes shell en toute sécurité dans un environnement isolé, avec réutilisation des ressources au sein de la session.
6. 🌈 Prise en charge de Web ChatUI.

## Démarrage rapide

### Déploiement cloud en un clic (RainYun)

Pour les utilisateurs qui souhaitent déployer AstrBot en un clic, le garder en ligne 24 heures sur 24 et ne pas gérer eux-mêmes de serveur, nous recommandons le service de déploiement cloud en un clic de RainYun ☁️ :

[![Deploy on RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### Déploiement en un clic

macOS / Linux / WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
```

Pour les prochaines mises à jour, exécutez `uv tool upgrade astrbot --python 3.12`.

### Déploiement Docker

Pour les personnes qui maîtrisent les conteneurs et recherchent un déploiement plus stable, adapté à la production.

Veuillez consulter la documentation officielle [Déployer AstrBot avec Docker](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot).

### Déploiement de l'application de bureau

Pour les personnes qui souhaitent utiliser AstrBot sur leur ordinateur, principalement via ChatUI.

Accédez à [AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop) pour télécharger et installer l'application ; cette méthode est conçue pour un usage desktop et n'est pas recommandée pour les scénarios serveur.

### Déploiement avec le lanceur

Pour les personnes qui souhaitent déployer rapidement AstrBot sur leur ordinateur et exécuter plusieurs instances dans des environnements isolés.

Accédez à [AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher) pour télécharger et installer.

**Autres méthodes de déploiement**

Si vous avez besoin d'une gestion par panneau ou d'une personnalisation plus poussée, consultez [Déploiement BT-Panel](https://docs.astrbot.app/deploy/astrbot/btpanel.html) pour une installation via BT Panel, [Déploiement 1Panel](https://docs.astrbot.app/deploy/astrbot/1panel.html) pour le marketplace 1Panel, [Déploiement CasaOS](https://docs.astrbot.app/deploy/astrbot/casaos.html) pour un déploiement visuel sur NAS/serveur domestique, et [Déploiement manuel](https://docs.astrbot.app/deploy/astrbot/cli.html) pour une installation complète depuis les sources avec `uv`.

## ❤️ Sponsors

Vous pouvez nous soutenir via [Afdian](https://afdian.com/a/astrbot_team) ou [nous contacter par e-mail](mailto:community@astrbot.app).

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>

## Plateformes de messagerie prises en charge

Connectez AstrBot à vos plateformes de chat préférées.

| Plateforme | Maintenance |
|---------|---------------|
| QQ | Officielle |
| Implémentation du protocole OneBot v11 | Officielle |
| WeChat personnel | Officielle |
| Telegram | Officielle |
| Application WeChat Work & Bot intelligent WeChat Work | Officielle |
| Comptes officiels WeChat | Officielle |
| Feishu (Lark) | Officielle |
| DingTalk | Officielle |
| Slack | Officielle |
| Discord | Officielle |
| LINE | Officielle |
| Satori | Officielle |
| KOOK | Officielle |
| Misskey | Officielle |
| Mattermost | Officielle |
| WhatsApp (Bientôt disponible) | Officielle |
| [Matrix](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | Communauté |
| [Rocket.Chat](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | Communauté |
| [VoceChat](https://github.com/HikariFroya/astrbot_plugin_vocechat) | Communauté |

## Services de modèles pris en charge

| Service | Type |
|---------|---------------|
| OpenAI et services compatibles | Services LLM |
| Anthropic | Services LLM |
| Google Gemini | Services LLM |
| Moonshot AI | Services LLM |
| Zhipu AI | Services LLM |
| DeepSeek | Services LLM |
| Ollama (Auto-hébergé) | Services LLM |
| LM Studio (Auto-hébergé) | Services LLM |
| [MiraRouter](https://mirarouter.com/) | Services LLM (Passerelle API, prend en charge tous les modèles) |
| [ShengSuanYun](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | Services LLM |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | Services LLM (Passerelle API, prend en charge tous les modèles) |
| [CompShare](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | Services LLM |
| [302.AI](https://share.302.ai/rr1M3l) | Services LLM |
| [TokenPony](https://www.tokenpony.cn/3YPyf) | Services LLM |
| [SiliconFlow](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | Services LLM |
| [PPIO Cloud](https://ppio.com/user/register?invited_by=AIOONE) | Services LLM |
| ModelScope | Services LLM |
| OneAPI | Services LLM |
| Dify | Plateformes LLMOps |
| Applications Alibaba Cloud Bailian | Plateformes LLMOps |
| Coze | Plateformes LLMOps |
| OpenAI Whisper | Services de reconnaissance vocale |
| SenseVoice | Services de reconnaissance vocale |
| Xiaomi MiMo Omni | Services de reconnaissance vocale |
| [DeepSeek STT](https://api-docs.deepseek.com/zh-cn/guides/asr/) | Services de reconnaissance vocale |
| OpenAI TTS | Services de synthèse vocale |
| [DeepSeek TTS](https://api-docs.deepseek.com/zh-cn/guides/tts/) | Services de synthèse vocale |
| Gemini TTS | Services de synthèse vocale |
| GPT-Sovits-Inference | Services de synthèse vocale |
| GPT-Sovits | Services de synthèse vocale |
| FishAudio | Services de synthèse vocale |
| Edge TTS | Services de synthèse vocale |
| Alibaba Cloud Bailian TTS | Services de synthèse vocale |
| Azure TTS | Services de synthèse vocale |
| Minimax TTS | Services de synthèse vocale |
| Xiaomi MiMo TTS | Services de synthèse vocale |
| Volcano Engine TTS | Services de synthèse vocale |

## ❤️ Contribuer

Les Issues et Pull Requests sont toujours les bienvenues ! N'hésitez pas à soumettre vos modifications à ce projet :)

### Comment contribuer

Vous pouvez contribuer en examinant les issues ou en aidant à la revue des pull requests. Toutes les issues ou PRs sont les bienvenues pour encourager la participation de la communauté. Bien sûr, ce ne sont que des suggestions - vous pouvez contribuer de la manière que vous souhaitez. Pour l'ajout de nouvelles fonctionnalités, veuillez d'abord en discuter via une Issue.

### Environnement de développement

AstrBot utilise `uv` pour la gestion des dépendances et `ruff` pour le formatage et le linting du code.

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```

## 🌍 Communauté

### Groupes QQ

Nous avons plus de 18 groupes de discussion. Consultez la page [Communauté](https://docs.astrbot.app/community.html) pour plus de détails.

### Serveur Discord

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Remerciements spéciaux

Un grand merci à tous les contributeurs et développeurs de plugins pour leurs contributions à AstrBot ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

Amis de l'open source ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - L'incroyable framework félin
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - La puissante « vie numérique » sur QQ !

## ⭐ Historique des étoiles

> [!TIP]
> Si ce projet vous a aidé dans votre vie ou votre travail, ou si vous êtes intéressé par son développement futur, veuillez donner une étoile au projet. C'est la force motrice derrière la maintenance de ce projet open source <3

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_La compagnie et la capacité ne devraient jamais être des opposés. Nous souhaitons créer un robot capable à la fois de comprendre les émotions, d'offrir de la présence, et d'accomplir des tâches de manière fiable._

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

</div>
