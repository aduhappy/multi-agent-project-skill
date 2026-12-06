# Mirasim 条件激活扩展规范（`multi-agent-project` Optional Host Extension）

> **🔒 宿主条件激活门控（Conditional Activation Gate — 必先检查）**  
> 本文件仅在当前运行环境**明确检测到 Mirasim 宿主**时激活，判定条件（满足任一即可）：
> 1. 当前会话已挂载 `mirasim` MCP 工具（如 `mirasim` / `start_session` / `list_sessions`）；或
> 2. 本机存在 Mirasim CLI 可执行文件：`~/.mirasim/bin/mirasim.cmd`（Windows）、`~/.mirasim/bin/mirasim`（macOS / Linux）或 `PATH` 中的 `mirasim`。
>
> **若处于非 Mirasim 环境**（如 Cursor、Claude Code 独立终端、Codex CLI 独立终端、Windsurf、VS Code Copilot 等）：**请立即忽略并跳过本文件**，严格按通用 `SKILL.md` 与 `协作规矩.md` 手工复制提示词续接，本文件不施加任何额外依赖或约束。

---

## 1. 分层解耦边界

`multi-agent-project` 技能本体（`SKILL.md`、`assets/协作规矩.md`、`assets/check_handoff.py`）保持 100% **软件无关、纯 Markdown + 纯标准库 Python**。本扩展包仅承载 Mirasim 宿主专属的自动化增强能力：

| 能力模块 | 脚本位置（用户本机） | 核心职责 |
|:--|:--|:--|
| **确认后原子开窗派发执行方** | `~/.mirasim/tools/dispatch_executor.py` | 两阶段确认（`--dry-run` 128-bit `nonce`/30 min + 全字段 `contract_sha256`/`contract_hmac` 绑定 → `--confirm-nonce` 核销）、双 `O_EXCL` 锁（卡级锁＋幂等锁）、账本级 `O_EXCL` 事务锁（`<ledger>.lock`）、`--mode cli\|mcp-lock`（脱管持锁 `detached_hold=True` + `hold_ttl_sec` 宽限保护）、`--reconcile` 崩溃与 orphan-lock 回收、`--void` |
| **三轨跨家族自动派审** | `~/.mirasim/tools/trigger_review.py` | 严格 `🟡待复核` 闸门、多线父目录 `../scripts/check_handoff.py` 核验、多家族集合互斥（支持裸斜杠 `Google/Anthropic` 等多分隔符）、`UNKNOWN` 硬阻断、`/swarm` 快照超集核验、账本级 `O_EXCL` 事务锁（`<state_path>.lock`）；支持 **模式 A（频道隔离线程）**、**模式 B（新窗 `prompt` 兜底）** 与 **模式 C（`--mode mcp-lock` 主控 MCP 托管可监控复核，含 `detached_hold` 宽限＋`--commit`/`--fail`/`--status`/`--reconcile`/`--void` 全套运维子命令）** |
| **外置私人助手映射** | `~/.mirasim/review-assistants.json` | 存放每位用户各自的复核助手名称、`uid`、家族与降级 `agent/model/effort`（**严禁提交进公开仓库**；仓库仅提供脱敏模板 `review-assistants.example.json`） |

> ⚠️ **本地状态目录安全提示（必须遵守）**  
> 本工具链写入的本机状态目录（默认 `~/.mirasim/`，以及通过 `--state-dir` / `--state-path` 指定的目录）包含**本地敏感运行时状态**：自动生成的 256-bit 随机签名密钥 `hmac.key`、一次性确认合同 `dispatch-confirmations/<nonce>.json`、私人助手配置 `review-assistants.json`、活跃锁文件 `locks/` 及派发/复核账本。  
> - **严禁**将该目录或其任意子文件同步至云盘（如网盘同步目录）、公共共享文件夹或提交至任何 Git 仓库；  
> - 在 macOS / Linux 下建议将状态目录保持为 `chmod 700`，密钥与确认合同保持为 `chmod 600`（脚本创建 `hmac.key` 与锁文件时默认申请 `0o600`），避免本机未授权进程或同步冲突篡改确认合同或泄露密钥。

