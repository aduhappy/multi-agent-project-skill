# Version notes

## 0.6.1 — 2026-12-28

> **升级速览（给使用者）**：新增第 7 个纯标准库治理脚本 `cloud_drop.py` 与 `check_handoff.py` 的 `A019` 巡检项，打通 **Google Drive 云同步目录 ⇄ 云端沙箱（如 Gemini Web 任务模式）** 的防覆盖回传闭环（云端打单包投递至 `文档/_云端投递/`，本地 `cloud_drop.py apply` 两阶段乐观锁增量合入，检测到基线或并发冲突即停止写盘，提交失败时尝试回滚并报告未恢复路径）；入口模板支持可选 `路径锚点`、任务卡头支持可选 `运行载体` 分流，上游仓库新增 `devtools/pack_gemini_web.py` 一键导出洁净的网页版技能包。既有 `v0.6.0` 项目完全向后兼容，按需运行 `python <技能目录>/assets/upgrade.py <项目根> [--all-lines] --apply` 即可无损分发新脚本与 `v0.6.1` 协作规矩。

### 新增
- **`assets/cloud_drop.py`（云端沙箱单包投递与本地乐观锁合入，纯标准库；单文件写入采用临时文件原子替换）**：
  - `pack`：云端沙箱过完闸门后将新增交付物、锁定非进度回写区哈希的 `card_patch` 及仅含新增四节交接段的 `status_append.md` 打为唯一命名的二进制 `.zip` 投递包（避免云盘接口无法原地覆写正文导致的同名重复文件、双同步盘冲突与自动格式转换，并在打包期前置拦截 `A009`/`A011`/`A017` 及 `成员快照` 违例）。
  - `status` / `apply`（支持单线、`--json` 及多线课题根 `--all-lines`）：两阶段冲突预检（检测到基线或并发冲突即停止写盘）、全字段 64 位 SHA-256 与 ZIP 实体 1:1 双射核验、随包新建 `成员快照` 隔离临时目录物化预检、Zip-Slip/符号链接/受保护治理文件拦截、`路径锚点` 串线拦截、并发乐观锁校验、`STATUS.md` 保持原 CRLF/LF/BOM 与尾部提示块的幂等纯追加、任务卡仅改 `## 进度回写`、自动联动 `sync_board.py`；双通道（外部收件箱 `--drop` 与项目内 `文档/_云端投递/`）统一在全部提交成功后将原包搬入项目 `<cloud_drop_dir>/_已合入/`（保留 `--keep-zip`/`--no-archive` 逃生开关，覆盖备份按 `<drop_id>__bak_*` 按需落盘），以临时文件原子替换写入纯文本台账 `<cloud_drop_dir>/applied_ledger.jsonl`（UTF-8 无 BOM + LF，每行 1 条紧凑 JSON，兼具 `drop_id` 跨收口机器防重放与损坏/重复 fail-closed；提交失败时尝试回滚并报告未恢复路径，原无则删），并在外部 `YYYY-MM-DD` 日期目录搬空且通过软链/联接/根祖先安全守卫后自动 `rmdir` 清理空日期目录、保留上级 `<项目>` 目录。
  - `purge`（收口卸重清理，支持 `--card T<N>` / `--closed` / `--dry-run` / `--apply` / `--json`）：默认只读预览，仅放行确认为 `✅已收口` 或 `🗄️作废` 的任务卡（兼容 `archived_cards_dir` 归档卡），在办卡或无法判定状态一律 `skipped_protected` 硬拒；老项目无台账的旧 `_已合入/` 包先自动回填台账（预览标 `backfill_ledger: true`）并回读复核再删原包；精准清理本卡 `_已合入/*.zip` 与关联 `_覆盖备份/<drop_id>*`（防前缀碰撞与软链/联接），永久保留 `applied_ledger.jsonl`。
  - `inbox`（只读全局扫件，支持 `--inbox` / `--json`）：严格按 `--inbox` > 环境变量 `MAP_CLOUD_INBOX` > `handoff_config.json` 的 `cloud_inbox_dir` 三级优先级定位全局云盘收件箱（皆空返非零并给配置提示），只读扫描全部项目待合入包，损坏 ZIP 标 `INVALID` 不中断扫描，绝不跨项目写盘。
- **`check_handoff.py` 新增 `A019` 提醒项**：自动扫描 `cloud_drop_dir`（默认 `<docs_dir>/_云端投递`）提示待合入云端投递包，并校验在用任务卡可选 `运行载体` 受控枚举（`本地｜云端沙箱｜双端`）；复核报告扫描自动排除 `cloud_drop_dir`。
- **`handoff_lib.py` 配置与解析扩展**：
  - `handoff_config.json` 新增第 10、11 个可选键：`cloud_drop_dir`（含防越界与防覆盖 `docs_dir`/`cards_dir`/`archived_cards_dir` 校验）与 `cloud_inbox_dir`（允许绝对路径与 `~`，拒非字符串/NUL/控制字符/`..` 段）。
  - `parse_card_header` 支持解析可选 `运行载体` 字段与别名归一化；新增 `extract_scope_anchor` 提取入口 `路径锚点`。
- **`devtools/pack_gemini_web.py` & `tests/test_v061_cloud_drive.py`**：支持从上游 Git 仓库一键导出剥离本机专属 `assets/mirasim/`、映射薄指针后缀并通过 7 脚本版本一致性与 A016 哈希核验的网页版技能包；新增涵盖台账防重放与回滚、外部合入搬回项目＋空日期目录清理、`purge` 收口卸重、`inbox` 全局扫件及软链/目录联接/Win32 边界的全量端到端与对抗单测。

### 更新
- **`upgrade.py`**：升级脚本清单纳入 `cloud_drop.py`（共 7 个核心脚本随 `--apply` / `--all-lines` 自动分发）。
- **`assets/mirasim/manage_sessions.py`（新版 Mira 协议兼容、防 20s 超时、并发 `delete-info` 提速与深度 Fail-Closed 加固）**：
  - 兼容新版 Mirasim `sessions --full` 对已结束会话省略 `phase`（改以终态 `runState` 表达）与嵌套 `spawned.from` 父会话字段；对 `spawnedFrom` / `spawned.from` 冲突或畸形字段一律 fail-closed（`spawned_from_conflict`）并保护合法父会话；收紧 `running`/`streaming` 仅放行缺失/`null`/严格布尔 `false`、`settled` 仅放行缺失/`null`/严格布尔 `true`；严格校验原始 `sessionKey`（拒首尾空白、Unicode `Cc` 控制字符含 C1 `U+0080–U+009F`、`-` 开头选项形态）与 NUL 路径，拒绝重复 JSON 键、非有限数值（`NaN`/`Infinity` 及 `1e999` 浮点溢出）、错误信封与非法或错键 `deleted`/`archived` 回执，关闭 argparse 长选项前缀缩写（`allow_abbrev=False`），全路径含 `source` 输出严格 RFC 8259 审计 JSON，并按 `raw_sessions` 原始下标顺序回放且保留 `runState` JSON 原值。
  - 防 20s 超时与提速：默认 `--source all` 保持完整跨来源父引用可见性（显式 `--source managed` 可选跳过 agent-native transcripts 扫描，拒绝宿主返回显式非 `managed` 含 `null` 冲突项且不做模糊自动降级；原过渡参数 `--all-sources` 收归为默认 `--source all`），独立宽松列表超时 `--list-timeout`（默认 `max(60, --timeout)` 秒）与单会话 `--timeout`（默认 20 秒），超时通过 Windows `CREATE_SUSPENDED`＋Job Object 原子纳管（回退 `taskkill /F /T`）/ POSIX `killpg` 强杀整棵后代进程树防突破时限；只读 `session delete-info` 改为线程池并发（`--workers`，默认 6，范围 `1–16`，调度及首轮/最终 worker 内部异常均记入 `errors[]` 置 `ok: false`）并在仅限超时（`rc == 124`）时最多退避重试 1 次；`--apply` 改为**逐项**变更前实时重验（先单次 `delete-info`、再重拉列表、最后重读本地账本与卡面并校验含全部关联记录的全量快照稳定），变更类 `delete`/`archive` 保持按序串行且绝不自动重试。
