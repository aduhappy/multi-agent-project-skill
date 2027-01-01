# Mirasim 条件激活扩展规范（`multi-agent-project` Optional Host Extension）

> **🔒 宿主条件激活门控（Conditional Activation Gate — 必先检查）**  
> 本文件仅在当前运行环境**明确检测到 Mirasim 宿主**时激活，判定条件（满足任一即可）：
> 1. 当前会话已挂载 `mirasim` MCP 工具（如 `mirasim` / `start_session` / `list_sessions`）；或
> 2. 本机存在 Mirasim CLI 可执行文件：`~/.mirasim/bin/mirasim.cmd`（Windows）、`~/.mirasim/bin/mirasim`（macOS / Linux）或 `PATH` 中的 `mirasim`。
>
> **若处于非 Mirasim 环境**（如 Cursor、Claude Code 独立终端、Codex CLI 独立终端、Windsurf、VS Code Copilot 等）：**请立即忽略并跳过本文件**，严格按通用 `SKILL.md` 与 `协作规矩.md` 手工复制提示词续接，本文件不施加任何额外依赖或约束。

---

## 1. 分层解耦边界

`multi-agent-project` 技能本体（`SKILL.md`、`assets/协作规矩.md`、`assets/*.py`）保持 100% **软件无关、纯 Markdown + 纯标准库 Python、零 Mira / `~/.mirasim/` 强依赖**。本扩展包仅承载 Mirasim 宿主专属的自动化增强能力；如需把 Mirasim 侧登记的自定义家族同步到具体工作区，仅允许通过 `manage_reviewers.py --sync-handoff-config <WS>` **单向写入**目标工作区的通用 `handoff_config.json`，通用核心层绝不反向读取 `~/.mirasim/`：

| 能力模块 | 脚本位置（用户本机） | 核心职责 |
|:--|:--|:--|
| **确认后原子开窗派发与返修闭环** | `~/.mirasim/tools/dispatch_executor.py` | 两阶段确认（`--dry-run` 128-bit `nonce`/30 min + 全字段 `contract_sha256`/`contract_hmac` 绑定 → `--confirm-nonce` 核销）、双 `O_EXCL` 锁（卡级锁＋幂等锁）、账本级 `O_EXCL` 事务锁、返修闭环（`--rework`/`--auto-rework`/`--max-rework-rounds`/`--rework-until`/`--grant-rework`/`--review-report` 放行 `🔵待收口`；首派禁传 `--parent-fp`、返修链全链路同卡同区校验与根作用域计数）、剥离围栏与 HTML 注释的唯一可见 `进度回写` 状态门控、`--mode cli\|mcp-lock`（`newWorktree` 对象 schema）、`--swarm`、Windows 映射盘保盘符（`#E20`）与 `--reconcile`/`--void` |
| **三轨跨家族自动派审与新窗复验** | `~/.mirasim/tools/trigger_review.py` | 严格 `🟡待复核` 闸门、多线父目录 `../scripts/check_handoff.py` 核验、14 内置家族＋动态 `custom_families`＋v1 括号家族兼容＋NFKC 规范化与源/模型分离 fail-closed 校验、`UNKNOWN` 硬阻断、`/swarm` 快照超集核验、多行复核兼容、`--fallback-source`/`--reverify --prev-report`（`--mode auto` 自动路由至 `prompt`、显式 `--mode chat` 拒收 `CHAT_MODE_UNSUPPORTED`）、`--next-reviewer`（跳过主审及其同家族助手）/`--exclude-reviewer`、Windows 映射盘保盘符与模式 A/B/C（含 Mode B `[review_ref:...]` 崩溃对账） |
| **复核助手与模型来源管理** | `~/.mirasim/tools/manage_reviewers.py` | v1/v2 `review-assistants.json` 向上兼容配置管理：`--discover-models` 只读探测 `magpie-catalog.json` 多 provider 分组与 Mira CLI、`--list-reviewers`、`--add-family`/`--remove-family`、`--add-reviewer`/`--remove-reviewer`（`--update` 保留未传字段＋`--no-use-assistant`）、`--add-fallback`（支持 `--family` 与强校验）/`--remove-fallback` 原子写盘并原样保留空别名族，以及 `--sync-handoff-config <WS>` 禁写技能仓自身并回读校验单向桥接至工作区 `handoff_config.json` |
| **工作区级子会话生命周期管理** | `~/.mirasim/tools/manage_sessions.py` | 单工作区作用域派生子会话清理（主控收口标准动作）：默认 `--dry-run` 预演、显式 `--apply` 执行，默认 `--action delete`（`ui-cli session delete`，可选 `--purge-native`）并支持 `--action archive`，内置 5 条全链路 fail-closed 防误删底线（顶层会话绝对保护、预览引文不作删除属主、坏账本/空白 `--card` 零宿主调用阻断、双重当前会话保护、`settled === false` 阻断、`delete-info` 显式 `worktreePath` 校验与宿主回执审计） |
| **外置私人助手映射（v2 Schema）** | `~/.mirasim/review-assistants.json` | 存放每位用户各自的复核助手、`custom_families`、主来源 `source` 与多来源 `fallbacks[]`（100% 向下兼容 v1，**严禁提交进公开仓库**；仓库仅提供脱敏模板 `review-assistants.example.json`） |

> ⚠️ **本地状态目录安全提示（必须遵守）**  
> 本工具链写入的本机状态目录（默认 `~/.mirasim/`，以及通过 `--state-dir` / `--state-path` 指定的目录）包含**本地敏感运行时状态**：自动生成的 256-bit 随机签名密钥 `hmac.key`、一次性确认合同 `dispatch-confirmations/<nonce>.json`、私人助手配置 `review-assistants.json`、活跃锁文件 `locks/` 及派发/复核账本。  
> - **严禁**将该目录或其任意子文件同步至云盘（如网盘同步目录）、公共共享文件夹或提交至任何 Git 仓库；  
> - 在 macOS / Linux 下建议将状态目录保持为 `chmod 700`，密钥与确认合同保持为 `chmod 600`（脚本创建 `hmac.key` 与锁文件时默认申请 `0o600`），避免本机未授权进程或同步冲突篡改确认合同或泄露密钥。

---

## 2. 确认后原子新窗口派发与返修闭环（`dispatch_executor.py`）

严格落实 `协作规矩.md`「主控不替用户私自开窗派发」与操作系统级防并发双开红线：

### 2.1 两阶段首派与授权返修闭环

1. **阶段 1 — 干跑预检与持久化确认契约（默认安全模式，绝不开窗）**
   ```bash
   python ~/.mirasim/tools/dispatch_executor.py \
     --workspace "<WORKSPACE_ABS_PATH>" \
     --card T27 \
     --agent antigravity \
     --model gemini-4-neon \
     --effort high \
     [--swarm] [--swarm-models "model-a,model-b"] \
     [--max-rework-rounds 2] [--rework-until "2026-12-28T09:00:00+08:00"] \
     --dry-run
   ```
   - 自动校验：首派卡面顶格状态为 `⬜可派`（G2）、`agent` 已安装且 `model` 命中 `catalog` 且路由未触碰 `ownOnly`（G3）、非 Git 目录禁止 `--worktree`/`--branch`（G4）；传 `--swarm` 时校验 `agent == antigravity`，自动在新窗首行注入 `/swarm ` 激活原生 Swarm 面板（不传 `--swarm-models` 时允许协调者按需从宿主可用模型池自主选择合适子代理；传了则将其一并纳入签名约束）。
   - 生成 128-bit 一次性 `nonce`（默认 30 分钟过期），基于本状态目录自动生成的随机 256-bit `hmac.key` 对全字段规范化合同（含 `nonce/issued_at/expires_at/route/branch/worktree/mode/agent/model/effort/card/exec_prompt_sha` 及可选的 `swarm/swarm_models/workspace_canonical/card_path_canonical`/返修授权字段）计算 `contract_sha256` 与 `contract_hmac`，原子持久化至 `~/.mirasim/dispatch-confirmations/<nonce>.json`；核销时改任一受保护字段均硬阻断。
   - **主控必须向用户展示摘要并停下等待用户显式确认**（含 `nonce`、目标卡号、锁定模型与工作区）。

