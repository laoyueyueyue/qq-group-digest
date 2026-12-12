# QQ Group Digest — QQ 群聊智能总结助手

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

> **English Overview** | [中文详细文档](#中文文档)
>
> **QQ Group Digest (v2.0)** is a local-first, privacy-focused assistant for high-volume QQ group chats — built with **FastAPI**, **SQLite WAL + FTS5**, **APScheduler**, **OneBot v11**, and a **Vue 3 + Vite offline SPA** (zero external CDN, zero Node.js required at daily runtime).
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

## 核心架构与工作流

```text
[官方 Windows QQ（扫码登录，日常照常聊天）]
        │  通过 Lucky Lillia Bot (Native 桥接官方 QQ，不输密码、不顶号)
        ▼  OneBot v11 反向 WebSocket (ws://127.0.0.1:8000/onebot/v11/ws)
[本地 Python 后端 (FastAPI + SQLite WAL/FTS5 + APScheduler + 统一 TaskManager)]
   ├── 白名单静默采集（0 实时 Token，解析引用回复 / 分享卡片链接 / 群文件 / QQ 表情）
   ├── 成员白名单过滤（支持按需只读同步 QQ 完整群名册，自动保留被引用原话摘要）
   ├── 离线分页补抓与断层回补（最高 5000 条，温和节流防风控，自动去重）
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
│   ├── factory.py           # FastAPI 应用工厂、生命周期与路由注册
│   ├── container.py         # 依赖注入容器（集中装配配置/存储/服务/协议端）
│   ├── paths.py             # 统一运行时路径管理（支持测试全隔离）
│   ├── api/                 # 按业务域拆分的 REST / SSE 路由（dashboard/groups/summaries/archives/qa/search/settings/onebot/backup/media/meta/pages）
│   ├── services/            # 领域服务（TaskManager、QaService、SearchService、GroupService、BackupService、AvatarService）
│   ├── storage/             # SQLite WAL 连接池、版本化迁移（v1→v3 + FTS5）与 5 个独立 Repository
│   ├── llm/                 # 纯 HTTP/SSE 传输层（断流自动重试）、分段缓存、Map-Reduce 管线与门面客户端
│   ├── onebot/              # OneBot v11 传输与只读护栏、分页补抓引擎、私聊指令路由、完整群成员同步
│   ├── parsers/             # QQ 表情映射、OneBot 消息段解析与导出 TXT 解析
│   ├── prompts/             # 总结风格预设与问答系统 Prompt 模板
│   ├── service.py           # 总结编排、重叠预检与手动导入核心服务
│   ├── database.py          # 存储层统一兼容门面
│   ├── archive.py           # Obsidian 兼容 Markdown 永久归档（安全 YAML 转义）
│   ├── cleaner.py           # 预清洗（去表情噪音、折叠复读机）与冷场/字数智能分段
│   ├── scheduler.py         # APScheduler 定时清理与可选定时自动总结
│   ├── config.py            # Pydantic 配置模型与线程安全原子持久化
│   ├── tz.py                # 独立时区工具（默认 Asia/Shanghai）
│   └── sample_data.py       # 内置模拟群聊数据生成器
├── frontend/                # Vue 3 + Vite 离线 SPA 前端源码（开发修改处）
│   ├── src/views/           # 6 大视图（控制台 / 历史归档 / 历史提问库 / 跨群检索与问答 / 导入 / 系统设置）
│   ├── src/components/      # 复用组件（ChatTimeline、QaThreadPanel、QuoteAskDrawer、MemberPickerModal 等）
│   └── src/core/            # API 封装、状态管理、Markdown 渲染与时区工具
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

# 打包输出到 static/dist/（供 start.bat 离线直接加载）
npm.cmd run build
```

## 隐私与免责声明

- 本工具仅供个人学习笔记整理与本地阅读使用，请勿将群友聊天记录与总结内容公开传播或用于商业/违规用途。
- `data/` 与 `archives/` 已默认加入 `.gitignore`，请勿将其上传至公开代码仓库。

## License

This project is licensed under the [MIT License](./LICENSE).