- **模板与规范文档**：更新 `assets/协作规矩.md`（签算 `v0.6.1` 首行 SHA-256）、`assets/AGENTS.md`、`assets/ROOT_AGENTS.md`、`assets/STATUS.md`、`assets/任务卡_模板.md`、`assets/任务卡_README.md`、`assets/scripts_README.md`、`assets/环境坑.md`、`references/gemini_drive_bridge.md`、`references/advanced.md`、`references/mirasim.md`、`assets/mirasim/README.md` 与 `SKILL.md`。
- **实机缺陷修复与派审韧性改进（`assets/check_handoff.py`、`assets/handoff_lib.py`、`assets/mirasim/manage_sessions.py`、`assets/mirasim/trigger_review.py`）**：
  - `check_handoff.py` / `handoff_lib.py`：`parse_markdown` 升级为单趟 $O(N)$ 围栏与原始 HTML 块（CommonMark Type-1 `pre`/`script`/`style`/`textarea` 及 Type-3/4/5）解析，保留未闭合围栏区间（`is_closed=False`）并收紧闭栏尾仅允 ASCII 空格/Tab（拒 `U+00A0` 假闭栏），并记录未闭合 `<!--` 歧义区间（保留旧卡正文可读性同时在复核方行提取与提示词围栏校验中拒绝采信歧义区内容，`find_prompt_sections_without_fence` 同步优化为单趟线性扫描），防止未闭合围栏、未闭合 HTML 注释或原始 HTML 块泄出假围栏、标题或复核身份；`A005` 增补在用卡每段 `## 📋 ...提示词` 须含至少 1 个已闭合非空围栏代码块校验；`H002` 排除代码与原始 HTML 块后支持 `0–3` 空格缩进的 `> **Scope：line/index**`（保留 4 列/Tab 缩进代码负例），并对未声明 `Scope：line` 的老多线根索引提示补 `Scope：index` 改用 `--scope index`。
  - `handoff_lib.py` / `trigger_review.py`：复核行识别统一兼容受控前缀多轮写法（如 `- 二审复核方：`、`- 终审复核方：`、`- R2 复核方：` 等，联动 `A009`/`A017`/`--role reviewer` 与派审解析，严防误匹配非复核行与节外/注释/代码块/原始 HTML 文本）。
  - `assets/mirasim/manage_sessions.py`：`TERMINAL_PHASES` 纳入 `"done"`（仍严守运行态与 `settled=false` 拦截）；`--apply` 校验回执时先拒绝冲突另一动作字段（删除含 `archived`、归档含 `deleted`）、异键或畸形值再判正向确认，保留纯 `{"ok": true}` 及精确目标键字符串回执 `{"deleted": "<sessionKey>"}` / `{"archived": "<sessionKey>"}` 合法兼容。
  - `assets/mirasim/trigger_review.py`：`--void`/`--fail` 成功 JSON 在保留全部既有顶层键与退出码前提下新增可选 `suggested_recovery` 与结构化参数数组 `suggested_recovery_argv`（最多 2 条脱敏可复用命令；保留字 `primary`/`next`、纯数字、`-` 开头及重名歧义源名自动改用数字索引并在生成前通过 `resolve_delivery_source` 回验选中源与家族，显示命令按目标 shell 做字面量单引号转义防 PowerShell `$env:`/`$var` 展开）；同时 `LOCKED_FOR_MCP` 输出本轮 `client_ref` 与 `lock_token`（`--commit`/`--fail`/`--void` 支持可选 `--client-ref`/`--lock-token` 轮次归属校验并在不匹配时 fail-closed 保留新账与新锁），`--reconcile` 孤儿锁回收、派发主路径结果写回（success/failure，遇新轮次返回 `ROUND_SUPERSEDED`）及异常退出清理 `release_lock_safely` 全部串行于 `<state_path>.lock` 内重读当前记录并核验归属，杜绝同指纹跨轮次误改新账或误删新锁。

- **入口与状态文件防膨胀滑动窗口与分级门控改造（`assets/handoff_lib.py`、`assets/archive_status.py`、`assets/check_handoff.py`、`assets/sync_board.py`、`assets/cloud_drop.py`、`assets/STATUS.md`、`references/advanced.md`）**：
  - `handoff_lib.py`：`HandoffConfig` 新增 5 个向后兼容可选键（`status_keep_blocks=5`、`status_max_bytes=15000`、`status_min_keep_blocks=2`、`auto_archive_on_sync=False`、`a003_strict=True`）并补全范围与严格布尔校验（缺失任意新键的老 `v0.5.4`/`v0.6.0`/`v0.6.1` 配置零报错平滑取默认，且解析捕获超长整数 `ValueError` 与深层嵌套 `RecursionError` 告警回退）；新增 `atomic_write_bytes()`（支持写完刷盘关闭临时文件后紧贴 `os.replace` 前的 `pre_replace_check` 回调，并在 `os.fdopen` 失败时先 `os.close(fd)` 再删 `.tmp` 保证 Windows 零临时文件残留）与内核级进程退出自动释放协同锁 `acquire_status_lock`/`status_lock`（Windows `msvcrt.locking` / POSIX `fcntl.flock` + inode 双验，锁句柄覆盖整个临界区、进程强退 `os._exit` 立即自动释放零死锁）及共享归档事务恢复函数 `reconcile_status_archive_txn`。
  - `archive_status.py`：落地「段数（默认 `--keep 5`）+ UTF-8 字节（新增 `--max-bytes 15000`，`0` 关闭）」双阈无损滑动窗口与 `--min-keep 2` 保底（含 `pinned_arch` 在用卡钉住段在内的归档后保留总段数触及 `min_keep` 即停，运行时夹紧 `<= keep`、绝不滚空、不强删在办卡记录；优先级 `CLI > handoff_config.json > 默认`；按可识别日期稳定选留最新段并保原文顺序，遇无日期/边界同日方向不明 fail-closed 停止提示；跨层 `##`+`###` 分组容器正文仅放唯一一处且落盘前执行非空行 `Counter` 精确守恒校验；与 `cloud_drop.py apply` 共用内核级协同锁覆盖读取→组装→校验→提交，先备妥并刷盘关闭 `STATUS.md` 临时文件再紧贴 `os.replace` 前复验源快照未变；异常处理彻底移除内存布尔标记，严格按磁盘两份文件实际 SHA-256 裁定已提交/回退归档/保留日志待恢复，防中断丢段或半写重试重复追加）。
  - `check_handoff.py`：`A003` 升级为软/硬分级门控（仅 `--scope line` 主控执行，`--role executor/reviewer` 永不阻断；直接采用磁盘字节数 `stat().st_size` 消除带 BOM 老文件 3 字节偏差）：`STATUS > 40,000 B` 或 `AGENTS > 25,000 B` 在 `a003_strict=true` 时判 `❌ FAIL`（`rc=1`）、`false` 时降级 `⚠️ WARN`（`rc=0`）并附精确字节数与一键修复命令；`STATUS/AGENTS > 15,000 B`、任务卡索引 `> 10,000 B`、存在且 `> 20,000 B` 的 `关键数字.md`/`环境坑.md` 均判 `⚠️ WARN`（`rc=0`）。
  - `sync_board.py` + `cloud_drop.py`：`sync_board.py` 新增互斥三态参数 `--auto-archive` / `--no-auto-archive`（优先级 `CLI > auto_archive_on_sync > False`），写入前严格校验 `board` 标记仅位于 `§4` 看板章节内（拒改 `§3`/`§3.5`），仅在任务卡目录存在且有可读任务卡、无错误、无重复卡、无未解析状态卡、无缺失标记跳过目标且写后只读复检一致时才联动归档 `STATUS.md`（缺/空卡目录与无标记老项目保留原有返回码 0 与看板内容不动且禁用本次自动归档，`--check` 严格零写盘）；`sync_project` 新增 `on_before_write` 与 `on_file_written` 回调，`cloud_drop.py apply` 显式传 `auto_archive=False`、持锁前先安全清理/回滚崩溃残留归档事务、全路径（含 `_write_status_under_held_lock`、看板/索引、投递物、任务卡、搬包与台账）在替换前登记原值与预期快照，回滚按磁盘三态指纹逐项核对验真并在状态未知或未恢复时明确报告未恢复。
  - `assets/STATUS.md` 与 `references/advanced.md`：增补「原始事实直传」槽位提示、16 键 `handoff_config.json` 完整说明、`A003` 分级阈值表、`关键数字.md`/`环境坑.md` 冷热分片指南与 `STATUS.md` 内核级协同锁/非协作写入系统限制说明，并重打 `dist/multi-agent-project-gemini-web.zip`（零改动 `SKILL.md` 与 `assets/协作规矩.md`）。

## 0.6.0 — 2026-12-27