2. **阶段 2 — 用户确认后原子占锁派发**
   - **路径 A（CLI 封装模式，`--mode cli`）**：
     ```bash
     python ~/.mirasim/tools/dispatch_executor.py \
       --workspace "<WORKSPACE_ABS_PATH>" \
       --card T27 \
       --confirm-nonce <32位hex_nonce> \
       --mode cli --timeout 15000
     ```
     脚本先核销一次性 `nonce`（G1），依次以 `os.open(..., O_CREAT | O_EXCL)` 抢占**卡级互斥锁 `card_<card_key>.lock`** 与**幂等锁 `dispatch_<fp>.lock`**（G5），再经账本级 `O_EXCL` 事务锁（`<ledger>.lock`：重读最新磁盘 JSON → 仅合并本条 → `os.replace` → 释锁）原子写账本 `status="pending"`，调用 `mirasim ui-cli prompt`（短指令＋卡路径＋`[dispatch_ref:...]`），落定后流转 `success` 或 `failure` 并释锁。
   - **路径 B（MCP 异步协同模式，`--mode mcp-lock`）**：
     ```bash
     python ~/.mirasim/tools/dispatch_executor.py \
       --workspace "<WORKSPACE_ABS_PATH>" \
       --card T27 \
       --confirm-nonce <32位hex_nonce> \
       --mode mcp-lock
     ```
     脚本占锁写 `pending`（在账本与双锁同时标记 `detached_hold=True` 与宽限 `hold_ttl_sec`，默认 600 s，可用 `--hold-ttl` 调整）并输出 `mcp_payload`（含 `clientRef` 与参数）；当启用 `--worktree` 时，`mcp_payload.args.newWorktree` 严格按 Mirasim MCP 对象 schema 输出 `{"branch": "<branch>"}`（指定 `--branch`）或 `{}`（未指定分支），绝不输出布尔值 `true`。主控调用 Mirasim MCP `atom="prompt"`（`sessionKey=null`）拿到 `sessionKey` 后执行：
     ```bash
     python ~/.mirasim/tools/dispatch_executor.py --commit --fp <FP> --session-key <SESSION_KEY>
     # 若 MCP 调用失败则运行：
     python ~/.mirasim/tools/dispatch_executor.py --fail --fp <FP> --error "<REASON>"
     ```

3. **复核打回后的干净新窗返修闭环（`--rework` / `--auto-rework` / `--grant-rework`）**
   - **唯一可见 `进度回写` 与返修状态门控（`allow_rework=True`）**：卡面解析先经受控 CommonMark 子集有限状态词法器剥离围栏代码块（```` ``` ```` / `~~~`，含引用块内围栏及出块自动闭合与围栏后块状态复位）、4 空格/Tab 缩进代码块（准确识别 ATX/Setext 标题、分割线、引用块惰性续行、嵌套引用块、引用块空列表项、引用块内缩进/围栏代码块与链接参考定义等块边界）、同段落跨行反引号行内代码、HTML 注释（`<!-- ... -->`，含反斜杠转义）与 Type-1/3/4/5 原始 HTML 块，并内置 **fail-closed 跨围栏 HTML 注释歧义护栏**（凡已开启的 `<!--` 在闭合前吞掉 ```` ``` ```` 或 `~~~`，派发立即报错阻断，0 `nonce` / 0 锁 / 0 宿主调用）；同时强要求可见正文经三脚本同源标题识别规则（支持 0–3 前导空格 ATX/Setext 标题并剥离 `*`/`_`/`` ` `` 强调符）存在**唯一** `##`/`### 进度回写` 节及**唯一**零缩进顶格状态行（缺失、重复节含缩进/加粗/Setext 同名节、缩进状态、重复顶格状态或跨行空状态一律硬阻断）。`allow_rework=True` 仅放行复核打回或待流转状态 **`🔵待收口`、`🟡待复核`、`⛔退回`、`⬜可派`**，严格硬阻断 **`⏳执行中`、`✅已收口`、`🗄️作废`、`🟠待裁定`、`⏸️暂缓`** 及混合/否定状态。
   - **首派严禁 `--parent-fp` 与返修链全链路同卡同区校验**：非返修首派在 `--dry-run`、合同生成、`--confirm-nonce` 及底层执行路径均硬阻断任何 `--parent-fp`（`REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL`）。返修入口（`--dry-run --rework`、`--confirm-nonce`、`--auto-rework`、`--grant-rework` 与原子写账本事务内）全链路回溯验证从 `parent_fp` 到根记录的每个节点：必须同规范工作区、同 `card_key`/`card_id`/`card_path`、状态合法（`success`/`superseded`）、无断链（`REWORK_CHAIN_BROKEN`）、无环（`REWORK_CHAIN_CYCLE`）、缓存 `root_fp` 与回溯根一致（`REWORK_ROOT_MISMATCH`）；绝不信任子节点缓存授权，返修预算严格落盘并读取自验证根记录，轮次计数按 `(workspace, card_key, root_fp)` 全局累计，重传根 `parent_fp` 无法重置额度。
   - **授权预算内免二次 `nonce` 自动返修（`--auto-rework`）**：仅当父派发链已登记用户明确授予的 `--max-rework-rounds <N>` 与/或 `--rework-until <ISO>`（首派写入，或中途用户获批后通过 `--grant-rework --fp <PARENT_FP> --max-rework-rounds N [--rework-until ISO] --reason "<说明>"` 追加登记），且当前仍在轮次上限与截止时间内，方可运行：
     ```bash
     python ~/.mirasim/tools/dispatch_executor.py \
       --workspace "<WORKSPACE_ABS_PATH>" \
       --card T27 \
       --auto-rework --parent-fp <PARENT_FP> \
       --review-report "<REPORT_PATH>" \
       [--rework-note "<返修要点>"] \
       --mode mcp-lock
     ```
     - 若传入 `--review-report` 且省略 `--rework-note`，脚本自动读取复核报告并安全摘取 `## 会出错` 节（至下一非围栏 `## ` 标题，清理控制字符并截断至 `<= 1200` 字）注入新返修窗指令；报告缺失或章节为空时安全降级不崩溃。
     - **严守授权红线**：未授权（`REWORK_UNAUTHORIZED`）、自我授权企图（`REWORK_SELF_AUTH_FORBIDDEN`）、跨卡/跨工作区借用（`REWORK_CARD_MISMATCH` / `REWORK_CHAIN_WORKSPACE_MISMATCH`）、超轮次（`REWORK_ROUND_LIMIT_EXCEEDED`）或超截止时间（`REWORK_DEADLINE_EXCEEDED`）一律返回 `rc=1` 与 `ok=false` 硬阻断；未获授权或超预算时须走 `--dry-run --rework --parent-fp <PARENT_FP>` 生成 `nonce` 等待用户显式确认后再 `--confirm-nonce`。

### 2.2 Windows 映射盘保盘符（`#E20`）、崩溃对账与安全底线