---

## 2. 设想一：确认后原子新窗口派发执行方（`dispatch_executor.py`）

严格落实 `协作规矩.md`「主控不替用户私自开窗派发」与操作系统级防并发双开红线：

### 2.1 两阶段标准流程

1. **阶段 1 — 干跑预检与持久化确认契约（默认安全模式，绝不开窗）**
   ```bash
   python ~/.mirasim/tools/dispatch_executor.py \
     --workspace "<WORKSPACE_ABS_PATH>" \
     --card T27 \
     --agent antigravity \
     --model gemini-4-neon \
     --effort high \
     --dry-run
   ```
   - 自动校验：卡面顶格状态为 `⬜可派`（G2）、`agent` 已安装且 `model` 命中 `catalog` 且路由未触碰 `ownOnly`（G3）、非 Git 目录禁止 `--worktree`/`--branch`（G4）。
   - 生成 128-bit 一次性 `nonce`（默认 30 分钟过期），基于本状态目录自动生成的随机 256-bit `hmac.key` 对全字段规范化合同（含 `nonce/issued_at/expires_at/route/branch/worktree/mode/agent/model/effort/card/exec_prompt_sha`）计算 `contract_sha256` 与 `contract_hmac`，原子持久化至 `~/.mirasim/dispatch-confirmations/<nonce>.json`；核销时改任一受保护字段（如延长 `expires_at` 或篡改 `route`）均硬阻断。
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
     脚本先核销一次性 `nonce`（G1，校验 `contract_sha256`＋`contract_hmac`＋全合同字段与实时卡面提示词 SHA，重放/过期/篡改任一字段一律硬阻断），依次以 `os.open(..., O_CREAT | O_EXCL)` 抢占**卡级互斥锁 `card_<card_key>.lock`** 与**幂等锁 `dispatch_<fp>.lock`**（G5），再经账本级 `O_EXCL` 事务锁（`<ledger>.lock`：重读最新磁盘 JSON → 仅合并本条 → `os.replace` → 释锁）原子写账本 `status="pending"`，调用 `mirasim ui-cli prompt`（短指令＋卡绝对路径＋`[dispatch_ref:...]`），落定后再次经账本事务锁流转 `success` 或 `failure` 并释锁。
   - **路径 B（MCP 异步协同模式，`--mode mcp-lock`）**：
     ```bash
     python ~/.mirasim/tools/dispatch_executor.py \
       --workspace "<WORKSPACE_ABS_PATH>" \
       --card T27 \
       --confirm-nonce <32位hex_nonce> \
       --mode mcp-lock
     ```
     脚本占锁写 `pending`（在账本与双锁同时标记 `detached_hold=True` 与宽限 `hold_ttl_sec`，默认 600 s，可用 `--hold-ttl` 调整）并输出 `mcp_payload`（含 `clientRef` 与参数）；主控随即调用 Mirasim MCP `atom="prompt"`（`sessionKey=null`），拿到 `sessionKey` 后调用：
     ```bash
     python ~/.mirasim/tools/dispatch_executor.py --commit --fp <FP> --session-key <SESSION_KEY>
     # 若 MCP 调用失败则运行：
     python ~/.mirasim/tools/dispatch_executor.py --fail --fp <FP> --error "<REASON>"
     ```

### 2.2 崩溃对账、Orphan-Lock 回收与人工安全底线