> **升级速览（给使用者）**
> - **核心变化**：通用核心层 4 大升级（14 家族补齐＋通用 `custom_families`、原生多行复核记录、百卡级冷热分层架构、防冷读串场模板与实战规则沉淀）**＋** Mirasim 条件激活扩展层 5 大闭环升级（执行返修新窗闭环与 `🔵待收口` 放行、v2 复核助手/模型来源管理与单向桥接、`--reverify` 零上下文新窗复验与切源换审、Windows 映射盘保盘符防 UNC 与 Mode B 对账修复、工作区级派生子会话收口清理）。
> - **架构解耦**：通用核心层保持 **100% 软件无关、零 Mira / `~/.mirasim/` 强依赖**（Cursor / Claude Code / Codex / Gemini CLI / 纯终端开箱即用）；Mirasim 扩展严格收拢于条件激活目录 `assets/mirasim/` 与 `references/mirasim.md`，仅通过 `manage_reviewers.py --sync-handoff-config` 单向桥接通用 `handoff_config.json`。
> - **破坏性变化**：无（`handoff_config.json` 新增 4 键与 `review-assistants.json` v2 字段全为可选，v1 配置与未升级的 `v0.5.4` 老项目零改动仍可正常运行）。
> - **老项目要不要改**：现有 `v0.5.4` 项目零改动不破坏；建议在项目或线级根目录运行 `python <技能目录>/assets/upgrade.py .` 预览后加 `--apply` 自动备份旧件并无损升级 6 个核心脚本与 `v0.6.0` `文档/协作规矩.md`（多线根索引加 `--all-lines`，二次运行严格幂等）；Mirasim 用户可按 `assets/mirasim/README.md` 复制更新 `~/.mirasim/tools/` 下 4 个脚本（保留现有 `review-assistants.json` 不覆盖）。

- **内置 5 大家族补齐 + 通用自定义家族配置（`assets/handoff_lib.py`、`assets/check_handoff.py`）**：
  - `CANONICAL_FAMILIES` 内置补齐 `MiniMax`（`minimax/稀宇/海螺/hailuo/abab`）、`Xiaomi`（`xiaomi/mimo/小米`）、`Mistral`（`mistral/mixtral/codestral/pixtral/ministral`）、`Meta`（`meta-llama/meta/llama`）、`Cohere`（`cohere/command-r`），消除各工作区手工热补分叉。
  - 扩展完全软件无关的 `handoff_config.json`（`HandoffConfig` 扩至 9 键），新增可选 `custom_families`（`dict[str, list[str]]`），支持任意非 Mira 用户配置私有/本地/新厂商家族或给内置家族追加别名；`normalize_family_name` / `extract_card_role_families` / `parse_member_snapshot_families` / `A017` 全链路生效，并落实 `[A-Za-z0-9_]` 词元边界与最长优先匹配、多家族切分符/首尾剥离符/占位符拒收、内置规范名与精确别名键归一化以及内置关键词冲突拦截。
- **原生多行复核记录与 A009 / A017 并集解析（`assets/handoff_lib.py`、`assets/check_handoff.py`、`assets/任务卡_模板.md`）**：
  - `进度回写` 除经典 `- 复核方：` 外原生支持带标签多行写法（如 `- 复核方（一审）：`、`- 复核方（二审）：`、`- 复核方(R2)：`），严格限定在 `进度回写` 节顶格解析防节外与注释伪造。
  - `extract_card_role_families(..., "reviewer")` 对全部复核行取家族并集并做逐行完整性校验（任意行显式 `UNKNOWN` 硬阻断，非占位复核行缺失家族不可被其他已填行静默掩盖，结构化跨家族规则下硬阻断 `A017`）；`A009` 逐行检验 ≤400 字，彻底解决双审/多轮复核撑爆单行的问题。
- **百卡级（100→500+ 卡）冷热分层与降噪（`assets/archive_status.py`、`assets/sync_board.py`、`assets/check_handoff.py`、`assets/handoff_lib.py`）**：
  - `handoff_config.json` 新增 3 个百卡分层可选键：`archived_cards_dir`（默认 `<cards_dir>/_归档`，禁止等于 `cards_dir`、其上级祖先目录或 `docs_dir`）、`board_recent_closed`（默认 `0` 不折叠保持兼容）与 `a002_ignore_globs`（相对 glob 列表精确忽略历史冻结脚本 A002 告警）。
  - `archive_status.py` 新增 `--archive-cards`（默认 `--keep-closed 15`，仅迁 `✅`/`🗄️` 卡至归档目录并生成 `归档索引.md`，绝不误迁未闭合卡，支持 `--dry-run`）与 `--split-decisions`（将超长决策全文表按卷拆分并生成轻量 `决策登记表_活跃索引.md`）。
  - `sync_board.py` 与 `check_handoff.py` 均新增 `--recent-closed N`（优先级：CLI > `board_recent_closed` > `0`），`N > 0` 时展开全部未收口卡 + 最近 N 张已收口卡，更早批次折叠为 1 行汇总指向 `归档索引.md`，配持久化配置或同值参数确保 `A007` 对齐不误报。
  - `check_handoff.py` 默认跳过 `archived_cards_dir` 内归档旧卡与旧报告（提供 `--include-archived` 全量扫描）并落实 `a002_ignore_globs`。
- **防冷读串场模板、实战规则沉淀与文档更新（`assets/任务卡_模板.md`、`assets/协作规矩.md`、`SKILL.md`、`references/advanced.md`、`assets/upgrade.py`）**：
  - `assets/任务卡_模板.md` 将「主控在立项前看过什么」移至卡尾（全部 🔒 节与变更记录之后、派发提示词之前），降低复核方冷读污染，并在 `进度回写` 注明支持多行复核写法。
  - `assets/协作规矩.md` 升至 `v0.6.0` 并刷新正文 SHA-256（保持 100% 自包含且 `≤16 KB`），精炼沉淀多行复核记录、`r2+` 返修必留只读 `*_r1_frozen.json` 清单副本、`STATUS.md` 纯追加防截断护栏、`R3+` 返修收敛裁定线以及百卡分层/通用配置指针；细则与 9 键完整示例下沉 `references/advanced.md`（§14–§16）。
  - `SKILL.md` 保持 `≤15 KB` 并补充 `handoff_config.json` 与百卡冷热分层命令；6 个核心脚本统一升至 `0.6.0`，`upgrade.py --apply` 支持 `v0.5.x → v0.6.0` 无损幂等升级。