- **保盘符防 UNC 展开（`#E20`）**：区分对外展示路径 `display_path(p, expand_unc=False)` 与内部指纹规范路径 `canonical_path(p)`。默认（不传 `--expand-unc`）在外部 `--cwd`、`mcp_payload.args.workdir` 与提示词中保留 Windows 映射盘符（如 `X:\proj`，避免被静默展开为 `\\server\share\proj` 触发 Agent 拒读）；内部 `fp`、合同防重放与实时会话比对统一用规范路径，并保持对老 `v0.5.4` 合同向下兼容。确需展开符号链接/UNC 时可显式传 `--expand-unc`。
- **查询状态**：`python ~/.mirasim/tools/dispatch_executor.py --status [--card T27]`
- **崩溃对账与孤儿锁回收**：`python ~/.mirasim/tools/dispatch_executor.py --reconcile`
  - 对 `--mode mcp-lock` 的合法脱管持锁记录（`detached_hold=True`）：在 `hold_ttl_sec`（默认 600 s）宽限期内受保护不被误杀；仅当超过 `hold_ttl_sec`（或显式 `--force-reconcile`）且查无匹配会话才回收。
  - `_match_live_session()` 强制校验会话 `workdir` 规范路径一致，按严格优先级匹配：**P1 原始 `clientRef == expected_ref`（不做 `.strip()`，非空但不相等时直接拒配、绝不回退扫文本） > P2 `[dispatch_ref:<ref>]` 词元边界文本匹配 > P3 无 `client_ref` 时的兜底启发式**；若同优先级命中多个不同会话，返回 `ambiguous_live_sessions` 并保持 `pending` 与双锁，绝不盲选。
  - 对常规 `cli` 模式已死或超租约（默认 120 s）记录：单会话命中 → 回填 `sessionKey` 置 `success` 并清锁；确认未建会话 → 置 `failure (reconciled_no_session)` 并清锁；宿主离线不可达 → **保持 `pending` 绝不盲目重开**。同时自动回收无对应 `pending` 记录（含 `superseded` 终态）的僵死 `card_*.lock` / `dispatch_*.lock`。
- **手工作废重派**：`python ~/.mirasim/tools/dispatch_executor.py --void <FP> --reason "<说明>"`（保留 `history` 审计轨迹并清锁）。
- **严禁自动放行交互**：若新会话返回待确认权限/提问（`interactions[]`），脚本**绝不自动替用户批准**，仅向用户报告 `sessionKey` 由人工在窗口确认。

---

## 3. 三轨自动跨家族独立复核与新窗复验（`trigger_review.py`）

执行方收工改卡面状态为 `🟡待复核` 并通过 `check_handoff.py --role executor --card <CARD>` 后，调用：

```bash
python ~/.mirasim/tools/trigger_review.py --workspace "<WORKSPACE_ABS_PATH>" --card <CARD>
```

### 3.1 六道硬门控、动态家族与多来源/换审/复验

1. **状态门控与 T1 多行复核兼容**：先经受控 CommonMark 子集有限状态词法器统一剥离围栏代码块（含引用块内围栏与围栏后块状态复位）、4 空格/Tab 缩进代码块（含 ATX/Setext 标题、分割线、引用块惰性续行、嵌套引用块、引用块空列表项、引用块内缩进/围栏代码块与链接参考定义块边界）、同段落跨行反引号行内代码、Type-1/3/4/5 原始 HTML 块与 HTML 注释（1:1 行对齐），并内置 **fail-closed 跨围栏 HTML 注释歧义护栏**（凡已开启的 `<!--` 在闭合前吞掉 ```` ``` ```` 或 `~~~`，派审立即报错阻断，0 锁 / 0 投递），强制校验可见 Markdown 经三脚本同源标题识别规则（支持 0–3 前导空格 ATX/Setext 标题并剥离 `*`/`_`/`` ` `` 强调符）存在唯一 `##`/`### 进度回写` 章节（任何缩进/加粗/Setext 重复同名节一律计数 `!= 1` 硬阻断）；逐行解析顶格 `- 状态：`（严格为 `🟡待复核`）与 `- 执行方：`；同时原生兼容 T1 多行复核写法（如 `- 复核方（一审）：`、`- 复核方（二审）：`、`- 复核方(R2)：`），不干扰 `- 状态：` / `- 执行方：` 解析并在结果 JSON 输出 `existing_reviewer_rows`。
2. **14 内置家族＋动态 `custom_families`＋v1 括号兼容＋NFKC 规范化＋无括号停顿边界**：
   - 与核心层 `handoff_lib.py`（v0.6.0）1:1 对齐全部 14 个内置家族（`Google`、`Anthropic`、`OpenAI`、`Cognition`、`DeepSeek`、`GLM`/`智谱`、`Moonshot`/`月之暗面`、`Alibaba`/`阿里`、`xAI`、`MiniMax`、`Xiaomi`/`小米`、`Mistral`、`Meta`、`Cohere`）；
   - 全部家族、别名、模型与来源字段统一经 **NFKC 规范化**（拦截全角 `ＵＮＫＮＯＷＮ`/`ＵＮＫ`/`Ｇｏｏｇｌｅ` 等绕过）；向上兼容 v1 括号家族写法（如 `"OpenAI (GPT)"`、`"智谱 (GLM)"`、`"智谱（GLM）"`、`"Anthropic (Claude)"` 在括号内外唯一指向同一合法家族时自动归一化；`"OpenAI (Google)"` / `"OpenAI (UNKNOWN)"` 等冲突或歧义写法一律拒收）；
   - 动态加载并校验 v2 `review-assistants.json` 顶层 `custom_families`（对已有空别名 `[]` 族仅在正则编译阶段跳过而不破坏加载），并合并目标工作区 `<workspace>/handoff_config.json` 的 `custom_families`（最长优先＋`[A-Za-z0-9_]` 词元边界匹配，严格拒收 `UNKNOWN`、空值、分隔符/括号或冲突伪装）；
   - `detect_families()` 加固无括号边界停顿（如 `家族 Google / 开工 2026-12-27`、`家族：Google / 成员快照 runs/s.json`、`家族：Google｜日期：2026-12-27`），在后续元字段关键词处干净止步，不误吞后续无冒号字段为 `UNKNOWN`，同时保留 `Google/Anthropic` 多家族拆分。
3. **快照超集核验**：执行方行含 `/swarm` 或登记 `Swarm快照`/`成员快照` 时，强校验 `declared_exec_fams >= evidence_fams`（未识别模型计 `UNKNOWN` 阻断）。
4. **独立复核提示词门控**：卡面必须存在 `## 📋 独立复核…提示词` 段落。
5. **多线父目录自检**：优先运行 `<ws>/scripts/check_handoff.py`，缺失且父目录存在 `AGENTS.md` + `scripts/check_handoff.py` 时以 `cwd=<ws>` 运行父检查器。
6. **三轨投递＋切源换审＋复验新窗＋投递路由门控＋保盘符（`#E20`）**：
   - **v2 多来源主备切源（`--fallback-source`）与源/模型分离 fail-closed 校验**：应对单一 provider HTTP 429 限流。配置文件加载阶段即对全部主/备条目的 `agent` 与 `model` 强制执行 `forbid_unknown=True` 与零宽 `Cf`/内部空白校验（即使未选中该备选源也提前 fail-closed 阻断）。不传时使用助手主配置 `prompt_fallback`（及其 `source` 标签）；传 `--fallback-source` 或 `--fallback-source next` 切到 `fallbacks[0]`；传 0 基下标（如 `0`、`1`）按位置选；传 provider 名称（如 `direct-api`、`backup-gateway`，不区分大小写）按来源名选（`primary` 回主源）。非主源自动纳入 `fp`，且对主/备条目执行非短路全词元家族核查并读取可选显式 `family` 字段：凡空模型、`UNKNOWN`（含 `@UNKNOWN` / 全角 / 括号包装 / 零宽 `Cf` 变体）、代理/模型标识含内部空白、多家族冲突字符串（如 `deepseek-gateway/gemini-4`）、无法识别且无合法显式 `family` 的模型（含仅网关前缀）、与助手声明家族冲突或与执行方家族集合重叠者，一律 fail-closed 硬阻断。
   - **跨家族换审（`--next-reviewer` / `--exclude-reviewer`）**：`--next-reviewer` 同时跳过默认/卡头主审 `R0` **以及所有与 `R0` 同家族的其他助手**（并在 `selection_reason` 审计记录 `skipped_same_family_as_primary=...`），按 `default_order` 与配置表选择下一位与执行方家族集合严格互斥、非 `UNKNOWN` 且通过主/备源 fail-closed 校验的复核助手；`--exclude-reviewer <id|name|alias>`（可重复或逗号分隔）显式排除指定助手；若无可用异家族助手则硬阻断。
   - **零上下文新窗复验（`--reverify --prev-report <PATH>`）**：二审/复验统一开零上下文干净新窗（杜绝追发旧窗触发跨会话写盘拦截）。两参数互为必需，要求前轮报告文件存在且可读；将前轮报告规范路径与内容 SHA-256 纳入 `fp`（获得独立复验指纹，报告内容变化即得新指纹），并在新窗提示词注入前轮报告展示路径、对照 `## 会出错` 逐项复验及保持冷读客观性的明确指引。
   - **切源/复验投递模式路由门控**：只要启用了 `--fallback-source` 或 `--reverify`，`--mode auto` 自动路由至 **`prompt`** 新窗投递（`auto_routed_to_prompt=True`，0 次 `chat` 调用，严格绑定备选 `agent`/`model`/`effort`/`route`/`assistant`），而显式 `--mode chat` 一律 fail-closed 拒收并返回 `CHAT_MODE_UNSUPPORTED`；未启用 `--fallback-source`/`--reverify` 时，`--mode auto` 维持原有 `chat` 优先＋不可用自动降级 `prompt` 行为。
   - **Mode B 对账修复**：`build_prompt_mode_text()` 首行强制写入 `[review_ref:<client_ref>]`（超长截断时同样保留），Mode B `pending_record` 与终态记录完整落盘 `agent`/`model`/`effort`/`route`/`assistant`/`source`，崩溃后 `--reconcile` 可准确命中。
   - **Windows 映射盘保盘符（`#E20`）**：外部 `--cwd`、`mcp_payload.args.workdir`、提示词与 `--prev-report` 展示路径默认保留盘符（不展开 UNC，可选 `--expand-unc`），内部 `fp` 与 `_match_live_review_session()` `workdir` 比对使用规范路径。
   - **原子防连发与 `--force` 边界**：`status="pending"` 记录无论是否传 `--force` 一律硬阻断返回 `ALREADY_PENDING`（`rc=1`）；`success` 默认返回 `ALREADY_TRIGGERED`（`rc=0`，可 `--force` 重派）；`failure`/`voided` 无需 `--force` 即可重派。

