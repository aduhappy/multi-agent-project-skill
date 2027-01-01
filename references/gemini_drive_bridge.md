# 云端 Gemini Web（任务模式）与本地 Agent（Google Drive 同步盘）双向协同规范（适配 v0.6.1）

> **激活条件**：当宿主为云端沙箱环境（如 Gemini Web App 聊天模式或任务模式，无本机文件系统直连，但可通过 Google Drive 工具读写同步到云盘的项目目录，并在沙箱 VM 运行 Python）时启用；纯本地 CLI / IDE 宿主仅在合入 `文档/_云端投递/` 包时使用 `cloud_drop.py`。

## 1. 云盘读写边界与“云端单包投递 → 本地乐观锁合入”铁律

- **为什么不能在云盘原地覆写治理文件**：
  1. Gemini 的 `drive:update_file` 仅能改文件名或父目录元数据，**不支持原地覆写已有 `.md` 正文**。
  2. 对已有 `AGENTS.md`、`STATUS.md` 或在用任务卡直接调 `drive:create_file` 会在云盘产生同名重复文件，并在 Google Drive / OneDrive 双同步目录下触发冲突副本；且任务模式长耗时执行期间，整文件覆盖会抹掉本地 Agent 并发追加的交接段。
  3. 对 `.md` / `.csv` 直接传 `text_content` 调 `drive:create_file` 易触发 Google Workspace 自动格式转换，破坏纯文本字节与哈希。