- **Mirasim 条件激活扩展层闭环升级（`assets/mirasim/*`、`references/mirasim.md`）**：
  - **执行返修新窗闭环与安全加固（`assets/mirasim/dispatch_executor.py`）**：合入 `--rework`、`--auto-rework`、`--parent-fp`、`--max-rework-rounds`、`--rework-until`、`--grant-rework`、`--review-report`（省略 `--rework-note` 时自动安全摘取 `## 会出错` 并截断至 `<= 1200` 字）与 `--rework-note`；首派全路径严禁 `--parent-fp`（`REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL`），返修链在干跑/确认/自动返修/追加授权与原子写账本事务内全链路校验同卡同区、防断链/环/伪造根缓存并以 `(workspace, card_key, root_fp)` 作用域计数；卡面状态门控经受控 CommonMark 子集词法器（围栏代码块、引用块惰性续行/嵌套引用块/空列表项、引用块内缩进与围栏代码块及围栏后块状态复位、4 空格/Tab 缩进代码块、ATX/Setext 标题、链接参考定义边界、同段落跨行反引号行内代码、Type-1/3/4/5 原始 HTML 块、HTML 注释与反斜杠转义，内置 fail-closed 跨围栏 HTML 注释歧义护栏：开启的 `<!--` 闭合前吞掉 ```` ``` ````/`~~~` 即报错阻断且 0 `nonce`/0 锁）剥离非正文内容并强要求唯一可见 `进度回写` 节与唯一顶格状态行，返修放行 `🔵待收口`/`🟡待复核`/`⛔退回`/`⬜可派` 并硬阻断 `⏳`/`✅`/`🗄️`/`🟠`/`⏸️` 及超轮次/超时/未授权/自我授权企图；修复 `mcp-lock` `newWorktree` 为对象 schema（`{"branch": ...}` / `{}`）；加固 `_match_live_session()` 的规范 `workdir` 校验、原始 `clientRef` 严格相等与多会话歧义保锁（`ambiguous_live_sessions`）。
  - **模型来源管理与 v2 向上兼容配置（`assets/mirasim/manage_reviewers.py`、`assets/mirasim/review-assistants.example.json`）**：升级模板至 v2 Schema（新增 `custom_families`、每助手 `source` 与 `fallbacks[]`，100% 兼容 v1 与合法 v1 括号家族写法）；新增 `manage_reviewers.py` 支持 `--discover-models`（只读聚合 `magpie-catalog.json` 多 provider 来源＋可选 Mira CLI 探测，离线平滑降级）、`--list-reviewers`、`--add-family`/`--remove-family`、`--add-reviewer`/`--remove-reviewer`（`--update` 完整保留未传字段并按与读取端一致的 v1 `source` 优先级保真迁移 `sources[]` 防被空 `fallbacks[]` 遮蔽或主备漂移＋`--no-use-assistant`）、`--add-fallback`（支持显式 `--family` 与 NFKC/多家族强校验）/`--remove-fallback`（按来源名或下标）原子写盘并原样保留已有空别名 `[]` 族；`--add-reviewer --update` 与 `--add-fallback` 在原子写盘前对合并后的完整主源 `prompt_fallback` 与全部继承/同级 `fallbacks[]`、最终别名集合（含自动追加标识）统一执行去包装/NFKC/保留词（`@UNKNOWN`、`Cf`、纯空白）、代理/模型内部空白及与 `trigger_review.py` 一致的模型必填与家族判据——无论 `use_assistant` 是否启用均无条件要求非空有效 `model`（缺失/`null`/空串一律拒写），且凡无法从模型名自动推断家族的模型必须带有效显式非 `UNKNOWN` 且匹配助手家族的 `family`，否则 fail-closed 拒写且原配置逐字节不动；`--sync-handoff-config <WS>` 沿目标路径祖先目录全程禁写技能仓根及任意子目录（`SKILL_REPO_TARGET_FORBIDDEN`）、回读校验 `verified_readback: true`、单向合并 `custom_families` 到目标工作区 `handoff_config.json` 并保留原键。
  - **跨家族派审切源、新窗复验、保盘符与 Mode B 修复（`assets/mirasim/trigger_review.py`）**：内置 14 家族与动态 `custom_families`（合并配置与工作区 `handoff_config.json` 时跨家族别名冲突 fail-closed 阻断，兼容 v1 括号家族写法与 v1 `sources[]`/空 `fallbacks[]` 双保险读取）；配置加载阶段即对全部主/备 `agent`/`model` 强制执行 `forbid_unknown=True` 与零宽格式字符（`Cf`）/纯空白/内部空白拒收，读/写/投递全链路落实 NFKC 规范化（投递值与校验值同口径），源/模型分离非短路全词元校验阻断多家族模型与无显式 `family` 不可识别模型；卡面解析统一采用受控 CommonMark 子集词法器（围栏代码块、引用块惰性续行/嵌套引用块/空列表项、引用块内缩进与围栏代码块及围栏后块状态复位、4 空格/Tab 缩进代码块、ATX/Setext 标题、链接参考定义边界、同段落跨行反引号行内代码、Type-1/3/4/5 原始 HTML 块、HTML 注释与反斜杠转义，内置 fail-closed 跨围栏 HTML 注释歧义护栏：开启的 `<!--` 闭合前吞掉 ```` ``` ````/`~~~` 即报错阻断独立复核且 0 锁）；新增 `--fallback-source`（主备源切换应对 429）、`--next-reviewer`（跳过主审及其同家族助手并严守跨家族互斥）/`--exclude-reviewer` 与 `--reverify --prev-report <path>`（将前轮报告路径/哈希纳入独立 `fp`，零上下文新窗注入复验与冷读指引）；启用 `--fallback-source` 或 `--reverify` 时 `--mode auto` 自动路由至 `prompt` 且显式 `--mode chat` 硬阻断 `CHAT_MODE_UNSUPPORTED`；兼容 T1 多行复核记录；修复 Mode B `build_prompt_mode_text()` 首行 `[review_ref:...]` 注入及 `pending_record` 落盘 `agent/model/effort/source`；加固无括号 `家族 Google / 开工 ...` 停顿边界防误判 `UNKNOWN`；两派发脚本统一拆分 `display_path`（默认保留 Windows 映射盘符 `X:\...`，可选 `--expand-unc`）与 `canonical_path`（内部指纹与对账校验）。
  - **工作区级子会话生命周期管理（`assets/mirasim/manage_sessions.py`、`references/mirasim.md`、`assets/mirasim/README.md`）**：新增单工作区作用域清理脚本并纳入主控收口标准动作（任务卡置 `✅已收口` 后清理派生子会话）；默认 `--dry-run` 预演、显式 `--apply` 执行，默认 `--action delete`（支持 `--purge-native`）并可选 `--action archive`；硬编码 5 条全链路 fail-closed 防误删红线（单区＋严保无 `spawnedFrom` 顶层会话即使命中账本亦绝不自动删＋仅 `preview` 引用 `[review_ref]`/`[dispatch_ref]` 绝不触发删除＋双重当前会话保护、仅限终态且拦截 `settled === false`、在筛选前对派发与复核账本中全部 3 个已知容器键并集（`triggered`/`records`/`dispatches`）强制要求为 JSON 对象（`dict`）并全量校验其记录与绑定字段类型（跨文件类型混放非对象容器一律 `ledger_corrupted` 且零宿主调用阻断，合法对象亦合并保护）、显式空白 `--card` 拒退且 `--card` 仅缩范围绝不绕过在办卡/多卡保护、`history[]` 条目须自带 `card_id` 绝不继承父卡号且无卡号或关联卡面缺失/不可解析的过期记录一律保护并经受控 CommonMark 子集词法器（围栏/引用块惰性续行与嵌套引用块及空列表项/引用块内缩进与围栏代码块及围栏后块状态复位/4 空格缩进代码块/ATX 与 Setext 标题/链接参考定义边界/同段落跨行反引号行内代码/Type-1/3/4/5 HTML 块/HTML 注释/反斜杠转义，内置 fail-closed 跨围栏 HTML 注释歧义护栏：开启的 `<!--` 闭合前吞掉 ```` ``` ````/`~~~` 即标 `unconfirmable_card_status` 且保护 0 删除）校验唯一可见 `进度回写` 终态、`session delete-info` 与 `delete`/`archive` 严格执行整段 `json.loads(stdout.strip())`（拒绝含前导非 JSON 文本）并要求出现的 `sessionKey`/`session_key`/`key`/`id`（含显式 `null` 或 `""`）为与目标一致的非空字符串、`session delete-info` 强要求显式 `worktreePath` 为 `null`/`""` 并校验列表冲突且禁传 `--remove-worktree`、`delete`/`archive` 须返回非空 JSON 正向确认回执（`ok`/`success`/`deleted`/`archived: true`，否则记 `host_action_unconfirmed` 进 `errors[]` 且主控收口须先检 `summary.errors`）、所有早退错误与畸形列表条目均输出完整结构化审计 JSON）。

## 0.5.4 — 2026-12-06

> **升级速览（给使用者）**
> - **核心变化**：修 `upgrade.py` 规矩指针误报并新增多线根索引 `--all-lines` 批量升级与交接草稿；A017 改为卡头结构化 `复核要求：`＋受控枚举硬阻断（自然语言探测降为 `⚠️ WARN`）；`handoff_config.json` 支持可选 `handoff_max_chars`；`协作规矩.md` 就地去重瘦身约 40%（保持自包含）；修订合入跨软件通用的「智能双轨＋逐题决策树对齐」协议（`references/interview.md`、`SKILL.md` 与 `协作规矩.md` §六）。
> - **破坏性变化**：无（原靠纯自然语言声明触发 A017 硬阻断的旧卡降为 `⚠️ WARN`，加 `> 复核要求：跨家族` 即可恢复硬阻断）。
> - **老项目要不要改**：现有任务卡、配置及旧版 `0.5.4` 项目零改动可继续跑（不升级时 A016 仍通过）；按需跑 `upgrade.py --apply`（多线仓在根目录跑 `upgrade.py . --all-lines --apply`）按精确字节自动备份并更新脚本与 `协作规矩.md`。

- **修复 `upgrade.py` 误报并新增多线批量升级与交接草稿（`assets/upgrade.py`）**：
  - 修复无 `## 卡面规矩` 节但索引正文已有 `协作规矩.md` 指针且无疑似旧规矩残留时误报「旧规矩未迁出」的问题（改为判 `already_pointer`）；残留改名旧规矩节或 `谁改卡面哪里` 表格时仍照常告警。
  - 新增 `--all-lines`：在多线课题根索引目录自动解析根 `AGENTS.md` 列出的全部有效工作线，一次性批量预览/升级并输出汇总表（在根索引不加该参数时也会给出提示）。
  - 单线/多线执行 `--apply` 且有实际写入时，末尾自动打印现成的四节式 `STATUS.md` 交接段草稿。