### 3.2 模式 C：主控 MCP 托管可监控复核（`--mode mcp-lock`）与运维命令

1. **门控占锁并生成 MCP 载荷**：
   ```bash
   python ~/.mirasim/tools/trigger_review.py \
     --workspace "<WORKSPACE_ABS_PATH>" \
     --card <CARD> \
     --mode mcp-lock \
     [--fallback-source next] [--next-reviewer] [--reverify --prev-report "<PREV_REPORT>"]
   ```
   抢占 `review_<fp>.lock`（`detached_hold=True`、`hold_ttl_sec=600`）并原子写账本 `pending`，返回 `mcp_payload`（`sessionKey=null` 强制全新冷读窗）。
2. **主控调用 MCP `atom="prompt"` 并落账释锁**：
   ```bash
   python ~/.mirasim/tools/trigger_review.py --commit --fp <FP> --session-key <SESSION_KEY>
   # 若 MCP 调用失败：
   python ~/.mirasim/tools/trigger_review.py --fail --fp <FP> --error "<REASON>"
   ```
3. **状态查询、崩溃对账与作废重派**（均经账本事务锁原子操作，支持 `--state-path` / `--lock-dir` 隔离）：
   - `python ~/.mirasim/tools/trigger_review.py --status [--card <CARD>] [--fp <FP>]`
   - `python ~/.mirasim/tools/trigger_review.py --reconcile [--force-reconcile] [--lease-sec 120]`：损坏账本/非法 schema 严格 fail-closed（绝不误删锁）；宽限期内 `detached_hold` 受保护；按 `workdir` 规范一致 + 原始 `clientRef` 精确相等 > `[review_ref:...]` 文本边界精确匹配，多会话同级命中判 `ambiguous_live_sessions` 保锁；仅回收合法确认的孤儿 `review_*.lock`。
   - `python ~/.mirasim/tools/trigger_review.py --void <FP> --reason "<说明>"`（保留 `history` 审计轨迹，幂等清锁）。

---

## 4. 复核助手、自定义家族与多来源管理（`manage_reviewers.py`）

`manage_reviewers.py` 为纯标准库 CLI，100% 兼容 v1 与 v2 `~/.mirasim/review-assistants.json`，写操作统一采用同目录临时文件 + `fsync` + `os.replace` 原子写盘（`UTF-8 无 BOM + LF`），均支持 `--dry-run` 预演与 `--config <PATH>` / `--catalog-path <PATH>` / `--mirasim-bin <PATH>` 路径注入：

- **只读探测本机模型与多来源（`--discover-models`）**：
  ```bash
  python ~/.mirasim/tools/manage_reviewers.py --discover-models [--agent pi] [--catalog-path ~/.mirasim/magpie-catalog.json]
  ```
  读取 `magpie-catalog.json` 按 `displayName` 聚合模型并展示全部可用 `providers`（标注 `multi_source`），同时尝试只读查询 Mira CLI（`chat assistants list`、`catalog --agent <A>` / `agents`）；catalog 缺失或 Mira CLI 离线时平滑降级返回结构化 JSON，不崩溃。
- **查看已配置复核助手与备选链（`--list-reviewers`）**：
  ```bash
  python ~/.mirasim/tools/manage_reviewers.py --list-reviewers
  ```
- **注册/移除自定义模型家族（`--add-family` / `--remove-family`）**：
  ```bash
  python ~/.mirasim/tools/manage_reviewers.py --add-family LocalLab --aliases locallab,local-llm [--update]
  python ~/.mirasim/tools/manage_reviewers.py --remove-family LocalLab [--dry-run]
  ```
  严格执行 NFKC 规范化与 T1 `handoff_lib.py` 校验口径：拒收空值、空白字符、全角/半角 `UNKNOWN`/保留词、分隔符与括号字符（`+/,|()（）【】` 等）、内置 14 家族名称/别名碰撞及跨自定义家族别名冲突；自动将配置平滑升至 `version: 2` 且写盘时原样保留已有空别名 `{"EmptyFam": []}` 条目不静默丢弃。`--remove-family` 拒删内置 14 家族、缺失家族及仍被任意复核助手或备选来源引用的家族。
- **新增、更新或移除复核助手（`--add-reviewer` / `--remove-reviewer`）**：
  ```bash
  python ~/.mirasim/tools/manage_reviewers.py --add-reviewer rev-local \
    --name LocalRev --family LocalLab --agent pi --model local/llm-v1 \
    [--uid ai-rev-local] [--effort high] [--source primary-gateway] \
    [--aliases rev-local,locallab] [--route own] [--assistant <ASSIST>] \
    [--use-assistant | --no-use-assistant] [--update]
  python ~/.mirasim/tools/manage_reviewers.py --remove-reviewer rev-local [--dry-run]
  ```
  校验非空字段、NFKC 合法性、合法家族（兼容内置 14 家族、精确别名与合法 v1 括号家族写法；自定义家族须先经 `--add-family` 注册）及模型家族一致性（拒收 `UNKNOWN`、多家族冲突、代理/模型含内部空白或与助手家族不匹配的模型）；写盘前对最终别名集合（含自动追加的 `<ID>`/`name` 标识）以及合并后的完整主源 `prompt_fallback` 与全部继承/迁移 `fallbacks[]` 条目统一执行去包装、NFKC、保留词（`@UNKNOWN`、`Cf`、空白）、代理/模型内部空白及与 `trigger_review.py` 一致的模型必填与家族判据——无论 `use_assistant` 是否启用均无条件要求非空有效 `model`（缺失/`null`/空串一律拒写），凡存在脏条目、或无法从模型名自动推断家族却缺少有效显式非 `UNKNOWN` 且匹配助手家族的 `family` 字段，均 fail-closed 拒写且原配置逐字节不变；未传 `--update` 时拒收重复 `<ID>`；使用 `--update` 时完整保留未显式传入的已有可选字段（`effort`、`route`、`assistant`、`use_assistant`、`uid`、`source`、`aliases`、`fallbacks` 及额外自定义键），并按与读取端一致的 v1 `source` 优先级（`prompt_fallback.source` 优先于顶层 `source`）迁移保真不改变主备来源，传 `--no-use-assistant` 可显式关闭 `use_assistant`。`--remove-reviewer` 同步清理 `default_order` 中对应条目。