- **v0.6.1 双通道安全读写协议**：
  1. **进门只读用 `system:drive-find`，进沙箱校验一律用 `drive:download_file_content` 保真拉取原字节**：
     - 快速浏览可用 `drive:read_file_content`；但只要需跑 `sync_board.py` / `check_handoff.py` / `cloud_drop.py`、校验 `文档/协作规矩.md`（A016 验首行版本与 LF 正文 SHA-256）或重开交付物核对，必须调 `drive:download_file_content` 拉取原始字节。
  2. **沙箱前缀拉取 + 真实目录树复原（防 `downloads/` 扁平同名覆盖）**：
     - `drive:download_file_content` 会将所有文件扁平存入沙箱 `downloads/{local_filename}`。多线或多目录拉取时，**`local_filename` 必须加路径前缀**（如 `03_论文__AGENTS.md`、`03_论文__文档__协作规矩.md`、`root__scripts__check_handoff.py`），随后在沙箱移动复原出真实目录层级（如 `/tmp/stage/<课题>/<线>/AGENTS.md` 及父级 `../scripts/`），使治理脚本在沙箱内零修改原生运行。
  3. **云端回传走单包二进制直投（支持“顶层固定总收件箱”与“项目内 `文档/_云端投递/`”双模式，统一全生命周期闭环）**：
     - **模式 1（推荐·云盘顶层纯收件箱，按项目与日期分目录）**：在云盘顶层固定使用 `_云端投递/<项目名>/<YYYY-MM-DD>/`（如 `我的云端硬盘/_云端投递/my-project/2026-12-30/`）。在沙箱镜像目录过完闸门后，调用 `python scripts/cloud_drop.py pack <沙箱根> -o /tmp/drops/ ...`（**`-o` 传目录**让脚本自动生成带 6 位防撞随机串的标准包名 `drop_<UTC时间戳>_<6位hex>_<卡号>_<角色>_<家族>.zip`），定位或创建 `_云端投递/<项目名>/<YYYY-MM-DD>/` 后调 1 次 `drive:create_file(mime_type="application/zip", base64_content="file:///.../drop_....zip")` 原样落包。
     - **模式 2（兼容·项目内 `文档/_云端投递/` 默认通道）**：若项目未启用顶层固定收件箱，按原方式上传至该线的 `文档/_云端投递/`（或 `handoff_config.json` 配置的 `cloud_drop_dir`）；本地运行 `python scripts/cloud_drop.py status` / `apply`（多线根加 `--all-lines`）预检合入，且 `check_handoff.py` 的 **`A019`** 会自动提醒未合入包。
     - **双通道统一生命周期（搬回项目暂留 → 台账防重放 → 收口 `purge` 卸重）**：
       1. **预检合入、默认搬包与台账回读**：无论来自顶层收件箱（`apply --drop "<日期目录或单包>"`）还是项目内 `文档/_云端投递/`，检测到基线或并发冲突即停止写盘；按序执行全部落盘（单文件写入采用临时文件原子替换）→ `sync_board` 同步复检 → 默认将原 ZIP 搬进目标项目 `<cloud_drop_dir>/_已合入/`（保留 `--keep-zip` / `--no-archive` 跳过搬包，`_覆盖备份/` 仅触发覆盖旧文件时按 `<drop_id>__bak_*` 按需生成）→ 写入并回读纯文本台账 `<cloud_drop_dir>/applied_ledger.jsonl`（UTF-8 无 BOM + LF，每行 1 条紧凑 JSON）→ 全部成功后清理外部空日期目录；任意一步失败时尝试回滚（含台账、搬移包、落盘文件与临时备份）并报告未恢复路径（不能仅凭原包离开收件箱判定成功）。
       2. **收件箱自动清日期空目录、留项目一级目录**：当 `--drop` 指向外部 `YYYY-MM-DD` 日期目录且本次至少合入 1 个包、搬完后目录完全为空（0 项）且非软链/目录联接/项目根或祖先目录时，自动 `rmdir` 删除该空日期目录，**保留上级 `<项目>` 目录**，让顶层收件箱始终只呈现未合入待办包。
       3. **台账机器防重放与老项目兼容**：`applied_ledger.jsonl` 永久留存 `drop_id` 与溯源字段；重放已记录的 `drop_id`（即使收口后原 ZIP 已被 `purge` 删除，或加 `--force`）一律 `fail-closed` 硬拦截；台账 JSON 损坏或重复 `drop_id` 同样 `fail-closed` 报错；老项目尚无台账时平滑兼容。
       4. **收口卸重清理（`cloud_drop.py purge`）**：任务卡正式收口（`✅已收口` 或 `🗄️作废`，兼容已移入 `archived_cards_dir` 的归档卡）后，运行 `python scripts/cloud_drop.py purge . --card T<编号>` 或 `--closed`（默认只读预览，支持 `--json`），确认后追加 `--apply` 删除 `_已合入/*.zip` 与关联 `_覆盖备份/<drop_id>*`，**永久保留 `applied_ledger.jsonl`**；在办卡或无法判定状态的包一律 `skipped_protected` 硬拒；老项目无台账的旧 `_已合入/` 包会先自动回填台账（预览标 `backfill_ledger: true`）再删原包。
       5. **只读全局扫件（`cloud_drop.py inbox`）**：支持跨全部项目一键只读巡检待合入包：`python scripts/cloud_drop.py inbox [项目根] [--inbox <收件箱目录>] [--json]`。定位优先级严格为 **`--inbox` > 环境变量 `MAP_CLOUD_INBOX` > `handoff_config.json` 的 `cloud_inbox_dir`**（三者皆空返回非零并给配置提示）；全程只读零写盘，坏 ZIP 标 `INVALID` 不中断扫描。
     - **跨时区容错说明**：`cloud_drop.py` 对 `status_append.md` 日期上限内建 `+1 天` 跨时区宽容，解决 UTC 云端沙箱在东八区 `00:00–07:59` 校验北京时间当日日期被判“未来日期”的问题（沙箱跑 `check_handoff.py` 如遇跨日也可传 `--today YYYY-MM-DD`）。
     - **纯聊天卡片交付（兜底/新建骨架）**：从零新建项目骨架（模式 A）或用户未启用云盘写入时，打包 `.zip` 或单文件经 `google:show_file` 交付本地解压。

## 2. 多课题/多线云盘极速寻址（`路径锚点` + 云端路径双保险）

