# 小克 · Cage 的 Claude Desktop 挂件

小克会出现在 Cage 默认的 Claude Desktop 窗口左下角。单击她，可查看当前账号的五小时及每周剩余额度和重置时间。装上配套的 Claude Code 会话桥，她还能在前台会话回复结束时提醒你，并显示本轮用量。

本项目**使用 GPT-6.2 Astra 制作**。市场首发版本为 **0.1.0**，对应本地版本 **0.6.4** 的功能。插件标识为 `xiaoke-companion`，运行在 Cage 的 Debian 客体内。

## 安装与使用

1. 在 Cage 侧栏打开「插件」，开启插件功能，再到「插件市场」安装并启用「小克桌面挂件」（Xiaoke Desktop Companion）。打开默认的「Claude Desktop」即可看到她。右键隐藏后，可从 Cage 侧栏的挂件设置页重新显示。
2. 只看账号额度，安装市场挂件即可。要启用本地 Code 会话的完成／失败提醒，在 **Cage 客体内的 Claude Code 交互终端**逐条输入下面两条命令。挂件首次启动会把随包的会话桥准备成本地插件源，安装范围由使用者选择。

   ```text
   /plugin marketplace add ~/.local/share/cage-xiaoke/claude-marketplace
   /plugin install cage-xiaoke-bridge@cage-xiaoke-local
   ```

   从市场仓库源码检视或测试时，也可以在 Cage 中打开仓库根目录，把第一条命令的路径换为 `./plugins/xiaoke-companion/claude-marketplace`。

3. 打开一个新的「本电脑」Code 会话。输入框上方出现小克的配对标记后，该前台会话便可触发提醒。输入 `/xiaoke-session` 可检查会话桥是否已加载。普通 Chat 页可显示挂件和账号额度；每轮用量由支持配对的本地 Code 会话提供。

| 操作 | 结果 |
| --- | --- |
| 单击角色 | 按下和松开分别响一声小黄鸭，气泡显示五小时、本周可用的读数及重置时间。再次点击气泡可看一句台词。 |
| 双击角色 | 切换星星眼、害羞或圈圈眼，随机显示一句原创台词。49 句普通台词会避开刚刚出现的一句，另有一条 0.5% 概率的彩蛋。 |
| 拖动或右键 | 移动角色、调整人物与右侧额度环大小、开关音效，或查看「用量记录」。 |
| 本地 Code 回复结束 | 完成与失败分别使用不同表情和合成提示音。气泡显示可核实的额度变化、Token 数和 API 等价金额。 |

## 运行条件与数据口径