- **查询状态**：`python ~/.mirasim/tools/dispatch_executor.py --status [--card T27]`
- **崩溃对账与孤儿锁回收**：`python ~/.mirasim/tools/dispatch_executor.py --reconcile`
  - 对 `--mode mcp-lock` 的合法脱管持锁记录（`detached_hold=True`）：在 `hold_ttl_sec`（默认 600 s）宽限期内，即使创建进程已正常退出，也不判死或删除双锁；仅当超过 `hold_ttl_sec`（或显式传 `--force-reconcile`）且查无匹配 live session 才按崩溃回收。
  - 对常规 `cli` 模式进程已死或超租约（默认 120 s）的 `pending` 记录，只读查询 `ui-cli sessions --cwd <ws> --full`：查到已建会话 → 回填 `sessionKey` 置 `success` 并清锁；确认未建会话 → 置 `failure (reconciled_no_session)` 并清锁；宿主离线不可达 → **保持 `pending` 等待人工裁定，绝不盲目重开**。
  - 自动扫描并回收无对应 `pending` 记录的僵死 `card_*.lock` / `dispatch_*.lock`（orphan-lock 回收）。
- **手工作废重派**：`python ~/.mirasim/tools/dispatch_executor.py --void <FP> --reason "<说明>"`（保留 `history` 审计轨迹并清锁，解除同卡互斥后方可重新 `--dry-run`）。
- **严禁自动放行交互**：若新会话返回待确认权限/提问（`interactions[]`），脚本**绝不自动替用户批准**，仅向用户报告 `sessionKey` 由人工在窗口确认。

---

## 3. 三轨自动跨家族独立复核（`trigger_review.py`）

执行方收工改卡面状态为 `🟡待复核` 并通过 `check_handoff.py --role executor --card <CARD>` 后，调用：

```bash
python ~/.mirasim/tools/trigger_review.py --workspace "<WORKSPACE_ABS_PATH>" --card <CARD>
```

### 3.1 六道硬门控与三轨投递

1. **状态门控（围栏＋HTML 注释词法清洗＋严格行级唯一章节限定）**：先经有限状态机统一剥离围栏代码块及单行/多行/跨章节/未闭合 `<!-- ... -->` HTML 注释（围栏内 `<!--` 不触发注释态，且保持 1:1 原始行对齐），再统计可见 Markdown 中全部 `#{2,6} 进度回写` 标题（数量 `!= 1`——含缺失、同级重复或 `## 进度回写` 内嵌套 `### 进度回写`——一律判二义硬阻断）；在唯一章节内逐行解析顶格 `- 状态：` 与 `- 执行方：`（冒号后仅允 `[ \t]*` 严禁跨行吞值，空字段、多行冲突、注释隐藏或节外伪造行一律硬阻断）；状态必须严格为 `🟡待复核`（同时满足 `🟡` 与 `待复核` 且禁止混入 `已收口`/`执行中` 等误导状态）。
2. **多家族集合互斥＋`UNKNOWN` 硬阻断**：`detect_families()` 不短路收集执行方行全部参与家族（完整支持 `家族：【Google+Anthropic】` 与裸斜杠 `家族：Google/Anthropic` 等常见写法）；为空或含 `UNKNOWN` 一律硬阻断。
3. **快照超集核验**：执行方行含 `/swarm` 或显式登记 `Swarm快照` / `成员快照` 时，强制解析快照 JSON，派生机器证据家族集合 `evidence_fams`，强校验 `declared_exec_fams >= evidence_fams`（未识别模型计 `UNKNOWN` 阻断；任何漏报家族阻断）。
4. **独立复核提示词门控**：卡面必须存在 `## 📋 独立复核…提示词` 段落。
5. **多线父目录自检**：优先运行 `<ws>/scripts/check_handoff.py`；缺失且 `<ws.parent>/scripts/check_handoff.py` 与 `<ws.parent>/AGENTS.md` 同时存在时，以 `cwd=<ws>` 运行父目录检查器（彻底消除多线子工作区旁路）。
6. **原子防连发＋三轨投递（`--mode auto|chat|prompt|mcp-lock`，默认 `auto`）**：
   - 先在账本事务锁内校验去重，再抢占 `O_EXCL` 原子锁 `review_<fp>.lock`，所有复核账本写入均经账本级 `O_EXCL` 事务锁（`<state_path>.lock`：重读最新磁盘 JSON → 仅合并本条 → `os.replace` → 释锁），彻底杜绝多卡并发写丢记录；
   - **状态语义与 `--force` 边界（安全增强）**：已有 `status="success"`（含历史无 `status` 键旧账本）默认返回 `ok=true, action="ALREADY_TRIGGERED"`（`rc=0`），可加 `--force` 强制重派；`failure`/`voided` 终态无需 `--force` 即可重派；**凡处于 `status="pending"` 的活跃记录，无论锁文件是否丢失、无论是否传 `--force`，一律无条件硬阻断返回 `ok=false, action="ALREADY_PENDING"`（`rc=1`）**，绝不覆写原 `client_ref` 或 `started_at`（须先经 `--commit`/`--fail`/`--reconcile`/`--void` 结案）；
   - **模式 A（频道隔离线程，主轨）**：在频道新建独立隔离线程（根消息不含 `@`，回复消息 `--thread <seq> --mention <uid>`），保持侧栏干净；
   - **模式 B（新窗 `prompt`，自动兜底）**：当 `--mode auto` 遭遇 `chatOpen refused: unavailable`（如单人界面频道不可用）或显式指定 `--mode prompt` 时，读取 `~/.mirasim/review-assistants.json` 中该复核助手的 `prompt_fallback`（`agent`/`model`/`effort`），调用 `ui-cli prompt --timeout 15000` 直开零上下文冷读复核新窗口并记账；
   - **模式 C（主控 MCP 托管可监控复核，`--mode mcp-lock`）**：与 `dispatch_executor.py --mode mcp-lock` 完全对仗，实现「主控全程可监控＋复核完工自动唤醒主控」的零上下文冷读闭环（细则见 §3.2）。