- **A017 结构化字段硬阻断 + 自然语言降级提示（`assets/handoff_lib.py`、`assets/check_handoff.py`、`assets/任务卡_模板.md`）**：
  - 卡头第 3 行新增可选结构化字段 `复核要求：【可选｜独立｜跨家族】`（`CardHeaderInfo.review_requirement`），A005 提示词齐备检查同步识别该字段。
  - A017 的 `❌ FAIL` 硬阻断（`rc=1`）仅由结构化字段（`复核要求：跨家族/独立`、`产物类型` 受控枚举及显式 `成员快照`）触发；无结构化字段时的中文自然语言极性探测补齐双重否定（如“不得跳过/不能不做”）并降级为 `⚠️ WARN` 兜底提示（`rc=0`），不再因中文措辞边界误阻断。
- **可选交接字数阈值与规矩文件瘦身（`assets/handoff_lib.py`、`assets/check_handoff.py`、`assets/协作规矩.md`）**：
  - `handoff_config.json` 开放可选整数字段 `handoff_max_chars`（默认 `800`，有效范围 `200–5000`，非法值告警并回退 `800`），A011 在线级与 `--role` 模式下均按该阈值检查。
  - `assets/协作规矩.md` 保持 100% 项目内自包含与六节固定标题，就地去重压缩约 40% 体积并刷新 `v0.5.4` 首行哈希；六个核心脚本统一升至 `0.5.4`。
- **跨软件通用「智能双轨＋逐题决策树对齐」协议（修订合入 `0.5.4`：`references/interview.md`、`SKILL.md`、`assets/协作规矩.md`）**：
  - 新增纯 Markdown 协议 `references/interview.md`（零绑定客户端内置命令或专有交互接口）：开干前先静默读盘，信息齐备走快路径；模式 A/B1 模糊开题或主控开新 `D-xx` / `写死` 型 🔒 卡遇未决边界时，沿决策树「一次 1 题＋推荐项」逐题对齐（交互提问工具如 `AskUserQuestion` / `ask_question` 仅作可选增强，纯终端/对话客户端自动回落带编号纯文本选项），收敛即停并直落 `AGENTS.md` / `D-xx` / 卡面 🔒 节，不另建访谈文件。
  - `SKILL.md` 在模式 A、模式 B1、核心工作流①及参考文档节接入该协议（全文件维持 `≤15 KB`）；`assets/协作规矩.md` §六新增“模糊需求与写死卡先逐题拍板”条款（保持 100% 自包含、`≤16 KB` 并刷新 `v0.5.4` 正文 `sha256`）。
  - 向下兼容与无损升级：版本号维持 `0.5.4`，既有旧版 `0.5.4` 项目不升级时 `check_handoff.py` 仍 `0` 失败且 `[A016] ✅`；运行 `upgrade.py --apply`（含多线 `--all-lines`）按精确字节比对自动备份旧版并平滑升级 `协作规矩.md`，二次运行幂等。

## 0.5.3 — 2026-12-04

> **升级速览（给使用者）**
> - **核心变化**：A017 支持多家族集合（`Google+Anthropic`）与可选 `成员快照` 核验并升级为红线硬阻断；新增 Mirasim 宿主可选扩展包（原子开窗派发与主控托管 MCP 复核锁）。
> - **破坏性变化**：已收口强复核卡若含 `UNKNOWN` 家族、跨家族重叠或成员快照漏报，A017 改为 `❌ FAIL`（`rc=1`）；历史空家族维持 `⚠️ WARN`。
> - **老项目要不要改**：普通工作区仅需 `upgrade.py --apply` 更新 6 个脚本与 `协作规矩.md`；不用 Mirasim 的项目完全不受扩展包影响。

- **多家族集合解析与可选 `成员快照` 核验（`assets/handoff_lib.py`、`assets/check_handoff.py`）**：
  - 新增 `extract_card_role_families()` 与 `normalize_family_name()`：支持 `+`/`、`/`,`/`/`/`|` 多家族拆分与规范化（未知归一为 `"UNKNOWN"`），保留旧接口向下兼容。
  - 新增 `parse_member_snapshot_families()`：支持执行方行可选 `成员快照：<路径>`（兼容 `子代理快照`/`Swarm快照`），从脱敏 JSON 独立派生执行家族并做超集核验。
  - A017 升级为分级双触发与红线硬阻断：红线违例（`UNKNOWN`、跨家族集合重叠、成员快照缺失/损坏/漏报）返回 `❌ FAIL`（`rc=1`），历史空家族维持 `⚠️ WARN`；加入子句级极性判定防否定/建议措辞误伤。
- **通用协作规矩微增与条件激活路由（`assets/协作规矩.md`、`SKILL.md`、`assets/upgrade.py`）**：
  - `assets/协作规矩.md` 新增“受控开窗派发”与“多模型并行留痕”两项软件无关原则；`SKILL.md` 末尾新增 1 行 Mirasim 条件激活路由指针；`upgrade.py` 改用通用目录扫描且绝不复制子目录。
- **Mirasim 条件激活扩展包增强（`assets/mirasim/trigger_review.py`、`references/mirasim.md`、`assets/mirasim/README.md`）**：
  - `trigger_review.py` 新增模式 C（`--mode mcp-lock`）：严格限定 `## 进度回写` 内单行解析，过 6 道门控后 `O_EXCL` 抢占 `review_<fp>.lock` 并原子写账本 `pending`，输出 `mcp_payload` 供主控调 MCP `prompt` 开零上下文复核窗并自动唤醒。
  - 安全边界：活跃 `pending` 记录无论是否带 `--force` 一律硬阻断返回 `ALREADY_PENDING`（`rc=1`）；历史 `success` 维持 `ALREADY_TRIGGERED`（`rc=0`）并支持 `--force`。
  - 配套原子运维子命令：`--commit`、`--fail`、`--status`、`--reconcile`（损坏账本 fail-closed、宽限期保护、按 `workdir`＋`clientRef` 精确三路对账与孤儿锁回收）、`--void`（留 `history` 并幂等清锁）。

## 0.5.2 — 2026-11-19

- **检查器对齐复核分级与暂缓卡状态（`assets/check_handoff.py` + `assets/handoff_lib.py`）**：
  - 状态集正式纳入 `⏸️暂缓`（`STATE_RE`、`PAUSED`、`_DEFAULT_STATE_WORDS`）：A005、A006、A009 及 `archive_status.py` 在用卡保留逻辑均跳过 `⏸️暂缓` 卡（消除挂起旧卡常驻警告与交接段被永久钉留），A007 与 `sync_board.py` 仍按未收口（`- [ ]`）同步。
  - A005 与 `协作规矩.md` §三复核分级阀门对齐：卡头标 `产物类型：格式整理` 或 `数据与出图` 的在用卡只需具备执行提示词即可通过 A005（独立复核可选）；未标类型及 `分析建模`、`头条数字` 卡仍须同卡具备执行与复核两段提示词。
- **补齐“数对方向偏却拿 PASS”的复核与受众盲区（`assets/协作规矩.md` + `assets/任务卡_模板.md`）**：
  - 激活卡头 `成品给谁看：【内部｜对外】`：`内部` 成品将负面结果与风险置顶暴露短板；`对外` 成品（导师审阅图册、汇报、论文稿）按“主发现与成立尺度 → 适用边界与公平基线并置”组织，不隐瞒负面结果，但不得把内部剥离指标或物理支持度失配的伪对照当作首页头条淹没主证据。
  - 扩充 `## 会出错` 判据：除数值算错、代码漏判与篡改定义外，违背 `AGENTS.md` 北极星与受众定位、把 §3.5 已登记否决事项重新画入/写回主产物，同样计入 `## 会出错` 并判 `NEEDS_FIX`。
  - §六“主控小改”扩为“主控小改与直办”：完全基于已验权威表/结果表重排叙事、版面或制作沟通稿且零新算模型数值的轻量事项（或用户点名主控直办事项），主控可直接办理并执行重开交付物核对与 `STATUS.md` 交接，免套双提示词重卡。