- 市场版要求 Cage 0.2.4 或更新版本，已验证的环境是 Cage 0.2.4 默认 Debian X11 桌面，挂件使用 Python Xlib、Pillow 和 PulseAudio。直接在浏览器打开网页预览可体验表情和台词，真实账号读数来自 Cage。[网页预览](view/index.html)
- 账号额度来自 Cage 自带的账号查询工具，按当前默认桌面的登录身份核对。单击先展示有效缓存，再异步刷新。多个会话或设备共享同一账号，回合间的额度差值也会包含它们同期的活动。读数缺失或跨过重置时会标为「未报告」。
- Token 合计包含普通输入、输出、缓存写入和缓存读取。「今日」从 Cage 桌面时区的零点起算，「近 7 天」取过去 168 小时；只汇总本机已记录、保留的最近 2,000 个主回合。金额优先来自会话的 API 等价用量账本，或按可核对的模型单价估算，订阅费用以官方账单为准。
- 清单声明环境内插件 `guest` 及四项权限。`files` 用于读写客体内的额度摘要、回合统计、偏好和会话桥安装源。`commands` 用于启动挂件、播放声音和调用 Cage 账号工具。`screen` 用于在前台 Claude 窗口中识别输入框附近的彩色配对标记，不做文字 OCR，也不保存或导出屏幕图像。`network` 对应 Cage 账号工具刷新当前账号额度的请求。[Cage 插件文档](https://github.com/Lee-xeo/Claude-Cage/blob/15dcec92cd6fbfd3b8135aee50f5f50d648708c2/docs/plugins.md)

## 来源与许可

**原创代码与对白。** 挂件、会话桥的独立实现及本版原创台词采用 MIT 许可，版权声明为 `Copyright (c) 2026 Cage Xiaoke contributors`。部分台词取材于 Claude 社区笑话、Anthropic 的物理实验和小卖部实验，具体出处见随包说明。[MIT 全文](LICENSE) · [来源说明](NOTICE.txt) · [物理实验](https://www.anthropic.com/research/vibe-physics) · [小卖部实验](https://www.anthropic.com/research/project-vend-1)

**交互与统计参考。** liangcka 的 `xiaoke-quota` 提供了点气泡翻页、普通语录防重，以及四项 Token 求和、今日与近七天汇总的设计参考。原版从本地 Claude Code 日志统计，Cage 版从本机已采集的主回合事件汇总。市场首发收录本项目的原创语录。liangcka 的原项目代码使用 PolyForm Noncommercial 1.0.0，原许可和 Required Notice 随包保留。[上游交互](https://github.com/liangcka/xiaoke-quota/blob/f1a82ff5549eadfe7d97ac1d76492178ed70a63c/app/ClaudeNiang.ps1) · [上游统计](https://github.com/liangcka/xiaoke-quota/blob/f1a82ff5549eadfe7d97ac1d76492178ed70a63c/app/Collector.ps1#L55-L87) · [上游许可副本](third-party/xiaoke-quota-LICENSE.txt)

**角色图片和动画。** 形象参考 ApprenTice（ApprenTice-Von）在 `AI-Fanworks` 中的《Claude-Chibi》，其原作参考为 ZipZipPipe 的《大 AI 与小 AI 们》。本项目参照该形象，用 ImageGen 重绘铜橙发肩胸像，制作六张透明表情图及十二帧眼睑图集。派生美术采用 **CC BY-NC-SA 4.0**，仅限非商业使用。分享时须保留署名、来源、许可及改动说明，发布改编图时须使用同一许可。[形象参考](https://github.com/ApprenTice-Von/AI-Fanworks/blob/cc5ace4aea5130d3d3ddcc1ebe087e3c7175aadc/ApprenTice/AI-Girls-and-Chibis/Claude-Chibi.png) · [画师授权](https://github.com/ApprenTice-Von/AI-Fanworks/blob/cc5ace4aea5130d3d3ddcc1ebe087e3c7175aadc/ApprenTice/AI-Girls-and-Chibis/README.md#授权说明) · [原作](https://www.bilibili.com/video/BV1tE9XBbErS/) · [完整署名](view/art/署名.txt) · [许可全文](https://creativecommons.org/licenses/by-nc-sa/4.0/)

**按压与松开音效。** 两段内置 WAV 直接取自 Slothfully_So 在 Freesound 以 **CC0 1.0** 发布的《Rubber Duck》。我们从作者条目的高品质试听中分别截取 0.299–0.537 秒和 0.574–0.682 秒，保留原速与立体声，调整音量并给两端加短淡变。按下、松开各响一声，短按时两声衔接的手感参考了 InhamiRei 的 Codex-DragonGirl。回复完成和失败各用一段独立合成的提示音。[作者与录音](https://freesound.org/people/Slothfully_So/sounds/685067/) · [Freesound 官方试听](https://cdn.freesound.org/previews/685/685067_14917920-hq.mp3) · [CC0 全文](third-party/CC0-1.0.txt) · [DragonGirl 交互参考](https://github.com/InhamiRei/Codex-DragonGirl/blob/4b8ef067ad72720257ea73736754c34df4dec4ad/src/renderer/audio.js#L179-L218)
