<p align="right"><strong>简体中文</strong> · <a href="README.en.md">English</a></p>

<p align="center">
  <img src="docs/images/wordmark.svg" width="380" alt="multi-agent-project"><br>
  <strong>跨 AI 工具可续接的项目文档骨架</strong>
</p>

<p align="center">
  <a href="LICENSE-MIT"><img src="https://img.shields.io/badge/Code-MIT-3b6998?labelColor=455569" alt="License: MIT"></a>
  <a href="LICENSE-CC-BY-SA-4.0"><img src="https://img.shields.io/badge/Content-CC%20BY--SA%204.0-0d9488?labelColor=455569" alt="License: CC BY-SA 4.0"></a>
  <a href="https://agents.md/"><img src="https://img.shields.io/badge/Standard-agents.md-475569?labelColor=334155" alt="agents.md standard"></a>
  <a href="#运行原理"><img src="https://img.shields.io/badge/Python-Stdlib%20Only-3b6998?labelColor=455569" alt="Python Stdlib Only"></a>
</p>

<p align="center">
  <a href="#安装"><strong>快速安装</strong></a> · <a href="#运行原理">运行原理</a> · <a href="#日常操作流程">日常流程</a> · <a href="#兼容工具">兼容工具</a> · <a href="SKILL.md">完整规范</a> · <a href="CHANGELOG.md">更新日志</a>
</p>

---

## 为什么做这个技能

**换了一个 AI 工具，或者新开一个窗口，项目又要从头解释一遍？**