- **遏制决策号通货膨胀与一键归档已取代决策（`assets/archive_status.py` + `assets/协作规矩.md`）**：
  - 明确日常建卡、常规收口、退回返修或版式微调不新开 `D-xx` 决策号（仅新口径、红线、推翻旧结论或关键裁定入 §3.5 表），同步更新 `assets/任务卡_模板.md`。
  - `archive_status.py` 新增 `--archive-decisions`（支持 `--dry-run`）：将 `AGENTS.md` §3.5 表中状态为 `SUPERSEDED` 的旧行原样迁至 `文档/决策记录/决策登记表_已取代归档_至<日期>.md` 并留 `>` 引用，`ACTIVE` 行原样保留。

## 0.5.1 — 2026-11-12

- **看板生成旧卡兼容（`assets/sync_board.py` + `assets/handoff_lib.py`）**：
  - 生成每张卡行时，任务名与依赖按严格优先级取值：`卡头新格式（一级标题＋> 依赖：）` → `现有索引表同卡号行的“任务名”“依赖”` → `卡文件名下划线后部分`。
  - 状态列的符号与状态词始终以卡面“进度回写”为准，现有索引行状态词后面的括号备注（如 `（D-21）`、`（由 T4b 接续）`、含反引号或竖线的备注）原样保留；卡面状态括号说明与索引备注不同时在输出提示指出具体卡号。
  - 取消 30 字任务名截断，生成表格行不做列宽填充对齐；卡号只认“T＋数字＋可选字母后缀”（一级标题首词为 `TODO`、`TIP` 等纯字母词时不当卡号；一级标题卡号与文件名卡号不一致时以文件名为准并提示）。
  - 索引行修复括号断格后列数仍与表头不同时，输出提示具体行号与多/少格数，该行的任务名和依赖改用卡头或文件名兜底（不按位置硬取，不拒写整表）；索引中有但无任何任务卡认领的行（如未建卡占位行或文件列指错行）逐行输出提示，不静默丢弃。
- **可选旧卡卡头回写（`upgrade.py --migrate-card-heads`）**：
  - 默认只预览：逐张列出缺少新卡头的旧卡及拟插入的两行卡头（`> 依赖：…` 与 `> 产物类型：未标注`，取值来源同旧卡兼容优先级）；默认升级流程不调用该操作。注意：状态备注只存在索引表里，回写卡头不带它。
  - 加 `--apply` 时先把原卡备份至 `文档/_作废/升级前_<日期>/`，再紧跟一级标题精确插入两行卡头，保留原文件 BOM 与 LF/CRLF 换行符，卡内其余字节零改动。
- **升级备份 `AGENTS.md` 与决策表迁全文提示（`assets/upgrade.py`）**：
  - `upgrade.py --apply` 在写盘时把 `AGENTS.md` 一并复制进 `文档/_作废/升级前_<日期>/`（只复制备份，绝不修改原 `AGENTS.md`）。
  - 当 `AGENTS.md` 超过 25 KB 且 §3.5 决策登记表为最大节时，手工整理清单新增“按 §3.5 规矩把决策表全文迁到 `文档/决策记录/决策登记表_全文.md`”提示。
- **规矩探测与标记区校验加固**：
  - 疑似规矩节探测关键词补充“规则”“要求”“约束”，并把一级标题（`# …`）纳入扫描。
  - `AGENTS.md` 的 `board` 标记区写盘前与 `cards` 对齐校验内容：标记内若含非看板勾选行（如表格、标题、普通段落或无勾选框列表）拒绝写入并说明原因，A007 同步提示。
  - 升级汇总遇到 `cards` 或 `board` 标记格式有误时，提示运行 `python scripts/sync_board.py --check` 查看具体错误。
  - 卡清单表不在“任务卡清单”节内时，打印提示指明该表实际所在的节名与行号。

## 0.5.0 — 2026-11-11

- **独立协作规矩文件 `assets/协作规矩.md` + 检查项 A016**：
  - 将原 `assets/任务卡_README.md`“卡面规矩”整节、`assets/AGENTS.md` §5 通用铁律（代码归位、收工规矩、复核分级阀门、开跑自证身份、关键测量双源交叉、关键数字单一来源、坏产物退役隔离）及任务卡两段提示词中的通用执行/复核/主控流程，原意不改搬入 `assets/协作规矩.md`（六节固定标题，首行带版本与正文 SHA-256 注释头），原处仅留一行指针。项目特有例外写在 `AGENTS.md` §5“本项目例外”，不直接改规矩文件；检查器新增 A016 提示规矩文件缺失、版本低于脚本或正文被改动。
- **模板大幅瘦身（≤6 KB）+ 检查项 A017**：
  - `assets/任务规划_模板.md` 改名为 `assets/任务卡_模板.md`（≤6 KB），卡头固定三行（`# T<编号> <任务名>`、`> 依赖：…`、`> 产物类型：…　成品给谁看：…`），两段派发提示词各压至 ≤8 行；检查器新增 A017（仅提示）：标“分析建模”“头条数字”的已收口卡复核方家族不能为空，“头条数字”还须与执行方不同家族。
  - `assets/AGENTS.md` 搬走通用铁律后瘦身至 ≤6 KB 且 ≤70 行（章节编号 §1–§7、§3.5、§5.5 不变），§4 预置看板同步标记，§5 保留“不可混用的维度”与“本项目例外”，§6 增加 `文档/协作规矩.md` 与 `文档/关键数字.md` 指针。
- **看板自动生成 `assets/sync_board.py`**：
  - 从 `文档/任务卡/*.md` 读取卡头与“进度回写”状态行，按卡号自然序重写 `AGENTS.md` §4 `<!-- board:start -->`…`<!-- board:end -->` 与任务卡索引 `<!-- cards:start -->`…`<!-- cards:end -->`（任务名超 30 字截断，旧卡自动退回文件名卡号与一级标题）；标记外内容逐字节不动，无标记不写盘并提示加标记。支持 `--check`；有标记时检查器 A007 自动调用它比对，无标记时 A007 保持 0.4.2 行为。
- **已有项目一键升级 `assets/upgrade.py`（`SKILL.md` 新增模式 C）**：
  - 默认只读预览，`--apply` 写盘前先把旧文件备份到 `文档/_作废/升级前_<日期>/`，自动完成四件事：更新 `scripts/` 下技能脚本、写入 `文档/协作规矩.md`、将索引旧“卡面规矩”原样移存 `文档/_作废/卡面规矩_旧.md` 并留指针、在索引卡清单表外加 `cards` 标记。绝不写入 `AGENTS.md`、已有任务卡、`STATUS.md`，仅打印 `AGENTS.md` 手工整理清单；重复运行幂等无改动。
- **新模板、指纹脚本、仓库换行规范与解析加固**：
  - 新增 `assets/关键数字.md` 与 `assets/对外名称对照.md`（规矩文件“权威层”统一指 `文档/关键数字.md` 与 §3.5 决策登记表；检查器新增 A018 仅提示两表是否存在）。
  - 新增纯标准库脚本 `assets/fingerprint.py`（`snapshot` 记目录/文件 SHA-256 到 JSON，`compare` 列出新增、删除、改动）。
  - 仓库新增 `.gitattributes` 统一 `*.py`、`*.md` 为 `eol=lf`。
  - 解析与配置健壮性加固：标题含“归档”二字的真实交接（如 `## Handoff（…，T5 归档整理）`）不再被排除；最新交接日期改为逐段按“标题优先、无则正文”求日期后再取最大；`handoff_config.json` 拒绝绝对路径与 `..` 越界路径并提示；缺库提示收窄为仅 `handoff_lib` 模块缺失时触发，不掩盖内部异常。

### 从 0.4.x 升级

1. 在项目或线级根目录先预览：`python <技能目录>/assets/upgrade.py .`（不写盘，查看变更项与 `AGENTS.md` 手工清单）。
2. 核对无误后执行：`python <技能目录>/assets/upgrade.py . --apply`（自动备份被替换文件到 `文档/_作废/升级前_<日期>/`，更新 `scripts/` 六个脚本、放入 `文档/协作规矩.md`、迁存旧“卡面规矩”并为索引表加 `cards` 标记；不触碰 `AGENTS.md`、已有任务卡、`STATUS.md`）。
3. 按需复制 `assets/关键数字.md`、`assets/对外名称对照.md` 到 `文档/`；按 `upgrade.py` 打印的清单手工删去 `AGENTS.md` §5 与 `文档/协作规矩.md` 重复的通用条目、补上 `### 本项目例外`；若需自动同步 §4 看板，在 §4 列表上下手工加上 `<!-- board:start -->` 与 `<!-- board:end -->` 后运行 `python scripts/sync_board.py`，最后跑 `python scripts/check_handoff.py --scope line` 验证。