### 3.2 模式 C：主控 MCP 托管可监控复核（`--mode mcp-lock`）与运维命令

当主控会话已挂载 Mirasim MCP 工具并希望直接跟踪复核窗口进度、完工自动接收通知时，使用三步闭环协议：

1. **门控占锁并生成 MCP 载荷**：
   ```bash
   python ~/.mirasim/tools/trigger_review.py \
     --workspace "<WORKSPACE_ABS_PATH>" \
     --card <CARD> \
     --mode mcp-lock
   ```
   - 严格跑完全部 6 道门控与去重防连发检查；
   - 生成唯一 `client_ref`（`review-<CARD>-<fp[:8]>-<token>`），以 `O_EXCL` 原子抢占 `review_<fp>.lock`（写入 `detached_hold=True`、`hold_ttl_sec` 默认 `600`、`hold_expires_at`、`client_ref`、`fp`、`pid`），并经 `update_ledger_atomic()` 原子落账 `status="pending"`；
   - 向 stdout 输出标准 JSON（含 `action="LOCKED_FOR_MCP"`、`fp`、`client_ref`、`lock_file`、`detached_hold`、`hold_ttl_sec`、`mcp_payload` 与 `commit_hint`/`fail_hint`）；其中 `mcp_payload.args` 从复核助手的 `prompt_fallback`（`agent`/`model`/`effort`/`route`/`assistant`）构建，`sessionKey=null` 强制全新冷读会话，`prompt` 携带 `[review_ref:<client_ref>]` 与完整卡面独立复核提示词。

2. **主控调用 MCP `atom="prompt"` 并落账释锁**：
   主控原样使用 `mcp_payload` 调用 Mirasim MCP `atom="prompt"`，拿到 `sessionKey` 后立刻落账并释放锁：
   ```bash
   python ~/.mirasim/tools/trigger_review.py --commit --fp <FP> --session-key <SESSION_KEY>
   # 若 MCP 调用失败则落账失败并释放锁（随后可重试）：
   python ~/.mirasim/tools/trigger_review.py --fail --fp <FP> --error "<REASON>"
   ```