- **追加、更新或移除备选来源（`--add-fallback` / `--remove-fallback`）**：
  ```bash
  python ~/.mirasim/tools/manage_reviewers.py --add-fallback rev-local \
    --source backup-gateway --agent pi --model backup/llm-v1 \
    [--family LocalLab] [--effort high] [--route own] [--assistant <ASSIST>] \
    [--use-assistant | --no-use-assistant] [--update]
  python ~/.mirasim/tools/manage_reviewers.py --remove-fallback rev-local --source <SOURCE_NAME_OR_INDEX> [--dry-run]
  ```
  `--add-fallback` 强校验目标助手存在及非空 `source`/`agent`/`model`，拒收 NFKC-`UNKNOWN`、多家族冲突或与助手家族冲突的模型，并在原子写盘前对合并后的完整主来源 `prompt_fallback` 与全部继承/同级 `fallbacks[]` 执行与 `trigger_review.py` 一致的模型必填与家族判据及全量复验（无论 `use_assistant` 是否启用均无条件要求非空有效 `model`，凡缺失/`null`/空串、无法自动推断家族且缺少有效显式非 `UNKNOWN` 且匹配助手家族的 `family`，或存在脏条目/非法容器，均 fail-closed 拒写且原配置逐字节不变）；若模型名本身无法自动归类，必须显式传与助手家族一致的 `--family`（否则 fail-closed 拒收；对已有坏备源可通过 `--add-fallback --update --family <FAMILY>` 补齐后修复写盘）；`--update` 保留未传字段。`--remove-fallback` 支持按不区分大小写的来源名或 0 基下标删除备选来源。
- **单向桥接自定义家族至工作区通用配置（`--sync-handoff-config`）**：
  ```bash
  python ~/.mirasim/tools/manage_reviewers.py --sync-handoff-config "<WORKSPACE_ABS_PATH>" [--dry-run]
  ```
  将 `review-assistants.json` 中的 `custom_families` **单向合并**写入 `<WORKSPACE>/handoff_config.json`（保留工作区已有全部键如 `docs_dir`/`cards_dir`/`board_recent_closed`/`a002_ignore_globs`，跳过源侧空别名条目并在输出记录 `skipped_empty_source_families`，写盘后执行回读校验并输出 `verified_readback: true` 与 `target_handoff_config`）；严禁指向技能仓根目录或 `assets/`（命中 `assets/handoff_lib.py` 或 `SKILL.md`＋`assets/协作规矩.md` 时以 `SKILL_REPO_TARGET_FORBIDDEN` 硬阻断），绝不反向修改 `~/.mirasim/` 或通用层 `assets/*.py`。

---

## 5. 工作区级子会话生命周期管理（`manage_sessions.py` · 主控收口标准动作）

> **📌 主控收口标准动作约定**
> 在任务卡处于执行、返修或复核期间（`⬜`/`⏳`/`🟡`/`🔵`/`⛔`/`🟠`/`⏸️`），该卡派生子会话**默认全部保留**（供用户随时查看或按需手动删除）。**仅当主控完成三检并将该卡状态正式置为 `✅已收口`（或 `🗄️作废`）后**，主控应作为收口标准收尾动作，按单卡运行 `manage_sessions.py` 先 `--dry-run` 预演核对、再 `--apply` 彻底清理该卡全部派生子会话，保持侧栏整洁并受 5 道 fail-closed 防误删红线保护。

### 5.1 命令行接口与默认语义

```bash
# 第一步：默认 --dry-run 预演清单（只读，不删除，强制对候选执行 delete-info 核查）
python ~/.mirasim/tools/manage_sessions.py \
  --workspace "<WORKSPACE_ABS_PATH>" \
  --card <CARD> \
  [--current-session <CONTROLLER_SESSION_KEY>]

# 第二步：核对候选与保护清单无误后显式 --apply 彻底删除（默认 --action delete）
python ~/.mirasim/tools/manage_sessions.py \
  --workspace "<WORKSPACE_ABS_PATH>" \
  --card <CARD> \
  --apply [--purge-native]

# 可选：改为归档而非彻底删除（--action archive；与 --purge-native 互斥）
python ~/.mirasim/tools/manage_sessions.py \
  --workspace "<WORKSPACE_ABS_PATH>" \
  --card <CARD> \
  --apply --action archive
```

- **单工作区作用域**：`--workspace <DIR>` 为必填项且严禁为空白或含 NUL 字节（空/空白/非法路径直接输出结构化错误 JSON 并退出，绝不回退当前工作目录）；默认保留 Windows 映射盘符供 `--cwd` 查询（可用 `--expand-unc` 显式展开）。CLI 关闭 `argparse` 长选项前缀缩写（`allow_abbrev=False`），`--apply`、`--purge-native` 等破坏性开关必须全拼。
- **动作与参数**：默认 `--dry-run`（不传 `--apply` 绝不改动任何会话）；默认 `--action delete`（调用 `mirasim ui-cli [--port N] session delete --session <KEY> [--purge-native]`，传 `--purge-native` 可连带清理 agent 本地 transcript）；支持 `--action archive`（调用 `session archive`，与 `--purge-native` 互斥）；支持可重复/逗号分隔 `--card`（如 `--card T1 --card T2`，**仅作范围过滤，绝不绕过在办卡/多卡保护**）、`--state-dir`、`--dispatch-ledger`、`--review-ledger`（自动兼容 `executor-dispatcher-state.json`/`dispatch-ledger.json` 与 `review-dispatcher-state.json`/`review-triggers.json`）与可重复 `--current-session`（与环境变量 `MIRASIM_SESSION_KEY`/`MIRASIM_CURRENT_SESSION` 合并共同受保护，互不覆盖）。
- **防超时、来源范围与并发提速参数**：列表拉取默认采用 `--source all`（查询该工作区全来源会话，完整保留跨来源父引用可见性；旧版过渡参数 `--all-sources` 已统一收归为默认 `--source all`）并使用独立宽松超时 `--list-timeout`（默认 `max(60, --timeout)` 秒，范围 `1–600`）；仅在用户显式指定 `--source managed` 时才附加 `--source managed` 跳过 agent-native transcripts 扫描（不做模糊自动降级，若宿主返回项携带显式 `"source"` 键且其值非 `"managed"`——包括显式 `null`——则以 `source_mismatch` 拦截，且在所有正常与早退审计 JSON 顶层统一输出 `"source"`；注意 `--source managed` 无法看到被宿主过滤隐藏的 native 子会话引用）。单会话操作（`delete-info`/`delete`/`archive`）默认超时 `--timeout 20` 秒（范围 `1–600`），超时在 Windows 上通过 `CREATE_SUSPENDED` 挂起创建→先 `AssignProcessToJobObject` 原子纳管（归组失败即阻断启动）→再 `NtResumeProcess` 放行→超时 `TerminateJobObject`（回退 `taskkill /F /T`）、POSIX 上通过 `killpg` 强杀整棵后代进程树防突破时限；只读 `session delete-info` 探针默认使用线程池并发执行（`--workers 6`，范围 `1–16`，`1` 为串行），仅在只读超时（`rc == 124`）时最多退避重试 1 次（非 124 错误绝不重试）；线程池调度与首轮/最终 worker 内部异常均记入 `errors[]`（`ok: false`、非零退出，保留前序已成功记录）并 fail-closed 保护未完成候选。`--apply` 模式在**逐项**发出每条变更紧前均重新执行实时重验（先单次 `delete-info`、再重拉最新会话列表、最后在全部网络等待结束后重读本地账本与卡面，核验 `phase`/`runState`/`spawnedFrom`/`card`/`reason` 及全部关联账本记录未发生漂移），凡变化、损坏或不可确认者均移入 `protected` 且 0 变更；变更类 `delete`/`archive` 保持按序串行且**绝不自动重试**（因宿主 `ui-cli` 暂不提供服务端原子条件删除，自最后一次只读查询返回至宿主受理变更命令之间仍存在宿主端极小固有非原子窗口，超时结果按未知处理须人工核查）。