## 0.4.2 — 2026-11-11

- **共享块级解析模块 `assets/handoff_lib.py`（`0.4.2`，纯标准库）**：
  - 将 `check_handoff.py` 与 `archive_status.py` 的 Markdown 解析统一收拢到 `handoff_lib.py`（先切块再判断：标题、列表项含续行、表格行、围栏代码块、缩进代码块、HTML 注释、普通段落及行内反引号代码标注；未闭合 `<!--` 与未闭合围栏按普通文字处理，不吞后续内容）。三个脚本一并复制到项目 `scripts/`，缺少 `handoff_lib.py` 时退出码 2 并给出复制提示。
- **新能力（约定 3–5）**：
  - **`--role`**：`check_handoff.py` 新增 `--role controller|executor|reviewer` 与 `--card T<卡号>`；`executor`/`reviewer` 模式跳过 `AGENTS.md` 全部检查，仅查 `STATUS.md` 非模板、最近交接段四节齐且 ≤800 字，配 `--card` 时再查该卡状态行、对应角色工具/模型/家族留痕及进度回写每行 ≤400 字。
  - **目录名可配置**：支持项目根放置 `handoff_config.json`（键：`docs_dir`、`cards_dir`、`index_file`、`review_dirs`），两脚本统一读取；缺文件用默认值，非法键或损坏 JSON 打印提示并回退默认值。
  - **归档保留在用卡交接段**：`archive_status.py` 发现待归档交接段标题含在用卡（状态非 `✅`/`🗄️`）卡号时保留该段、不占 `--keep` 名额，并在输出注明因此多留的段数。
- **解析与检查细节修正（V1–V9）**：
  - **V1**：行内反引号里的 `<!--`、空注释 `<!-->`/`<!--->` 及未闭合 `<!--` 不再吞掉后续状态行与正文。
  - **V2**：模板残留裸占位句（如 `例 T3 进行中（2026-06-15）`）中的示例日期不参与 §3 与 TL;DR 取数。
  - **V3**：`STATUS.md` 中被 `<!-- -->` 注释掉的交接标题不计入交接段，检查器与归档脚本口径一致。
  - **V4**：H006 在无交接段时的兜底日期仅从 `STATUS.md` 正文提取（不取非交接小节标题中的日期），并在说明中标注兜底来源。
  - **V5**：任务卡 `### 进度回写` 三级标题同样识别。
  - **V6**：卡号比对不分大小写；多张任务卡文件名卡号重复时在 A007 点名具体文件。
  - **V7**：任务卡目录内文件名含“复核”的文件不再按任务卡检查，改为在 A015 提示“复核报告放错目录”。
  - **V8**：`AGENTS.md` 出现多张决策登记表时在 A013 提示，并对全部表检查重复 ID 与取代链。
  - **V9**：A002 同时识别数字成员与元组字面量（如 `YEARS = [2019, 2020]`），文档字符串写明适用范围（只看列表、集合、元组字面量）。

## 0.4.1 — 2026-11-11

- **检查器 `assets/check_handoff.py`（`0.4.1`，新增 `--version`）**：
  - **A1**：`assets/AGENTS.md` §4 示例行改用不撞真实卡且不预勾的 `Tx`/`Ty`/`Tz`；看板仅含模板占位行时，H008 不算“有任务行”、A004 不算“已勾一项”。
  - **A2**：H005 仅在交接标题、“现状”行、交接字段等模板位置残留占位符时判未填，正文与代码块中引用字面 `YYYY-MM-DD` 不再误阻断；失败说明写明具体缺项。
  - **A3**：H003 改为对比 `AGENTS.md` §3 日期与 `STATUS.md` 最新交接日期（有比 §3 新超 N 天的交接而 §3 未跟上才失败；`STATUS.md` 无交接时退回与今天比），项目停工超 7 天进门不再误败。
  - **A4**：A006、A009、A012 均跳过已收口（`✅`）与作废（`🗄️`）卡（A012 按报告文件名前缀匹配对应卡，无对应卡照查），通过说明列出跳过数量。
  - **A5**：A002 自动排除 `*_COLORS` / `*_PALETTES` 等显示与配色常量及全十六进制色值字典/列表，并支持 `# noqa: A002` 行内豁免；口径集合常量漂移照报。
  - **A6**：A011 扩展为检查最近 5 段交接（不足 5 段查全部），逐段列出超 800 字或缺四节的标题。
  - **A7**：新增提示项 A013，核查 §3.5 决策登记表无重复 ID 且 `ACTIVE`/`SUPERSEDED` 双向取代链自洽（被取代旧决策已迁出表外不报）。
  - **A8**：新增提示项 A014，按节统计 `AGENTS.md` 剩余 `【待填】` 数量，§5“不可混用的维度”未填单独点名。
  - **A9**：新增提示项 A015，缺失 `文档/任务卡/` 或 0 张任务卡时明确提示卡类检查（A005–A009）未执行。
  - **A10**：结尾汇总区分阻断失败数与提示条数（如 `0 项失败，N 条提示。`），有提示时不再笼统显示“全部通过”。
  - **交接标题、卡面状态与日期解析加固**：`##` 与 `###` 交接标题各自独立成段并取所有交接标题最新日期（检查器与归档脚本一致，`####` 及更深的标题不算交接段）；**行为变更说明**：裸写 `## 交回`（无 `T<卡号>+日期` 且不以日期开头）不再算交接段（避免 `## 交回说明` 等普通说明节被误判，`## T13c 交回（2026-11-11）` 或以日期开头的标题仍正常识别）；读任务卡“进度回写”的“状态：”行前先剥离围栏代码块与 `<!-- -->` 注释（含多行），再只认行首顶格状态行（缩进的一律不算，容许冒号前空格与无列表符；规矩写明“状态行顶格写”），状态仍无法解析时在 A007 等提示中点名；交接日期兼容 `YYYY/MM/DD`、`YYYY.MM.DD`、`YYYY年MM月DD日` 并细化 H005/H006 失败说明；§3（含 `## 3` 标题行）与 TL;DR 提取日期时按占位片段剔除 `【待填…】` 等括号占位与字面 `YYYY-MM-DD`（保留同行的真实日期），§3 全为占位时提示“§3 还是模板占位”；A013 决策 ID 归一化比对（`D38` ↔ `D-38`）；索引模板 A011 表述同步为“最近 5 段”；测试子进程统一显式 UTF-8。
- **归档脚本 `assets/archive_status.py`（`0.4.1`，新增 `--version`）**：
  - **B1 & 归档守恒**：检测并保持原文件换行符（LF 或 CRLF），新建归档文件与 `STATUS.md` 一致，Windows 下归档不再把 LF 改写成 CRLF；被归档段前面的非交接小节和散文字随被归档段一并迁入归档文件（归档前后所有非空行守恒）；同步支持 `##`/`###` 交接段（`####` 及更深不算）与多种日期标题格式。
- **模板与文档**：
  - **C1**：`assets/AGENTS.md` §5 论文结论/头条数字复核口径统一为“必须跨模型家族独立复核”。
  - **C2**：重写 `references/example_filled_AGENTS.md`，补齐 `Scope: line`、§3.5 决策登记表、跨家族复核阀门与 `文档/任务卡/`。
  - **C3**：精简 `README.md`，删去重复维护的板块/骨架/十条硬要求长清单与未定义的 `进度日志.md`，统一链接到 `SKILL.md`。
  - **C4**：`SKILL.md` frontmatter `description` 末尾补入不适用场景，全文件保持 ≤15KB。
  - **C5**：`assets/CLAUDE.md` 在保留说明句基础上新增 `@AGENTS.md` 原生导入；`README.md` 兼容表按官方文档补齐 GitHub Copilot CLI 发现规则。
  - **C6**：`assets/STATUS.md` 移除与 TL;DR 重复的“现状一屏”块，检查器与归档脚本兼容新旧两种 `STATUS.md`。
  - **C7**：`assets/任务卡_README.md` 新增分阶段交回规矩（交样张保留 `⏳执行中` 并注“样张待主控看”，不改 `🟡待复核`）。
  - **C8**：清理 6 个未维护英文占位文件（`SKILL.en.md` 及 `assets/` 下 5 个英文模板），将 `README.en.md` 改写为精简英文导览（≤60 行）。
