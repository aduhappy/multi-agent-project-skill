---
name: multi-agent-project
description: 初始化或重构"跨 agent、跨软件可续接"的项目文档骨架。当用户开新项目/新课题、想建立多智能体协同工作流、提到 AGENTS.md / CLAUDE.md / GEMINI.md / .cursorrules / copilot-instructions / 项目记忆 / agent 接力 / 换软件继续 / 上下文丢失，或现有项目缺统一入口导致每个 agent 反复问相同问题、互相覆盖、接不上前任工作时使用。即使是"帮我建个项目文档""怎么让多个 AI 工具协同""开个新课题要准备什么"这类模糊请求也适用。不适用于单文件小脚本、已有完善入口且无需改动的项目、纯翻译或问答。
---

# 多 Agent 协同项目骨架（跨软件可续接）

> **安装**：clone `https://github.com/aduhappy/multi-agent-project-skill` 到宿主工具的 skills 目录，**末段目录名必须钉为 `multi-agent-project`**（各工具路径表见 [`references/install.md`](references/install.md)）。

## 这技能干嘛

在项目根生成**软件无关的纯 Markdown 协同骨架**（唯一入口 `AGENTS.md` + 薄指针 + 自包含任务卡 + 脚本自检归档）；跨 Claude / Cursor / Gemini / ZCode / Codex / Copilot 续接，不丢上下文、不互相覆盖。

核心原则四条：
1. **真相只有一份**：`AGENTS.md` 是唯一权威入口；`CLAUDE.md` / `GEMINI.md` / `.cursorrules` / `copilot-instructions.md` 全是 3 行薄指针。
2. **细节外链、入口要短**：入口控制在 1–2 屏，细则下沉到 `文档/` 专题文件，超限由脚本归档。
3. **纯 Markdown + 相对路径 + 标准库脚本**：不依赖软件专属语法或第三方包。
4. **信任但验证**：关键产物按分级独立复核通过才放行下游；复核通过前标“待验，下游不得启用”。

**触发**：开新项目/建多 AI 协同/上下文丢失。**不适用**：单文件小脚本、已有完善 `AGENTS.md`、纯翻译或问答。

## 怎么用（三种模式）

### 模式 A：从零生成骨架

0. **预置决策登记表**：在线级 `AGENTS.md` §3.5 预置空表（模板已带），建模/取数前先 grep 此表。
1. **先读后问（双轨）**：先读已有 README/目录/代码；信息齐备走快路径（给默认值一次确认）；**模糊开题或关键边界未决走逐题拷问**（一次 1 题＋推荐项，见 [`references/interview.md`](references/interview.md)），拍板直落入口与 `D-01`。
2. **锁死“不可混用的维度”**：把本领域绝不能混用的口径/单位/坐标系/分辨率/时期写成 §5 硬规则。
3. **建入口**：**单线项目**拷 `assets/AGENTS.md`；**多线项目**拷 `assets/ROOT_AGENTS.md` 作根索引，并为每条线拷 `assets/AGENTS.md`（冷启动与四条规矩见 [`references/multi_line.md`](references/multi_line.md)）。未知项留 `【待填】`，已知项直接填入（填完前检查器 A014 有【待填】提示属正常）。
4. **薄指针**：按勾选复制 `assets/CLAUDE.md`、`GEMINI.md`、`assets/multi-agent.mdc`（→ `.cursor/rules/`）、`.cursorrules`、`copilot-instructions.md`（→ `.github/`），均指当前 scope 根 `AGENTS.md`；未选不生成。
5. **建规矩与任务卡**：拷 `assets/协作规矩.md`、`任务卡_README.md` 到 `文档/`（规矩项目不改，例外写 §5“本项目例外”），照 `assets/任务卡_模板.md` 建 `文档/任务卡/T1_<主题>.md`（执行与复核同卡）。多树/迁移另拷 `迁移协议.md`、`经验教训.md`。
6. **权威层与专题**：拷 `assets/关键数字.md`、`对外名称对照.md` 到 `文档/`；按需拷 `环境坑.md`，或建 `文档/决策记录/`、`词汇表.md`（见 [`references/advanced.md`](references/advanced.md)）。
7. **数据集溯源**：每类数据目录放 `来源.txt`（拷 `assets/来源.txt`）；无明确数据源可跳过。
8. **脚本归位**：建 `scripts/` + `scripts/README.md`（`assets/scripts_README.md`），复制 `handoff_lib.py`、`check_handoff.py`、`archive_status.py`、`sync_board.py`、`upgrade.py`、`fingerprint.py`、`cloud_drop.py`（自 `assets/`）到 `scripts/`。可在项目根放零宿主依赖的 `handoff_config.json`（`custom_families`、`archived_cards_dir`/`board_recent_closed`/`a002_ignore_globs`、`cloud_drop_dir` 及 `cloud_inbox_dir`，见 [`references/advanced.md`](references/advanced.md)）：
   - 看板同步：`python scripts/sync_board.py` 同步 §4（`board`）与索引（`cards`），支持 `board_recent_closed` 或 `--recent-closed N` 折叠旧卡。
   - 收工自检：主控跑 `python scripts/check_handoff.py --scope line|index`，执行/复核方跑 `--role executor|reviewer --card T<卡号>`（H001–H009 + A001–A019）。
   - 归档、指纹与云端合入：`archive_status.py`（支持 `--archive-decisions`/`--archive-cards`/`--split-decisions`）；`fingerprint.py snapshot/compare`；云盘协同用 `cloud_drop.py pack/status/apply/purge/inbox`。