- 云盘搜索返回扁平文件列表（可能同时存在十余个同名 `AGENTS.md` / `STATUS.md`，且刚同步的新文件可能有几分钟 `fullText` 索引延迟）。
- **寻址规范**：
  1. 新建或维护云盘同步项目时，在根索引与各线 `AGENTS.md` 顶部填写 `> **路径锚点**：<课题名>/<线目录>`（如 `my-research/03_paper`）。`cloud_drop.py pack/apply` 会自动提取并双向核验该锚点，防止把 A 线的包误合入 B 线。
  2. **本地撰写云端派发提示词时，建议同时给出 `路径锚点` 与云盘相对路径**（如 `Google Drive 路径：我的云端硬盘/projects/demo`），便于云端直接按目录层级定位，完全避开新同步文件的全文检索延迟。
  3. 无目录路径时用结构化组合检索：`drive:search_files(query="title = 'AGENTS.md' and fullText contains '<锚点或线名>'")`，1 次调用锁定目标线 `AGENTS.md` 的 `id` 与所在目录 `parentId`，再按 `parentId = '<线目录ID>'` 列出 `STATUS.md`、`文档/` 与 `scripts/`。

## 3. 网页版任务模式（Task Mode）三类高价值角色与门控

任务卡头与 `任务卡_README.md` 支持可选标注 `运行载体：本地｜云端沙箱｜双端`（`A019` 校验受控枚举）：

1. **云端沙箱执行方（`运行载体：云端沙箱` 或 `双端`）**：
   - **适用范围**：不依赖本机专有软件（ArcPy、Windows Office COM、本地 GPU 大模型服务）且输入数据 ≤100 MB 的自包含任务——文献检索与溯源核查、中小表格清洗与统计建模、图表生成、扫描表册数字化、汇报 PPTX 生成、文稿故事线与去 AI 味全量核查等。
   - **开工体量与环境自检门控**：沙箱执行前先查任务卡输入与 `drive:get_file_metadata` 的 `fileSize`；若必需输入 >100 MB、仅存于本机非同步盘（如 `D:\scratch`）或强依赖 Windows COM / ArcPy，**立即停下并告知改标 `运行载体：本地`**，严禁降级编造近似数据。
   - **交付自检**：落盘后在沙箱用 Python 脚本**重开最终交付物本身**（`.docx`/`.pptx`/`.xlsx`/`.csv`/`.pdf`）过完卡面全部闸门，再调 `cloud_drop.py pack --role executor --new-state 🟡待复核` 打包投递。
2. **独立 / 跨模型家族冷读复核方**：
   - **跨家族硬门槛席位（`头条数字` / `论文结论` / `复核要求：跨家族`）**：当执行方为 `OpenAI`、`GLM`、`DeepSeek`、`Anthropic`、`MiniMax` 等异家族模型时，网页版 Gemini（`Google` 家族）天然满足 `A017` 跨家族集合互斥要求。严格执行“先只拉取成品冷读并写报告第一节 → 再拉取卡面与说明、换路径写独立脚本重算”流程，输出两节式报告（`## 会出错` / `## 建议`，末行单独 `PASS` 或 `NEEDS_FIX`），用 `cloud_drop.py pack --role reviewer --new-state 🔵待收口` 投递。
   - **网页版双窗口异模型独立复核与多轮返修交接（如 Carbon 执行 + Neon 新窗口自检，最后交本地终审收口）**：
     - 对标 `复核要求：独立`（涵盖 `分析建模`、`参数选定`、代码/脚本/技能工程改造等）或 `可选` 的任务，完全支持在窗口 1 用 `Gemini Carbon` 执行，再新开零上下文窗口 2 切 `Gemini Neon` 冷读独立复核——两窗口在进度回写中如实填写 `工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】` 与 `工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】`，完全符合 `协作规矩.md` §三与 `A017` 规范。注意：单窗口内调 `invoke_subagent` 仅算内部自检，**绝不替代**新开零上下文窗口或外部模型的冷读复核；且若卡头标 `复核要求：跨家族`（或 `头条数字` / `论文结论`）且执行方含 `Google`，则不得用同属 `Google` 家族的窗口充当跨家族复核方（仅可作一审预检，终审须回本地交异家族模型）。
     - **网页版多轮审改防冲突规矩**：窗口 2 复核窗口 1 尚未在本地合入的成品时，可拉取云盘基线＋窗口 1 的 `drop_*_executor_*.zip` 在沙箱先 `cloud_drop.py apply --drop <exec.zip> --keep-zip` 还原成品后冷读重算。若一审打回返修，**切勿在云盘 `文档/_云端投递/` 堆积多份作废的执行包**（否则本地批量 `apply` 时前包把状态推进为 `🟡`，后续执行包期望 `⬜` 会报状态冲突）：推荐返修轮次先经 `google:show_file` 在两窗间审改，或在重投前先移除 `_云端投递/` 中的作废旧包；待网页版自检 `PASS` 后，确保云盘投递箱中仅保留**最终 1 份执行包**与时间戳靠后的**1 份一审复核包**（若交回本地再做跨家族二审，一审包用 `- 复核方（一审）：...` 且 `--expect-state 🟡 --new-state 🟡待复核`；若直接由本地主控收口，则 `--new-state 🔵待收口`）。本地同步后一次 `cloud_drop.py apply` 即可按文件名顺序连续预检合入两包（检测到冲突即停止写盘）。