- **仓库与测试**：
  - **D1–D3**：新增 GitHub Actions 三平台（Ubuntu / macOS / Windows）测试工作流；两个脚本与测试入口设置 `sys.dont_write_bytecode = True`，运行测试不在 `assets/` 留 `__pycache__`；`tests/test_skill.py` 为全部 22 条改动补齐含真实项目写法的回归测试。

## 0.4.0 — 2026-11-10

- 新增 `assets/archive_status.py`：一键保留 `STATUS.md` 最近 N 段（默认 10）交接与 `AGENTS.md` §3 最近 5 条快照，其余原样迁入 `文档/*_归档_至<日期>.md` 并在入口留 `>` 引用；`check_handoff.py` A003 超限时区分 `STATUS` 超限（跑 `archive_status.py`）与 `AGENTS` 超限（多半在 §3.5 决策表，按规矩迁全文）。
- `assets/STATUS.md` 交接段改为“谁做的”一行＋四节（`改了什么 / 怎么验证的 / 没做什么 / 不确定处`），整段 ≤800 字；`check_handoff.py` 新增 A011（最新交接段 ≤800 字且四节齐）、A012（复核报告末尾单独一行 `PASS` 或 `NEEDS_FIX`），A006 超 15KB 时列出最大三节与字节数；全部新检查只提示不阻断。
- `check_handoff.py` 修正三处误报/漏检：A007 支持 §4 一行合并多卡并按各卡内联状态符号逐卡比对（含 `T12a/b` 斜杠简写与依赖括号屏蔽）；A005 跳过已收口（`✅`）与作废（`🗄️`）卡，只查在用卡提示词；H004 只将模板原样占位（`【待填】`、未改模板句、空值行）判为未填，不再误杀正文里的“例：”“e.g.”“TODO”；`assets/任务卡_README.md` 索引示例行改用 `Tx`/`Ty`/`Tz`，避免新骨架首跑撞真实 `T1` 卡。
- `assets/任务卡_README.md` 与 `assets/任务规划_模板.md` 更新五条执行规矩：复核意见分“会出错（须写出错场景）/ 建议”两节且只按“会出错”返工；核查类卡不替复核方划范围（冷读不读“主控在立项前看过什么”，先用脚本自列全量清单）；闸门必须用脚本重开最终交付物本身；计数和派生数一律由脚本算出（写作卡只取权威层已有的数）；主控收口三查。
- 新增可选资产 `assets/环境坑.md`（现象 / 原因 / 解法 / 出处卡号单一来源），`assets/AGENTS.md` §7 加指针；`assets/经验教训.md` 补第 9、10 条。
- `references/advanced.md` 新增可选进阶：模型战绩表（`文档/模型战绩.csv`）与卡头“任务契约”四行；`SKILL.md` 瘦身至 ≤15KB，安装说明与并列多线课题分别移入 `references/install.md`、`references/multi_line.md`，标准委派话术移入 `references/advanced.md`；`tests/test_skill.py` 补齐脚本回归测试与关键模板资产关键词断言。

## 0.3.8 — 2026-10-26

- 任务卡“范围”行加“自由度”（写死／目标＋底线）；目标＋底线的卡只列目标、底线、建议，底线含数字只取权威层、已否决决定不得重提；措辞纪律改写成“禁止→可用”对照。
- 停止条件分实质（停）与程序性（记“偏离”继续）。
- `任务卡_README.md` 加：主控小改门槛、复核默认先冷读、负面结果放最前、分歧并列、审—改最多 3 轮、可选的阶段通读及其例行提示词；决策表只登记约束后续工作的决定。冷读开头段放在模板复核方提示词里。
- 检查器加 A009（“进度回写”单行超 400 字）、A010（§3 单条超 600 字），只提示不阻断；测试各加通过、不通过样例。旧说法并入：复核方提示词末条“使用者角度提意见”并进报告句，“对不上就停”“报告分必须改建议改”等句改写。

## 0.3.7 — 2026-10-24

- 检查器加 A007（卡面“进度回写”收口与否和 §4 看板、任务卡索引对不上）、A008（§3 超 5 条或挂着卡面已收口的“待审查”），都只提示不阻断；测试各加通过、不通过样例。
- “谁改哪里”只留 `任务卡_README.md` 一张表（补：执行方、复核方不写 AGENTS 任何一节；主控不替用户派执行方），SKILL.md、README、AGENTS 模板、任务卡模板改成指针；同处加可选的“主控收口附注”条件；任务卡模板 🔒 节加模拟／检验类卡派出前 3 行自查。
- 收口补：任务卡模板两段提示词里的权限复述压成一句指针；`references/example_filled_AGENTS.md` 同步；A007、A008 各补一个只触发自身的反例测试。

## 0.3.6 — 2026-10-15

- 检查器 A005、A006 统一按“标题带 📋 或‘提示词’”识别提示词段。
- `任务卡_README.md` 写明提示词段怎么数，提示词标题一律以 📋 开头。
- SKILL.md 第 5 步改为指向任务卡模板。

## 0.3.5 — 2026-10-15

- 🔴 任务卡卡头加“进度回写”（状态＋执行方、复核方、主控各一行），执行方、复核方必须改、也只能改这一节；新增状态 `🔵待收口`。
- 🔴 谁改哪里统一成一张表，放在 `任务卡_README.md`“卡面规矩”；AGENTS、STATUS 模板与 SKILL.md 同步。
- 🔴 卡面就地改、不往卡末追加：🔒 节写死，其余节改成最新并记“变更记录”；同时有效的提示词只留执行、复核两段；写明何时开新卡；例行签核提示词放索引一处。
- 检查器：A006 提示任务卡 >15KB 或提示词段 >3；A003 计入任务卡索引（15KB）。
- `经验教训.md` 加第 7、8 条。

## 0.3.4 — 2026-10-13

- 任务卡模板按实战结构重写：大白话为什么做、主控立项前看过什么、已经定了的事、输入核对、闸门、写死的定义与判据、另报、措辞、产物、不做的事、注意、收口方式。
- 🔴 一个任务一张卡：执行和独立复核写在同一张卡里，不另开复核卡。
- 🔴 主控默认不执行任务卡，只读探查、出卡、答疑、收口；用户明确要求时例外。
- 派发提示词：执行方要点直接写结论；两段都以“做完用几句大白话告诉我”收尾；复核方先查执行方身份、不复用执行方脚本、报告分“必须改”“建议改”。
- 状态词 `⬜未开始` 改为 `⬜可派`，索引加“当前可派”一行。
- 检查器加 A005：任务卡缺执行方或独立复核方提示词时提醒。

## 0.3.3 — 2026-09-19

- 主控登记推翻或暂停结论的决策时，同一次收工在入口 TL;DR 和故事段挂红旗。
- 决策表每格一两句、证据列只放链接；超体积线时全文迁到 `文档/决策记录/决策登记表_全文.md`，§3.5 只作索引。
- 检查器 H006 的交接标题扩为“含 Handoff 或以日期开头”；A003 提示改为“入口留一行 > 引用”。

## 0.3.2 — 2026-09-19

- 任务卡加状态 `🟠待裁定（不可派）`；执行方提示词第一句先查状态。
- 家族按模型名写（GPT→OpenAI 等），连模型名都不知道才写 UNKNOWN；论文结论/头条数字类复核不得与执行方同家族。
- 决策登记表只由主控登记。
- 卡面数字注明出处，执行方开工先核对。
- 任务卡加可选“判读规则”：结果出来前写死判据，产出先落候选文件。
- “自包含”写明边界：不依赖聊天记录，可读线级 AGENTS/STATUS 与卡内列出的输入。
- SKILL.md 删去重复内容；`git rev-parse` 身份红线标为仅多树/迁移项目保留。
- 检查器 A003 超限时提示归档做法。

## 0.3.1 — 2026-09-17

- 硬要求加第 10 条「哈希只记判据用得上的」：只给交付物、声称未改的输入、manifest 登记的关键产物记哈希。

## 0.3.0 — 2026-09-17

- 根索引 / 线级分开：多线课题的根 `AGENTS.md` 只做索引（`assets/ROOT_AGENTS.md`），每条线自包含；检查器加 `--scope index`（I001–I003）。
- 关键任务卡同时带执行方和复核方两份派发提示词，并写明谁（工具/模型/家族）做的。
- 检查器精简为 H001–H009 + A001–A004 + 根索引 3 项，加 `--today`。
- 删除委派任务模板、交付与复核报告模板、INDEX 对照表、仓库自身的 AGENTS/STATUS、测试夹具与布局检查脚本；英文镜像改为“待更新”短页。
- 加 `tests/test_skill.py` 冒烟测试。