9. **建 `STATUS.md`**：拷 `assets/STATUS.md` 填首段交接（“谁做的”＋四节 ≤800 字，去 `YYYY-MM-DD`）。标题仅认 `##`/`###`（`####` 及更深不算交接；含 `Handoff`/`交接` 或日期/`T<卡号>+日期` 开头；`## 交回说明`、`## 归档说明` 不算）。
10. **写入约束**：把环境路径、行为红线、工作盘分流分别填入线级 §7、§5、§5.5。
11. **验证交回**：跑 `python scripts/sync_board.py`、`python scripts/check_handoff.py` 与 `python scripts/archive_status.py --dry-run`，告知用户已生成文件、默认值和待确认项。

### 模式 B：诊断已有项目

- **B1 烂项目修补（零文档或协同混乱）**：对照骨架列缺项清单，模糊边界按 [`references/interview.md`](references/interview.md) 逐题对齐后增量补齐，**绝不覆盖已有文件**。
- **B2 好项目增强（已有完善文档，只缺入口发现）**：不动已有文档，只加 3 行 `AGENTS.md` 薄指针指向现有主文档，按需加 `CLAUDE.md` 等薄指针。

### 模式 C：升级已有骨架（0.3.x–0.6.0 → 当前版本）

1. **先预览再执行**：跑 `python <技能目录>/assets/upgrade.py .`（多线根加 `--all-lines`）预览，确认后加 `--apply` 写盘（备份旧件及 `AGENTS.md` 至 `文档/_作废/升级前_<日期>/`，幂等）。
2. **脚本自动四件事**：① 更新 `scripts/` 技能脚本；② 写入新版 `文档/协作规矩.md`；③ 索引旧“卡面规矩”移存 `文档/_作废/卡面规矩_旧.md` 并留指针；④ 索引卡表外加 `cards` 标记。**默认绝不写 `AGENTS.md`、已有任务卡、`STATUS.md`**（可选 `--migrate-card-heads` 补旧卡两行卡头）。
3. **主控可选收尾**：按提示清 `AGENTS.md` §5 重复条目、补“本项目例外”（超 25KB 且 §3.5 占大头时迁决策表全文）；加 `<!-- board:start/end -->` 后跑 `sync_board.py`。

## 文件骨架