### 5.2 硬编码 5 条防误删红线（全链路 Fail-Closed）

> 护栏按固定优先级判定：`malformed_session_entry`（预扫描畸形/重复键）→ `current_session` → `is_parent_session` → `other_workspace` / `malformed_session_entry`（NUL `workdir`）→ `source_mismatch` → `spawned_from_conflict` / `top_level_session` → 红线 2（活跃/未落定/非终态）→ 红线 3（`card_filter_mismatch` 优先于 `open_card_active_session` / `unconfirmable_card_status`）→ 红线 4（worktree）；最终 `protected[]` 与 `candidates[]` 严格按 `raw_sessions` 原始索引顺序回放。

1. **仅限本工作区派生子会话（绝不跨区、绝不删主控与顶层对话）**：会话规范化 `workdir` 必须严格等于目标 `--workspace`（含 NUL 字节或非法路径按 `malformed_session_entry` 拦截；若兼具当前或父会话身份则按前述优先级先行保护）；`sessionKey` 按原值精确校验与匹配（不做 `.strip()` 改写；凡含首尾空白、任意 Unicode `Cc` 控制字符（覆盖 ASCII C0/DEL 及 C1 `U+0080–U+009F`）或以 `-` 开头的选项形态键一律按 `malformed_session_entry` 拦截）；显式 `--source managed` 时若条目自带显式 `"source"` 键且其值非 `"managed"`（含显式 `null`）则以 `source_mismatch` 拦截。**同时保护**环境变量（`MIRASIM_SESSION_KEY`/`MIRASIM_CURRENT_SESSION`）与全部 `--current-session` CLI 参数指定的会话（`current_session`）；父会话引用兼容顶层 `spawnedFrom` 与嵌套 `spawned.from`，**绝不**删除被当前可见列表内任意其他会话 `spawnedFrom` / `spawned.from` 引用的父会话（`is_parent_session`）；若同一会话的 `spawnedFrom` 与 `spawned.from` 均为非空字符串且不一致，或存在畸形非字符串/非 `null` 的 `spawnedFrom`/`spawned.from` 或非对象/非 `null` 的 `spawned`，则**继续保护另一侧全部合法父会话**并以 `spawned_from_conflict` 保护该子会话。**绝对顶层保护**：凡同时缺失 `spawnedFrom` 与 `spawned.from` 的顶层会话，**即使其 `sessionKey`/`clientRef` 出现在派发或复核账本中，也一律严格保护为 `top_level_session`**（若同时为其他会话父项则优先记 `is_parent_session`），绝不纳入删除候选。**严格账本属主绑定**：仅精确 `sessionKey` 或无冲突精确结构化 `clientRef` 可建立可确认账本属主；`preview`/`title` 中的 `[dispatch_ref:...]`/`[review_ref:...]` 文本引文**绝不**视作删除属主，若无确认账本匹配而仅出现文本引文则显式保护为 `quoted_ref_only`（留待人工核实）。
2. **仅限终态且已落定会话**：接受显式终态 `phase` ∈ `{"completed", "incomplete", "failed"}`（在显式终态 `phase` 下，`runState` 缺失、`null` 或空/纯空白字符串视同未设置予以兼容放行），或（适配新版 Mirasim `sessions --full` 对已结束会话省略 `phase` 的真实行为）`phase` 缺失/`null` 且 `runState` 明确为 `{"completed", "incomplete", "failed"}`；`running` 与 `streaming` 仅放行缺失、`null` 或严格布尔 `false`（其余任意值如 `true`/`0`/`{}`/`[]`/`"false"` 一律按 `active_session` 拦截）；`settled` 仅放行缺失、`null` 或严格布尔 `true`（其余任意值如 `false`/`0`/`1`/`"true"`/`"false"` 一律按 `unsettled_session` 拦截）；凡存在活跃/非空非终态/非字符串（非 `null`）`runState`（`active_run_state`/`non_terminal_run_state`）、非空 `interactions`/`pendingInteractions`、显式非终态/非字符串 `phase`、或 `phase` 与 `runState` 均缺失或为空/纯空白，一律 `protected` 拦截。
3. **仅限「确定无用」会话（坏账本/全容器零调用阻断、`--card` 仅缩范围且拒空）**：
   - **账本全容器与记录绑定字段 Fail-Closed 校验（0 次宿主调用）**：在调用宿主 `sessions` / `delete-info` / `delete` 之前，优先读取并校验工作区派发账本与复核账本：拒绝含重复 JSON 键的对象；无论账本文件类型，均对**全部 3 个已知容器键并集**（`triggered`/`records`/`dispatches`）中所有已出现的键强制要求为 JSON 对象（仅 `dict`，数组 `[]`、`null`、字符串、数值等非对象一律 fail-closed 拒收）并全量校验其全部记录、绑定字段类型与 NUL 字节禁令（`workspace`/`workspace_canonical`/`sessionKey`/`client_ref`/`clientRef`/`card_id`/`history` 等均须在按工作区筛选之前完成合法性核验）及合并参与保护；只要任一已存在账本文件无法读取、UTF-8/JSON 解码失败、含重复键或 NUL 字节、顶层或任一已知容器键非对象、或记录/绑定字段类型畸形，立即写入 `errors[]`（`reason="ledger_corrupted"`）并返回 `ok: false`（非零退出码），**阻断一切破坏性操作且 0 次宿主调用**。
   - **卡面词法与可确认性**：解析 `<workspace>` 实时卡面状态（含 `_归档/` 目录；经受控 CommonMark 子集词法器剥离围栏代码块（含引用块内围栏与围栏后块状态复位）、4 空格/Tab 缩进代码块、ATX/Setext 标题、引用块惰性续行/嵌套引用块/引用块空列表项/引用块内缩进与围栏代码块、链接参考定义边界、Type-1/3/4/5 原始 HTML 块、HTML 注释、同段落跨行反引号行内代码与反斜杠转义 `` \` `` / `\<`，并内置 **fail-closed 跨围栏 HTML 注释歧义护栏**——凡已开启的 `<!--` 在闭合前吞掉 ```` ``` ```` 或 `~~~`，立即判定卡面不可确认且 0 删除；强要求经三脚本同源标题识别规则（支持 0–3 前导空格 ATX/Setext 标题并剥离 `*`/`_`/`` ` `` 强调符）存在唯一可见 `##`/`### 进度回写` 节与唯一顶格 `- 状态：`；活记录须精确命中 `✅已收口` 或 `🗄️作废`，活记录卡号缺失、查无卡文件或卡面不可确认时记 `open_card_active_session` 并在 `detail` 标明 `unconfirmable_card_status`）。**废弃/历史记录严禁继承父卡号且须有可确认卡面**：每一条匹配账本记录（包括 `history[]` 中的每一项及 `voided`/`superseded`/`failure`）均须**自带**非空 `card_id`（`history[]` 项绝不从父记录继承 `card_id`）且对应工作区内唯一存在、状态可清晰解析的真实任务卡；废弃/历史记录凡缺失 `card_id`、查无卡文件或卡面不可解析/重名歧义者，一律以 `unconfirmable_card_status` 保护。
   - **全部关联记录均须安全（含多卡关联）**：若会话关联多张卡，必须所有关联卡/记录均已收口/作废或归属卡面可确认的废弃账本记录（`voided`/`superseded`/`failure`）；只要任意关联记录仍挂载在未收口/不可确认状态卡的活跃记录上，一律以 `open_card_active_session` 保护；任何 `pending` 账本记录（`ledger_pending`）或无账本关联会话（`unlinked_session`）一律保护。
   - **显式 `--card <C>` 语义**：显式传入空/纯空白或无有效卡号的 `--card`（如 `--card ""`、`--card ", "`）直接 fail-closed 拒退（`reason="invalid_card_filter"`，退出码 `2`，0 次宿主调用）。有效 `--card <C>` **仅用于缩小本次处理范围**（不匹配 `<C>` 的会话记 `card_filter_mismatch` 跳过），**绝不绕过**在办卡保护、多卡全安全校验、红线 1、2、4——例如对 `🟡待复核` 的 `T2` 传 `--card T2`，或会话同时关联已收口 `T1` 与未收口 `T2` 而传 `--card T1`，均以 `open_card_active_session` 强制保护。