3. **主控全局盘点、出卡与定时看门狗（Subagents + Scheduled Actions）**：
   - 多线大课题盘点或“收口三查”可调 `invoke_subagent` 并行拉取各线 `AGENTS.md` / `STATUS.md` 并在沙箱跑 `check_handoff.py` 汇总。
   - 可配合定时任务（Scheduled Actions）定期只读巡检云盘活跃项目（检查待合入投递包 `A019`、新交回的 `🟡`/`🔵` 卡、`AGENTS.md` 逼近 25 KB、`STATUS.md` 单段 >800 字、权威表滞后），**仅简明汇报状态变化与异常本身**，不主动冗余代写由本地 Agent 处理的返修/派单提示词。

## 4. 多线项目脚本路径实查、按需加载与交互拷问规范

- **多线脚本路径必先实查（严禁盲写 `scripts/`）**：并列多线课题（`01_软件/`、`02_专利/`、`03_论文/`）的 7 个治理脚本可能集中放在父级总仓 `../scripts/`，也可能在线内单独放置 `./scripts/`。写出任何 `python .../*.py` 命令前，**必须先通过 `drive:search_files` 实查本线与父级目录是否存在 `scripts/`，并核对该线 `AGENTS.md` §5「本项目例外」**，严格按真实路径（`python scripts/...` 或 `python ../scripts/...`）书写。
- **技能资源按需拉取与薄指针还原**：调 `get_skill_resources` 只取当前步骤所需模板与 7 个核心脚本（`handoff_lib.py`、`check_handoff.py`、`archive_status.py`、`sync_board.py`、`upgrade.py`、`fingerprint.py`、`cloud_drop.py`）；组装骨架时将 `assets/multi-agent.mdc.md` 与 `assets/cursorrules.md` 分别还原为 `.cursor/rules/multi-agent.mdc` 与 `.cursorrules`。同步上游 GitHub 仓库到网页版技能库时，可用上游 `devtools/pack_gemini_web.py` 一键剥离本机专属 `assets/mirasim/` 与 `references/mirasim.md`（省约 150+ KB 并避免触发云端安全扫描拦截）。
- **Grill 逐题拷问优先调 `ask_question`**：命中 `references/interview.md` 逐题拷问路径时，优先用原生 `ask_question` 单题发问（推荐项置顶标 `（推荐）`），拍板直落 `AGENTS.md` / `D-xx` / 卡面 🔒 节。

## 5. 云端任务模式标准五步 SOP（沙箱实操范式）

> **网页版触发与模型登记约定**：
> 1. 在 Gemini 网页版派发云端执行或复核提示词时，开头显式加上 **`@multi-agent-project `**，确保任务模式直接加载本技能与云盘读写规范。
> 2. 网页版宿主不会向容器自动注入模型选择器子代号；若提示词未显式指明当前子型号，严禁盲猜，按零编造口径在 `--model` 与进度回写中如实填写 `Gemini Web Task Mode` 或 `Gemini Web`。