```
<项目根>/
├── AGENTS.md                          ← 线级唯一权威入口（TL;DR + §1–§7，含 §3.5 决策表、§5.5 路径约定）
├── STATUS.md                          ← 增量 handoff（每段四节 ≤800 字）
├── CLAUDE.md / GEMINI.md / ...        ← 薄指针 → 指向当前 scope 根 AGENTS.md（按需）
├── 文档/
│   ├── 协作规矩.md                    ← 卡面规矩 + 通用铁律 + 各角色须知唯一出处（技能整份提供，项目不改）
│   ├── 任务卡/T1_<主题>.md            ← 自包含任务卡（执行 + 独立复核同卡）
│   ├── 任务卡_README.md               ← 依赖链 + 任务卡清单（含 cards 标记）
│   ├── 关键数字.md / 对外名称对照.md  ← 关键数字权威表 / 内部名↔对外名对照表
│   ├── 环境坑.md                      ← 软件/环境/同步盘已知坑单一来源（可选）
│   ├── 迁移协议.md / 经验教训.md      ← 多树迁移协议 / 规则实测案例（可选）
│   └── 决策记录/ · 词汇表.md          ← 复杂决策详卡 · 术语表（可选）
├── <数据集名>/来源.txt                ← DOI/URL/日期/口径/单位
└── scripts/
    ├── README.md                      ← 脚本索引
    ├── handoff_lib.py                 ← 共享 Markdown 块级解析与路径配置库
    ├── check_handoff.py               ← 收工交接自检（H001–H009 + A001–A019，支持 --role）
    ├── archive_status.py              ← STATUS 与 AGENTS §3 一键归档（保留在用卡交接段）
    ├── sync_board.py                  ← 从任务卡自动同步 AGENTS §4 与索引卡清单表
    ├── upgrade.py                     ← 已有骨架一键升级（默认只预览，绝不写入口/卡/STATUS）
    ├── fingerprint.py                 ← 目录/文件 SHA-256 快照与新增/删除/改动比对
    └── cloud_drop.py                  ← 云端单包投递、合入、收口卸重与只读扫件
```

## AGENTS.md 板块与边界（照 `assets/AGENTS.md` 填）

- **0. TL;DR**（3 行：当前阶段 / 下一步 / 阻塞）→ **1. 北极星** → **2. 方法/引擎** → **3. 现在在哪**（1–5 条带日期累计快照；增量细节下沉 `STATUS.md`，不重复）→ **3.5 决策登记表**（具约束力的决策唯一权威源，一行一决策，`ACTIVE`/`SUPERSEDED` 双向链，严禁静默覆盖或复制第二张表）→ **4. 任务看板** → **5. 铁律/约定** → **5.5 路径约定** → **6. 深读指针** → **7. 环境/工具**（含 `文档/环境坑.md` 指针）。
- **§5 铁律 vs §5.5 路径约定**：铁律管“能不能做”（不改原始数据、口径不混用、计数用脚本）；路径约定管“做了放哪”（>50MB 或大批量中间件进 scratch，小产物回项目根，防云同步爆炸）。完整填好范例见 [`references/example_filled_AGENTS.md`](references/example_filled_AGENTS.md)。

## 跨软件能续的 10 条硬要求

1. **纯 Markdown + 相对路径 + 标准文件名**。
2. **数据带 `来源.txt`**（DOI/URL/日期/口径/单位/已知问题）。
3. **收工按角色与 scope 执行（先实查脚本路径）**——各角色权限表见 `文档/协作规矩.md`；多线项目输出或执行 CLI 命令前先实查该线是 `./scripts/` 还是 `../scripts/`，再按 `--scope line|index` 跑 `check_handoff.py`。
4. **路径纪律**——大文件进工作盘、小产物回仓库；复制不剪切。
5. **进门先读当前 scope 入口**——读 `AGENTS.md` 与 `STATUS.md`，先 grep §3.5 决策表；多树/迁移项目首条动作跑 `git rev-parse --show-toplevel` 核对绝对路径。
6. **关键数字与口径参数单一来源**——口径/样本集抽进唯一 `config`，不在多脚本各自硬编码；计数和派生数一律由脚本算出。
7. **坏产物与旧脚本一并退役隔离**——标 `_DEPRECATED` 或移入 `_作废/`，在 §5 顶挂红字，同步 §4 与 `STATUS.md`。
8. **谁做的要留痕**——任务卡和 `STATUS.md` 写明工具、模型、家族和日期；家族按模型名写，未知写 `UNKNOWN`（不算复核通过）；论文结论/头条数字类复核须跨模型家族。
9. **关键测量双源交叉**——用失效模式不同的路径复算；不一致记 `UNKNOWN` 并停下游。
10. **哈希只记判据依赖的对象**——只给交付物、声称未改的输入记哈希，开工收尾比对，不给每份日志逐个算。

