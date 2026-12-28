# `assets/mirasim/` — Mirasim 宿主可选自动化工具集

> 仅面向 **Mirasim** 用户；非 Mirasim 用户无需安装本目录任何文件，`multi-agent-project` 通用技能仍可完整使用。

## 文件清单

| 文件 | 用途 | 是否提交仓库 |
|:--|:--|:--|
| `trigger_review.py` | 跨工作区三轨自动独立复核派发器（模式 A 频道隔离线程 ＋ 模式 B 新窗 `prompt` 自动兜底 ＋ 模式 C `--mode mcp-lock` 主控 MCP 托管可监控复核；内置 14 家族＋动态 `custom_families`（运行时跨家族别名冲突 fail-closed 阻断）＋v1 括号家族与 `sources[]`/空 `fallbacks[]` 双保险兼容；配置加载阶段即对全部主/备 `agent`/`model` 强制 `forbid_unknown=True` 与零宽 `Cf`/纯空白/内部空白拒收，读/写/投递全链路 NFKC 与源/模型分离校验；受控 CommonMark 子集词法器覆盖围栏代码块、引用块惰性续行/嵌套引用块/空列表项、引用块内缩进与围栏代码块及围栏后块状态复位、4 空格/Tab 缩进代码块、ATX/Setext 标题、链接参考定义边界、同段落跨行反引号行内代码、Type-1/3/4/5 原始 HTML 块、HTML 注释与反斜杠转义，并内置 fail-closed 跨围栏 HTML 注释歧义护栏（开启的 `<!--` 闭合前吞掉 ```` ``` ````/`~~~` 即报错阻断，0 锁）；`--fallback-source`/`--reverify --prev-report` 在 `--mode auto` 下自动路由至 `prompt` 并拒收显式 `--mode chat`；`--next-reviewer` 自动跳过主审及其同家族助手；多行复核记录兼容、Windows 映射盘保盘符与 Mode B `[review_ref:...]` 崩溃对账） | ✅ 开源随仓 |
| `dispatch_executor.py` | 两阶段确认门控的原子幂等新窗口执行派发器（`--dry-run` 128-bit `nonce` / `--confirm-nonce` 核销 / 卡级＋幂等双 `O_EXCL` 锁 / `--mode cli\|mcp-lock` / 返修闭环 `--rework`/`--auto-rework`/`--max-rework-rounds`/`--rework-until`/`--grant-rework`/`--review-report` 放行 `🔵待收口` / 首派严禁 `--parent-fp` 且返修链全链路同卡同区校验与根作用域计数 / 经受控 CommonMark 子集词法器（围栏代码块、引用块惰性续行/嵌套引用块/空列表项、引用块内缩进与围栏代码块及围栏后块状态复位、4 空格/Tab 缩进代码块、ATX/Setext 标题、链接参考定义边界、同段落跨行反引号行内代码、Type-1/3/4/5 原始 HTML 块、HTML 注释与反斜杠转义，含 fail-closed 跨围栏 HTML 注释歧义护栏：开启的 `<!--` 闭合前吞掉 ```` ``` ````/`~~~` 即报错阻断，0 `nonce`/0 锁）剥离非正文并强要求唯一可见 `进度回写` 节 / `newWorktree` 对象 schema / `--swarm` 原生 Swarm 激活 / Windows 映射盘保盘符 / `--status`/`--reconcile`/`--void`） | ✅ 开源随仓 |
| `manage_reviewers.py` | 复核助手与模型来源管理工具（v1/v2 兼容：`--discover-models` 只读探测 `magpie-catalog.json` 与 Mira CLI、`--list-reviewers`、`--add-family`/`--remove-family`、`--add-reviewer`/`--remove-reviewer`（`--update` 保留未传字段并按读取端一致的 v1 `source` 优先级保真迁移 `sources[]` 防被空 `fallbacks[]` 遮蔽＋`--no-use-assistant`）、`--add-fallback`（支持 `--family` 显式声明与强校验）/`--remove-fallback`（按源名或下标）原子写盘并原样保留已有空别名族；`--add-reviewer --update` 与 `--add-fallback` 在原子写盘前对合并后的完整主源 `prompt_fallback` 与全部继承/同级 `fallbacks[]`、最终别名集合（含自动追加标识）统一执行去包装/NFKC/保留词（`@UNKNOWN`、`Cf`、空白）、代理/模型内部空白及与 `trigger_review.py` 一致的模型必填与家族判据——无论 `use_assistant` 是否启用均无条件要求非空有效 `model`，且无法自动推断家族的模型必须带有效显式非 `UNKNOWN` `family`，否则 fail-closed 拒写且原配置逐字节不变；`--sync-handoff-config <WS>` 沿目标祖先路径禁写技能仓根及任意子目录并回读校验单向同步至工作区通用 `handoff_config.json`） | ✅ 开源随仓 |
| `manage_sessions.py` | 工作区级子会话生命周期管理工具（默认 `--dry-run` 预演、显式 `--apply` 执行，默认 `--action delete` 调用 `ui-cli session delete` 并可选 `--purge-native` 或 `--action archive`；全链路 fail-closed 防误删红线：严保无 `spawnedFrom` 顶层会话（即使命中账本亦绝不自动删）、仅 `preview` 引用 `[review_ref]`/`[dispatch_ref]` 绝不触发删除、在筛选前对派发与复核账本中全部 3 个已知容器键并集（`triggered`/`records`/`dispatches`）强制要求为 JSON 对象（`dict`）并全量校验其记录与绑定字段类型（跨文件类型混放非对象容器一律 `ledger_corrupted` 且 0 宿主调用阻断，合法对象亦合并保护）、显式空白 `--card` 拒退、`--card` 仅缩范围绝不绕过在办卡/多卡保护、`history[]` 条目须自带 `card_id` 绝不继承父卡号且无卡号或卡面缺失/不可解析的过期记录一律保护、受控 CommonMark 子集词法器（围栏/引用块惰性续行与嵌套引用块及空列表项/引用块内缩进与围栏代码块及围栏后块状态复位/4 空格缩进代码块/ATX 与 Setext 标题/链接参考定义边界/同段落跨行反引号行内代码/Type-1/3/4/5 HTML 块/HTML 注释/反斜杠转义，内置 fail-closed 跨围栏 HTML 注释歧义护栏：开启的 `<!--` 闭合前吞掉 ```` ``` ````/`~~~` 即标 `unconfirmable_card_status` 且保护 0 删除）解析卡状态、双重当前会话保护、`settled === false` 阻断、`delete-info` 与 `delete`/`archive` 严格执行整段 `json.loads(stdout.strip())`（拒绝前导非 JSON 文本）并要求出现 `sessionKey`/`session_key`/`key`/`id`（含显式 `null` 或 `""`）时必须为与目标一致的非空字符串、`delete-info` 强要求显式 `worktreePath` 为 `null`/`""` 且校验列表冲突、`delete`/`archive` 须返回非空 JSON 正向确认回执（否则记 `host_action_unconfirmed` 进 `errors[]` 且主控收口须先检 `summary.errors`）、所有早退错误均输出结构化审计 JSON，纳入主控收口标准动作） | ✅ 开源随仓 |
| `review-assistants.example.json` | v2 外置复核助手、自定义家族与多来源备选链模板（向下兼容 v1，零私人数据；复制为 `~/.mirasim/review-assistants.json` 后按本机环境修改） | ✅ 开源随仓 |

## 快速安装

- **零依赖**：纯 Python 3.10+ 标准库，兼容 Windows / macOS / Linux，自动探测 `~/.mirasim/bin/mirasim.cmd`（Windows）、`~/.mirasim/bin/mirasim`（macOS / Linux）或 `PATH` 中的 `mirasim`。
- **安装命令**（不改动已有 Mirasim 助手；已有 `review-assistants.json` 时自动跳过、不覆盖）：
  - macOS / Linux:
    ```bash
    mkdir -p ~/.mirasim/tools
    cp trigger_review.py dispatch_executor.py manage_reviewers.py manage_sessions.py ~/.mirasim/tools/
    [ -f ~/.mirasim/review-assistants.json ] || cp review-assistants.example.json ~/.mirasim/review-assistants.json
    ```
  - Windows (PowerShell):
    ```powershell
    New-Item -ItemType Directory -Force "$HOME\.mirasim\tools" | Out-Null
    Copy-Item trigger_review.py, dispatch_executor.py, manage_reviewers.py, manage_sessions.py "$HOME\.mirasim\tools\"
    if (-not (Test-Path "$HOME\.mirasim\review-assistants.json")) {
      Copy-Item review-assistants.example.json "$HOME\.mirasim\review-assistants.json"
    }
    ```
- **复核助手与模型来源探测**：先跑 `python ~/.mirasim/tools/manage_reviewers.py --discover-models`（只读查 `magpie-catalog.json` 与本机 Mirasim 助手/目录）——已有异家族助手直接复用，也可通过 `--add-family` / `--add-reviewer` / `--add-fallback` 维护多来源主备链，再按需用 `--sync-handoff-config <WS>` 单向同步自定义家族到工作区通用配置。

## 常用只读验证与典型用法

```bash
# 1. 运行离线单元测试（纯临时目录 + mock CLI，不发真帖、不开真窗、不动真实账本）
python -B -m pytest -p no:cacheprovider tests/test_mirasim_tools.py -v
# 或直接用标准库 unittest 运行：
python -B tests/test_mirasim_tools.py -v