4. **Worktree 100% Fail-Closed 保护（`session delete-info` 并发只读探针 + 列表证据互验 + 逐项变更前实时重验）**：列表接口拒绝含重复 JSON 键、非有限 JSON 数值（`NaN`/`Infinity` 及 `1e999` 等浮点溢出）及错误信封（`ok !== true`、`success !== true` 或非空 `error`）；对每一条通过红线 1–3 的候选（**无论 `--dry-run` 还是 `--apply`**），通过线程池并发（`--workers`，默认 `6`）强制调用 `mirasim ui-cli [--port N] session delete-info --session <KEY>`（仅在超时 `rc == 124` 时最多退避重试 1 次，超时经 Windows `CREATE_SUSPENDED`＋Job Object 原子纳管 / POSIX `killpg` 强杀整棵后代进程树，并按 `raw_sessions` 原始顺序回放结果）并对整段 `stdout` 执行严格防重复键、禁非有限数值的 `json.loads(stdout.strip())` 解析（拒绝含前导非 JSON 文本/日志前缀、重复键或 `NaN`/`Infinity`/`1e999` 溢出的脏输出）：
   - 命令非零退出、含非 JSON 前缀/重复键/非有限数值/非 JSON/非对象或错误载荷（存在 `ok` 且 `ok !== true`、存在 `success` 且 `success !== true` 或非空 `error`）→ `delete_info_failed`（若为首轮或最终 worker 内部异常另记入 `errors[]` 置 `ok: false`）；
   - 凡回执出现 `sessionKey`/`session_key`/`key`/`id` 键（含显式 `null` 或空串 `""`），其值须为非空字符串且与目标 `sessionKey` 精确一致，否则 → `delete_info_session_mismatch`；
   - 必须**显式包含 `worktreePath` 键**且其值严格为 `null` 或空字符串 `""`；缺失键、纯空白字符串或非字符串非 `null` 类型 → `delete_info_inconclusive`；
   - 非空 `worktreePath` 或含 worktree 标记 → `has_worktree`；
   - 若 `sessions` 列表条目自身带 worktree 证据（`worktreePath`/`worktree`/`hasWorktree`/`worktreeBranch` 等）却与空 `delete-info` 冲突 → `worktree_evidence_conflict`；
   - `--apply` 模式在**逐项**发出每条变更紧前先执行单次 `delete-info`、再重拉会话列表、最后在全部网络等待结束后重读本地账本与卡面并校验全量快照稳定（含 `phase`/`runState`/`spawnedFrom`/`card`/`reason` 及全部关联账本记录，`stale_snapshot_changed`），凡变化、损坏或新绑 worktree 者均移入 `protected` 且 0 变更；且**严禁传递 `--remove-worktree`**。
5. **全路径严格 RFC 8259 审计 JSON、宿主正向回执核验与主控收口必检项**：不仅正常执行输出严格无 `NaN`/无溢出浮点的完整 JSON（`allow_nan=False`，含 `ok`、`mode`、`action`、`purge_native`、`source`、`workspace`、`workspace_canonical`、`summary`、`candidates`、`executed`、`protected`、`errors`，其中 `protected[].runState` 与 `candidates[].runState` 均保留 JSON 原值），**全部早退错误**（未知参数、长选项缩写、`--action archive --purge-native`、空/缺失/含 NUL `--workspace`、空/空白 `--card`、非法 `--port`/`--timeout`/`--list-timeout`/`--workers`、损坏账本、缺少 Mirasim CLI、列表失败含 `host_returncode`、线程池及首轮/最终 worker 内部异常等）同样输出含顶层 `source`（解析失败无法确定时显式为 `null`）的合法结构化审计 JSON（`ok: false` 与非零退出码）；`list_sessions` 中畸形条目（非对象、缺失/空白/含首尾空白/Unicode `Cc` 控制字符/`-` 开头 `sessionKey`）或重复 `sessionKey` 全部按原始 `raw_sessions` 下标顺序记入 `protected`（`malformed_session_entry`），同时保留其有效 `spawnedFrom`/`spawned.from` 父会话保护并保持 `scanned == candidates + protected`。在 `--apply` 模式下，即使宿主 `delete`/`archive` 返回退出码 `0`，仍对整段 `stdout` 执行严格防重复键、禁 `NaN`/`Infinity`/浮点溢出的 `json.loads(stdout.strip())` 并核验结构化回执：
   - 凡回执存在 `ok !== true`、`success !== true`、非空 `error`、`deleted === false` 或 `archived === false` 者均记入 `errors[]`（`host_action_failed`）；
   - 回执必须为**严格整段 JSON 非空对象**且包含**明确正向确认字段**（`ok: true`、`success: true`，或当前动作对应的 `deleted: true` / `archived: true`；异动作布尔真如 delete 仅回 `archived: true` 判 `host_action_unconfirmed`）；若回执出现 `sessionKey`/`session_key`/`key`/`id` 键，其值须为与目标精确一致的非空字符串；若出现当前动作字段（delete 时的 `deleted` / archive 时的 `archived`），其值**仅允许为严格布尔 `true` 或与目标精确一致的非空字符串**（显式 `null`、`0`、`1`、`{}`、`[]`、空串或错键一律拦截；真实 Mira 回执 `{"ok": true, "deleted": "<key>"}` 凭 `ok: true` 且 `deleted == <key>` 放行）；凡空输出、含前导非 JSON 文本/重复键/非有限数值、空对象 `{}`、非 JSON/非对象、缺少正向确认，或已出现的通用/动作字段类型非法、为空、显式 `null` 或不一致者，一律记入 `errors[]`（`host_action_unconfirmed`），绝不计入 `executed[]`，并令最终审计返回 `ok: false` 与非零退出码。
   - **主控收口强制前置检查**：执行 `manage_sessions.py --apply` 后、在依据 `executed[]` 判定清理收口之前，主控**必须**先检查审计 JSON 的 `summary.errors` 与 `errors[]` 以及进程退出码——凡 `ok: false`、退出码非零或 `summary.errors > 0`，均表示 fail-closed 早退中止或宿主动作失败/未确认，**绝不可误判为「没有可删除会话」**，必须先排查修复并核实宿主状态后再收口。

---

## 6. `/swarm` 灵活协同、自主选模与三条安全底线

本技能**不限制是否使用 `/swarm`**——无论是用户手动开启，还是由主控经 `dispatch_executor.py --swarm`（确认 `nonce` 后在新窗首行注入 `/swarm ` 自动点亮原生 Swarm 面板）派发，均鼓励按任务特点高效协作，同时优化使用方式并守住三条安全底线：

1. **按需拆分、允许执行方自主选择合适的子代理**：
   - 不强制预拆固定工位，也**不为了用 swarm 而硬拆**：简单或强耦合任务协调者可直接完成或只配 1 个轻量辅助/质检员；可并行或多维度任务再按需拉起 worker；
   - **子代理选模权下放协调者**：未显式传 `--swarm-models` 约束时，允许协调者根据子任务性质从当前宿主 `/swarm` 可用模型池中择优选用合适子代理（例如核心建模/编码/精修用强模型，检索/批量扫描/格式核对用轻量快模型）；若用户显式指定了 `--swarm-models` 集合，则严格在指定集合内选模；
   - **预留异家族复核空间**：跨家族选用子代理时，须注意避让本卡预期的外部独立复核助手家族，避免把可用异家族全部占用导致无法通过跨家族互斥门控。