## 核心工作流（5 步）

`① 委派 → ② 执行 + 自检 → ③ 独立复核 → ④ 接收入库 → ⑤ handoff 落盘`

| 产物类型 | 示例 | 复核要求 |
|---|---|---|
| 纯文本/格式类 | 写作、格式转换、数据搬运 | 自检 + 脚本核数；成品可选一次阶段通读 |
| 分析/建模/参数选定 | 模型拟合、参数调优、样本清洗 | **必须独立复核** |
| 论文结论/头条数字 | 端点均值、百分比变化、方向判定 | **必须跨模型家族独立复核** |
| 数据整理/可视化 | CSV 清洗、图表生成 | 有自动化闸门并重开交付物核对时自检够 |

- **① 委派**：主控探查、出卡、答疑、收口，不跑重活（小改/零新算重排/用户点名直办除外，见 `文档/协作规矩.md` §六）；仅 `⬜可派` 可派，未裁定标 `🟠`、挂起标 `⏸️`。开新 `D-xx` 或写死 🔒 卡遇未决口径时，先按 [`references/interview.md`](references/interview.md) 逐题拍板直落 `⬜可派`；常规建卡不新开 `D-xx`。分析任务先写死判据，产出先落候选文件。
- **② 执行 + 自检**：开工改 `⏳执行中`；过闸门须**用脚本重开最终交付物本身**核对（导出图和日志不算）；对外成品按“主发现→适用边界与基线并置”组织；发现卡面实质有错有权停下质疑，程序性出入记“偏离”继续。
- **③ 独立复核**：复核结论同样需可证伪证据；先查身份（头条数字同家族即停），再**先冷读成品**（核查类先用脚本自列清单），后独立重算；报告分 `## 会出错`（含数值算错及违背北极星/受众/已否决决定的方向跑偏）与 `## 建议`，末行单独 `PASS` 或 `NEEDS_FIX`；**只按“会出错”返工**，最多 3 轮。
- **④ 接收入库 & ⑤ handoff 落盘**：主控执行“收口三查”（读“没做什么”与“会出错” → 脚本重开核交付物 → 同步入口与索引），更新 `来源.txt` / `scripts/README.md`；推翻或暂停结论时同步在 TL;DR 和故事段挂红旗。
- **两层续接**：**硬续接（主依赖）**靠仓库 Markdown 真相源；**软续接（增强）**靠工具记忆层加速检索，核心结论必须落回 Markdown。

## 参考文档与自定义提醒

- **参考**：[`interview.md`](references/interview.md)（拷问协议） · [`install.md`](references/install.md)（安装） · [`multi_line.md`](references/multi_line.md)（多线） · [`advanced.md`](references/advanced.md)（配置/百卡分层/委派话术/`模型战绩.csv`/契约等） · [`example_filled_AGENTS.md`](references/example_filled_AGENTS.md)（范例）。
- **裁剪**：占位符统一 `【待填】`；纯前端简化 §5.5，小项目跳过可选件；薄指针统一，勿覆盖已有 `AGENTS.md`。
- **宿主扩展**：仅 Mirasim（检测到 mirasim MCP 或 `~/.mirasim/bin/mirasim`；首次建/升骨架、派发/派审或收口清子会话时）按需读 [`references/mirasim.md`](references/mirasim.md)；云端 Gemini（Google Drive / 网页版任务模式协同）按需读 [`references/gemini_drive_bridge.md`](references/gemini_drive_bridge.md)；其他工具跳过，直接按通用核心层运行。