`multi-agent-project` 是一个遵循 [agents.md](https://agents.md/) 标准的 [Agent Skill](https://agentskills.io/)，用于在项目根目录建立一套软件无关的纯 Markdown 协同骨架。它面向科研、数据密集、多数据集和长管线项目——把项目状态、决策记录、任务卡与交接日志都落回仓库文件，而不是锁在某一家客户端的聊天记录里。

换到 Claude Code、Cursor、Gemini CLI、Codex、ZCode 或 GitHub Copilot 里的任意一个，新开的 agent 先读 `AGENTS.md`、`STATUS.md` 和当前任务卡，就能按记录继续工作。

<table>
  <tr>
    <td width="50%" valign="top"><strong>一份真相，多工具通用</strong><br><code>AGENTS.md</code> 是唯一入口，其他工具只放指向它的薄指针。</td>
    <td width="50%" valign="top"><strong>按风险分级独立复核</strong><br>一任务一卡：分析建模与参数选定须独立复核，论文结论与头条数字须跨模型家族复核。</td>
  </tr>
  <tr>
    <td width="50%" valign="top"><strong>长项目按需归档</strong><br>支持按条数与体积目标归档 <code>STATUS.md</code> 旧段，老任务卡与已取代决策也可迁入冷区。</td>
    <td width="50%" valign="top"><strong>本地与云盘单包协同</strong><br>云端任务将改动打成单个 <code>.zip</code> 投递，回本地检测到基线或并发冲突即停止写盘，提交失败时尝试回滚并报告未恢复路径。</td>
  </tr>
</table>

---

## 运行原理

### 一份真相，多工具薄指针

整套骨架支持单线项目（`Scope: line`）和多线课题根索引（`Scope: index`，根索引只做导航，各子线各自维护状态）。所有 AI 工具的入口文件（`CLAUDE.md`、`GEMINI.md`、`.cursor/rules/*.mdc`、`.github/copilot-instructions.md`）都只是薄指针，统一指向 `AGENTS.md`。

[![核心原理：多工具薄指针指向唯一真相入口 AGENTS.md](docs/images/architecture.svg)](docs/images/architecture.svg)

这套结构靠四条约束运转：

- **真相只有一份**：项目目标、当前阶段、`ACTIVE / SUPERSEDED` 决策登记表、任务看板、行为铁律、路径约定（`§5.5`）与环境路径（`§7`）集中在一份 1–2 屏的 `AGENTS.md` 里。路径约定把大文件放进工作盘、小产物留在仓库，减少云同步拥堵和多 agent 互相覆写的风险。
- **细节外链，口径单一**：通用协作规矩单独放在 `文档/协作规矩.md`（带哈希校验，升级可直接整份替换）。各数据集目录自带 `来源.txt` 记清 DOI、日期与单位；反复引用的数字和对外命名分别固定在 `文档/关键数字.md` 与 `文档/对外名称对照.md`，计数和派生值由脚本算出。
- **纯文本与标准库脚本**：仓库只依赖纯 Markdown、相对路径和 7 个零第三方依赖的 Python 脚本，在能读取仓库文档并运行 Python 脚本的客户端间可跨平台续接。
- **文件续接优先于软件记忆**：客户端自带的记忆功能（如 Claude / Cursor Memory）只作检索加速，核心结论必须写回 Markdown。合格判据很直接——**删光所有工具的记忆层，下个 agent 只读仓库文档依然能接上。**

#### 与同类 skill 的定位区别

| Skill | 侧重点 | 典型场景 |
|---|---|---|
| [lufox-digital/agent-rules-skill](https://github.com/lufox-digital/agent-rules-skill)（原 `netresearch/agent-rules-skill`） | 从 Makefile / package.json 提取命令，生成 `AGENTS.md` | 常规软件工程项目 |
| **multi-agent-project（本 skill）** | 多 agent 接力骨架、任务卡流转、数据溯源与分级复核 | 科研、数据分析、多数据集与长管线项目 |

---

## 日常操作流程

日常协作按“主控建卡 → 执行方隔离完成 → 按风险独立复核 → 主控验真收口”四步循环。每次换角色都开干净新窗冷读文件，靠任务卡里的状态推进，不靠长对话口头转述。

[![日常操作流：建卡、执行、按风险复核与验真收口](docs/images/workflow.svg)](docs/images/workflow.svg)

1. **先读盘再对齐，模糊处逐题拍板**：开新课题或建需求锁定型任务卡（`🔒`）前，agent 会先静默扫描已有文件；信息齐备直接走快路径，边界未定时按 [`references/interview.md`](references/interview.md) 一次只问 1 题并附推荐项（纯终端自动退回编号选项）。拍板后直接写入 `AGENTS.md`、决策登记表（`D-xx`）或任务卡，不产生额外访谈文件。
2. **一任务一卡，按分级配提示词**：每张卡（`文档/任务卡/T1_主题.md`）按复核要求放置提示词——格式整理与非头条数据出图可仅写执行提示词，其余强复核卡同卡写执行与复核双提示词。执行方接卡后先将状态从 `⬜ 可派` 改为 `⏳ 执行中`，落盘后过自动化检查、重开最终交付物并用脚本核数（跳过复核的低风险卡同样须满足这三项，角色自检只查交接与卡面），完工回写 `🟡 待复核`、按 `assets/STATUS.md` 模板追加四节增量交接（`改了什么` / `怎么验证的` / `没做什么` / `不确定处`）并运行 `--role executor --card T1`。
3. **按风险分级独立复核**：格式整理与非头条出图复核可选；分析建模与参数选定必须新窗独立复核（允许同家族不同会话）；论文结论、头条数字或卡头显式要求跨家族的任务必须换**不同模型家族**复核。复核方直接重开最终交付物并用脚本核数，落盘报告（末尾单行 `PASS` 或 `NEEDS_FIX`），无论通过或需返修均统一回写 `🔵 待收口`（`⛔ 退回` 仅由主控读报告后决定并改写），再追加四节交接并运行 `--role reviewer --card T1`。
4. **主控收口三查 → 决定退回或标 ✅ → 同步看板并复检**：主控先读执行方“没做什么”与实际存在的复核报告 `## 会出错`、用脚本重开最终交付物核数，并先同步入口/索引跑预检。若需返修，由主控将卡面改为 `⛔ 退回` 并重开新窗放行（经 `⬜` 重新派发）；确认通过则写收口交接、更新 `AGENTS.md` §3 并将卡面改为 `✅ 已收口`，随后再跑 `sync_board.py` 与 `check_handoff.py --scope line` 核实本卡实际受检（多线根 `--scope index` 只查 `I001–I003`，不能替代各线检查）。`A017` 在收口后检查家族、卡头与成员快照：强复核卡未提取到任何复核家族时给出警告（退出码 0 仍须核实身份）；分析建模/参数选定的同家族独立会话需人工确认；论文结论、头条数字或显式跨家族卡出现家族重叠、跨家族多轮复核已有有效家族时另一已填行缺家族、异常卡头或成员快照违例均阻断。

### 常用维护命令

项目初始化后，日常主要用到以下几条纯标准库命令（若多线子线共享父目录脚本，将 `scripts/` 换为 `../scripts/`）：

```bash
# 1. 执行方 / 复核方收工角色自检（须带 --card，才会检查当前卡回写）
python scripts/check_handoff.py --role executor --card T1
python scripts/check_handoff.py --role reviewer --card T1

# 2. 主控收口：标 ✅ 前、后各执行一次同步与线级全检（标 ✅ 前先做三查与核数）
#    （多线根 --scope index 只查 I001–I003，不能替代各子线的 --scope line）
python scripts/sync_board.py
python scripts/check_handoff.py --scope line

# 3. 已有 0.3.x–0.6.0 项目升级（先不带 --apply 只读预览；SKILL_DIR 为本技能安装目录）
python "$SKILL_DIR/assets/upgrade.py" .
# 核对无误后再加 --apply 写盘（多线根另加 --all-lines）
```

---

## 长项目归档与云端协同

项目连续推进几十轮后，常见两个维护难题：入口与状态文件越追加越长，以及云同步盘跨端写文件互相覆盖。仓库内置两套脚本机制分别处理：

[![长期归档维护与云盘单包协同](docs/images/lifecycle.svg)](docs/images/lifecycle.svg)

- **入口与状态文件按需归档**：`STATUS.md` 默认归档目标为保留最新 5 段且不超过 `15,000 B`（保底 `2` 段，且在办卡钉住的旧段不会被归档，实际可能超过 5 段）。需要时手动运行 `python scripts/archive_status.py`，或在同步看板时显式加 `--auto-archive`（或配 `auto_archive_on_sync=true`），将早于窗口的旧段迁入 `文档/STATUS_归档_至<日期>.md`（写入带 OS 内核锁与崩溃恢复校验）。看板同步联动只处理 `STATUS.md`；归档老旧已收口卡与已取代决策分别运行 `archive_status.py --archive-cards`（落 `文档/任务卡/_归档/`）与 `--archive-decisions`（落 `文档/决策记录/决策登记表_已取代归档_至<日期>.md`）。线级主控自检的 `A003` 默认对超硬线文件（`AGENTS.md > 25,000 B` 或 `STATUS.md > 40,000 B`）阻断（设 `a003_strict=false` 可降为警告），且不阻断 `--role executor/reviewer`。
- **Google Drive 云端沙箱单包协同**：云端沙箱（如网页版任务模式）只读云盘文档，完工后按实际载荷打包（至少含一项交付物、卡面回写或交接段），例如沙箱根已有 `results.csv` 时运行 `python scripts/cloud_drop.py pack . -o /tmp/drops/ --role executor --model "Gemini" --deliverable results.csv`（若同时回写卡面与交接，按 [`references/gemini_drive_bridge.md`](references/gemini_drive_bridge.md) 补齐 `--card`、`--new-state`、`--role-line` 与 `--status-append`；主控受控更新可加 `--controlled-update`），不原地覆写正文。两种投递路径与本地合入命令一一对应：
  - **外部全局收件箱**（如 `_云端投递/<项目>/<YYYY-MM-DD>/`）：回到目标线运行 `python scripts/cloud_drop.py apply --drop "<同步后的日期目录>"`（与 `--all-lines` 互斥）；
  - **项目内投递箱**（默认 `文档/_云端投递/`）：直接运行 `python scripts/cloud_drop.py status` 与 `apply`（多线课题根可加 `--all-lines`）。
  合入前做两阶段预检与路径锚点核对，检测到基线或并发冲突即停止写盘；提交失败时尝试回滚并报告未恢复路径（单文件写入采用临时文件原子替换），成功后写入 `applied_ledger.jsonl` 防止重复合入，卡收口后可按需 `purge` 卸重原包。完整约定见 [`references/gemini_drive_bridge.md`](references/gemini_drive_bridge.md)；在本仓库运行 `python devtools/pack_gemini_web.py` 可一键导出剥离本机扩展的网页版技能包。

---

## 安装

### 方式一：让 agent 自动安装（推荐）

如果你的客户端具备读写文件与执行命令权限，可直接对 AI agent（Claude Code / Cursor / Gemini / Codex / ZCode / Copilot 等）说：

> **把 `aduhappy/multi-agent-project-skill` 装成 skill**

agent 会识别当前系统和客户端目录并完成 clone，装完新开一个会话即可使用；无命令执行权限的客户端请用下方手动 clone。完整路径见 [`references/install.md`](references/install.md)。

### 方式二：手动 clone

```bash
# 用户级（装一次，所有项目可用；Codex CLI / ZCode 示例）
git clone https://github.com/aduhappy/multi-agent-project-skill.git ~/.agents/skills/multi-agent-project

# 项目级（仅当前项目可用）
git clone https://github.com/aduhappy/multi-agent-project-skill.git .agents/skills/multi-agent-project
```

| 工具 | 用户级技能安装路径 | 项目级技能安装路径 | 项目内薄指针（由本技能生成） |
|---|---|---|---|
| ZCode / Codex CLI | `~/.agents/skills/multi-agent-project` | `<项目>/.agents/skills/multi-agent-project` | 直读 `AGENTS.md` |
| Claude Code | `~/.claude/skills/multi-agent-project` | `<项目>/.claude/skills/multi-agent-project` | `CLAUDE.md` |
| Cursor | — | `<项目>/.cursor/skills/multi-agent-project` | `.cursor/rules/multi-agent.mdc`（legacy `.cursorrules`） |

> Windows 下 `~` 对应 `%USERPROFILE%`；若目标目录不存在，先新建再 clone。**末段目录名必须保持 `multi-agent-project`。**

### 何时触发

对已安装该 skill 的 agent 说出类似需求即可触发：

- “开新项目 / 新课题，帮我建一套多 agent 协同文档”
- “`AGENTS.md` 怎么组织”“换软件继续干活不丢上下文”
- “重构现有项目入口，让多个 AI 工具能接力”

单文件小脚本、已有完善入口且无需改动、纯翻译或问答不会触发。

### 只要模板文件，不装 skill

如果只想直接复用骨架，按对应布局把 [`assets/`](assets/) 里的模板和脚本复制到你的项目即可：
- **单线项目**：复制 `AGENTS.md` 与 `STATUS.md` 到项目根；
- **多线课题根**：将 `ROOT_AGENTS.md` **复制并重命名为根 `AGENTS.md`**，同时放根 `STATUS.md`，并在各子线目录放各自的 `AGENTS.md` 与 `STATUS.md`（见 [`references/multi_line.md`](references/multi_line.md)）；
- **通用文档与脚本**：复制 `协作规矩.md`、`任务卡_模板.md`、`任务卡_README.md`、`关键数字.md`、`对外名称对照.md` 到 `文档/`；将 `assets/` 根目录下的 7 个 `.py` 脚本（`handoff_lib.py`、`check_handoff.py`、`archive_status.py`、`sync_board.py`、`upgrade.py`、`fingerprint.py`、`cloud_drop.py`）复制到 `scripts/`。

> 注：0.5.0 起原 `assets/任务规划_模板.md` 已更名为 `assets/任务卡_模板.md`。如果你的工具链对中文路径敏感，可对自定义专题文档与数据文件改用 ASCII 名；受检查器固定校验的核心文件（`AGENTS.md`、`STATUS.md`、`文档/协作规矩.md`）应保留约定文件名，若需自定义目录或索引路径请通过 `handoff_config.json` 配置（同时不要改动本 skill 的安装目录名 `multi-agent-project`）。

---

## 兼容工具

遵循 [agents.md](https://agents.md/) 开放标准：

| 工具 | 入口文件 | 支持 |
|---|---|---|
| Claude Code | `CLAUDE.md`（`@AGENTS.md` 自动导入）→ `AGENTS.md` | ✅ |
| Cursor | `.cursor/rules/*.mdc` / `.cursorrules` | ✅（推荐 `.mdc`） |
| Gemini CLI / Antigravity | `GEMINI.md` → `AGENTS.md` | ✅ |
| GitHub Copilot（IDE） | `.github/copilot-instructions.md` → `AGENTS.md` | ✅ |
| GitHub Copilot CLI | 原生发现 `AGENTS.md`、`CLAUDE.md`、`GEMINI.md`、`.github/copilot-instructions.md` | ✅ |
| OpenAI Codex | `AGENTS.md` | ✅ |
| ZCode | `AGENTS.md` | ✅ |
| 任意纯文本编辑器 / 终端 | `AGENTS.md`（纯 Markdown） | ✅ |

---

## 完整规范与参考文档

完整规范统一维护在 [`SKILL.md`](SKILL.md) 中——[文件骨架](SKILL.md#文件骨架)、[`AGENTS.md` 板块与边界](SKILL.md#agentsmd-板块与边界照-assetsagentsmd-填)与[跨软件能续的 10 条硬要求](SKILL.md#跨软件能续的-10-条硬要求)，其余参考文档：

- **填好的 `AGENTS.md` 完整样例**：[`references/example_filled_AGENTS.md`](references/example_filled_AGENTS.md)
- **逐题决策树对齐协议**：[`references/interview.md`](references/interview.md)
- **多线课题与进阶配置（`handoff_config.json`、百卡分层、防膨胀阈值）**：[`references/multi_line.md`](references/multi_line.md) · [`references/advanced.md`](references/advanced.md)
- **Google Drive 与网页版沙箱协同指南**：[`references/gemini_drive_bridge.md`](references/gemini_drive_bridge.md)
- **各客户端安装路径清单**：[`references/install.md`](references/install.md)

仓库开发者运行自测与网页版打包：

```bash
python tests/test_skill.py
python tests/test_v061_cloud_drive.py
python devtools/pack_gemini_web.py
```

---

## 起源与参考

这套骨架脱胎于真实科研项目的多 agent 协作：多源数据集、长分析管线（拉数据 → 清洗 → 建模 → 制图与写稿）、云同步目录以及多软件多模型接力。实战里踩过的坑——不同 agent 覆盖彼此产出、找不到最新状态、云同步撞文件、新窗口推翻已拍板方向——都沉淀成了这里的规则和脚本检查项。

设计过程中参考并致谢以下开源项目：

- [lufox-digital/agent-rules-skill](https://github.com/lufox-digital/agent-rules-skill)（原 `netresearch/agent-rules-skill`）—— 双许可证结构、README 发布结构与薄指针思路
- [breezewish/CodexPotter](https://github.com/breezewish/CodexPotter) —— 跨轮次文件记忆（`STATUS.md`）、新 agent 进门仪式与任务委派方式
- [OthmanAdi/planning-with-files](https://github.com/OthmanAdi/planning-with-files) —— 生命周期闸门与会话恢复模式

## 许可证

采用双许可证：

- **代码与脚本**：[MIT](LICENSE-MIT)
- **文档与模板内容**：[CC BY-SA 4.0](LICENSE-CC-BY-SA-4.0)
