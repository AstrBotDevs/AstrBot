<p align="center">
  <img src="./docs/public/images/astrbot-banner.webp" alt="AstrBot – あらゆるチャットアプリで使える、自分だけの AI エージェントを組み立てるためのパーツ。">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
</p>

<p align="center">
  <a href="#クイックスタート"><strong>クイックスタート</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>ドキュメント</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>プラグインマーケット</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>ブログ</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="最新リリース"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Docker のプル数"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
</p>

---

<p align="center">AstrBot は、チャットアプリ向けのボットを作成・運用できるオープンソースの AI エージェントプラットフォームです。AI モデルと連携し、プラグインで機能を拡張したボットを、QQ、WeChat、飛書（Lark）、Telegram、Discord などで利用できます。</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="./README_zh.md">简体中文</a> ·
  <a href="./README_zh-TW.md">繁體中文</a> ·
  <a href="./README_fr.md">Français</a> ·
  <a href="./README_es.md">Español</a> ·
  <a href="./README_ru.md">Русский</a>
</p>

<p align="center">
  <img src="./docs/public/images/astrbot-dashboard.webp" alt="AstrBot のダッシュボードとプラグインマーケット">
</p>

## 主な機能

1. 💯 無料 & オープンソース。
2. ✨ 優れたエージェント実行基盤（Agent Harness）を内蔵。
3. 🧩 [3,000 以上のプラグイン](https://cloud.astrbot.app/)をワンクリックでインストール可能。
4. 🌐 QQ、WeChat、飛書（Lark）、釘釘（DingTalk）、Telegram、Slack、[その他のプラットフォーム](#サポートされているメッセージプラットフォーム)と連携。
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) により、隔離環境での安全なコード実行やシェル呼び出し、セッション内でのリソースの再利用が可能。
6. 🌈 Web ChatUI に対応。

## クイックスタート

### RainYun ワンクリッククラウドデプロイ

AstrBot をワンクリックで 24 時間稼働させたいものの、サーバーを自分で管理したくないユーザーには、RainYun のワンクリッククラウドデプロイサービスをおすすめします ☁️:

[![Deploy on RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### ワンクリックデプロイ

macOS / Linux / WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
```

インストール後の更新には `uv tool upgrade astrbot --python 3.12` を実行してください。

### Docker デプロイ

コンテナ運用に慣れていて、より安定した本番環境向けのデプロイ方法を求めるユーザー向けです。

公式ドキュメント [Docker を使用した AstrBot のデプロイ](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot) をご参照ください。

### デスクトップアプリのデプロイ

デスクトップで AstrBot を使い、主に ChatUI を利用するユーザー向けです。

[AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop) からダウンロードしてインストールしてください。この方式はデスクトップ向けであり、サーバー用途には推奨されません。

### ランチャーのデプロイ

デスクトップで素早くデプロイし、複数のインスタンスを独立した環境で動かしたいユーザー向けです。

[AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher) からダウンロードしてインストールしてください。

**その他のデプロイ方法**

パネル操作での導入やより高度なカスタマイズが必要な場合は、[宝塔パネルデプロイ](https://docs.astrbot.app/deploy/astrbot/btpanel.html)（BT Panel 経由の導入）、[1Panel デプロイ](https://docs.astrbot.app/deploy/astrbot/1panel.html)（1Panel アプリマーケット経由）、[CasaOS デプロイ](https://docs.astrbot.app/deploy/astrbot/casaos.html)（NAS / ホームサーバー向け可視化導入）、[手動デプロイ](https://docs.astrbot.app/deploy/astrbot/cli.html)（`uv` とソースベースのフルカスタム導入）を参照してください。

## ❤️ スポンサー

[Afdian](https://afdian.com/a/astrbot_team) または[メール](mailto:community@astrbot.app)からのご支援を歓迎します。

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>

## サポートされているメッセージプラットフォーム

AstrBot をよく使うチャットプラットフォームに接続できます。

| プラットフォーム | 保守 |
|---------|---------------|
| QQ | 公式 |
| OneBot v11 プロトコル実装 | 公式 |
| 個人 WeChat | 公式 |
| Telegram | 公式 |
| WeChat Work アプリケーション & WeChat Work インテリジェントボット | 公式 |
| WeChat 公式アカウント | 公式 |
| Feishu (Lark) | 公式 |
| DingTalk | 公式 |
| Slack | 公式 |
| Discord | 公式 |
| LINE | 公式 |
| Satori | 公式 |
| KOOK | 公式 |
| Misskey | 公式 |
| Mattermost | 公式 |
| WhatsApp (近日対応予定) | 公式 |
| [Matrix](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | コミュニティ |
| [Rocket.Chat](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | コミュニティ |
| [VoceChat](https://github.com/HikariFroya/astrbot_plugin_vocechat) | コミュニティ |


## サポートされているモデルサービス

| サービス | 種類 |
|---------|---------------|
| OpenAI および互換サービス | 大規模言語モデルサービス |
| Anthropic | 大規模言語モデルサービス |
| Google Gemini | 大規模言語モデルサービス |
| Moonshot AI | 大規模言語モデルサービス |
| 智谱 AI | 大規模言語モデルサービス |
| DeepSeek | 大規模言語モデルサービス |
| Ollama (セルフホスト) | 大規模言語モデルサービス |
| LM Studio (セルフホスト) | 大規模言語モデルサービス |
| [MiraRouter](https://mirarouter.com/) | 大規模言語モデルサービス（APIゲートウェイ、全モデル対応） |
| [勝算雲](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | 大規模言語モデルサービス |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | 大規模言語モデルサービス（APIゲートウェイ、全モデル対応） |
| [優云智算](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | 大規模言語モデルサービス |
| [302.AI](https://share.302.ai/rr1M3l) | 大規模言語モデルサービス |
| [小馬算力](https://www.tokenpony.cn/3YPyf) | 大規模言語モデルサービス |
| [硅基流動](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | 大規模言語モデルサービス |
| [PPIO 派欧云](https://ppio.com/user/register?invited_by=AIOONE) | 大規模言語モデルサービス |
| ModelScope | 大規模言語モデルサービス |
| OneAPI | 大規模言語モデルサービス |
| Dify | LLMOps プラットフォーム |
| Alibaba Cloud 百炼アプリケーション | LLMOps プラットフォーム |
| Coze | LLMOps プラットフォーム |
| OpenAI Whisper | 音声認識サービス |
| SenseVoice | 音声認識サービス |
| Xiaomi MiMo Omni | 音声認識サービス |
| [DeepSeek STT](https://api-docs.deepseek.com/zh-cn/guides/asr/) | 音声認識サービス |
| OpenAI TTS | 音声合成サービス |
| [DeepSeek TTS](https://api-docs.deepseek.com/zh-cn/guides/tts/) | 音声合成サービス |
| Gemini TTS | 音声合成サービス |
| GPT-Sovits-Inference | 音声合成サービス |
| GPT-Sovits | 音声合成サービス |
| FishAudio | 音声合成サービス |
| Edge TTS | 音声合成サービス |
| Alibaba Cloud 百炼 TTS | 音声合成サービス |
| Azure TTS | 音声合成サービス |
| Minimax TTS | 音声合成サービス |
| Xiaomi MiMo TTS | 音声合成サービス |
| Volcano Engine TTS | 音声合成サービス |

## ❤️ コントリビューション

Issue や Pull Request は大歓迎です!このプロジェクトに変更を送信してください :)

### コントリビュート方法

Issue を確認したり、PR(プルリクエスト)のレビューを手伝うことで貢献できます。どんな Issue や PR への参加も歓迎され、コミュニティ貢献を促進します。もちろん、これらは提案に過ぎず、どんな方法でも貢献できます。新機能の追加については、まず Issue で議論してください。

### 開発環境

AstrBot は依存関係の管理に `uv`、コードのフォーマットとチェックに `ruff` を使用しています。

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```

## 🌍 コミュニティ

### QQ グループ

18 以上のチャットグループがあります。詳細は[コミュニティ](https://docs.astrbot.app/community.html)をご覧ください。

### Discord サーバー

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Special Thanks

AstrBot への貢献をしていただいたすべてのコントリビューターとプラグイン開発者に特別な感謝を ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

オープンソースの仲間たち ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - 素晴らしい猫フレームワーク
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - QQ 上の強力な「デジタル生命」！

## ⭐ Star History

> [!TIP]
> このプロジェクトがあなたの生活や仕事に役立ったり、このプロジェクトの今後の発展に関心がある場合は、プロジェクトに Star をください。これがこのオープンソースプロジェクトを維持する原動力です <3

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_共感力と能力は決して対立するものではありません。私たちが目指すのは、感情を理解し、心の支えとなるだけでなく、確実に仕事をこなせるロボットの創造です。_

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

</div>