1. **定位与拉取**：优先按提示词给定的云盘相对路径（或用 `drive:search_files` 结合 `路径锚点`）定位线目录 `parentId`，用带前缀的 `drive:download_file_content` 拉取 `AGENTS.md`、`STATUS.md`、`文档/协作规矩.md`、`文档/任务卡_README.md`、目标任务卡及输入文件至 `downloads/`，复原至 `/tmp/stage/<线>/`（及 `../scripts/`）。**若后续要在沙箱模拟 `cloud_drop.py apply`，顺手拉齐 `文档/任务卡/*.md` 未归档在用卡**（避免模拟 `sync_board.py` 清掉沙箱看板里的其余旧卡）。
2. **开工门控**：核对任务卡状态（执行须 `⬜`，复核须 `🟡`）、`§3.5` 决策登记表、`关键数字.md`、`对外名称对照.md` 及输入体量/环境可行性。
3. **执行/冷读重算与过闸门**：完成交付物或复核报告，编写独立核验脚本**重开最终交付物文件本身**逐项核对卡面闸门。
4. **打单包并自检**：将本轮四节交接段（≤800 字）写入 `/tmp/status_append.md`，运行（**`-o` 传目录让脚本自动生成带 6 位防撞随机串的标准包名**）：
   ```bash
   python scripts/cloud_drop.py pack /tmp/stage/<线> -o /tmp/drops/ \
     --role <executor|reviewer|controller> --tool "Gemini Web" --model "<如实填写的模型名>" --family "Google" \
     --card T<编号> --new-state <🟡待复核|🔵待收口> \
     --role-line "<符合 ≤400 字的身份与结果回写行>" \
     --status-append /tmp/status_append.md \
     --deliverable <交付物相对路径>
   ```
   并在沙箱副本模拟 `cloud_drop.py apply` 后运行 **`python scripts/check_handoff.py --role <executor|reviewer> --card T<编号>`**（固定带 `--role` 与 `--card`，免被无关旧卡或未同步快照干扰）确认 `0 FAIL`。（若任务卡声明 `成员快照`，推荐随同本包 `--deliverable` 一并打包；若拆成同批次两包投递，快照包文件名须排在卡面包之前。权威层表 `关键数字.md` / `对外名称对照.md` 与 `AGENTS.md` 须由主控走 `--controlled-update` 带基线更新。）
5. **投递云盘与底部自动吐出「下一棒可复制提示词」**：
   - 将生成的 `drop_*.zip` 二进制上传至云盘固定总投递箱 **`_云端投递/<项目名>/<YYYY-MM-DD>/`**（或项目内 `文档/_云端投递/`），按需经 `google:show_file` 展示核心交付物。
   - **完工回复最底部固定输出一段可直接复制的代码块，减少用户手动拼词与切换成本**：
     - **若本轮是云端执行方**：底部输出「下一棒网页版新窗一审复核提示词」（开头带 `@multi-agent-project `，写清云盘项目目录、投递箱日期目录、**刚上传的执行包精确文件名**、成品相对路径、执行方已用模型与换模型提醒；**严禁在提示词里剧透自己的结论、得分或自我辩护**，保住独立冷读）。
     - **若本轮是网页版一审复核方且结论为 `PASS`**（或单窗完工直接交回本地）：底部输出「发回本地主控的一键合入与终审提示词」，写清项目 `路径锚点`、固定收件箱的日期目录相对路径（如 `_云端投递/<项目名>/<YYYY-MM-DD>/`）以及待合入的精确包名清单（终版执行包 + 一审复核包），让用户直接复制发回本地主控一键执行 `python scripts/cloud_drop.py apply --drop "<同步后的日期目录>"`（合入后自动搬入项目 `_已合入/`、写入 `applied_ledger.jsonl` 并清理空日期目录；待该卡正式收口后，可再跑 `python scripts/cloud_drop.py purge --card T<编号> --apply` 释放原包空间）。
