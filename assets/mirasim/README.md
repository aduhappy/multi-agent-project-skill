# `assets/mirasim/` — Mirasim 宿主可选自动化工具集

> 仅面向 **Mirasim** 用户；非 Mirasim 用户无需安装本目录任何文件，`multi-agent-project` 通用技能仍可完整使用。

## 文件清单

| 文件 | 用途 | 是否提交仓库 |
|:--|:--|:--|
| `trigger_review.py` | 跨工作区三轨自动独立复核派发器（模式 A 频道隔离线程 ＋ 模式 B 新窗 `prompt` 自动兜底 ＋ 模式 C `--mode mcp-lock` 主控 MCP 托管可监控复核，含 `--commit`/`--fail`/`--status`/`--reconcile`/`--void`；支持多线父目录 `check_handoff.py`、多家族集合互斥、`UNKNOWN` 硬阻断与快照超集核验） | ✅ 开源随仓 |
| `dispatch_executor.py` | 两阶段确认门控的原子幂等新窗口执行派发器（`--dry-run` 128-bit `nonce` / `--confirm-nonce` 核销 / 卡级＋幂等双 `O_EXCL` 锁 / `--mode cli\|mcp-lock` / `--swarm` 原生 Swarm 自动激活与可选 `--swarm-models` / `--status` / `--reconcile` 含 orphan-lock 回收 / `--void`） | ✅ 开源随仓 |
| `review-assistants.example.json` | 外置复核助手与降级模型配置模板（零私人数据，复制为 `~/.mirasim/review-assistants.json` 后按本机环境修改） | ✅ 开源随仓 |

## 快速安装

- **零依赖**：纯 Python 3.10+ 标准库，兼容 Windows / macOS / Linux，自动探测 `~/.mirasim/bin/mirasim.cmd`（Windows）、`~/.mirasim/bin/mirasim`（macOS / Linux）或 `PATH` 中的 `mirasim`。
- **安装命令**（不改动已有 Mirasim 助手；已有 `review-assistants.json` 时自动跳过、不覆盖）：
  - macOS / Linux:
    ```bash
    mkdir -p ~/.mirasim/tools
    cp trigger_review.py dispatch_executor.py ~/.mirasim/tools/
    [ -f ~/.mirasim/review-assistants.json ] || cp review-assistants.example.json ~/.mirasim/review-assistants.json
    ```
  - Windows (PowerShell):
    ```powershell
    New-Item -ItemType Directory -Force "$HOME\.mirasim\tools" | Out-Null
    Copy-Item trigger_review.py, dispatch_executor.py "$HOME\.mirasim\tools\"
    if (-not (Test-Path "$HOME\.mirasim\review-assistants.json")) {
      Copy-Item review-assistants.example.json "$HOME\.mirasim\review-assistants.json"
    }
    ```
- **复核助手配置**：先跑 `mirasim ui-cli --port 4970 chat assistants list`——已有异家族助手直接填其 `id`/`uid`/`name` 复用；未建过助手可在 Mirasim 新建 1–2 个异家族助手，或只配 `prompt_fallback` 并用 `--mode prompt` 直开冷读复核窗。

## 常用只读验证与离线测试

```bash
# 运行离线单元测试（纯临时目录 + mock CLI，不发真帖、不开真窗、不动真实账本）
python -B -m pytest -p no:cacheprovider tests/test_mirasim_tools.py -v
# 或无需 pytest 直接运行标准库 unittest（推荐直接文件路径，避免某些环境中 site-packages `tests` 包遮蔽）：
python -B tests/test_mirasim_tools.py -v

# 干跑验证复核派发（仅校验门控，不投递；可加 --mode mcp-lock 预览 MCP 载荷）
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --dry-run

# 模式 C：主控 MCP 托管可监控复核（占锁 -> 主控调 MCP prompt -> --commit / --fail 落账释锁）
python ~/.mirasim/tools/trigger_review.py --workspace "<WS>" --card T1 --mode mcp-lock
python ~/.mirasim/tools/trigger_review.py --commit --fp <FP> --session-key <SESSION_KEY>
python ~/.mirasim/tools/trigger_review.py --status --card T1
python ~/.mirasim/tools/trigger_review.py --reconcile
python ~/.mirasim/tools/trigger_review.py --void <FP> --reason "<说明>"

# 干跑生成执行派发确认令牌（仅落盘 nonce，不开窗；可加 --swarm 自动激活新窗原生 Swarm 并由执行方自主选模）
python ~/.mirasim/tools/dispatch_executor.py --workspace "<WS>" --card T1 --agent antigravity [--swarm] --dry-run
```

完整协议、`/swarm` 灵活协同规范与崩溃对账细则见 `references/mirasim.md`。
