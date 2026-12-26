# QQ Group Digest — QQ 群聊智能总结助手

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

> **English Overview** | [中文详细文档](#中文文档)
>
> **QQ Group Digest (v2.4.0)** is a local-first, privacy-focused assistant for high-volume QQ group chats — built with **FastAPI**, **SQLite WAL + FTS5**, **APScheduler**, **OneBot v11**, and a **Vue 3 + Vite offline SPA** (zero external CDN, zero Node.js required at daily runtime).
>
> - **Zero-Token Collection**: Silently archives whitelisted group messages into local SQLite (WAL + FTS5 trigram full-text index) with zero LLM consumption during ingestion; supports paginated offline catch-up (up to 5,000 messages), timeline gap backfill, per-group sender whitelists (with on-demand QQ member roster sync), and manual `.txt` imports.
> - **Read-Only Account Safety**: Enforces strict read-only protection by default so no automated messages are ever sent back to QQ groups.
> - **Dual-Model Map-Reduce Summarization**: Pre-cleans noise (stickers, repetitive "+1" floods), segments long chats by silence gaps/length, caches Map outputs to disk (`data/chunk_cache/`), supports separate fast Map models & flagship Reduce models, hardens mid-stream SSE retries, and writes Obsidian-compatible Markdown digests.
> - **Quote-to-Ask, Multi-Turn Q&A & History Library**: Highlight any passage (or click any topic/follow-up question card) in a summary to open a persistent multi-turn SSE Q&A drawer with per-turn model switching; browse, filter, pin, search, and export all past Q&A threads in the dedicated **Q&A History Library**, plus cross-group FTS5 search.
>
> **Quick Start (Windows / Python 3.10+)**: Double-click `start.bat` (auto-creates `.venv` and opens `http://127.0.0.1:8000`; prebuilt `static/dist/` runs offline without Node.js). Run tests with `.\.venv\Scripts\python.exe -m pytest -v`. Licensed under the [MIT License](./LICENSE).

---

<a id="中文文档"></a>

## 中文文档

> **采集阶段 0 Token · 大号安全只读保护 · 双模型 Map-Reduce 分段总结 · 划词引用多轮追问 & 历史提问库 · 跨群 FTS5 检索 · 离线零 CDN**

专为每日上千条消息的高活跃 QQ 群打造的 Windows 本地效率工具。无需云服务器、无需 Docker，在个人电脑上即可全自动静默收集白名单群聊消息；需要回顾时一键调用 **Magpie 代理（如 WorkBuddy DeepSeek / Codex / Claude 等）** 或任意 OpenAI 兼容接口，把水群闲聊一句带过，将高价值知识、工具链接、实操经验详细提炼并**适当引用群友原话**，永久存档为 Obsidian 兼容的 Markdown 日报；还可以直接在日报里**划词引用 / 一键追问**，沉淀为可分类、可检索的个人知识库。

---

## 本地图片文字识别（OCR）

在原消息中点开已收纳的图片，就能手动识别并复制图中文字。识别结果保存在本地，跨群搜索和群友历史都能搜到。比如群里有人只发了一张「项目进度安排」截图，识别后搜索「项目进度」即可定位原消息。

**首次安装**　运行过一次 `start.bat` 后，在项目根目录执行以下命令，然后重启程序。模型随 RapidOCR 安装包提供，识别时使用本机 CPU，不上传图片，不消耗模型 Token。未安装时仍可收纳和查看图片。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-ocr.txt
```

在系统设置中可以分别开启两项功能，默认都关闭。

- **自动识别新收纳的图片**会处理新收纳的群图片，包括补抓时新下载的图片。单张历史图片可在预览中点击「识别文字」→「开始识别」。
- **将已识别文字纳入日报**会把生成日报时已有的识别文字标为图片内容，随对话文本一起交给配置的总结模型，占用文本 Token。每张图片最多引用 600 字，每条消息的图片引文合计最多 1,200 字。只想在本机检索时，保持此项关闭即可。若识别晚于日报生成，可选原日期重新生成日报。

识别结果和消息正文分开保存。原消息沿用 FTS5，图片文字与语音转写使用关联查询。对于长图和小字，重要数字请对照原图核实。

### 批量识别历史图片

1. 在「控制台」点「历史图片识字」，或从单个群卡片、系统设置的 OCR 区域进入。无需连接 QQ，也无需启用自动识别。批量识别只处理已收纳到本机的图片，不会补拉媒体或生成日报。
2. 选择单群或全部启用了采集和图片收纳的群。默认按**原消息时间**筛选近 7 天，也可选近 24 小时、3 天、30 天、全部已保留历史或自定义起止日期。自定义日期按系统设置的时区计算，包含首尾两天。只处理符合群成员筛选规则的消息。
3. 查看预检数量，选择「仅未识别」「仅重试失败」或「未识别 + 失败」，再点「开始识别」。已识别、已确认无文字和已排队的图片会跳过。启动时固定本批清单，处理时检查文件并复用相同图片的识别结果。识别成功即可搜索。
4. 每次运行一个批次，手动识别单图和新图自动识别优先。关闭窗口不影响处理。暂停或取消会等正在识别的图片处理完，已保存的文字保留。若有失败，可修复缺失或损坏的文件后点「同范围重试失败」，核对数量再启动。

本机的 `data/ocr_jobs.sqlite3` 保存单图队列、失败标记和最近一次批量任务的清单与进度。重启后运行中的批次会自动续跑，已暂停的批次保持暂停。已完成的文字保存在原消息库中。若进度文件丢失，可重新预检，已识别的图片会自动跳过。

## v2.4.0 群友画像

打开「群友画像」，在单群列表里预检并生成长期档案。聊天原文到期后，已生成的档案、证据、备注和标签仍会保留。原有「精选群友」个人报告保持独立。

- **跨群总档案**按相同的 5 至 13 位数字 QQ 号匹配，先在至少两个启用的白名单群建档，再勾选来源并用主模型融合。重新融合时保留总档案的手动备注、标签和置顶状态。改变来源群组合后仅根据新选择的来源生成。
- **迷你卡**支持日报引文署名、聊天时间线和搜索结果中的发言人。只有昵称且同群重名时跳过预览。悬停或点击查看无需调用模型。
- **群友对比**可并排查看同群 2 至 4 人的档案和依据。**互动关系图谱**只统计当前保留消息中的直接回复，支持查看双向次数、选取成员加入对比。两者均在本地完成。
- **搜索与问答**可按关键词查找单群画像和总档案。所有来源群都在检索范围内时才会召回总档案。发送问答时，相关画像摘要、置信度、标签及手动备注摘录会作为上下文提供给所选模型，回答下方显示参考份数。
- **自动画像**默认关闭。在「系统与白名单设置」同时打开全局和单群开关并保存。默认每周日 02:30 运行，已建档成员新增至少 15 条有效发言才会更新，按最久未更新优先，每轮最多 10 人。点击「按已保存设置立即执行」可提前运行一轮。单段、分段、合并与格式修复均使用专用模型 workbuddy/deepseek-v4.1-flash，整轮 Token 不限额。模型不可用时不切换到主模型。
- 启动时自动迁移至 SQLite v9。跨群 Markdown 保存在 archives/群友画像/跨群总档案/，普通聊天备份 ZIP 默认排除整个画像目录。使用 app.maintenance 私密快照备份及恢复，恢复后全局和单群自动画像均关闭。

## v2.3.0 模型监控、调用诊断与系统体检

左侧菜单新增 **📈 模型监控与诊断**（控制台 Token 卡片右上角也新增快捷直达入口），并无损升级 SQLite Schema 至 **v7**（为 `token_usage` 补齐 `status / ttft_ms / retries / error_type / error_message / cache_hit` 遥测字段，完整兼容 `app.maintenance` 私密快照与恢复）：

- **离线 SVG 趋势图与多维分布**：支持 7 / 14 / 30 天时间窗口切换，纯离线 SVG 渲染每日 Prompt / Completion 堆叠柱状图与失败标记，支持点击某日直达当日流水；同步展示按业务类型（日报总结 / 知识整合 / 智能问答 / 连通测试）与按群聊的消耗分布占比。
- **模型性能与稳定性榜单**：自动统计各模型的调用次数、成功率、重试率、流式首字延迟（TTFT）等级、平均总耗时与输出吞吐（`tok/s`），支持点击表头自由排序。
- **全链路调用流水与失败排障日志**：支持按状态（成功 / 失败 / 缓存命中）、模型、业务类型、错误分类、指定日期筛选与分页；失败记录自动按 `timeout / connect / rate_limit / server_error / auth_error / bad_request / stream_abort / empty_response` 归类，附带中文排查建议与一键复制诊断摘要。
- **一键系统健康体检 & 分段缓存可视化管理**：一键检查 SQLite 完整性与外键、Markdown 归档一致性（发现漂移可直接一键无损修复）、近 24 小时调用稳定性、可选实时模型网关连通测速、磁盘占用构成；支持可视化查看 `ChunkCache` 分段提炼缓存预览、单条删除、按 3 天过期清理或全量清空。

## v2.2.0 跨日报知识整合与长文并排对照阅读

左侧菜单新增 **🧩 知识整合**（也可在「日报归档阅读」顶部点击 **「🧩 跨日报整合」** 快速进入），并同步升级日报归档、知识整合与历史提问库的长文阅读与对照体验：

- **周期综述 & 专题整合双模式**：
  - **周期综述**：支持按业务时区手动选择本周、上周、近 7 天、近 30 天、本月、上月或自定义时段，跨单群或多群汇总历史日报；同群同日同时存在全天日报与增量日报时，默认优先勾选全天日报防止重复喂料。
  - **专题整合**：按专题名称与关键词在历史日报、知识收藏、历史问答中召回相关素材，跨日跨群串联「专题核心结论 → 观点演化时间线 → 共识与分歧对照 → 关键依据与验证节点 → 延伸关注与待答问题」。
- **0 Token 预览 + 复用双模型管线**：整合前先 0 Token 预览候选素材、总字数和预计分段数，用户确认后再触发后台生成，复用 Map 快模型 + Reduce 主模型、分段缓存与中途安全停止；整合基于已归档产物，原始聊天清理后仍可随时整合，不推进任何群的增量进度。
- **可点击来源追溯与长期归档**：输入素材自动分配确定性编号（`[D#]` 日报、`[F#]` 收藏、`[Q#]` 问答），正文中已登记编号渲染为可点击来源角标，直达原日报/问答或一键在右侧对照栏加载完整原文；整合笔记同步归档为 Obsidian 兼容 Markdown（`archives/知识整合/`），支持划词追问、收藏整篇或片段，并随 SQLite v6 自动纳入 `app.maintenance` 私密快照、检查与恢复。
- **长文阅读与真分屏并排对照（日报归档 / 知识整合 / 历史提问库通用）**：
  - **右侧常驻悬浮大纲**：随滚动高亮当前条目，支持 **一键「📁 全折叠 / 全展开」**（将话题卡收成一屏紧凑标题清单）与双向 **「↩ 上一处 / 上一轮」** 快速来回跳转；
  - **🔍 篇内关键词即时筛选**：0 请求本地筛词（支持空格分隔多词），仅保留命中条目/轮次并高亮关键词；
  - **📌 右侧真分屏并排对照栏**：点击任意话题、章节、问答轮次、整篇日报或引用来源的「📌 对照」，即可钉在右侧独立滚动对照栏，支持同篇条对条、跨日报/跨页对照、宽屏双栏与列表一键收起。

## v2.1.0 原话溯源与知识收藏

### 从日报核对原话

- 日报中的「查看原话」会定位并高亮发言，显示同群前后各最多 5 条消息。默认遵循当前成员筛选，可临时查看全员。点击「引用追问」只打开提问草稿，发送后才调用模型。
- 在单段总结和分段提炼、合并时，助手会要求模型为有依据的关键观点附上逐字引文。程序在本地核对原文，带署名的引文还会核对昵称和业务时区的分钟时间。只有唯一匹配的引文才提供定位入口。转述、重复且无法区分的发言、格式不符的引文不会强行关联。逐字匹配可以核实出处，不代表自动验证了观点是否正确。
- 默认引文格式为 `> 「连续的原话片段」 —— 昵称 (HH:MM)`。未署名的引文仅在有准确入选记录且至少 8 字、唯一匹配时关联。修改过的提示词仍会保留，本版增加了引文格式要求，旧版分段缓存会按新提示词重新计算。
- 新版启动后，数据库结构自动升级至 v5。现有日报会利用本地仍保留的原文尝试匹配。缺少入选明细的旧日报要求引文、姓名、时间全部吻合，入口标为「查看历史匹配」。已经清理且没有记录的原文无法还原。
- 原始消息过期后，日报只保留已引用的摘录、署名和时间，不额外保留周边聊天。重做全天日报会更新引用。要长期保留某条完整发言，可在清理前点击「收藏完整消息」。

### 使用知识收藏

| 来源 | 收藏入口 |
| --- | --- |
| 聊天消息 | 原消息预览、日报聊天原文或跨群搜索结果旁的「收藏」 |
| 日报 | 划词后点「收藏片段」，也可在顶部「收藏整篇」 |
| 引用 | 打开「查看原话」，选择「收藏摘录」或「收藏完整消息」 |
| 多轮问答 | 「收藏提问」保存单个问题，「收藏本轮」保存问题与回答，省略模型思考过程。置顶仍只影响会话排序 |

在左侧「知识收藏」按来源、分类、标签筛选，搜索标题、内容、来源和备注。可编辑标题、分类、标签及备注，回看仍然存在的来源，或基于收藏重新追问。支持单条导出和按当前筛选条件导出所有匹配项为带 YAML 标签的 Markdown。

收藏独立保存。更新或删除原日报、清理聊天、删除会话都不会删除已保存的收藏。重复收藏相同来源的相同内容不会覆盖备注。删除收藏不会删除来源。下方的本地私密快照包含收藏和引用关系，控制台的聊天 ZIP 不包含知识收藏库。

## v2.0.2 数据可靠性更新

- **增量按实际消息计算。** 统计、预检和总结都只选当前成员筛选范围内、已入库且尚未处理的消息。补抓旧消息、同秒到达的消息、模型运行期间新增的消息都会留给下一次增量。全天、自定义等范围总结只标记实际选中的行。放宽成员筛选后，新纳入成员尚未处理的消息也会进入增量。
- **首次增量覆盖本地仍保留的消息，可能跨天。** 定时增量也使用这个规则。手动总结前可在控制台核对待总结数量。删除归档不会重置已处理进度，重做可指定日期范围。清理过期原文会同步清理对应的处理记录与原文关联。
- **升级经过 v4 时会初始化处理进度。** 旧版没有逐条处理记录。迁移时，消息时间不晚于旧游标且入库时间不晚于上次更新游标时间的记录视作已处理。旧版曾跳过的消息或当时被白名单过滤的消息无法全部推断，必要时可按日期重新总结。新归档默认按实际入选的消息回看原文，旧归档保留时间段查询。
- **归档分开保存。** 全天日报优先使用 `YYYY-MM-DD.md`，其他总结使用日期、生成时间、模式及必要的序号。重做日报会保留原记录 ID 和问答关联。旧文件共用、缺失或正文不匹配时，下载会从数据库生成 Markdown。检查和修复工具见下文。
- **成员筛选。** 控制台显示名片或昵称，悬停可核对 QQ 号。选择成员优先保存账号，改名后仍匹配。纯昵称筛选仍按文字匹配。有 QQ 号时，数字昵称不会冒充同号账号。完整名册只在手动同步时获取，缓存随进程退出而清空。未发言成员的选择会保留，重启后没有名片时先显示 QQ 号。

### 归档检查、私密快照和恢复

控制台的 ZIP 用于导出 Markdown 和可选的聊天文本，聊天文本遵循成员筛选。恢复问答和增量进度请使用下面的本地快照。快照包含**所有仍保留的原始消息（含筛选范围外的成员）、总结、问答、群配置、提示词、时区和保留天数**。快照未加密，不复制模型密钥和 OneBot 凭证。恢复时会从数据库重建 Markdown，外部手工编辑的笔记请另外保留原文件。

在项目根目录下使用 PowerShell。快照支持 v2.0.1 的 SQLite v3 数据库，可在升级启动前执行。下面的快照和恢复路径均为示例，每次使用新目录。

```powershell
# 创建项目之外的私密快照，检查 SQLite 完整性并写入 SHA-256 校验值
.\.venv\Scripts\python.exe -m app.maintenance backup "$HOME\qq-private-01"

# 只读检查归档，发现异常时列出记录 ID 并返回退出码 1
.\.venv\Scripts\python.exe -m app.maintenance check

# 仅在需要时执行。先关闭助手，再为异常记录另建文件并更新索引，保留原文件
.\.venv\Scripts\python.exe -m app.maintenance repair

# 验证快照并恢复到不存在的目录，随后检查恢复结果
.\.venv\Scripts\python.exe -m app.maintenance restore "$HOME\qq-private-01" "$HOME\qq-restored-01"
.\.venv\Scripts\python.exe -m app.maintenance --root "$HOME\qq-restored-01" check
```

恢复会创建 `data/` 和 `archives/`，并按目标目录写入完整归档路径。要作为独立实例运行，可把同版本的程序文件复制到这个恢复目录，保留恢复出的数据和归档目录，关闭原实例后双击新目录的 `start.bat`。协议与模型连接使用默认配置，默认只读，定时总结关闭。

## 核心架构与工作流

```text
[官方 Windows QQ（扫码登录，日常照常聊天）]
        │  通过 Lucky Lillia Bot (Native 桥接官方 QQ，不输密码、不顶号)
        ▼  OneBot v11 反向 WebSocket (ws://127.0.0.1:8000/onebot/v11/ws)
[本地 Python 后端 (FastAPI + SQLite WAL/FTS5 + APScheduler + 统一 TaskManager)]
   ├── 白名单静默采集（0 实时 Token，解析引用回复 / 分享卡片链接 / 群文件 / QQ 表情）
   ├── 按群设置成员白名单和黑名单（可按需同步 QQ 群名册）
   ├── 离线分页补抓与断层回补（最高 10000 条，温和节流防风控，自动去重）
   ├── 规则预清洗 + 独立时区自然日/自然周切分（默认 Asia/Shanghai，跨时区出差不乱套）
   ├── 双模型 Map-Reduce 引擎（Map 快模型 + Reduce 旗舰模型 + 磁盘断点缓存 + SSE 断流自动重试）
   ├── 永久 Markdown 归档（archives/<群名>/<YYYY-MM-DD>.md，兼容 Obsidian YAML）
   ├── 多轮流式问答 & 历史提问库（划词引用追问 / 按轮切模型 / 跨群 FTS5 检索 / Markdown 导出）
   └── 离线 Vue 3 + Vite Web 控制台（预编译至 static/dist/，0 外部 CDN，日常运行无需 Node）
```

---

## 核心特性

1. **采集与总结完全解耦（0 实时 Token 消耗）**
   - 白名单群消息静默写入本地 SQLite（WAL 并发模式 + FTS5 trigram 全文索引），不消耗任何 AI 额度；
   - 仅当你主动触发总结、定时总结或发起追问时才调用大模型。
2. **专为「只有大号在群里」设计的双保险防风控**
   - **硬核只读保护（默认开启）**：代码层面永久禁止向任何群发送消息；开启「大号安全只读模式」后同时拦截所有私聊外发，确保 0 自动外发行为。
   - **按群成员白名单 + 完整群名册按需同步**：可只看群内核心大佬发言（自动保留其引用回复的原话上下文）；弹窗支持按需调用 OneBot 只读接口 `get_group_member_list` 同步群成员，也能搜不到时一键直接加入 QQ 号。
   - **零风控手动导入（方案 B）**：不想挂任何协议插件时，可直接上传 QQ 导出的 `.txt` 或粘贴聊天记录，同样享受全套清洗、分段总结和归档。
3. **高质量长对话总结（双模型 Map-Reduce + 断点缓存 + 断流容错）**
   - **成员筛选** 在群卡片点「成员筛选 → 黑名单」，搜索群名片、昵称或 QQ 号，勾选后点「保存并立即生效」。可切换到「白名单」只看部分成员，留空则不限制。两份名单同时保存。优先选 QQ 号，按昵称添加会匹配同名记录。
   - 黑名单只在当前群生效，优先于白名单和精选。原消息、归档原文、发言统计、搜索和新生成的总结或个人报告会过滤这些发言。临时放宽白名单也不会显示黑名单成员的消息。启用黑名单后，只显示能在本地确认来源且未屏蔽的引用摘要。
   - 原消息仍按设置的天数保留。取消勾选并保存后，可重新查看尚未过期的记录。已有日报、个人报告和收藏保持原样。
   - **⭐ 精选群友** 支持每个群选多人。想保留全群讨论时，留空「成员白名单」，在控制台群卡片点「精选群友」并保存。优先选 QQ 号以跟踪改名，缺少 QQ 号的导入记录可按昵称匹配，同名发言会一起显示。
   - 点击群卡片的「精选群友（人数）」，按昵称或 QQ 号搜索并切换成员，点「管理精选」增删成员。历史发言默认最新在下，往上滚动加载更早消息，可切换顺序或回到最新。支持关键词、今天、昨天、近 3 天、近 7 天、本周和自定义日期。日报的「查看本篇发言」默认限定本篇时段，点「全部历史」查看本地保留的全部记录。查询原文不调用模型。
   - 阅读日报时，点击「精选群友 · 观点与预期」「核心干货与深度讨论」标题或下方各话题标题即可折叠和展开。目录跳转会展开对应内容，已有日报无需重新生成。
   - 新生成的日报会在有实质内容时单列「精选群友 · 观点与预期」，整理本人依据、明确的预期和群友的回应与分歧，随 Markdown 一起归档。两份成员名单共同决定总结范围。单独查看精选群友的历史不会修改白名单或增量进度。
   - **个人深度报告** 在群卡片点「精选群友」，选择一人并切到「深度报告」，指定起止日期（按工作时区，包含首尾两天），再点「生成深度报告」。也可以从历史发言切换过去，沿用已选日期。分析使用本地尚存的本人发言，不受历史页的关键词、分页或成员白名单影响。「包含直接回复」只补充所选日期内双方直接引用的消息，其他人仍受成员白名单限制。
   - 生成时调用已配置的模型，可停止或关闭窗口稍后回看。报告单独保存在 `archives/精选群友/`，可在同一成员的「深度报告」中回看和下载。不会推进群聊增量进度或覆盖已有日报。网页 ZIP 备份包含这些 Markdown 文件，只备份 SQLite 则不包含个人报告。
   - 支持 **双模型路由**（Map 分段提炼用快模型省 80%+ 旗舰额度，Reduce 终稿合并用主模型）；支持按群配置风格预设（自动 / 投研财经 / 技术实战 / 大佬语录 / 综合）；
   - 每段提炼结果落盘缓存（`data/chunk_cache/`），支持任务中途安全取消并保留缓存；内置重复总结防呆提醒；
   - 传输层针对 Magpie / WorkBuddy 等上游偶发 `ECONNRESET` 断流进行了 SSE 错误包识别与中途断流自动重试加固。
4. **划词引用追问、多轮问答历史库与跨群检索（v2.0 新增）**
   - **引用即提问**：阅读日报时选中任意片段，或直接点击「❓ 待跟进的好问题」及话题卡片上的 **「💬 追问」**，立刻在右侧抽屉引用上下文并选择模型流式回答（支持深度思考折叠展示与每轮自由切换模型）。
   - **历史提问库（左侧菜单「🗂️ 历史提问库」）**：打开任意日报会自动展示关联过的历史追问；也可在全局历史库中按**分类、标签、来源类型、群聊、模型、置顶**多维筛选、全文搜索、继续多轮追问或一键导出 `.md`。
   - **跨群 FTS5 检索**：支持在单群、多选群或全部群中同时检索聊天记录、历史日报与问答记录。
5. **可选 QQ 私聊指令**（关闭只读模式且配置管理员 QQ 后生效）：支持 `总结 群名 [今天|昨天|近3天|增量]`、`问 群名 问题`、`补抓 群名`、`状态`。

---

## 快速上手

### 1. 安装并启动总结助手
- 需要 Python 3.10+（推荐 3.11~3.13）。
- 双击 **[start.bat](start.bat)**（首次运行自动创建 `.venv` 并安装依赖），浏览器会自动打开 `http://127.0.0.1:8000`。
- 如果已配置好 Lucky Lillia Bot（放在同级目录 `../LuckyLilliaBot`），直接双击 **[start_all.bat](start_all.bat)** 即可一键联动启动后端 + LLBot（自动防重复启动）。

### 2. 对接 Magpie（WorkBuddy DeepSeek 等）
1. 确保本地 **Magpie** 网关正在运行（默认 `http://127.0.0.1:3425/v1`）。
2. 在网页进入 **「⚙️ 系统与白名单设置」** → 点击 **「🔄 拉取模型」** → 点选代理出来的模型（例如 `workbuddy/deepseek-v4.1-flash`）→ 点击 **「⚡ 测试连接」** → 点右上角 **「💾 保存全部设置」**。
3. 回到控制台点击 **「🧪 导入模拟群聊体验」** → **「⚡ 生成总结」**，零成本验证完整效果。

### 3. 对接真实 QQ 群（Lucky Lillia Bot / OneBot v11）
详见手把手接入文档：[NAPCAT_GUIDE.md](NAPCAT_GUIDE.md)。

---

## 实战踩坑与经验复盘（真实走通总结）

以下是本项目从零落地到完整跑通期间亲测总结的一手避坑经验，供同样在 Windows 本地折腾个人 QQ 总结助手的开发者参考：

### 坑 1：NapCatQQ 停更，Windows 协议端如何选型？
- 原 `NapNeko/NapCatQQ` 官方仓库已宣布结束并清空 Releases。
- 实测最顺手的替代方案是原 LLOneBot 升级而来的 **Lucky Lillia Bot（LLBot v9+）**，提供免 Docker 的 Windows Desktop 图形版，内置插件市场一键安装 `OneBot 11`（连带安装 `NTQQ 协议`），完美兼容标准 OneBot v11 协议。

### 坑 2：大号既要挂协议端，又要电脑正常聊 QQ，怎么避免顶号且不输密码？
实测下来，不同协议模式的真实表现差异很大：
- ❌ **`Direct` 纯协议 · Linux / Windows**：会直接把你电脑上正在用的官方 Windows QQ 顶下线（桌面端互斥）。
- ❌ **`Direct` 纯协议 · iPad / HarmonyPad**：虽然不顶电脑 QQ，但腾讯对平板端限制了**不支持二维码扫码登录**，只能输账号密码——对主力大号来说存在不必要的密码输入风险。
- ✅ **最佳实践：`Native`（桥接官方 QQ 模式）**：
  1. 先完全退出本机原有 QQ，再通过 LLBot 的 `Native` 模式直接拉起官方 Windows QQ 客户端；
  2. **100% 在腾讯官方 QQ 窗口里手机扫码登录**（绝不在第三方界面输入密码）；
  3. 你平时就在这个官方 QQ 窗口正常聊天，**完全不顶号**，且底层就是官方客户端，风控风险远低于纯协议模拟。

### 坑 3：LLBot 的 Auth Token 申请与状态排查
- 使用 `NTQQ 协议` 需在 `auth.luckylillia.com` 申请免费 Auth Token（需填写合规的个人使用用途 + 上传你自己机器人的真实界面截图，不要截 LLBot 自身界面）。
- 若点击「补抓」提示 `Direct client not logged in`，说明 OneBot WebSocket 已经连通，只是协议端里的 QQ 尚未登录或改密后凭证失效，切回 LLBot 完成登录即可。

### 坑 4：白名单配置别填错字段
- 反向 WebSocket 地址 `ws://127.0.0.1:8000/onebot/v11/ws` 是填在 **LLBot 的 OneBot 11 插件配置**里的；
- 本程序「白名单群聊」第一格填的是 **纯数字 QQ 群号**（只有识别为纯数字群号才会匹配该群事件并显示「📥 补抓」按钮）。

### 坑 5：Windows 本地代理与 Magpie 避坑
- 很多开发者电脑上开着 Clash/V2Ray 系统代理，直接用默认 `httpx` 请求 `http://127.0.0.1:3425/v1` 容易误走系统代理导致 502/超时。本项目在调用本地 Magpie 时显式设置了 `trust_env=False`，直连回环地址更稳。
- 一键启动脚本同时拉起后端和 LLBot 时，应**先启 FastAPI 监听 8000 端口，再延迟 2 秒拉起 LLBot**，否则反向 WebSocket 会先连一次报 `ECONNREFUSED`。

### 坑 6：安全边界铁律
- 大号使用第三方桥接时，务必做到：**只装官方 `NTQQ 协议` 和 `OneBot 11` 两个插件（不乱装陌生插件）** + **始终开启只读保护（绝不自动发消息）** + **不把 `data/` 和 `archives/` 提交到公开仓库**。

---

## 目录结构

```text
├── app/
│   ├── main.py              # ASGI 启动入口（委托给 factory.create_app）
│   ├── maintenance.py       # 归档检查、无覆盖修复、快照与恢复
│   ├── factory.py           # FastAPI 应用工厂、生命周期与路由注册
│   ├── container.py         # 依赖注入容器（集中装配配置/存储/服务/协议端）
│   ├── paths.py             # 统一运行时路径管理（支持测试全隔离）
│   ├── api/                 # 按业务域拆分的 REST / SSE 路由（dashboard/groups/summaries/archives/syntheses/knowledge/qa/search/monitor/settings/onebot/backup/media/meta/pages）
│   ├── services/            # 领域服务（TaskManager、MonitorService、SynthesisService、KnowledgeService、QaService、SearchService、GroupService、BackupService、AvatarService）
│   ├── storage/             # SQLite WAL 连接池、版本化迁移（v1→v7 + FTS5）与独立 Repository
│   ├── llm/                 # 纯 HTTP/SSE 传输层（TTFT/重试/错误分类遥测）、分段缓存、Map-Reduce 管线与门面客户端
│   ├── onebot/              # OneBot v11 传输与只读护栏、分页补抓引擎、私聊指令路由、完整群成员同步
│   ├── parsers/             # QQ 表情映射、OneBot 消息段解析与导出 TXT 解析
│   ├── prompts/             # 总结风格预设、知识整合与问答系统 Prompt 模板
│   ├── service.py           # 总结编排、重叠预检与手动导入核心服务
│   ├── database.py          # 存储层统一兼容门面
│   ├── archive.py           # Obsidian 兼容 Markdown 永久归档（安全 YAML 转义）
│   ├── cleaner.py           # 预清洗（去表情噪音、折叠复读机）与冷场/字数智能分段
│   ├── scheduler.py         # APScheduler 定时清理与可选定时自动总结
│   ├── config.py            # Pydantic 配置模型与线程安全原子持久化
│   ├── tz.py                # 独立时区工具（默认 Asia/Shanghai）
│   └── sample_data.py       # 内置模拟群聊数据生成器
├── frontend/                # Vue 3 + Vite 离线 SPA 前端源码（开发修改处）
│   ├── src/views/           # 9 大视图（控制台 / 历史归档 / 知识收藏 / 知识整合 / 历史提问库 / 跨群检索与问答 / 导入 / 模型监控与诊断 / 系统设置）
│   ├── src/components/      # 复用组件（CompareDock、ReadingOutline、SynthesisBuilderModal、ChatTimeline、QaThreadPanel、QuoteAskDrawer、MemberPickerModal 等）
│   └── src/core/            # API 封装、状态管理、监控离线 SVG 图表、并排对照/大纲阅读增强、Markdown 渲染与时区工具
├── static/dist/             # Vite 预编译离线静态产物（日常 start.bat 直接托管，无需 Node）
├── tests/                   # 按模块拆分的 pytest 自动化测试套件（100% tmp_path 隔离）
├── start.bat                # 单启总结助手
├── start_all.bat            # 一键联动启动总结助手 + LuckyLilliaBot（防重复启动）
├── NAPCAT_GUIDE.md          # Windows 零基础接入 QQ (Lucky Lillia Bot) 指南
└── requirements.txt         # Python 依赖
```

## 开发与测试

### 运行后端单元测试

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

### 前端开发与重新打包（仅修改 `frontend/` 源码时需要，日常使用无需 Node.js）

```powershell
# 进入前端目录安装依赖（首次）
cd frontend
npm.cmd install

# 本地热更新开发（自动代理 /api 到 127.0.0.1:8000）
npm.cmd run dev

# 用 Node.js 22 串行运行前端组件测试
node --test --test-concurrency=1 tests/*.test.js

# 打包输出到 static/dist/（供 start.bat 离线直接加载）
npm.cmd run build
```

## 隐私与免责声明

- 本工具仅供个人学习笔记整理与本地阅读使用，请勿将群友聊天记录与总结内容公开传播或用于商业/违规用途。
- `data/` 与 `archives/` 已默认加入 `.gitignore`，请勿将其上传至公开代码仓库。

## License

This project is licensed under the [MIT License](./LICENSE).
