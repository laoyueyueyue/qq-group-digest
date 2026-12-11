# QQ Group Digest — QQ 群聊智能总结助手

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

> **English Overview** | [中文详细文档](#中文文档)
>
> **QQ Group Digest** is a local-first, privacy-focused assistant for high-volume QQ group chats (built with **FastAPI**, **SQLite WAL**, **APScheduler**, **OneBot v11**, and a **zero-CDN Web UI**).
>
> - **Zero-Token Collection**: Silently archives whitelisted group messages into local SQLite (WAL mode) with zero LLM consumption during ingestion; also supports offline history backfill and manual `.txt` chat-log imports.
> - **Read-Only Account Safety**: Enforces strict read-only protection by default so no automated messages are sent back to groups.
> - **Map-Reduce LLM Summarization**: Pre-cleans noise (stickers, repetitive "+1" floods), segments long conversations by silence gaps/length, caches intermediate Map outputs to disk (`data/chunk_cache/`), and generates structured, Obsidian-compatible Markdown digests via any OpenAI-compatible API (e.g., local Magpie / DeepSeek).
> - **Interactive Timeline & Q&A**: Includes an offline Web console with a rich chat timeline reader (search, sender filter, hourly jump bar), natural-language Q&A over recent history, and automated retention cleanup + backup reminders.
>
> **Quick Start (Windows / Python 3.10+)**: Run `start.bat` (auto-creates `.venv` and launches `http://127.0.0.1:8000`) and run tests with `pytest -v`. Licensed under the [MIT License](./LICENSE).

---

<a id="中文文档"></a>

## 中文文档

> **采集阶段 0 Token · 大号安全只读保护 · Magpie / DeepSeek 分段总结 · 7 天自动清理 · Markdown 永久归档**

专为每日上千条消息的高活跃 QQ 群打造的 Windows 本地效率工具。无需云服务器、无需 Docker，在个人电脑上即可全自动静默收集白名单群聊消息；需要回顾时一键调用 **Magpie 代理（如 WorkBuddy DeepSeek 额度）** 或任意 OpenAI 兼容接口，把水群闲聊一句带过，将高价值知识、工具链接、实操经验详细提炼并**适当引用群友原话**，永久存档为 Obsidian 兼容的 Markdown 日报。

---

## 核心架构与工作流

```text
[官方 Windows QQ（扫码登录，日常照常聊天）]
        │  通过 Lucky Lillia Bot (Native 桥接官方 QQ，不输密码、不顶号)
        ▼  OneBot v11 反向 WebSocket (ws://127.0.0.1:8000/onebot/v11/ws)
[本地 Python 后端 (FastAPI + SQLite WAL + APScheduler)]
   ├── 白名单静默采集（0 实时 Token，解析引用回复 / 分享卡片链接 / 群文件）
   ├── 离线消息补抓（关机期间漏掉的消息开机一键补齐，自动去重）
   ├── 原始记录 7 天自动清理（每天凌晨清理过期数据）
   ├── 规则预清洗（去纯表情噪音 + 折叠刷屏复读机 + 按冷场与字数智能切段）
   ├── DeepSeek 分段总结引擎（Map-Reduce + 磁盘断点缓存 + Token 统计）
   ├── 永久 Markdown 归档（archives/<群名>/<YYYY-MM-DD>.md，兼容 Obsidian）
   └── 本地离线 Web 控制台（日报阅读 / 一键总结 / 7天记录问答 / 零风控 TXT 导入）
```

---

## 核心特性

1. **采集与总结完全解耦（0 实时 Token 消耗）**
   - 白名单群消息静默写入本地 SQLite（WAL 并发模式），不消耗任何 AI 额度；
   - 仅当你主动触发总结、定时总结或提问时才调用大模型。
2. **专为「只有大号在群里」设计的双保险防风控**
   - **硬核只读保护（默认开启）**：代码层面不提供任何向群发消息的接口；开启「大号安全只读模式」后同时拦截所有私聊外发，确保 0 自动外发行为。
   - **零风控手动导入（方案 B）**：不想挂任何协议插件时，可直接上传 QQ 导出的 `.txt` 或粘贴聊天记录，同样享受全套清洗、分段总结和归档。
3. **长对话高质量总结（Map-Reduce + 断点缓存）**
   - 预清洗阶段自动过滤纯表情噪音、合并连续刷屏复读机、还原引用回复原话与分享卡片链接；
   - 日均上千条消息自动按冷场间隔与字数切段，每段提炼结果落盘缓存（`data/chunk_cache/`），防止代理超时重试重复烧积分；最终按**主题聚类去重**输出结构化日报。
4. **双端交互 + 7 天自然语言问答**
   - **本地 Web 面板**（纯原生前端，0 外部 CDN 依赖，离线秒开）：内置日报 Markdown 阅读器、全文搜索、一键拉取 Magpie 模型列表、可视化 Prompt 调教、7 天原始记录 AI 问答、以及模拟群聊一键体验。
   - **可选 QQ 私聊指令**（关闭只读模式且配置管理员 QQ 后生效）：支持 `总结 群名 [今天|昨天|近3天|增量]`、`问 群名 问题`、`补抓 群名`、`状态`。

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
│   ├── main.py          # FastAPI 主入口、REST API 与 OneBot 反向 WS 端点
│   ├── onebot.py        # OneBot v11 双模式接入、白名单过滤、大号只读硬拦截、离线补抓
│   ├── parser.py        # OneBot 消息段解析（引用/卡片/文件）与 QQ 导出 TXT 解析
│   ├── cleaner.py       # 预清洗（去表情噪音、折叠复读机）与冷场/字数智能分段
│   ├── llm.py           # Magpie / OpenAI 兼容客户端、Map-Reduce 断点缓存、Token 统计
│   ├── service.py       # 总结、7天检索问答、手动导入核心业务编排
│   ├── database.py      # SQLite (WAL) 存储与 7 天自动清理
│   ├── archive.py       # 标准 Markdown 永久归档（YAML Frontmatter）
│   ├── scheduler.py     # APScheduler 定时清理与可选定时自动总结
│   ├── config.py        # Pydantic 配置持久化与默认 Prompt
│   └── sample_data.py   # 内置模拟群聊数据生成器
├── static/              # 纯原生离线 Web 控制台（index.html / style.css / app.js）
├── tests/               # pytest 自动化测试套件
├── start.bat            # 单启总结助手
├── start_all.bat        # 一键联动启动总结助手 + LuckyLilliaBot（防重复启动）
├── NAPCAT_GUIDE.md      # Windows 零基础接入 QQ (Lucky Lillia Bot) 指南
└── requirements.txt     # Python 依赖
```

## 运行测试

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## 隐私与免责声明

- 本工具仅供个人学习笔记整理与本地阅读使用，请勿将群友聊天记录与总结内容公开传播或用于商业/违规用途。
- `data/` 与 `archives/` 已默认加入 `.gitignore`，请勿将其上传至公开代码仓库。

## License

This project is licensed under the [MIT License](./LICENSE).