3. **状态查询、崩溃对账与作废重派（全部经账本事务锁原子操作，支持 `--state-path` / `--lock-dir` 隔离）**：
   - **查询账本与活跃复核锁**：`python ~/.mirasim/tools/trigger_review.py --status [--card <CARD>] [--fp <FP>]`
   - **崩溃对账与孤儿锁回收**：`python ~/.mirasim/tools/trigger_review.py --reconcile [--force-reconcile] [--lease-sec 120]`
     - **损坏/缺失账本与异常锁 fail-closed**：对账与孤儿锁扫描均以 `strict=True` 读取账本；若账本文件存在但 JSON 损坏、schema 非法或不可读，立即输出 `ok=false` 并以非零退出码中止，**严禁删除任何 `review_*.lock`**；若账本文件缺失且 `review_*.lock` 为宽限期内活跃 `detached_hold` 锁，或锁内存在损坏 JSON / 异常字段类型 / 与文件名 `fp` 不一致且无终态账本证明（未传 `--force-reconcile`），同样 fail-closed 保留不按普通死锁误删（缺失账本时标注 `INDETERMINATE_LEDGER_STATE`）；
     - `detached_hold=True` 且未超 `hold_ttl_sec`（默认 600 s）的 `pending` 记录：受保护不被误杀，返回 `detached_hold_active_skipped` 并保留锁；
     - 超 TTL 或非 `detached_hold` 僵死锁：只读查询 `ui-cli sessions --cwd <ws> --full`，按“结构化 `clientRef` 精确相等 > `[review_ref:...]` 文本边界精确匹配”优先级执行（校验 `workdir` 规范路径一致：① 高优先级结构化字段原始字符串严格相等 `clientRef == client_ref`，不做 `.strip()`，带首尾空白或不同 `clientRef` 一律拒配且不回退扫文本，高优先级结构化命中优先于低优先级文本匹配；② 仅在无结构化 `clientRef` 时匹配 `preview`/`title` 完整边界标签 `[review_ref:<client_ref>]` 或严格词边界 token），且同级命中多个不同会话时按 `ambiguous_live_sessions` 保锁不盲收口；单会话命中 → 回填 `sessionKey` 置 `success` 并清锁；确认无会话 → 置 `failure (reconciled_no_session)` 并清锁；宿主不可达 → **保持 `pending` 绝不盲清**；
     - 仅在账本完整合法确认终态/无对应活跃持有，或锁已过 `hold_ttl_sec`/显式 `--force-reconcile` 时，回收孤儿 `review_*.lock`（绝不误碰 `dispatch_*.lock` / `card_*.lock`）。
   - **手工作废重派**：`python ~/.mirasim/tools/trigger_review.py --void <FP> --reason "<说明>"`（原子置 `voided`、完整保留 `history` 审计轨迹并清锁，允许重新触发；若记录已是 `voided`，幂等返回 `ALREADY_VOIDED` 并仍执行一次 best-effort 清锁与回报 `lock_removed`）。

---

## 4. `/swarm` 显式白名单授权与脱敏快照约定

当用户在支持原生 `/swarm` 的宿主中启动蜂群执行任务卡时，必须同时满足四条边界：