2. **写隔离底线（防并发踩踏）**：Git 仓库多 worker 并行写优先使用 `workspace:"share"|"branch"`；无 `.git` 的非 Git 工作区仅做只读并行或严格互不相交的文件产出；无论是否 Git 工作区，`STATUS.md` 与任务卡「进度回写」均须由协调者单点独占写入。
3. **收尾 `kill` 前强制落盘脱敏成员快照（透明可审计）**：在 `kill` 任何 worker 之前，调用 `swarm(action="status")` 导出零凭据脱敏 JSON 快照至本卡运行目录，并在卡面执行方行如实登记全部实际参与的模型与家族集合（供 `trigger_review.py` 自动校验快照超集与跨家族互斥，绝不漏报）：
   ```text
   - 执行方：已完成（工具：Antigravity /swarm｜模型：Model-A + Model-B｜家族：【Google+Anthropic】｜Swarm快照：runs/<card>/swarm_status_snapshot.json｜日期：YYYY-MM-DD）
   ```
   最小脱敏 JSON 格式：
   ```json
   {
     "captured_at": "2026-12-04T12:00:00Z",
     "card": "Txx",
     "coordinator_model": "gemini-4-neon-high",
     "members": [
       {"name": "worker-1", "model": "gemini-4-carbon-medium", "family": "Google", "state": "waiting"}
     ]
   }
   ```
4. **内部自检绝不替代外部冷读复核**：Swarm 内部 verifier 共享公共消息板且受协调者调度，仅属执行侧内部质检，**严禁替代外部零上下文、跨家族集合互斥的独立复核**。

---

## 7. 一键部署与复核助手引导（Windows / macOS / Linux）

> **无副作用声明**：更新技能目录（`git pull`）或运行 `upgrade.py` **绝不会**修改你已有的 Mirasim 助手、`setting.json` 或 `~/.mirasim/review-assistants.json`；本扩展完全按需启用，已有助手直接复用即可。

1. **复制脚本至本机 Mirasim 工具目录**（纯 Python 3.10+ 标准库，零第三方依赖；**如已存在 `~/.mirasim/review-assistants.json` 切勿覆盖**）：
   - **macOS / Linux**：
     ```bash
     mkdir -p ~/.mirasim/tools
     cp assets/mirasim/trigger_review.py assets/mirasim/dispatch_executor.py assets/mirasim/manage_reviewers.py assets/mirasim/manage_sessions.py ~/.mirasim/tools/
     [ -f ~/.mirasim/review-assistants.json ] || cp assets/mirasim/review-assistants.example.json ~/.mirasim/review-assistants.json
     ```
   - **Windows (PowerShell)**：
     ```powershell
     New-Item -ItemType Directory -Force "$HOME\.mirasim\tools" | Out-Null
     Copy-Item assets\mirasim\trigger_review.py, assets\mirasim\dispatch_executor.py, assets\mirasim\manage_reviewers.py, assets\mirasim\manage_sessions.py "$HOME\.mirasim\tools\"
     if (-not (Test-Path "$HOME\.mirasim\review-assistants.json")) {
       Copy-Item assets\mirasim\review-assistants.example.json "$HOME\.mirasim\review-assistants.json"
     }
     ```
2. **首次接入复核助手与多来源配置（绝不覆盖或重复创建现有助手）**：
   先执行 `python ~/.mirasim/tools/manage_reviewers.py --discover-models`（只读探测 `magpie-catalog.json` 及本机现有助手与模型目录）：
   - **情况 A（已有 Mirasim 助手）**：无需新建，也不会影响原有助手；直接将与主力执行模型**不同模型家族**的 `id`/`uid`/`name` 及主/备 `prompt_fallback`/`fallbacks[]` 填入 `~/.mirasim/review-assistants.json`（或通过 `manage_reviewers.py --add-reviewer` / `--add-fallback` 管理）；
   - **情况 B（尚未建过任何复核助手，想用模式 A 频道隔离线程）**：在 Mirasim 空间中新建 1–2 个与主力执行模型**异家族**的助手，再运行 `--discover-models` 或 `mirasim ui-cli --port 4970 chat assistants list` 获取 `id`/`uid`/`name` 并录入配置；
   - **情况 C（不想建频道助手，极简模式 B / C）**：不建频道助手也可直接使用——仅配好各复核角色的 `family`、`prompt_fallback` 与可选 `fallbacks[]`，调用 `trigger_review.py` 时用 `--mode prompt` 或 `--mode mcp-lock` 直接开零上下文冷读复核新窗；若注册了私有/自定义家族，再执行 `manage_reviewers.py --sync-handoff-config <YOUR_WORKSPACE>` 单向同步到工作区通用配置即可。
   > 以上配置均保留在本地 `~/.mirasim/review-assistants.json`，**切勿提交到 Git 仓库或同步网盘**。
3. **只读干跑验证**：
   ```bash
   python ~/.mirasim/tools/manage_reviewers.py --list-reviewers
   python ~/.mirasim/tools/trigger_review.py --workspace "<YOUR_WORKSPACE>" --card <CARD> --dry-run
   python ~/.mirasim/tools/dispatch_executor.py --workspace "<YOUR_WORKSPACE>" --card <CARD> --agent <AGENT> --dry-run
   python ~/.mirasim/tools/manage_sessions.py --workspace "<YOUR_WORKSPACE>" --card <CARD>
   ```
4. **首次建/升骨架时的主控全局规则一次轻询问（先查后问，已配静默跳过）**：
   - 当智能体在 Mirasim 环境下首次为项目搭建或升级 `multi-agent-project` 骨架收尾时，先只读检查当前 Agent 的用户全局规则文件（如 `~/.gemini/GEMINI.md`、`~/.claude/CLAUDE.md`、`~/.codex/AGENTS.md`）是否已包含 `manage_sessions.py` 或主控派发/收口约定：
     - **若已配置**：直接静默跳过，不再重复打扰。
     - **若尚未配置**：绝不静默篡改用户全局文件，而是向用户提出轻量三选一：① **写入用户全局规则（推荐，一次配置全机工作区通用）**；② **仅写入当前项目 `AGENTS.md` §5「本项目例外」（只管本项目，不动全局）**；③ **暂不配置，按需手动触发**。
   - 经用户显式同意后，可追加如下脱敏通用 4 条模板（严禁写入任何私人绝对路径或他人助手名）：
     ```markdown
     ## Mirasim 主控协同常规约定（可选）
     1. **开窗派发先确认**：新卡派发先跑 `python ~/.mirasim/tools/dispatch_executor.py --workspace "<WS>" --card <CARD> --agent <AGENT> --dry-run`，向用户展示摘要与 `nonce` 并获批后再 `--confirm-nonce` 开窗；仅在用户明确授予返修预算时才走 `--auto-rework`。
     2. **跨家族独立复核**：任务卡置 `🟡待复核` 并过自检后，调用 `python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card <CARD>` 触发与执行方不同模型家族的零上下文复核。
     3. **`/swarm` 写隔离与留痕**：按需拆分 worker，收尾 `kill` 前落盘脱敏成员快照并在卡面如实登记全部参与家族；内部自检不替代外部独立复核。
     4. **收口后清理派生子会话**：仅当任务卡完成三检并正式置为 `✅已收口` 或 `🗄️作废` 后，主控收尾先跑 `python ~/.mirasim/tools/manage_sessions.py --workspace "<WS>" --card <CARD>` 只读预演核对 `candidates` 与保护清单，确认无误再加 `--apply` 清理该卡派生子会话（在办卡默认保留，未入账历史子会话须先经用户确认）。
     ```