# 2. 执行派发与授权返修闭环（dispatch_executor.py）
python ~/.mirasim/tools/dispatch_executor.py --workspace "<WS>" --card T1 --agent antigravity [--swarm] [--max-rework-rounds 2] --dry-run
python ~/.mirasim/tools/dispatch_executor.py --workspace "<WS>" --card T1 --confirm-nonce <NONCE> --mode mcp-lock
python ~/.mirasim/tools/dispatch_executor.py --workspace "<WS>" --card T1 --auto-rework --parent-fp <PARENT_FP> --review-report "<REPORT_PATH>" --mode mcp-lock
python ~/.mirasim/tools/dispatch_executor.py --grant-rework --fp <PARENT_FP> --max-rework-rounds 2 --reason "<用户授权说明>"

# 3. 模型来源管理与单向桥接（manage_reviewers.py）
python ~/.mirasim/tools/manage_reviewers.py --discover-models [--agent pi]
python ~/.mirasim/tools/manage_reviewers.py --list-reviewers
python ~/.mirasim/tools/manage_reviewers.py --add-family LocalLab --aliases locallab,local-llm
python ~/.mirasim/tools/manage_reviewers.py --add-reviewer rev-local --name LocalRev --family LocalLab --agent pi --model local/llm-v1 --source primary-gateway
python ~/.mirasim/tools/manage_reviewers.py --add-fallback rev-local --source backup-gateway --agent pi --model backup/llm-v1 [--family LocalLab] --effort high
python ~/.mirasim/tools/manage_reviewers.py --remove-fallback rev-local --source backup-gateway [--dry-run]
python ~/.mirasim/tools/manage_reviewers.py --remove-reviewer rev-local [--dry-run]
python ~/.mirasim/tools/manage_reviewers.py --remove-family LocalLab [--dry-run]
python ~/.mirasim/tools/manage_reviewers.py --sync-handoff-config "<WS>" [--dry-run]

# 4. 跨家族派审、切源换审与零上下文复验（trigger_review.py）
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --dry-run
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --mode mcp-lock
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --mode mcp-lock --fallback-source [next|0|direct-api]
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --mode mcp-lock --next-reviewer [--exclude-reviewer reviewer-code]
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --mode mcp-lock --reverify --prev-report "<PREV_REPORT_PATH>"
python ~/.mirasim/tools/trigger_review.py --commit --fp <FP> --session-key <SESSION_KEY>
python ~/.mirasim/tools/trigger_review.py --status --card T1
python ~/.mirasim/tools/trigger_review.py --reconcile
python ~/.mirasim/tools/trigger_review.py --void <FP> --reason "<说明>"

# 5. 主控收口后清理工作区派生子会话（manage_sessions.py，默认 --dry-run）
python ~/.mirasim/tools/manage_sessions.py --workspace "<WS>" --card T1
python ~/.mirasim/tools/manage_sessions.py --workspace "<WS>" --card T1 --apply [--purge-native]
python ~/.mirasim/tools/manage_sessions.py --workspace "<WS>" --card T1 --apply --action archive
```

完整协议、`/swarm` 灵活协同规范、5 条防误删底线与崩溃对账细则见 `references/mirasim.md`。