1. **显式模型白名单授权**：不得仅写模糊的“允许自主选模”；必须在用户口令或任务卡派发提示词中显式列明允许选用的具体模型白名单（仅限当前宿主 `/swarm` 模型池内可用模型），协调者不得越界选用名单外模型。
2. **收尾 `kill` 前强制落盘脱敏成员快照**：在 `kill` 任何 worker 之前，调用 `swarm(action="status")` 导出零凭据脱敏 JSON 快照至本卡运行目录及备份目录，并在卡面执行方行登记：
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
       {"name": "worker-1", "model": "claude-sonnet-5-5-medium", "family": "Anthropic", "state": "waiting"}
     ]
   }
   ```
3. **非 Git 工作区文件分区铁律**：无 `.git` 的工作区无法使用 `workspace:"share"|"branch"`，`/swarm` 仅限只读并行或严格互不相交的文件产出，且 `STATUS.md` 与任务卡「进度回写」必须由协调者单点独占写入。
4. **内部自检绝不替代冷读复核**：Swarm 内部 verifier 共享公共消息板且受协调者调度，仅属执行侧内部质检，**严禁替代外部零上下文、跨家族集合互斥的独立复核**。

---

## 5. 给朋友的一键部署与复核助手引导（Windows / macOS / Linux）

> **无副作用声明**：更新技能目录（`git pull`）或运行 `upgrade.py` **绝不会**修改你已有的 Mirasim 助手、`setting.json` 或 `~/.mirasim/review-assistants.json`；本扩展完全按需启用，已有助手直接复用即可。

1. **复制脚本至本机 Mirasim 工具目录**（纯 Python 3.10+ 标准库，零第三方依赖；**如已存在 `~/.mirasim/review-assistants.json` 切勿覆盖**）：
   - **macOS / Linux**：
     ```bash
     mkdir -p ~/.mirasim/tools
     cp assets/mirasim/trigger_review.py assets/mirasim/dispatch_executor.py ~/.mirasim/tools/
     [ -f ~/.mirasim/review-assistants.json ] || cp assets/mirasim/review-assistants.example.json ~/.mirasim/review-assistants.json
     ```
   - **Windows (PowerShell)**：
     ```powershell
     New-Item -ItemType Directory -Force "$HOME\.mirasim\tools" | Out-Null
     Copy-Item assets\mirasim\trigger_review.py, assets\mirasim\dispatch_executor.py "$HOME\.mirasim\tools\"
     if (-not (Test-Path "$HOME\.mirasim\review-assistants.json")) {
       Copy-Item assets\mirasim\review-assistants.example.json "$HOME\.mirasim\review-assistants.json"
     }
     ```
2. **首次接入复核助手（AI 引导分流——绝不覆盖或重复创建现有助手）**：
   先执行 `mirasim ui-cli --port 4970 chat assistants list` 与 `mirasim ui-cli --port 4970 catalog --agent <AGENT>` 探测本机现有助手与可用模型：
   - **情况 A（已有 Mirasim 助手）**：无需新建，也不会影响原有助手；直接将现有助手中与你主力执行模型**不同模型家族**的 `id`/`uid`/`name` 及对应 `prompt_fallback`（`agent`/`model`/`effort`）填入 `~/.mirasim/review-assistants.json` 即可；
   - **情况 B（尚未建过任何复核助手，想用模式 A 频道隔离线程）**：在 Mirasim 空间中新建 1–2 个与主力执行模型**异家族**的助手（例如主力用 Gemini 时，建一个 DeepSeek/Claude/SWE/Codex 助手），再跑 `chat assistants list` 把 `id`/`uid`/`name` 填入 `~/.mirasim/review-assistants.json`；
   - **情况 C（不想建频道助手，极简模式 B）**：不建频道助手也可直接使用——仅在 `~/.mirasim/review-assistants.json` 里配好各复核角色的 `family` 与 `prompt_fallback`（`agent`/`model`/`effort`），调用 `trigger_review.py` 时加 `--mode prompt` 直接开冷读复核新窗。
   > 以上配置均保留在本地 `~/.mirasim/review-assistants.json`，**切勿提交到 Git 仓库或同步网盘**。
3. **只读干跑验证**：
   ```bash
   python ~/.mirasim/tools/trigger_review.py --workspace "<YOUR_WORKSPACE>" --card <CARD> --dry-run
   python ~/.mirasim/tools/dispatch_executor.py --workspace "<YOUR_WORKSPACE>" --card <CARD> --agent <AGENT> --dry-run
   ```
