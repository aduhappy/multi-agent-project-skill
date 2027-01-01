#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Smoke and regression tests for check_handoff.py, archive_status.py, and skill assets."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO / "assets"
HANDOFF_LIB = ASSETS_DIR / "handoff_lib.py"
CHECKER = ASSETS_DIR / "check_handoff.py"
ARCHIVER = ASSETS_DIR / "archive_status.py"
TODAY = "2026-09-15"

_ORIG_SUBPROCESS_RUN = subprocess.run
_DUMP_DIR: Path | None = None
_DUMP_COUNTERS: dict[str, int] = {}


def _normalize_temp_paths(text: str, cmd: list[str]) -> str:
    tmp_root = Path(tempfile.gettempdir()).resolve()
    out = text
    for tok in cmd:
        try:
            p = Path(tok).resolve()
        except OSError:
            continue
        if p == tmp_root or tmp_root in p.parents:
            # Find the immediate child under system temp dir (e.g. .../Temp/tmpXYZ)
            cur = p
            while cur.parent != tmp_root and cur != cur.parent:
                cur = cur.parent
            for cand in sorted({str(cur), tok.split("does_not_exist")[0].rstrip("/\\")}, key=len, reverse=True):
                if cand and len(cand) > 3:
                    out = out.replace(cand, "<TMPDIR>")
    return out


def _tracing_subprocess_run(cmd, *args, **kwargs):
    res = _ORIG_SUBPROCESS_RUN(cmd, *args, **kwargs)
    if _DUMP_DIR is not None and isinstance(cmd, (list, tuple)):
        str_cmd = [str(x) for x in cmd]
        is_checker = str(CHECKER) in str_cmd
        is_archiver = str(ARCHIVER) in str_cmd
        if (is_checker or is_archiver) and not any(f in str_cmd for f in ("--help", "--version")):
            caller = "main_inline"
            frame = sys._getframe(1)
            while frame is not None:
                fname = frame.f_code.co_name
                if fname.startswith("test_"):
                    caller = fname
                    break
                frame = frame.f_back
            seq = _DUMP_COUNTERS.get(caller, 0) + 1
            _DUMP_COUNTERS[caller] = seq
            kind = "check" if is_checker else "archive"
            _DUMP_DIR.mkdir(parents=True, exist_ok=True)
            payload = f"rc={res.returncode}\n--- stdout ---\n{res.stdout or ''}"
            if res.stderr:
                payload += f"\n--- stderr ---\n{_normalize_temp_paths(res.stderr, str_cmd)}"
            (_DUMP_DIR / f"{caller}__{seq:03d}__{kind}.txt").write_bytes(payload.encode("utf-8"))
    return res


subprocess.run = _tracing_subprocess_run

if str(ASSETS_DIR) not in sys.path:
    sys.path.insert(0, str(ASSETS_DIR))

import archive_status as archiver_mod  # noqa: E402
import check_handoff as checker_mod  # noqa: E402
import handoff_lib as hl_mod  # noqa: E402


def _clean_env() -> dict[str, str]:
    return dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")


def run(root: Path, *args: str) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-B", str(CHECKER), str(root), "--today", TODAY, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
    )
    return result.returncode, result.stdout


def run_archiver(root: Path, *args: str) -> tuple[int, str, str]:
    result = subprocess.run(
        [sys.executable, "-B", str(ARCHIVER), str(root), "--today", TODAY, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
    )
    return result.returncode, result.stdout, result.stderr


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_bytes_eol(path: Path, text: str, eol: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    out = norm.replace("\n", "\r\n") if eol == "\r\n" else norm
    path.write_bytes(out.encode("utf-8"))


def build(root: Path) -> Path:
    line = root / "03_paper"
    write(root / "AGENTS.md", "# AGENTS\n\n> **Scope: index**\n\n| 线 | 入口 |\n|---|---|\n| 论文 | `03_paper/AGENTS.md` |\n")
    write(line / "AGENTS.md",
          "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n> - **当前阶段**：初稿（2026-09-15）\n> - **下一步**：写方法\n> - **阻塞**：无\n\n"
          "## 3. 现在在哪\n- 2026-09-15：初稿完成\n\n## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
          "## 4. 任务看板\n- [x] T1 初稿\n- [ ] T2 方法\n")
    write(line / "STATUS.md", "# STATUS\n\n## Handoff（2026-09-15）\n- 本次做了什么：写完初稿，动了草稿文件，没有阻塞。\n")
    write(line / "CLAUDE.md", "# 本项目的权威入口是 AGENTS.md\n")
    return line


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def test_asset_sizes() -> None:
    for rel, limit in (
        ("SKILL.md", 15_000),
        ("assets/协作规矩.md", 25_000),
        ("assets/任务卡_README.md", 15_000),
        ("assets/任务卡_模板.md", 6_000),
        ("assets/AGENTS.md", 6_000),
        ("assets/关键数字.md", 15_000),
        ("assets/对外名称对照.md", 15_000),
    ):
        fp = REPO / rel
        size = len(fp.read_bytes())
        check(size <= limit, f"{rel} exceeded {limit} bytes: {size}B")
    agents_lines = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    check(len(agents_lines) <= 70, f"assets/AGENTS.md exceeded 70 lines: {len(agents_lines)} lines")


def test_040_features() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        line = build(root)

        # --- A006 lists largest 3 sections when active card > 15KB (and ignores fenced ## headings) ---
        big_card = line / "文档" / "任务卡" / "T2_方法.md"
        write(
            big_card,
            "# T2 方法\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n"
            + "## 第一大节\n" + ("甲" * 3200) + "\n\n"
            + "## 第二大节\n" + ("乙" * 2000) + "\n\n"
            + "## 📋 执行方派发提示词\n````text\n做\n## 假标题不能算独立节\n" + ("丙" * 1200) + "\n````\n\n"
            + "## 📋 独立复核方派发提示词\n````text\n核\n````\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A006] ⚠️" in out, "oversized card must warn A006:\n" + out)
        check(
            "最大三节：「第一大节」" in out and "「第二大节」" in out and "「📋 执行方派发提示词」" in out,
            "A006 must list largest 3 sections in order:\n" + out,
        )
        check("假标题" not in out, "fenced ## heading inside 4-backtick prompt must not be treated as a section:\n" + out)
        big_card.unlink()

        # --- A011 handoff <= 800 chars and 4 sections present ---
        handoff_prefix = (
            "## Handoff（2026-09-15）\n"
            "- **谁做的**：工具 Antigravity / 模型 Gemini / 家族 Google；角色：执行方\n"
            "- **改了什么**：完成初稿。\n"
            "- **怎么验证的**：`python check.py` 输出 OK。\n"
            "- **没做什么**：无。\n"
            "- **不确定处**："
        )
        for target_len, expect in ((800, "✅"), (801, "⚠️")):
            pad = "字" * (target_len - len(handoff_prefix))
            write(line / "STATUS.md", "# STATUS\n\n" + handoff_prefix + pad + "\n")
            rc, out = run(line)
            check(
                rc == 0 and f"[A011] {expect}" in out,
                f"handoff of {target_len} chars must give A011 {expect}:\n" + out,
            )
            if target_len == 801:
                check("801 字（超 800 字）" in out, "A011 must report 801 chars over limit:\n" + out)

        # Missing one of the 4 sections (怎么验证的)
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-15）\n"
            "- **谁做的**：主控\n- **改了什么**：建卡。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A011] ⚠️" in out and "缺节：怎么验证的" in out,
              "handoff missing 怎么验证的 must warn A011:\n" + out)

        # Subheading `### ` form + template trailing `> ⚠️` note must also pass A011
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-15）\n"
            "- **谁做的**：执行方\n"
            "### 改了什么\n新增脚本。\n"
            "### 怎么验证的\n`pytest` 0 failed。\n"
            "### 没做什么\n无。\n"
            "### 不确定处\n无。\n\n"
            "> ⚠️ 任务执行中以任务卡“进度回写”为准。\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A011] ✅" in out, "### 4-section handoff with trailing template note must pass A011:\n" + out)

        # --- A012 review report trailing standalone PASS / NEEDS_FIX ---
        rc, out = run(line)
        check("[A012] ✅" in out and "暂无复核报告" in out, "no review files must pass A012:\n" + out)

        rev1 = line / "文档" / "T1_独立复核_GLM_2026-09-15.md"
        rev2 = line / "文档" / "T2_复核_Gemini_2026-09-15.md"
        card_with_fuhe = line / "文档" / "任务卡" / "T3_口径复核.md"
        deprecated_rev = line / "文档" / "_作废" / "T0_复核_old.md"

        write(rev1, "# T1 复核\n\n## 会出错\n无\n\n## 建议\n无\n\nPASS\n\n")
        write(rev2, "# T2 复核\n\n## 会出错\n1. 错（出错场景：空输入崩溃）\n\n## 建议\n无\n\nNEEDS_FIX\n")
        write(card_with_fuhe, "# T3 口径复核\n\n## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 复核方派发提示词\n```text\n核\n```\n")
        write(deprecated_rev, "# 旧复核\n没有结论行也不应报错\n")
        rc, out = run(line)
        check(rc == 0 and "[A012] ✅" in out and "2 份复核报告" in out,
              "PASS and NEEDS_FIX review reports (ignoring task card & _作废) must pass A012:\n" + out)

        write(rev2, "# T2 复核\n\n总体通过，无须返修。\n")
        rc, out = run(line)
        check(rc == 0 and "[A012] ⚠️" in out and "T2_复核_Gemini_2026-09-15.md" in out,
              "review report without PASS/NEEDS_FIX must warn A012:\n" + out)

        write(rev2, "# T2 复核\n\n结论：PASS\n")
        rc, out = run(line)
        check(rc == 0 and "[A012] ⚠️" in out and "T2_复核_Gemini_2026-09-15.md" in out,
              "non-standalone PASS line must warn A012:\n" + out)
        write(rev2, "# T2 复核\n\n## 会出错\n无\n\n## 建议\n无\n\nPASS\n")

        # --- archive_status.py pass and fail cases ---
        arc_rc, _, _ = run_archiver(root / "does_not_exist")
        check(arc_rc == 2, "archive_status on missing dir must exit 2")
        arc_rc, _, _ = run_archiver(line, "--keep", "0")
        check(arc_rc == 2, "archive_status with --keep 0 must exit 2")
        empty_dir = root / "empty_dir"
        empty_dir.mkdir()
        arc_rc, _, _ = run_archiver(empty_dir)
        check(arc_rc == 2, "archive_status on dir without STATUS/AGENTS must exit 2")

        # No-op when <= 10 handoffs and <= 5 §3 items
        before_status = (line / "STATUS.md").read_text(encoding="utf-8")
        arc_rc, arc_out, _ = run_archiver(line)
        check(arc_rc == 0 and "无需归档" in arc_out, "small STATUS must no-op cleanly:\n" + arc_out)
        check((line / "STATUS.md").read_text(encoding="utf-8") == before_status, "no-op must not touch STATUS.md")

        # Oversized STATUS.md (> 40KB, 14 sections from 2026-09-02 to 2026-09-15)
        many_blocks = []
        for day in range(2, 16):
            d_str = f"2026-09-{day:02d}"
            filler = "内" * (3500 if day < 6 else (500 if day < 11 else 80))
            many_blocks.append(
                f"## Handoff（{d_str}，T{day}）\n"
                f"- **谁做的**：执行方\n"
                f"- **改了什么**：第 {day} 轮产物 {filler}\n"
                f"- **怎么验证的**：`python verify.py` 通过\n"
                f"- **没做什么**：无\n"
                f"- **不确定处**：无"
            )
        write(line / "STATUS.md", "# STATUS.md — 增量 Handoff\n\n> 只记增量。\n\n" + "\n\n".join(many_blocks) + "\n")
        check(len((line / "STATUS.md").read_bytes()) > 40_000, "fixture STATUS.md must exceed 40KB")
        rc, out = run(line)
        check(rc == 1 and "[A003] ❌" in out and "STATUS.md" in out and "archive_status.py" in out,
              "oversized STATUS (>40KB) must fail A003 under default a003_strict=True and suggest archive_status.py:\n" + out)
        write(line / "handoff_config.json", '{"a003_strict": false}\n')
        rc_lax, out_lax = run(line)
        check(rc_lax == 0 and "[A003] ⚠️" in out_lax and "STATUS.md" in out_lax and "archive_status.py" in out_lax,
              "oversized STATUS (>40KB) must warn A003 when a003_strict=false:\n" + out_lax)
        (line / "handoff_config.json").unlink()

        # Dry-run must not write
        arc_rc, arc_out, _ = run_archiver(line, "--dry-run")
        check(arc_rc == 0 and "[DRY-RUN]" in arc_out, "dry-run must print preview:\n" + arc_out)
        check(len((line / "STATUS.md").read_bytes()) > 40_000, "dry-run must not shrink STATUS.md")

        # Actual archive (explicit --keep 10 --max-bytes 0): archives 4 sections (09-02..09-05), keeps 10 (09-06..09-15)
        arc_rc, arc_out, _ = run_archiver(line, "--keep", "10", "--max-bytes", "0")
        check(arc_rc == 0 and "已归档 4 段" in arc_out, "must archive 4 oldest sections:\n" + arc_out)
        new_st = (line / "STATUS.md").read_text(encoding="utf-8")
        check(len(new_st.encode("utf-8")) < 40_000, "archived STATUS.md must be under 40KB")
        check("> 更早的交接段已归档到 `文档/STATUS_归档_至2026-09-05.md`。" in new_st,
              "STATUS.md must contain > blockquote reference to archive file:\n" + new_st[:400])
        arch_file = line / "文档" / "STATUS_归档_至2026-09-05.md"
        check(arch_file.is_file(), "archive file must be created")
        arch_text = arch_file.read_text(encoding="utf-8")
        for day in (2, 3, 4, 5):
            check(f"2026-09-{day:02d}" in arch_text and f"2026-09-{day:02d}，T{day}" not in new_st,
                  f"day {day} must move from STATUS.md to archive file")
        for day in range(6, 16):
            check(f"2026-09-{day:02d}，T{day}" in new_st, f"recent day {day} must stay in STATUS.md")

        rc, out = run(line)
        check(rc == 0 and "[A003] ✅" in out and "[A011] ✅" in out and "[H006] ✅" in out,
              "post-archive line must pass H006, A003, and A011:\n" + out)

        # Second archive: first test same-day append (two sections dated 2026-09-05), then different-day link append
        cur_st = (line / "STATUS.md").read_text(encoding="utf-8").replace("2026-09-06，T6", "2026-09-05，T6_补")
        write(line / "STATUS.md", cur_st)
        arc_rc, _, _ = run_archiver(line, "--keep", "9")
        check(arc_rc == 0, "same-day append archive must succeed")
        same_day_text = arch_file.read_text(encoding="utf-8")
        check("2026-09-02，T2" in same_day_text and "2026-09-05，T6_补" in same_day_text,
              "same-day archive must append without overwriting earlier archived sections")
        check((line / "STATUS.md").read_text(encoding="utf-8").count("STATUS_归档_至2026-09-05.md") == 1,
              "same-day archive must not duplicate > reference link in STATUS.md")

        arc_rc, _, _ = run_archiver(line, "--keep", "8")
        check(arc_rc == 0, "third archive run must succeed")
        second_arch = line / "文档" / "STATUS_归档_至2026-09-07.md"
        check(second_arch.is_file() and "2026-09-07" in second_arch.read_text(encoding="utf-8"),
              "third archive must write new dated file")
        check(
            "`文档/STATUS_归档_至2026-09-05.md`、`文档/STATUS_归档_至2026-09-07.md`"
            in (line / "STATUS.md").read_text(encoding="utf-8"),
            "existing > archive quote line must append second archive link cleanly",
        )

        # AGENTS.md §3 archiving when §3 exceeds 5 items (8 snapshots + 1 阻塞 = 9 items -> keeps 4 + 1 = 5 items)
        sec3_many = "\n".join(f"- ✅ 2026-09-{d:02d}：完成里程碑 {d}" for d in range(8, 16))
        write(
            line / "AGENTS.md",
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n> - **当前阶段**：初稿（2026-09-15）\n> - **下一步**：写方法\n> - **阻塞**：无\n\n"
            f"## 3. 现在在哪\n{sec3_many}\n- **阻塞**：无\n- `→ 本轮增量 handoff 见 STATUS.md`\n\n"
            "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n- [x] T1 初稿\n- [ ] **T3 口径复核**\n",
        )
        rc, out = run(line)
        check("[A008] ⚠️" in out and "§3 9 条" in out, "9 bullets in §3 must warn A008 before archive:\n" + out)
        arc_rc, arc_out, _ = run_archiver(line)
        check(arc_rc == 0 and "AGENTS.md §3：已归档 4 条" in arc_out, "must archive 4 oldest §3 items:\n" + arc_out)
        agents_arch = line / "文档" / "AGENTS_归档_至2026-09-11.md"
        check(agents_arch.is_file() and "里程碑 8" in agents_arch.read_text(encoding="utf-8"),
              "AGENTS §3 archive file must contain oldest milestones")
        new_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        check("> 更早的 §3 快照已归档到 `文档/AGENTS_归档_至2026-09-11.md`。" in new_agents,
              "AGENTS.md §3 must include > archive quote line:\n" + new_agents)
        rc, out = run(line)
        check(rc == 0 and "[H003] ✅" in out and "[A008] ✅" in out,
              "archived AGENTS.md §3 must pass H003 and A008:\n" + out)


def test_r1_a007_merged_inline_states() -> None:
    """§4 line listing multiple cards with inline status emojis checks each card individually."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T10g_报告.md", "# T10g\n\n## 进度回写\n- 状态：✅已收口\n")
        write(cards_dir / "T10h_图集.md", "# T10h\n\n## 进度回写\n- 状态：🗄️作废（由 T12g 接续）\n")
        write(cards_dir / "T12a_分析.md", "# T12a\n\n## 进度回写\n- 状态：✅已收口\n")
        write(cards_dir / "T12b_配图.md", "# T12b\n\n## 进度回写\n- 状态：✅已收口\n")
        write(
            cards_dir / "T12g_图集40页.md",
            "# T12g\n\n## 进度回写\n- 状态：🟡待复核\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(
            cards_dir / "T13b_技能升级.md",
            "# T13b\n\n## 进度回写\n- 状态：⏳执行中\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(cards_dir / "T10_MVP.md", "# T10\n\n## 进度回写\n- 状态：🗄️作废\n")

        merged_sec4 = (
            "## 4. 任务看板\n"
            "- [x] **T10 MVP** —— 🗄️ 作废\n"
            "- [ ] **T10g 报告**✅、**T10h 图集**🗄️（由 T12g 接续）、**T12g 图集 40 页**⬜、"
            "**T12a/b 结构版**✅、**T13b 技能 0.4.0**⬜　- [ ] **T11 二期**（依赖 T10）\n"
        )
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        write(line / "AGENTS.md", base_agents.split("## 4. 任务看板")[0] + merged_sec4)
        rc, out = run(line)
        check(
            rc == 0 and "[A007] ✅" in out,
            "merged §4 line with synced inline emojis must pass A007 without false alarm on T10g:\n" + out,
        )

        write(cards_dir / "T13b_技能升级.md", "# T13b\n\n## 进度回写\n- 状态：✅已收口\n")
        write(
            cards_dir / "T12b_配图.md",
            "# T12b\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc, out = run(line)
        check(
            rc == 0 and "[A007] ⚠️" in out and "T13b 卡面 ✅／§4 ⬜" in out and "T12b 卡面 ⬜／§4 ✅" in out,
            "merged §4 line must detect drift on later cards and slash-grouped cards:\n" + out,
        )
        check("T10g 卡面" not in out, "synced first card T10g must still not be falsely flagged:\n" + out)


def test_r1_index_template_no_collision() -> None:
    """Fresh skeleton copying assets/任务卡_README.md + real T1 card (⬜可派) passes A007 once synced (and never collides Tx/Tz without markers)."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        index_asset = (REPO / "assets" / "任务卡_README.md").read_text(encoding="utf-8")
        write(
            line / "文档" / "任务卡" / "T1_数据清洗.md",
            "# T1 数据清洗\n\n## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        write(
            line / "AGENTS.md",
            base_agents.split("## 4. 任务看板")[0] + "## 4. 任务看板\n- [x] **T0 初始化**\n- [ ] **T1 数据清洗**\n",
        )
        # 1) Legacy mode (without cards markers): Tx/Ty/Tz rows must not collide with real T1 card
        legacy_index = index_asset.replace("<!-- cards:start -->\n", "").replace("<!-- cards:end -->\n", "")
        write(line / "文档" / "任务卡_README.md", legacy_index)
        rc_leg, out_leg = run(line)
        check(
            rc_leg == 0 and "[A007] ✅" in out_leg and "[A005] ✅" in out_leg,
            "legacy 任务卡_README.md without markers + T1 ⬜ card must pass A007 & A005:\n" + out_leg,
        )
        # 2) 0.5.0 mode (with cards markers): warns to run sync_board.py before sync, passes A007 after sync_board.py
        write(line / "文档" / "任务卡_README.md", index_asset)
        rc_unsync, out_unsync = run(line)
        check(
            rc_unsync == 0 and "[A007] ⚠️" in out_unsync and "sync_board.py" in out_unsync,
            "marked 任务卡_README.md with unsynced Tx/Ty/Tz must prompt sync_board.py on A007:\n" + out_unsync,
        )
        res_sb = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(line)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_sb.returncode == 0, f"sync_board.py must succeed:\n{res_sb.stdout}\n{res_sb.stderr}")
        rc_sync, out_sync = run(line)
        check(
            rc_sync == 0 and "[A007] ✅" in out_sync and "[A005] ✅" in out_sync,
            "marked 任务卡_README.md after sync_board.py must pass A007 & A005:\n" + out_sync,
        )


def test_r1_a005_skips_closed_and_deprecated() -> None:
    """A005 ignores closed (✅) and deprecated (🗄️) cards whose prompts were deleted at closure."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_已收口无提示词.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")
        write(cards_dir / "T1d_已作废无提示词.md", "# T1d\n\n## 进度回写\n- 状态：🗄️作废（D-21）\n")
        write(
            cards_dir / "T2_在用齐全.md",
            "# T2\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        write(
            line / "AGENTS.md",
            base_agents.split("## 4. 任务看板")[0]
            + "## 4. 任务看板\n- [x] **T1 已收口**\n- [x] **T1d 作废**\n- [ ] **T2 在用**\n",
        )
        rc, out = run(line)
        check(
            rc == 0 and "[A005] ✅" in out,
            "closed/deprecated cards without prompts must be skipped by A005:\n" + out,
        )

        write(cards_dir / "T3_执行中少提示词.md", "# T3\n\n## 进度回写\n- 状态：⏳执行中\n\n## 📋 执行方派发提示词\n```text\n做\n```\n")
        rc, out = run(line)
        check(
            rc == 0 and "[A005] ⚠️" in out and "T3_执行中少提示词.md" in out
            and "T1_已收口无提示词.md" not in out and "T1d_已作废无提示词.md" not in out,
            "A005 must flag only active card missing prompt, not closed/deprecated ones:\n" + out,
        )


def test_r1_h004_prose_vs_template_placeholders() -> None:
    """H004 allows normal prose ('例：', 'e.g.', 'TODO') while blocking unfilled templates."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        agents_tpl = (
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
            "{tldr_body}\n---\n\n"
            "## 3. 现在在哪\n- 2026-09-15：初稿完成\n\n## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n- [x] T1 初稿\n"
        )
        for valid_tldr in (
            "> - **当前阶段**：T1–T9 已收口（例：19 张图已换 GS(2024)0650 标准边界）\n> - **下一步**：派 T12g\n> - **阻塞**：无",
            "> - **当前阶段**：跑通自检脚本（e.g. check_handoff.py）\n> - **下一步**：清理源码 TODO 注释\n> - **阻塞**：无",
        ):
            write(line / "AGENTS.md", agents_tpl.format(tldr_body=valid_tldr))
            rc, out = run(line)
            check(rc == 0 and "[H004] ✅" in out, f"filled TL;DR prose must pass H004:\n{valid_tldr}\n{out}")

        raw_asset_agents = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8")
        write(
            line / "AGENTS.md",
            raw_asset_agents.replace("2026-06-15", TODAY),
        )
        rc, out = run(line)
        check(rc == 1 and "[H004] ❌" in out, "raw assets/AGENTS.md template must fail H004:\n" + out)

        for bad_tldr in (
            "> - **当前阶段**：【待填】\n> - **下一步**：写方法\n> - **阻塞**：无",
            "> - **当前阶段**：例 T3 进行中\n> - **下一步**：写方法\n> - **阻塞**：无",
            "> - **当前阶段**：已完成初稿\n> - **下一步**：第一个动作，精确到文件/命令\n> - **阻塞**：无",
            "> - **当前阶段**：已完成初稿\n> - **下一步**：写方法\n> - **阻塞**：无 / 等用户确认 X / 等数据下载",
            "> - **当前阶段**：[TODO]\n> - **下一步**：写方法\n> - **阻塞**：无",
            "> - **当前阶段**：初稿（YYYY-MM-DD）\n> - **下一步**：写方法\n> - **阻塞**：无",
            "> - **当前阶段**：\n> - **下一步**：写方法\n> - **阻塞**：无",
        ):
            write(line / "AGENTS.md", agents_tpl.format(tldr_body=bad_tldr))
            rc, out = run(line)
            check(rc == 1 and "[H004] ❌" in out, f"unfilled template TL;DR must fail H004:\n{bad_tldr}\n{out}")


def test_r1_asset_keywords_and_restored_refs() -> None:
    """Keyword assertions on key templates and restored sentences in references."""
    status_tpl = (REPO / "assets" / "STATUS.md").read_text(encoding="utf-8")
    for kw in ("谁做的", "改了什么", "怎么验证的", "没做什么", "不确定处", "archive_status.py"):
        check(kw in status_tpl, f"assets/STATUS.md missing keyword: {kw}")

    readme_tpl = (REPO / "assets" / "任务卡_README.md").read_text(encoding="utf-8")
    check("协作规矩.md" in readme_tpl, "assets/任务卡_README.md must point to 协作规矩.md")
    check("| T1 |" not in readme_tpl, "assets/任务卡_README.md must not have real '| T1 |' example row")

    rules_tpl = (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8")
    for kw in (
        "## 会出错",
        "## 建议",
        "NEEDS_FIX",
        "只按“会出错”返工",
        "核查类卡不替复核方划范围",
        "闸门查交付物本身",
        "计数和派生数一律脚本给出",
        "主控收口三查",
        "archive_status.py",
        "重开最终交付物",
        "计数与派生数一律由脚本",
    ):
        check(kw in rules_tpl, f"assets/协作规矩.md missing keyword: {kw}")

    agents_tpl = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8")
    for kw in ("环境坑.md", "决策登记表_全文.md", "文档/协作规矩.md", "文档/关键数字.md", "本项目例外", "<!-- board:start -->", "<!-- board:end -->"):
        check(kw in agents_tpl, f"assets/AGENTS.md missing keyword: {kw}")

    card_tpl = (REPO / "assets" / "任务卡_模板.md").read_text(encoding="utf-8")
    for kw in ("主控在立项前看过什么", "## 会出错", "NEEDS_FIX", "环境坑.md", "文档/协作规矩.md", "产物类型", "成品给谁看"):
        check(kw in card_tpl, f"assets/任务卡_模板.md missing keyword: {kw}")

    adv_ref = (REPO / "references" / "advanced.md").read_text(encoding="utf-8")
    for kw in (
        "模型战绩.csv",
        "任务契约",
        "两个不同字段，不得混用",
        "短链路（1–2 个 agent、产物简单）可跳过独立复核",
    ):
        check(kw in adv_ref, f"references/advanced.md missing keyword: {kw}")


def test_r1_a003_distinguishes_status_vs_agents() -> None:
    """A003 message distinguishes STATUS overflow (archive_status.py) vs AGENTS overflow (§3.5)."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        big_table = "".join(f"| D-{i:03d} | {'决策内容填充' * 40} |\n" for i in range(1, 140))
        write(
            line / "AGENTS.md",
            base_agents.replace("| ID | 决策 |\n|---|---|\n", "| ID | 决策 |\n|---|---|\n" + big_table),
        )
        check(len((line / "AGENTS.md").read_bytes()) > 25_000, "fixture AGENTS.md must exceed 25KB")
        rc, out = run(line)
        check(
            rc == 1 and "[A003] ❌" in out and "AGENTS 超限多半在 §3.5" in out and "决策登记表_全文.md" in out,
            "AGENTS-only A003 overflow (>25KB) must fail under default a003_strict=True and point to §3.5 migration:\n" + out,
        )
        check("STATUS 超限" not in out, "AGENTS-only overflow must not print STATUS 超限:\n" + out)
        write(line / "handoff_config.json", '{"a003_strict": false}\n')
        rc_lax, out_lax = run(line)
        check(
            rc_lax == 0 and "[A003] ⚠️" in out_lax and "AGENTS 超限多半在 §3.5" in out_lax and "决策登记表_全文.md" in out_lax,
            "AGENTS-only A003 overflow (>25KB) must downgrade to WARN when a003_strict=false:\n" + out_lax,
        )


# =====================================================================
# 0.4.1 Regression Tests (22 items: A1–A10, B1, C1–C8, D1–D3)
# =====================================================================


def test_041_a1_board_template() -> None:
    """A1: assets/AGENTS.md §4 uses unticked Tx/Ty/Tz; template-only board fails H008 and warns A004."""
    agents_tpl = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8")
    sec4_tpl = checker_mod.section(agents_tpl, "4", {"任务看板", "下一步任务看板"})
    check("[x]" not in sec4_tpl.lower(), "assets/AGENTS.md §4 must not pre-tick any template task:\n" + sec4_tpl)
    check(not re.search(r"\bT[1-9]\b", sec4_tpl), "assets/AGENTS.md §4 must not use real T1..T9 IDs:\n" + sec4_tpl)
    check("Tx" in sec4_tpl and "Ty" in sec4_tpl, "assets/AGENTS.md §4 should use Tx/Ty placeholders:\n" + sec4_tpl)

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "文档" / "任务卡" / "T1_数据清洗.md",
            "# T1 数据清洗\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        base_head = (line / "AGENTS.md").read_text(encoding="utf-8").split("## 4. 任务看板")[0]
        # Case 1: §4 copied directly from assets/AGENTS.md (with board markers + template placeholder lines)
        write(line / "AGENTS.md", base_head + sec4_tpl + "\n")
        rc, out = run(line)
        check(rc == 1 and "[H008] ❌" in out, "board with only template rows must fail H008:\n" + out)
        check("[A004] ⚠️" in out, "board with only template rows must not pass A004:\n" + out)
        check(
            "[A007] ⚠️" in out and "sync_board.py" in out and "T1 卡面" not in out,
            "marked template §4 must prompt sync_board.py on A007 without false status collision on T1:\n" + out,
        )
        # Legacy unmarked §4 with Tx/Ty/Tz placeholders still passes A007 directly
        sec4_unmarked = sec4_tpl.replace("<!-- board:start -->\n", "").replace("<!-- board:end -->\n", "").replace("<!-- board:end -->", "")
        write(line / "AGENTS.md", base_head + sec4_unmarked + "\n")
        rc_unm, out_unm = run(line)
        check("[A007] ✅" in out_unm, "unmarked template §4 must not collide with real T1 card on A007:\n" + out_unm)

        # Case 2: Even if user left old pre-ticked `[x] **T1【待填】**`, H008 & A004 still reject template-only board
        write(
            line / "AGENTS.md",
            base_head + "## 4. 任务看板\n- [x] **T1【待填】** —— ✅完成 2026-06-15\n- [ ] **T2【待填】**\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[H008] ❌" in out and "[A004] ⚠️" in out,
              "pre-ticked placeholder row must not count as real task or checked item:\n" + out)


def test_041_a2_status_placeholder_scope() -> None:
    """A2: Literal YYYY-MM-DD in STATUS prose/code blocks does not fail H005; template positions fail with clear detail."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Pasting checker hint text with literal YYYY-MM-DD inside 怎么验证的 (real bug reproduction)
        write(
            line / "STATUS.md",
            "# STATUS.md — 增量 Handoff\n\n"
            "## Handoff（2026-09-15，T13c 自检：🟡待复核）\n"
            "- **谁做的**：工具 Antigravity / 模型 Gemini / 家族 Google；角色：执行方\n"
            "### 改了什么\n修复检查器误报。\n"
            "### 怎么验证的\n"
            "之前空跑曾提示：未找到交接段（标题须含 Handoff 或以 YYYY-MM-DD 开头）；现复测输出全绿：\n"
            "```text\n--today YYYY-MM-DD  覆盖日期\n```\n"
            "### 没做什么\n无。\n"
            "### 不确定处\n无。\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[H005] ✅" in out, "YYYY-MM-DD quoted in prose/fenced block must pass H005:\n" + out)

        # Unfilled template heading must fail H005 and explain why (never print '已填')
        raw_status_tpl = (REPO / "assets" / "STATUS.md").read_text(encoding="utf-8")
        write(line / "STATUS.md", raw_status_tpl)
        rc, out = run(line)
        check(rc == 1 and "[H005] ❌" in out, "raw STATUS template must fail H005:\n" + out)
        h005_block = out.split("[H005]")[1].split("[H006]")[0]
        check("已填" not in h005_block and ("占位符" in h005_block or "真实日期" in h005_block),
              "failed H005 detail must explain what is missing instead of saying 已填:\n" + h005_block)


def test_041_a3_h003_vs_handoff_date() -> None:
    """A3: H003 compares §3 date against STATUS latest handoff date (falls back to today only when STATUS has no handoffs)."""
    doc = checker_mod.__doc__ or ""
    check("STATUS" in doc and ("最新交接" in doc or "交接日期" in doc),
          "check_handoff.py docstring must state H003 now compares with STATUS handoff date")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Project paused for 35 days: §3 is 2026-09-14, STATUS latest handoff is 2026-09-15, today is 2026-10-20 -> PASS
        agents_txt = (line / "AGENTS.md").read_text(encoding="utf-8").replace("2026-09-15", "2026-09-14")
        write(line / "AGENTS.md", agents_txt)
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-15，T1 收口）\n"
            "- **谁做的**：主控\n- **改了什么**：T1 收口。\n- **怎么验证的**：脚本全过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        res = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-10-20"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res.returncode == 0 and "[H003] ✅" in res.stdout,
              "paused project (>30d since both §3 and STATUS) must pass H003:\n" + res.stdout)

        # New handoff on 2026-09-25 while §3 stayed at 2026-09-14 (lag = 11d > 7d) -> FAIL H003
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-25，T2 交回）\n"
            "- **谁做的**：执行方\n- **改了什么**：完成 T2。\n- **怎么验证的**：脚本全过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        res2 = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-10-20"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res2.returncode == 1 and "[H003] ❌" in res2.stdout,
              "§3 lagging >7 days behind STATUS latest handoff must fail H003:\n" + res2.stdout)

        # No handoff headings in STATUS at all -> fallback to comparing §3 against today -> FAIL H003
        write(line / "STATUS.md", "# STATUS\n\n本文件尚未写入交接段，仅记录建档日期 2026-09-15 供初始化核验使用，长度超过五十个字符。\n")
        res3 = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-10-20"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res3.returncode == 1 and "[H003] ❌" in res3.stdout,
              "when STATUS has no handoff blocks, H003 must fall back to comparing against today:\n" + res3.stdout)


def test_041_a4_skip_closed_cards_and_reviews() -> None:
    """A4: A006, A009, A012 skip ✅/🗄️ cards (including letter-suffixed & no-underscore names) and report skipped counts."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        # Closed & deprecated cards that exceed 15KB and have >400-char rows + old review reports without PASS/NEEDS_FIX
        write(
            cards_dir / "T10b_配图.md",
            "# T10b\n\n## 进度回写\n- 状态：✅已收口\n- 执行方：" + ("甲" * 450) + "\n\n## 内容\n" + ("乙" * 5500),
        )
        write(
            cards_dir / "T10h图集.md",
            "# T10h\n\n## 进度回写\n- 状态：🗄️作废\n- 主控收口：" + ("丙" * 430) + "\n\n## 内容\n" + ("丁" * 5500),
        )
        write(line / "文档" / "T10b_复核_GLM_20261108.md", "# T10b 旧复核\n结论通过，无单独结论行。\n")
        write(line / "文档" / "T10bR1_复核_DeepSeek.md", "# T10b 返修复核\n同意收口。\n")
        write(line / "文档" / "T10h复核报告.md", "# T10h 无下划线复核报告\n已作废。\n")

        base_head = (line / "AGENTS.md").read_text(encoding="utf-8").split("## 4. 任务看板")[0]
        write(
            line / "AGENTS.md",
            base_head + "## 4. 任务看板\n- [ ] **T10b 配图**✅、**T10h 图集**🗄️\n- [x] **T1 初稿**\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A006] ✅" in out and "跳过 2 张收口/作废" in out,
              "A006 must skip closed/deprecated bloated cards and show skipped count:\n" + out)
        check("[A009] ✅" in out and "跳过 2 张收口/作废" in out,
              "A009 must skip closed/deprecated long rows and show skipped count:\n" + out)
        check("[A012] ✅" in out and "跳过 3 份收口/作废卡报告" in out,
              "A012 must skip review reports of closed/deprecated cards and show skipped count:\n" + out)

        # Active cards & unmatched/active review reports MUST still be checked
        write(
            cards_dir / "T12h_图集正式版.md",
            "# T12h\n\n## 进度回写\n- 状态：🟡待复核\n\n## 版式\n" + ("戊" * 5500)
            + "\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(
            cards_dir / "T12f_汇总两图.md",
            "# T12f\n\n## 进度回写\n- 状态：🔵待收口\n- 主控收口：" + ("己" * 457)
            + "\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(line / "文档" / "T12h_复核_混元.md", "# T12h 复核\n缺末尾结论行。\n")
        write(line / "文档" / "T99_复核_未知卡.md", "# 无对应卡的复核报告\n缺末尾结论行。\n")
        write(
            line / "AGENTS.md",
            base_head + "## 4. 任务看板\n- [ ] **T10b 配图**✅、**T10h 图集**🗄️、**T12h 图集正式版**⬜、**T12f 汇总图**🔵\n- [x] **T1 初稿**\n",
        )
        rc, out = run(line)
        check("[A006] ⚠️" in out and "T12h_图集正式版.md" in out and "T10b" not in out,
              "A006 must flag only active oversized card T12h:\n" + out)
        check("[A009] ⚠️" in out and "T12f_汇总两图.md" in out and "T10b" not in out,
              "A009 must flag only active card T12f:\n" + out)
        check(
            "[A012] ⚠️" in out and "T12h_复核_混元.md" in out and "T99_复核_未知卡.md" in out
            and "T10b" not in out and "T10h" not in out,
            "A012 must flag active-card & unmatched review reports while skipping closed ones:\n" + out,
        )


def test_041_a5_a002_display_constants() -> None:
    """A5: A002 ignores *_COLORS / palette constants / inline noqa while catching caliber constant drift."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "scripts" / "plot_map1.py",
            "ZONE_COLORS = {'I': '#1b9e77', 'II': '#d95f02'}\n"
            "FIG_PALETTE = ['#112233', '#445566']\n"
            "DAM = {'NO_DAM': '#ECEFF1', 'P1': '#B2E2E2'}\n"
            "TEMP_LABELS = ['甲', '乙']  # noqa: A002\n",
        )
        write(
            line / "scripts" / "plot_map2.py",
            "ZONE_COLORS = {'I': '#7570b3', 'II': '#e7298a'}\n"
            "FIG_PALETTE = ['#abcdef', '#fedcba']\n"
            "DAM = {'NO_DAM': '#E8EDF0', 'P1': '#F7FCFD'}\n"
            "TEMP_LABELS = ['甲', '丙']  # noqa: A002\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A002] ✅" in out,
              "display/color constants and # noqa: A002 lines must not trigger A002:\n" + out)

        # Caliber constant drift MUST still warn A002
        write(
            line / "scripts" / "plot_map1.py",
            (line / "scripts" / "plot_map1.py").read_text(encoding="utf-8")
            + "ZONE_NAMES = ['贺兰山', '银川平原']\n",
        )
        write(
            line / "scripts" / "plot_map2.py",
            (line / "scripts" / "plot_map2.py").read_text(encoding="utf-8")
            + "ZONE_NAMES = ['贺兰山', '银川平原', '六盘山']\n",
        )
        rc, out = run(line)
        check(
            rc == 0 and "[A002] ⚠️" in out and "ZONE_NAMES" in out
            and "ZONE_COLORS" not in out and "DAM:" not in out and "TEMP_LABELS" not in out,
            "A002 must report caliber constant ZONE_NAMES while keeping display constants excluded:\n" + out,
        )


def test_041_a6_a011_recent_five_handoffs() -> None:
    """A6: A011 inspects the most recent 5 handoff blocks (including ### subheadings and varied heading formats)."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))

        def _seg(head: str, body_pad: int = 10, omit_uncertain: bool = False) -> str:
            unc = "" if omit_uncertain else "### 不确定处\n无。\n"
            return (
                f"{head}\n"
                "- **谁做的**：执行方\n"
                f"### 改了什么\n{'改' * body_pad}\n"
                "### 怎么验证的\n`python check.py` 通过。\n"
                "### 没做什么\n无。\n"
                f"{unc}"
            ).rstrip()

        # 6 blocks: #1 (6th from end) is 900 chars (ignored); #3 (in recent 5) is 900 chars; #4 misses 不确定处; #6 (latest) is valid!
        segs = [
            _seg("## Handoff（2026-09-10，T1 旧超长段）", body_pad=820),
            _seg("## 交接（2026-09-11，T2）", body_pad=20),
            _seg("## Handoff（2026-09-12，T13a 复核：🔵待收口）", body_pad=820),
            _seg("## [2026-09-13] T13b 执行方", body_pad=20, omit_uncertain=True),
            _seg("## T13c 交回（2026-09-14）", body_pad=20),
            _seg("## Handoff（2026-09-15，主控收口）", body_pad=20),
        ]
        write(line / "STATUS.md", "# STATUS\n\n" + "\n\n".join(segs) + "\n")
        rc, out = run(line)
        check(
            rc == 0 and "[A011] ⚠️" in out
            and "T13a 复核" in out and "超 800 字" in out
            and "[2026-09-13] T13b 执行方" in out and "缺节：不确定处" in out
            and "T1 旧超长段" not in out,
            "A011 must check recent 5 blocks (catching #3 and #4 even when #6 is short) and ignore 6th-oldest #1:\n" + out,
        )


def test_041_a7_a013_decision_chain() -> None:
    """A7: A013 checks duplicate IDs and ACTIVE/SUPERSEDED chain consistency (supporting |r|>0.8 cells, blank lines, migrated-out targets)."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")

        valid_table = (
            "## 3.5 决策登记表\n\n"
            "| ID | 状态 | 决策 | 取值/口径 | 理由 | 日期 | 证据文档 | 取代了谁 | 被谁取代 |\n"
            "|----|------|------|-----------|------|------|----------|----------|----------|\n"
            "| D-01 | SUPERSEDED | 旧口径 | 初版 | 历史 | 2026-09-10 | ->a.md | -- | D-03 |\n\n"
            "| D-32 | ACTIVE | 因子筛选 | |r|>0.8 按优先级留一，VIF>10 剔除 | 去共线 | 2026-09-12 | ->b.md | -- | -- |\n"
            "| D-03 | ACTIVE | 新口径 | 修订版 | 复核修正 | 2026-09-14 | ->c.md | D-01 | -- |\n"
            "| D-60 | ACTIVE | 全文结构 | 9 章版 | 老师定 | 2026-09-15 | ->d.md | D-55 | -- |\n\n"
        )
        write(
            line / "AGENTS.md",
            base_agents.replace("## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n", valid_table),
        )
        rc, out = run(line)
        check(rc == 0 and "[A013] ✅" in out and "4 条决策链自洽" in out,
              "valid decision table (with blank line, |r|>0.8 pipe in cell, and migrated-out D-55) must pass A013:\n" + out)

        broken_table = (
            "## 3.5 决策登记表\n\n"
            "| ID | 状态 | 决策 | 取值/口径 | 理由 | 日期 | 证据文档 | 取代了谁 | 被谁取代 |\n"
            "|----|------|------|-----------|------|------|----------|----------|----------|\n"
            "| D-38 | ACTIVE | 水指标 | 产水量 | 初定 | 2026-09-10 | ->a.md | -- | -- |\n"
            "| D-51 | ACTIVE | 水源涵养 | 水量平衡法 | 修订 | 2026-09-12 | ->b.md | D-38 | -- |\n"
            "| D-38 | ACTIVE | 重复号 | 重复 | 误贴 | 2026-09-12 | ->b.md | -- | -- |\n"
            "| D-47 | SUPERSEDED | 旧交付 | 已废 | 改版 | 2026-09-13 | ->c.md | -- | -- |\n"
            "| D-20 | ACTIVE | 拦沙量 | 公式 | 有效 | 2026-09-14 | ->d.md | -- | D-21 |\n\n"
        )
        write(
            line / "AGENTS.md",
            base_agents.replace("## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n", broken_table),
        )
        rc, out = run(line)
        check(
            rc == 0 and "[A013] ⚠️" in out
            and "D-51／D-38" in out
            and "重复 ID：D-38" in out
            and "D-47 为 SUPERSEDED 但未填“被谁取代”" in out
            and "D-20 为 ACTIVE 但填了“被谁取代”" in out,
            "broken decision chain must report all 4 categories in A013:\n" + out,
        )


def test_041_a8_a014_agents_placeholders() -> None:
    """A8: A014 reports remaining 【待填】 counts by section and calls out unfilled §5 不可混用的维度."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        raw_agents = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8")
        # Fill only TL;DR, §3, and §4 so H001-H009 pass, leaving remaining 【待填】 in §1, §2, §5, §5.5, §6, §7
        partially_filled = (
            raw_agents
            .replace("【待填：例 T3 进行中】", "T1 准备中（2026-09-15）")
            .replace("【待填：第一个动作，精确到文件/命令】", "运行 python scripts/clean.py")
            .replace("【待填：无 / 等用户确认 X / 等数据下载】", "无")
            .replace("- ✅ 【待填：最近完成的事，带日期。例 2026-06-15：数据集 X 已下载清洗，落在 <路径>】", "- ✅ 2026-09-15：完成骨架搭建")
            .replace("- ✅ 【待填：另一件完成的事】\n", "")
            .replace("  - 【待填：例：数据 A 的口径与文献 B 不一致，已对比三种口径均不匹配（详见 `reports/xxx.md`），等导师确认选哪种。无阻塞则填\"无\"。】", "  - 无")
        )
        partially_filled = re.sub(
            r"## 4\. 下一步任务看板.*?(?=\n## 5\.)",
            "## 4. 下一步任务看板\n- [x] **T0 骨架初始化**\n- [ ] **T1 数据清洗**\n",
            partially_filled,
            flags=re.DOTALL,
        )
        write(line / "AGENTS.md", partially_filled)
        rc, out = run(line)
        check(
            rc == 0 and "[A014] ⚠️" in out
            and "剩余" in out and "§1:" in out and "§5:" in out
            and "§5“不可混用的维度”尚未填写" in out,
            "partially filled Mode A skeleton must pass H-gates and warn A014 with section counts & §5 dimension alert:\n" + out,
        )


def test_041_a9_a015_missing_or_empty_cards_dir() -> None:
    """A9: Missing 文档/任务卡/ or 0 cards emits A015 advisory stating card checks were not executed."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        rc, out = run(line)
        check(
            rc == 0 and "[A015] ⚠️" in out and "未找到 文档/任务卡/" in out and "A005—A009" in out,
            "missing 文档/任务卡/ must warn A015:\n" + out,
        )
        (line / "文档" / "任务卡").mkdir(parents=True, exist_ok=True)
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[A015] ⚠️" in out2 and "0 张任务卡" in out2 and "A005—A009" in out2,
            "empty 文档/任务卡/ (0 cards) must warn A015:\n" + out2,
        )
        write(
            line / "文档" / "任务卡" / "T1_初稿.md",
            "# T1\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        rc3, out3 = run(line)
        check(rc3 == 0 and "[A015] ✅" in out3, "non-empty 文档/任务卡/ must pass A015:\n" + out3)


def test_041_a10_summary_counts() -> None:
    """A10: Footer distinguishes fail count and advisory count; never says 全部通过 when advisories exist."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Make line 100% green (0 fails, 0 advisories)
        write(line / "文档" / "协作规矩.md", (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "关键数字.md", (REPO / "assets" / "关键数字.md").read_text(encoding="utf-8"))
        write(line / "文档" / "对外名称对照.md", (REPO / "assets" / "对外名称对照.md").read_text(encoding="utf-8"))
        write(
            line / "文档" / "任务卡" / "T1_初稿.md",
            "# T1\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        write(
            line / "文档" / "任务卡" / "T2_方法.md",
            "# T2\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-15）\n"
            "- **谁做的**：主控\n- **改了什么**：建项。\n- **怎么验证的**：自检通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        rc, out = run(line)
        check(rc == 0 and "0 项失败，0 条提示（全部通过）。" in out,
              "0 fails and 0 advisories must print '0 项失败，0 条提示（全部通过）。':\n" + out)

        # Trigger 1 advisory (delete cards dir -> A015 warns)
        for fp in (line / "文档" / "任务卡").glob("*.md"):
            fp.unlink()
        rc2, out2 = run(line)
        check(rc2 == 0 and "0 项失败，1 条提示。" in out2 and "全部通过" not in out2,
              "0 fails with 1 advisory must print '0 项失败，1 条提示。' and NOT '全部通过':\n" + out2)


def test_041_b1_archive_preserves_eol() -> None:
    """B1: archive_status.py preserves LF (0 CRLF) and CRLF (100% CRLF) across STATUS, AGENTS, and new archive files."""
    for eol_name, eol in (("LF", "\n"), ("CRLF", "\r\n")):
        with tempfile.TemporaryDirectory() as temp:
            line = Path(temp)
            blocks = []
            for day in range(4, 16):  # 12 handoffs -> archive 2, keep 10
                d_str = f"2026-09-{day:02d}"
                blocks.append(
                    f"### Handoff（{d_str}，T{day}）\n"
                    "- **谁做的**：执行方\n"
                    f"### 改了什么\n完成第 {day} 步。\n"
                    "### 怎么验证的\n脚本重开交付物核对通过。\n"
                    "### 没做什么\n无。\n"
                    "### 不确定处\n无。"
                )
            status_content = "# STATUS.md — 增量 Handoff\n\n> 只记增量。\n\n" + "\n\n".join(blocks) + "\n"
            sec3_bullets = "\n".join(f"- ✅ 2026-09-{d:02d}：快照 {d}" for d in range(9, 16))  # 7 items -> archive 3, keep 4+1
            agents_content = (
                "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
                "> - **当前阶段**：进行中\n> - **下一步**：下一步\n> - **阻塞**：无\n\n"
                f"## 3. 现在在哪\n{sec3_bullets}\n- **阻塞**：无\n- `→ 见 STATUS.md`\n\n"
                "## 4. 任务看板\n- [x] **T1 完成**\n"
            )
            write_bytes_eol(line / "STATUS.md", status_content, eol)
            write_bytes_eol(line / "AGENTS.md", agents_content, eol)

            before_blocks = checker_mod.handoff_blocks((line / "STATUS.md").read_bytes().decode("utf-8"))
            check(len(before_blocks) == 12, f"{eol_name}: expected 12 handoffs before archive, got {len(before_blocks)}")

            arc_rc, arc_out, arc_err = run_archiver(line, "--keep", "10", "--agents-keep", "5")
            check(arc_rc == 0, f"{eol_name}: archive_status failed: {arc_out}\n{arc_err}")

            status_arch = line / "文档" / "STATUS_归档_至2026-09-05.md"
            agents_arch = line / "文档" / "AGENTS_归档_至2026-09-11.md"
            check(status_arch.is_file() and agents_arch.is_file(), f"{eol_name}: archive files must exist")

            for target in (line / "STATUS.md", status_arch, line / "AGENTS.md", agents_arch):
                raw = target.read_bytes()
                crlf_cnt = raw.count(b"\r\n")
                lf_cnt = raw.count(b"\n")
                if eol == "\n":
                    check(crlf_cnt == 0 and lf_cnt > 0, f"LF input produced {crlf_cnt} CRLFs in {target.name}")
                else:
                    check(crlf_cnt > 0 and crlf_cnt == lf_cnt,
                          f"CRLF input produced bare LF in {target.name} (crlf={crlf_cnt}, lf={lf_cnt})")

            kept_blocks = checker_mod.handoff_blocks((line / "STATUS.md").read_bytes().decode("utf-8"))
            arch_blocks = checker_mod.handoff_blocks(status_arch.read_bytes().decode("utf-8"))
            check(
                len(kept_blocks) == 10 and len(arch_blocks) == 2 and len(kept_blocks) + len(arch_blocks) == len(before_blocks),
                f"{eol_name}: handoff count mismatch: before={len(before_blocks)}, kept={len(kept_blocks)}, arch={len(arch_blocks)}",
            )


def test_041_c1_agents_cross_family_review() -> None:
    """C1: Universal cross-family review rule lives in assets/协作规矩.md §三; assets/AGENTS.md §5 points to 文档/协作规矩.md."""
    agents_tpl = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8")
    sec5 = checker_mod.section(agents_tpl, "5", {"铁律 / 约定", "铁律"})
    check("文档/协作规矩.md" in sec5 and "本项目例外" in sec5, "assets/AGENTS.md §5 must point to 文档/协作规矩.md and include 本项目例外")
    check("复核人不同" not in sec5, "assets/AGENTS.md §5 must remove outdated （复核人不同） wording")
    rules_tpl = (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8")
    check("必须跨模型家族独立复核" in rules_tpl and "复核人不同" not in rules_tpl, "assets/协作规矩.md must say 必须跨模型家族独立复核")


def test_041_c2_example_filled_agents() -> None:
    """C2: references/example_filled_AGENTS.md matches current template and passes H001–H009 + A001 in a temp project."""
    ex = (REPO / "references" / "example_filled_AGENTS.md").read_text(encoding="utf-8")
    for kw in ("Scope：line", "## 3.5 决策登记表", "必须跨模型家族独立复核", "文档/任务卡/"):
        check(kw in ex, f"references/example_filled_AGENTS.md missing required current-template element: {kw}")
    check("任务规划_桥梁冲刷评估.md" not in ex, "example_filled_AGENTS.md must not point to legacy flat plan file")

    with tempfile.TemporaryDirectory() as temp:
        proj = Path(temp)
        write(proj / "AGENTS.md", ex)
        write(proj / "CLAUDE.md", (REPO / "assets" / "CLAUDE.md").read_text(encoding="utf-8"))
        write(
            proj / "STATUS.md",
            "# STATUS.md — 增量 Handoff\n\n"
            "## Handoff（2026-06-15，T2 收口）\n"
            "- **谁做的**：主控 Claude / Anthropic\n"
            "- **改了什么**：完成 T2 两期 DEM 差分收口并登记 D-03。\n"
            "- **怎么验证的**：重开 `outputs/dem_diff_bridge.tif` 核对投影与中误差，运行 `check_handoff.py` 通过。\n"
            "- **没做什么**：T4 待断面到齐。\n"
            "- **不确定处**：无。\n",
        )
        for cid, st in (("T1_航测", "✅已收口"), ("T2_差分", "✅已收口"), ("T3_水文", "✅已收口"), ("T4_建模", "⏳执行中"), ("T5_初稿", "⬜可派")):
            write(
                proj / "文档" / "任务卡" / f"{cid}.md",
                f"# {cid}\n\n## 进度回写\n- 状态：{st}\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
            )
        res = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(proj), "--today", "2026-06-16"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        out = res.stdout
        check(res.returncode == 0, "example_filled_AGENTS.md project must exit 0:\n" + out)
        for hcode in (f"H00{i}" for i in range(1, 10)):
            check(f"[{hcode}] ✅ PASS" in out, f"example_filled_AGENTS.md must pass {hcode}:\n" + out)
        for acode in ("A001", "A013", "A014"):
            check(f"[{acode}] ✅ PASS" in out, f"example_filled_AGENTS.md must pass {acode}:\n" + out)


def test_041_c3_readme_dedup_no_progress_log() -> None:
    """C3: README.md links to SKILL.md instead of duplicating the 3 long checklists, and drops 进度日志.md."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    check("进度日志" not in readme, "README.md must remove SKILL.md-absent 进度日志 / 进度日志.md")
    for dup_heading in ("## 生成的文件骨架", "## AGENTS.md 的板块（顺序即优先级）", "## 跨软件能续的十个硬要求"):
        check(dup_heading not in readme, f"README.md must not maintain duplicate full section: {dup_heading}")
    check("SKILL.md#" in readme, "README.md summary must link to SKILL.md sections")


def test_041_c4_skill_description_and_size() -> None:
    """C4: SKILL.md frontmatter description includes inapplicable scenarios and file stays <= 15KB."""
    skill_bytes = (REPO / "SKILL.md").read_bytes()
    check(len(skill_bytes) <= 15_000, f"SKILL.md must stay <= 15000B, got {len(skill_bytes)}B")
    skill_text = skill_bytes.decode("utf-8")
    fm_match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", skill_text, re.DOTALL)
    check(bool(fm_match), "SKILL.md must have valid YAML frontmatter")
    desc_lines = [ln for ln in fm_match.group(1).splitlines() if ln.startswith("description:")]
    check(len(desc_lines) == 1, "SKILL.md frontmatter must contain description line")
    desc = desc_lines[0]
    for kw in ("不适用", "单文件小脚本", "纯翻译或问答"):
        check(kw in desc, f"SKILL.md frontmatter description missing '{kw}': {desc}")


def test_041_c5_claude_import_and_copilot_cli() -> None:
    """C5: assets/CLAUDE.md keeps prose instruction and adds @AGENTS.md import; README compatibility table covers Copilot CLI."""
    claude_md = (REPO / "assets" / "CLAUDE.md").read_text(encoding="utf-8")
    check("请先读本文件所在目录的 `AGENTS.md`" in claude_md, "assets/CLAUDE.md must retain 请先读... sentence")
    check(bool(re.search(r"(?m)^@AGENTS\.md\s*$", claude_md)),
          "assets/CLAUDE.md must have standalone @AGENTS.md import outside backticks:\n" + claude_md)
    check(checker_mod.pointer_ok(claude_md), "assets/CLAUDE.md must pass pointer_ok()")

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    check("Copilot CLI" in readme, "README.md compatibility table must include verified GitHub Copilot CLI row")


def test_041_c6_status_template_and_compat() -> None:
    """C6: assets/STATUS.md drops 现状一屏; checker and archiver work on both old (with 现状一屏) and new STATUS.md."""
    status_tpl = (REPO / "assets" / "STATUS.md").read_text(encoding="utf-8")
    check("现状一屏" not in status_tpl, "assets/STATUS.md must remove duplicate 现状一屏 block")

    for label, header_extra in (
        ("new_no_snapshot", ""),
        ("old_with_snapshot", "## 现状一屏（2026-09-01 更新）\n> **阶段**：T1 完成\n> **唯一闸门/阻塞**：无\n\n"),
    ):
        with tempfile.TemporaryDirectory() as temp:
            line = build(Path(temp))
            blocks = [
                f"## Handoff（2026-09-{d:02d}，T{d}）\n"
                "- **谁做的**：执行方\n- **改了什么**：更新。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。"
                for d in range(4, 16)
            ]
            write(line / "STATUS.md", "# STATUS.md\n\n" + header_extra + "\n\n".join(blocks) + "\n")
            rc, out = run(line)
            check(rc == 0 and "[H005] ✅" in out and "[H006] ✅" in out and "[A011] ✅" in out,
                  f"{label}: checker failed before archive:\n{out}")
            arc_rc, arc_out, _ = run_archiver(line, "--keep", "10")
            check(arc_rc == 0 and "已归档 2 段" in arc_out, f"{label}: archiver failed:\n{arc_out}")
            rc2, out2 = run(line)
            check(rc2 == 0 and "[H005] ✅" in out2 and "[H006] ✅" in out2 and "[A011] ✅" in out2,
                  f"{label}: checker failed after archive:\n{out2}")


def test_041_c7_staged_sample_handoff_rule() -> None:
    """C7: 协作规矩.md specifies keeping ⏳ and writing '样张待主控看' (not 🟡) for sample handoffs; 任务卡_README.md points to it."""
    readme_tpl = (REPO / "assets" / "任务卡_README.md").read_text(encoding="utf-8")
    readme_rules_ptr = readme_tpl.split("## 卡面规矩", 1)[1].split("## 例行签核提示词", 1)[0]
    check("协作规矩.md" in readme_rules_ptr, "assets/任务卡_README.md 卡面规矩 must point to 协作规矩.md")
    rules_tpl = (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8")
    check(
        "样张待主控看" in rules_tpl and "⏳" in rules_tpl and "🟡" in rules_tpl,
        "assets/协作规矩.md must document staged sample handoff rule (⏳ + 样张待主控看, not 🟡)",
    )


def test_041_c8_english_files_cleanup() -> None:
    """C8: 6 English placeholder files removed; README.en.md is real English overview <= 60 lines."""
    removed = (
        "SKILL.en.md",
        "assets/AGENTS_EN.md",
        "assets/STATUS_EN.md",
        "assets/source_EN.txt",
        "assets/task_cards_README.md",
        "assets/task_plan_template.md",
    )
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    for rel in removed:
        check(not (REPO / rel).exists(), f"retired English placeholder file must be deleted: {rel}")
        check(Path(rel).name not in readme, f"README.md must not reference deleted file {rel}")

    en_path = REPO / "README.en.md"
    check(en_path.is_file(), "README.en.md must exist")
    en_text = en_path.read_text(encoding="utf-8")
    en_lines = en_text.splitlines()
    check(10 <= len(en_lines) <= 60, f"README.en.md must be 10..60 lines, got {len(en_lines)}")
    check("pending update" not in en_text.lower() and "temporarily retired" not in en_text.lower(),
          "README.en.md must be a real English overview, not a retired placeholder")
    for kw in ("AGENTS.md", "git clone", "README.md", "SKILL.md"):
        check(kw in en_text, f"README.en.md missing key content '{kw}'")
    check("README.en.md" in readme, "README.md should link to README.en.md")


def test_041_d1_github_actions_ci() -> None:
    """D1: GitHub Actions workflow runs tests/test_skill.py across Ubuntu, macOS, and Windows."""
    ci_file = REPO / ".github" / "workflows" / "ci.yml"
    check(ci_file.is_file(), ".github/workflows/ci.yml must exist")
    ci_text = ci_file.read_text(encoding="utf-8")
    for runner in ("ubuntu-latest", "macos-latest", "windows-latest"):
        check(runner in ci_text, f"ci.yml must include {runner}")
    check("tests/test_skill.py" in ci_text, "ci.yml must execute tests/test_skill.py")


def test_041_d2_no_assets_pycache() -> None:
    """D2: Running test_skill.py and scripts (even without -B) leaves no __pycache__ inside assets/."""
    for fp in (REPO / "tests" / "test_skill.py", HANDOFF_LIB, CHECKER, ARCHIVER):
        src = fp.read_text(encoding="utf-8")
        check("dont_write_bytecode = True" in src, f"{fp.name} must set sys.dont_write_bytecode = True")

    # Spawn a subprocess WITHOUT -B or PYTHONDONTWRITEBYTECODE to invoke both scripts' --help
    env_no_b = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    env_no_b["PYTHONIOENCODING"] = "utf-8"
    env_no_b["PYTHONUTF8"] = "1"
    for script in (CHECKER, ARCHIVER):
        res = subprocess.run(
            [sys.executable, str(script), "--help"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_no_b,
        )
        check(res.returncode == 0, f"{script.name} --help failed")

    check(not (ASSETS_DIR / "__pycache__").exists(), "assets/__pycache__ must not exist after running tests/scripts")


def test_041_d3_versions_and_changelog() -> None:
    """D3: All seven scripts expose __version__ == '0.6.1' and --version; CHANGELOG.md documents 0.6.1, 0.6.0, 0.5.4, and upgrade history."""
    check(getattr(hl_mod, "__version__", None) == "0.6.1", "handoff_lib.__version__ must be '0.6.1'")
    check(getattr(checker_mod, "__version__", None) == "0.6.1", "check_handoff.__version__ must be '0.6.1'")
    check(getattr(archiver_mod, "__version__", None) == "0.6.1", "archive_status.__version__ must be '0.6.1'")

    for sname in ("handoff_lib.py", "check_handoff.py", "archive_status.py", "sync_board.py", "upgrade.py", "fingerprint.py", "cloud_drop.py"):
        script = ASSETS_DIR / sname
        res = subprocess.run(
            [sys.executable, "-B", str(script), "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        combined = (res.stdout + res.stderr).strip()
        check(res.returncode == 0 and "0.6.1" in combined, f"{script.name} --version must output 0.6.1, got: {combined}")

    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    check(bool(re.search(r"(?m)^##\s+0\.6\.1\b", changelog)), "CHANGELOG.md must have a ## 0.6.1 section")
    check(bool(re.search(r"(?m)^##\s+0\.6\.0\b", changelog)), "CHANGELOG.md must preserve ## 0.6.0 section")
    check(bool(re.search(r"(?m)^##\s+0\.5\.4\b", changelog)), "CHANGELOG.md must preserve ## 0.5.4 section")
    check(bool(re.search(r"(?m)^##\s+0\.5\.3\b", changelog)), "CHANGELOG.md must preserve ## 0.5.3 section")
    check(bool(re.search(r"(?m)^##\s+0\.5\.2\b", changelog)), "CHANGELOG.md must preserve ## 0.5.2 section")
    check(bool(re.search(r"(?m)^##\s+0\.5\.1\b", changelog)), "CHANGELOG.md must preserve ## 0.5.1 section")
    check(bool(re.search(r"(?m)^##\s+0\.5\.0\b", changelog)), "CHANGELOG.md must preserve ## 0.5.0 section")
    check("从 0.4.x 升级" in changelog, "CHANGELOG.md must include '从 0.4.x 升级' section")
    check(bool(re.search(r"(?m)^##\s+0\.4\.2\b", changelog)), "CHANGELOG.md must preserve ## 0.4.2 section")
    check(bool(re.search(r"(?m)^##\s+0\.4\.1\b", changelog)), "CHANGELOG.md must preserve ## 0.4.1 section")


def test_041_r1_mixed_heading_levels_and_archive() -> None:
    """R1: Both ## and ### handoff headings form independent segments; latest handoff date spans all; archiver preserves count & order."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # §3 is 2026-09-15; STATUS has ## Handoff (09-05) with ### inner headings, then ### 交接 (09-15)
        mixed_status = (
            "# STATUS\n\n"
            "## Handoff（2026-09-05，旧段）\n"
            "### 改了什么\n完成初版。\n### 怎么验证的\n脚本通过。\n### 没做什么\n无。\n### 不确定处\n无。\n\n"
            "## 附录记录\n\n"
            "### 交接（2026-09-15，新段三级标题）\n"
            "- **谁做的**：执行方\n- **改了什么**：完成返修。\n- **怎么验证的**：测试全过。\n- **没做什么**：无。\n- **不确定处**：无。\n"
        )
        write(line / "STATUS.md", mixed_status)
        blocks = checker_mod.handoff_blocks(mixed_status)
        _, arch_blocks, _ = archiver_mod.parse_status(mixed_status)
        check(len(blocks) == 2, f"checker must split ## and ### handoff into 2 blocks, got {len(blocks)}")
        check(len(arch_blocks) == 2, f"archiver must split ## and ### handoff into 2 blocks, got {len(arch_blocks)}")
        rc, out = run(line)
        check(rc == 0 and "[H003] ✅" in out and "[H006] ✅" in out and "[A011] ✅" in out,
              "mixed ## and ### handoff headings must use latest date 2026-09-15 and pass H003/H006/A011:\n" + out)

        # Reverse mixed order: ### (09-05) followed by ## (09-15), 12 total blocks -> archive keeps 10, archives 2, preserves order
        segs = []
        for day in range(4, 16):
            hashes = "##" if day % 2 == 0 else "###"
            d_str = f"2026-09-{day:02d}"
            if day in (6, 10, 14):
                segs.append(
                    f"{hashes} Handoff（{d_str}，第{day}段）\n"
                    f"### 改了什么\n改{day}。\n### 怎么验证的\n验{day}。\n### 没做什么\n无。\n### 不确定处\n无。"
                )
            else:
                segs.append(
                    f"{hashes} 交接（{d_str}，第{day}段）\n"
                    f"- **改了什么**：改{day}。\n- **怎么验证的**：验{day}。\n- **没做什么**：无。\n- **不确定处**：无。"
                )
        status_12 = "# STATUS.md\n\n## 现状一屏（2026-09-15 更新）\n> **阶段**：测试\n\n" + "\n\n".join(segs) + "\n"
        write(line / "STATUS.md", status_12)
        check(len(checker_mod.handoff_blocks(status_12)) == 12, "12 mixed blocks before archive")
        check(len(archiver_mod.parse_status(status_12)[1]) == 12, "archiver must see 12 mixed blocks")

        arc_rc, arc_out, _ = run_archiver(line, "--keep", "10")
        check(arc_rc == 0 and "已归档 2 段" in arc_out and "保留 10 段" in arc_out, "archiver output mismatch:\n" + arc_out)
        after_status = (line / "STATUS.md").read_text(encoding="utf-8")
        arch_file = line / "文档" / "STATUS_归档_至2026-09-05.md"
        check(arch_file.is_file(), "archived file up to 2026-09-05 must exist")
        kept_b = checker_mod.handoff_blocks(after_status)
        arch_b = checker_mod.handoff_blocks(arch_file.read_text(encoding="utf-8"))
        check(len(kept_b) == 10 and len(arch_b) == 2, f"segment count must be conserved (10+2), got {len(kept_b)}+{len(arch_b)}")
        check("2026-09-04" in arch_b[0] and "2026-09-05" in arch_b[1], "archived blocks order must be preserved")
        check("2026-09-06" in kept_b[0] and "2026-09-15" in kept_b[-1], "kept blocks order must be preserved")


def test_041_r2_card_state_ignores_fenced_blocks() -> None:
    """R2: single_card_state strips fenced code blocks inside 进度回写 before matching 状态 line."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_初稿.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")

        # Case 1: fenced ✅ example BEFORE real ⬜可派 -> must read ⬜ (unticked T2 on §4 passes A007)
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n"
            "```markdown\n- 状态：✅已收口\n```\n"
            "- 状态：⬜可派\n\n"
            "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A007] ✅" in out, "fenced ✅ before real ⬜ must not cause A007 false alarm:\n" + out)

        # Case 2: ~~~ fenced ⬜ example BEFORE real ✅已收口 on a >16KB closed card without prompts -> must read ✅
        agents_closed = (line / "AGENTS.md").read_text(encoding="utf-8").replace("- [ ] T2 方法", "- [x] T2 方法")
        write(line / "AGENTS.md", agents_closed)
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n"
            "~~~text\n- 状态：⬜可派\n~~~\n"
            "- 状态：✅已收口\n\n## 历史内容\n" + ("甲" * 6000) + "\n",
        )
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[A005] ✅" in out2 and "[A006] ✅" in out2 and "[A007] ✅" in out2,
            "fenced ⬜ before real ✅ must treat card as closed across A005/A006/A007:\n" + out2,
        )


def test_041_r3_non_hyphen_handoff_dates_and_clear_h005_h006() -> None:
    """R3: 2026/11/11, 2026.11.11, 2026年11月11日 recognized in handoffs; H005/H006 explain exact failure reason."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        for heading in (
            "## 交接（2026/09/15）",
            "## Handoff（2026.09.15）",
            "## 交接（2026年9月15日）",
            "## 2026/9/15 主控补记",
            "## T2（2026.9.15）",
        ):
            write(
                line / "STATUS.md",
                f"# STATUS\n\n{heading}\n"
                "- **谁做的**：执行方\n- **改了什么**：完成修改。\n- **怎么验证的**：脚本通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
            )
            rc, out = run(line)
            check(rc == 0 and "[H005] ✅" in out and "[H006] ✅" in out,
                  f"non-hyphen handoff heading '{heading}' must pass H005 & H006:\n{out}")

        # H005 & H006 clear messages when handoff has no date / future date / invalid date
        write(
            line / "STATUS.md",
            "# STATUS\n\n## 交接（待补日期）\n"
            "- **谁做的**：执行方\n- **改了什么**：写了超过五十个字的真实正文但忘了写日期，检查器应当说清原因。\n",
        )
        rc_nodate, out_nodate = run(line)
        check(
            rc_nodate == 1 and "未找到真实日期" in out_nodate and "STATUS None" not in out_nodate and "无有效日期" in out_nodate,
            "missing date in handoff must explain clearly in H005 and H006 without 'STATUS None':\n" + out_nodate,
        )

        write(
            line / "STATUS.md",
            "# STATUS\n\n## 交接（2099/01/01）\n"
            "- **谁做的**：执行方\n- **改了什么**：写了未来日期的正文超过五十个字，检查器应当指出是未来日期。\n",
        )
        rc_fut, out_fut = run(line)
        check(
            rc_fut == 1 and "未来日期" in out_fut and "晚于 today" in out_fut,
            "future date must explicitly report future date in H005 and H006:\n" + out_fut,
        )


def test_041_r4_sec3_placeholder_dates_ignored() -> None:
    """R4: Example dates on 【待填】 lines in §3 are excluded from H003/H006/H009; all-placeholder §3 says '§3 还是模板占位'."""
    with tempfile.TemporaryDirectory() as temp:
        proj = Path(temp)
        raw_agents = (REPO / "assets" / "AGENTS.md").read_text(encoding="utf-8")
        # Fill TL;DR and §4, leave §3 untouched (contains '【待填：...例 2026-06-15...】')
        semi_agents = (
            raw_agents
            .replace("【待填：例 T3 进行中】", "T1 进行中（2026-09-14）")
            .replace("【待填：第一个动作，精确到文件/命令】", "跑 python scripts/check_handoff.py")
            .replace("【待填：无 / 等用户确认 X / 等数据下载】", "无")
            .replace("- [ ] **Tx【待填：例 数据清洗（建真实卡后替换示例行）】**", "- [ ] **T1 数据清洗**")
        )
        write(proj / "AGENTS.md", semi_agents)
        write(proj / "CLAUDE.md", (REPO / "assets" / "CLAUDE.md").read_text(encoding="utf-8"))
        write(
            proj / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-15）\n"
            "- **谁做的**：执行方\n- **改了什么**：初始化。\n- **怎么验证的**：脚本。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        rc, out = run(proj)
        check(rc == 1 and "[H003] ❌" in out and "[H006] ❌" in out and "[H009] ✅" in out,
              "unfilled §3 must fail H003/H006 and not falsely fail H009:\n" + out)
        check("2026-06-15" not in out, "template example date 2026-06-15 in §3 must never leak into output:\n" + out)
        check("§3 还是模板占位" in out, "all-placeholder §3 must state '§3 还是模板占位':\n" + out)

        # Partially filled §3: real line has 2026-09-14, leftover 【待填】 line has newer date 2026-09-15 -> must use 2026-09-14
        partial_agents = semi_agents.replace(
            "- ✅ 【待填：另一件完成的事】",
            "- ✅ 2026-09-14：完成数据盘点\n- ✅ 【待填：例 2026-09-15：待补充示例】",
        )
        write(proj / "AGENTS.md", partial_agents)
        rc2, out2 = run(proj)
        check(rc2 == 0 and "§3 2026-09-14" in out2,
              "real §3 date 2026-09-14 must be used while ignoring date on leftover 【待填】 line:\n" + out2)


def test_041_s1_relaxed_state_line_and_unparsed_warning() -> None:
    """S1: Card state line allows space before colon and omitted list marker; unparseable card is named in A007."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        agents_all_done = (line / "AGENTS.md").read_text(encoding="utf-8").replace("- [ ] T2 方法", "- [x] T2 方法")
        write(line / "AGENTS.md", agents_all_done)
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_初稿.md", "# T1\n\n## 进度回写\n状态：✅已收口\n")
        write(cards_dir / "T2_方法.md", "# T2\n\n## 进度回写\n- 状态 : ✅已收口\n")
        rc, out = run(line)
        check(
            rc == 0 and "[A005] ✅" in out and "[A007] ✅" in out,
            "state lines without bullet ('状态：✅') or with space ('- 状态 : ✅') must parse as closed:\n" + out,
        )

        # Unparseable state line -> A007 names the card explicitly
        write(
            cards_dir / "T2_方法.md",
            "# T2\n\n## 进度回写\n- 状态：已完成但没写图标\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[A007] ⚠️" in out2 and "状态行无法解析：T2_方法.md" in out2,
            "card with unparseable state line must be named in A007 warning:\n" + out2,
        )


def test_041_s3_decision_id_normalization() -> None:
    """S3: Decision IDs like D38 and D-38 (or D05 and D-05) are normalized before chain/duplicate checks."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        agents_base = (line / "AGENTS.md").read_text(encoding="utf-8")
        bad_norm_table = (
            "## 3.5 决策登记表\n"
            "| ID | 状态 | 决策 | 取值/口径 | 理由 | 日期 | 证据文档 | 取代了谁 | 被谁取代 |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
            "| D-38 | ACTIVE | 水口径 | 产水 | 旧 | 2026-09-10 | 方案 | -- | -- |\n"
            "| D-51 | ACTIVE | 水源涵养 | 平衡法 | 新 | 2026-09-12 | T4c | D38 | -- |\n"
        )
        write(line / "AGENTS.md", agents_base.replace("## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n", bad_norm_table))
        rc, out = run(line)
        check(
            rc == 0 and "[A013] ⚠️" in out and "D-51／D-38" in out,
            "D38 without hyphen referencing D-38 ACTIVE in table must trigger A013:\n" + out,
        )

        good_norm_table = bad_norm_table.replace(
            "| D-38 | ACTIVE | 水口径 | 产水 | 旧 | 2026-09-10 | 方案 | -- | -- |",
            "| D-38 | SUPERSEDED | 水口径 | 产水 | 旧 | 2026-09-10 | 方案 | -- | D51 |",
        )
        write(line / "AGENTS.md", agents_base.replace("## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n", good_norm_table))
        rc2, out2 = run(line)
        check(rc2 == 0 and "[A013] ✅" in out2, "valid chain using D38/D51 shorthand must pass A013:\n" + out2)


def test_041_s7_handoff_heading_words_and_docs() -> None:
    """S7: Headings like '## 交回说明' are NOT treated as handoffs; docs state recognized handoff heading words."""
    skill_md = (REPO / "SKILL.md").read_text(encoding="utf-8")
    status_tpl = (REPO / "assets" / "STATUS.md").read_text(encoding="utf-8")
    check("交回说明" in skill_md and "Handoff" in skill_md and "交接" in skill_md,
          "SKILL.md must document recognized handoff heading words and note '交回说明' is excluded")
    check("交回说明" in status_tpl, "assets/STATUS.md must note '交回说明' is not a handoff heading")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        status_with_note = (
            "# STATUS\n\n"
            "## Handoff（2026-09-15）\n"
            "- **谁做的**：执行方\n- **改了什么**：初稿。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n\n"
            "## 交回说明\n"
            "这里只是一段补充说明，不是交接段，不含四节。\n"
        )
        write(line / "STATUS.md", status_with_note)
        check(len(checker_mod.handoff_blocks(status_with_note)) == 1, "'## 交回说明' must not count as a handoff in checker")
        check(len(archiver_mod.parse_status(status_with_note)[1]) == 1, "'## 交回说明' must not count as a handoff in archiver")
        rc, out = run(line)
        check(rc == 0 and "[A011] ✅" in out, "'## 交回说明' must not cause A011 missing-sections warning:\n" + out)


def test_041_s8_subprocess_utf8_no_gbk_error() -> None:
    """S8: All text-mode subprocess calls in test_skill.py explicitly set encoding='utf-8'; bare run emits no stderr decode error."""
    import ast

    src = (REPO / "tests" / "test_skill.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("run", "Popen", "check_output"):
                kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
                is_text = any(
                    k in kw_map and isinstance(kw_map[k], ast.Constant) and kw_map[k].value is True
                    for k in ("text", "universal_newlines")
                )
                if is_text:
                    enc_node = kw_map.get("encoding")
                    check(
                        isinstance(enc_node, ast.Constant) and str(enc_node.value).lower().replace("_", "-") == "utf-8",
                        f"subprocess.{node.func.attr} at line {node.lineno} with text=True must pass encoding='utf-8'",
                    )

    bare_env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    probe = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            f"import sys; sys.path.insert(0, {str(REPO / 'tests')!r}); import test_skill; test_skill.test_041_d2_no_assets_pycache()",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=bare_env,
    )
    check(
        probe.returncode == 0 and "UnicodeDecodeError" not in probe.stderr and "Traceback" not in probe.stderr,
        f"bare subprocess run emitted stderr error:\n{probe.stderr}",
    )


def test_041_s10_index_template_a011_recent_five() -> None:
    """S10: assets/协作规矩.md describes A011 as checking the recent 5 handoff blocks ('最近 5 段')."""
    rules_tpl = (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8")
    check(
        "最近 5 段交接 ≤800 字" in rules_tpl and "最新交接段 ≤800 字" not in rules_tpl,
        "assets/协作规矩.md must state '最近 5 段交接 ≤800 字' for A011",
    )


def test_041_r2_s1_sec3_heading_date_counted() -> None:
    """R2-S1: Date on the '## 3' heading line is counted toward §3 date (fixing R1 [1:] regression)."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-11-11，最新交接）\n"
            "- **谁做的**：主控\n- **改了什么**：跟进。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        # Exact R1 bug scenario: heading has 2026-11-10, body latest is 2026-10-01, STATUS is 2026-11-11
        agents_s1 = (
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
            "> - **当前阶段**：收口中（2026-11-10）\n> - **下一步**：复查\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪（截至 2026-11-10）\n"
            "- ✅ 2026-10-01：底座完成\n\n"
            "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(line / "AGENTS.md", agents_s1)
        res = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res.returncode == 0 and "[H003] ✅" in res.stdout and "§3 2026-11-10" in res.stdout and "[H006] ✅" in res.stdout,
            "§3 heading date 2026-11-10 must be counted and pass H003/H006:\n" + res.stdout,
        )

        # Similar variant 1: '## 3 现在在哪（2026/11/10 更新）' (no dot, slash date) and no date in body bullets
        agents_s1_var = agents_s1.replace(
            "## 3. 现在在哪（截至 2026-11-10）\n- ✅ 2026-10-01：底座完成",
            "## 3 现在在哪（2026/11/10 更新）\n- ✅ 底座已完成（详见主表）",
        )
        write(line / "AGENTS.md", agents_s1_var)
        res_var = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res_var.returncode == 0 and "[H003] ✅" in res_var.stdout and "§3 2026-11-10" in res_var.stdout,
            "slash date in '## 3 现在在哪（2026/11/10 更新）' without body dates must pass H003:\n" + res_var.stdout,
        )

        # Similar variant 2: placeholder date inside heading '## 3. 现在在哪（【待填：截至 2026-11-10】）' must NOT count
        agents_s1_ph = agents_s1.replace(
            "## 3. 现在在哪（截至 2026-11-10）\n- ✅ 2026-10-01：底座完成",
            "## 3. 现在在哪（【待填：截至 2026-11-10】）\n- ✅ 【待填：最近完成的事】",
        )
        write(line / "AGENTS.md", agents_s1_ph)
        res_ph = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res_ph.returncode == 1 and "[H003] ❌" in res_ph.stdout and "§3 还是模板占位" in res_ph.stdout,
            "placeholder date inside §3 heading must still be stripped:\n" + res_ph.stdout,
        )


def test_041_r2_s2_inline_placeholder_span_stripping() -> None:
    """R2-S2: Strip only placeholder spans (【待填…】, YYYY-MM-DD, etc.) instead of whole line in §3 and TL;DR."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-11-11，最新交接）\n"
            "- **谁做的**：主控\n- **改了什么**：跟进。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )

        def _make_agents(tldr_lines: str, sec3_lines: str) -> str:
            return (
                f"# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n{tldr_lines}\n\n"
                f"## 3. 现在在哪\n{sec3_lines}\n\n"
                "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
                "## 4. 任务看板\n- [x] T1 初稿\n"
            )

        clean_tldr = "> - **当前阶段**：交付中（2026-11-10）\n> - **下一步**：收口\n> - **阻塞**：无"

        # Exact R1 bug scenario a: real date + inline 【待填：页数】 on the same §3 line
        write(
            line / "AGENTS.md",
            _make_agents(
                clean_tldr,
                "- ✅ 2026-10-01：底座完成\n- 🔶 交付（2026-11-10）：报告已发【待填：页数】",
            ),
        )
        res_a = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res_a.returncode == 0 and "[H003] ✅" in res_a.stdout and "§3 2026-11-10" in res_a.stdout,
            "real date 2026-11-10 sharing line with 【待填：页数】 must be counted in §3:\n" + res_a.stdout,
        )

        # Exact R1 bug scenario b: real date + literal YYYY-MM-DD on the same §3 line
        write(
            line / "AGENTS.md",
            _make_agents(
                clean_tldr,
                "- ✅ 2026-10-01：底座完成\n- ✅ 2026-11-10：规定日期写 YYYY-MM-DD 格式",
            ),
        )
        res_b = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res_b.returncode == 0 and "[H003] ✅" in res_b.stdout and "§3 2026-11-10" in res_b.stdout,
            "real date 2026-11-10 sharing line with literal YYYY-MM-DD must be counted in §3:\n" + res_b.stdout,
        )

        # Similar variant 1: same line has real 2026-11-10 AND newer example date inside 【待填：…】 / [TODO: …]
        write(
            line / "AGENTS.md",
            _make_agents(
                clean_tldr,
                "- ✅ 2026-10-01：底座\n- 🔶 交付（2026-11-10）：已发【待填：例 2026-11-14 补表】 [TODO: 2026/11/15 核对]",
            ),
        )
        res_c = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-15"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res_c.returncode == 0 and "[H003] ✅" in res_c.stdout and "[H006] ✅" in res_c.stdout and "§3 2026-11-10" in res_c.stdout,
            "placeholder dates on the same line must be stripped while keeping real 2026-11-10:\n" + res_c.stdout,
        )

        # Similar variant 2: TL;DR line has real 2026-11-10 alongside literal YYYY-MM-DD / 【待填：页数】 (check H009 uses 2026-11-10, not older 2026-10-01)
        tldr_mixed = (
            "> - **当前阶段**：底座（2026-10-01）\n"
            "> - **下一步**：2026-11-10 交付件按 YYYY-MM-DD 归档【待填：页数】\n"
            "> - **阻塞**：无"
        )
        write(line / "AGENTS.md", _make_agents(tldr_mixed, "- ✅ 2026-11-10：交付完成"))
        res_d = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            "[H009] ✅" in res_d.stdout and "TL;DR 2026-11-10 vs §3 2026-11-10" in res_d.stdout,
            "TL;DR date extraction must also strip only placeholder spans and keep 2026-11-10 for H009:\n" + res_d.stdout,
        )

        # Similar variant 3: quoted unclosed “【待填” in §3 prose + real project STATUS prose mentioning 【待填】
        write(line / "AGENTS.md", _make_agents(clean_tldr, "- ✅ 排除“【待填”前缀误伤（2026-11-10）"))
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-11-11，T13c 复查）\n"
            "- **谁做的**：复核方\n"
            "- **改了什么**：修复把与【待填】同行的真实日期丢弃的问题。\n"
            "- **怎么验证的**：真实日期与【待填】同行用例通过。\n"
            "- **没做什么**：无。\n"
            "- **不确定处**：带【待填】行的口径已明确。\n",
        )
        res_e = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            res_e.returncode == 0 and "[H003] ✅" in res_e.stdout and "[H005] ✅" in res_e.stdout,
            "quoted unclosed 【待填 in §3 and prose mentioning 【待填】 in STATUS fields must pass H003 & H005:\n" + res_e.stdout,
        )


def test_041_r2_s3_top_level_card_state_and_html_comments() -> None:
    """R2-S3: Card state strips fenced blocks and <!-- --> comments, then matches only unindented top-level 状态 line; rules document '状态行顶格写'."""
    rules_tpl = (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8")
    check("状态行顶格写" in rules_tpl, "assets/协作规矩.md must state '状态行顶格写'")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_初稿.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")

        # Exact R1 bug scenario 1: 4-space indented code block with '- 状态：✅已收口' before real top-level '- 状态：⬜可派'
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n"
            "示例写法：\n\n"
            "    - 状态：✅已收口\n\n"
            "- 状态：⬜可派\n\n"
            "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        rc1, out1 = run(line)
        check(
            rc1 == 0 and "[A007] ✅" in out1 and "1 张在用卡" in out1,
            "4-space indented example '- 状态：✅已收口' must be ignored so card stays ⬜:\n" + out1,
        )

        # Exact R1 bug scenario 2: multiline HTML comment '<!--\n- 状态：✅已收口\n-->' before real '- 状态：⬜可派'
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n"
            "<!--\n- 状态：✅已收口\n-->\n"
            "- 状态：⬜可派\n\n"
            "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[A007] ✅" in out2 and "1 张在用卡" in out2,
            "multiline HTML comment '<!-- - 状态：✅已收口 -->' must be ignored so card stays ⬜:\n" + out2,
        )

        # Similar variant 1: 2-space indent, tab indent, blockquote '> 状态：✅', and HTML comment with fake '## ' & unclosed fence
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n"
            "  - 状态：✅已收口\n"
            "\t- 状态：✅已收口\n"
            "> 状态：✅已收口 / ⬜可派\n"
            "<!--\n## 假标题节\n```markdown\n- 状态：✅已收口\n-->\n"
            "- 状态：⬜可派\n\n"
            "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        rc3, out3 = run(line)
        check(
            rc3 == 0 and "[A007] ✅" in out3 and "1 张在用卡" in out3,
            "2-space/tab indent, blockquote, and multiline comment with ## heading must all be ignored:\n" + out3,
        )

        # Similar variant 2: only indented state line + template '> 状态：🟠...' legend -> must report unparseable, not read ⬜ or 🟠
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n"
            "  - 状态：⬜可派\n"
            "> 状态：🟠待裁定（不可派）/ ⬜可派 / ✅已收口\n\n"
            "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        rc4, out4 = run(line)
        check(
            rc4 == 0 and "[A007] ⚠️" in out4 and "状态行无法解析：T2_方法.md" in out4,
            "card with only indented state line (plus blockquote legend) must report 状态行无法解析:\n" + out4,
        )


def test_041_r2_adv1_archive_nonempty_line_conservation() -> None:
    """R2-Adv1: Non-handoff sections/prose before archived segments move into archive file; all non-empty lines are conserved."""
    # Scenario 1 (chronological, exact R1 MARKER_ALPHA / MARKER_BETA scenario + indented prose)
    with tempfile.TemporaryDirectory() as temp:
        proj = Path(temp)
        segs = []
        for day in range(4, 16):  # 12 handoffs: 04, 05 archived; 06..15 kept
            d_str = f"2026-09-{day:02d}"
            prefix = ""
            if day == 5:
                prefix = "## 阶段背景备忘\nMARKER_ALPHA：这段非交接文字在被归档段之前，绝不能两边都丢。\n    INDENTED_ALPHA：四空格缩进备注行\n\n"
            elif day == 6:
                prefix = "## 里程碑过渡说明\nMARKER_BETA：这段非交接文字在首个保留段之前，应留在新 STATUS。\n\n"
            segs.append(
                f"{prefix}## Handoff（{d_str}，T{day}）\n"
                "- **谁做的**：执行方\n"
                f"- **改了什么**：第 {day} 步变更记录。\n"
                "- **怎么验证的**：脚本通过。\n"
                "- **没做什么**：无。\n"
                "- **不确定处**：无。"
            )
        before_text = (
            "# STATUS.md — 增量 Handoff\n\n> 本文件只记增量。\n\n"
            + "\n\n".join(segs)
            + "\n\n## 尾部附注\nMARKER_GAMMA：末尾非交接附注行。\n"
        )
        write(proj / "STATUS.md", before_text)
        before_nonempty = [ln for ln in before_text.splitlines() if ln.strip()]

        arc_rc, arc_out, _ = run_archiver(proj, "--keep", "10")
        check(arc_rc == 0 and "已归档 2 段" in arc_out, "archive_status must archive 2 segments:\n" + arc_out)

        new_status = (proj / "STATUS.md").read_text(encoding="utf-8")
        arch_file = proj / "文档" / "STATUS_归档_至2026-09-05.md"
        check(arch_file.is_file(), "archive file must exist")
        arch_text = arch_file.read_text(encoding="utf-8")

        check("MARKER_ALPHA" in arch_text and "INDENTED_ALPHA" in arch_text,
              "gap before archived block (MARKER_ALPHA) must be written into archive file:\n" + arch_text)
        check("MARKER_BETA" in new_status and "MARKER_GAMMA" in new_status,
              "gap before kept block (MARKER_BETA) and trailing note (MARKER_GAMMA) must stay in STATUS.md:\n" + new_status)

        combined_lines = set(new_status.splitlines()) | set(arch_text.splitlines())
        missing_lines = [ln for ln in before_nonempty if ln not in combined_lines]
        check(not missing_lines, f"non-empty lines lost after archiving: {missing_lines}")

    # Similar variant: reverse-chronological STATUS (newest on top, oldest at bottom) with gap before archived tail
    with tempfile.TemporaryDirectory() as temp:
        proj = Path(temp)
        rev_segs = []
        for day in range(15, 3, -1):  # 15..06 kept, 05..04 archived
            d_str = f"2026-09-{day:02d}"
            prefix = "## 早期散记\nMARKER_REV_GAP：倒序排布时旧段前面的散文字。\n\n" if day == 5 else ""
            rev_segs.append(
                f"{prefix}## Handoff（{d_str}，T{day}）\n"
                "- **谁做的**：执行方\n"
                f"- **改了什么**：倒序第 {day} 步。\n"
                "- **怎么验证的**：通过。\n"
                "- **没做什么**：无。\n"
                "- **不确定处**：无。"
            )
        rev_before = "# STATUS.md\n\n" + "\n\n".join(rev_segs) + "\n"
        write(proj / "STATUS.md", rev_before)
        rev_nonempty = [ln for ln in rev_before.splitlines() if ln.strip()]

        arc_rc2, _, _ = run_archiver(proj, "--keep", "10")
        check(arc_rc2 == 0, "reverse-chronological archive must succeed")
        new_rev = (proj / "STATUS.md").read_text(encoding="utf-8")
        arch_rev = (proj / "文档" / "STATUS_归档_至2026-09-05.md").read_text(encoding="utf-8")
        check("MARKER_REV_GAP" in arch_rev, "MARKER_REV_GAP in reverse-chrono STATUS must enter archive file")
        missing_rev = [ln for ln in rev_nonempty if ln not in (set(new_rev.splitlines()) | set(arch_rev.splitlines()))]
        check(not missing_rev, f"reverse-chrono non-empty lines lost after archiving: {missing_rev}")


def test_041_r2_adv2_7_h4_excluded_in_docs_and_a011() -> None:
    """R2-Adv2&7: #### and deeper headings are not handoff segments; SKILL.md, assets/STATUS.md, and A011 message state this explicitly."""
    skill_md = (REPO / "SKILL.md").read_text(encoding="utf-8")
    status_tpl = (REPO / "assets" / "STATUS.md").read_text(encoding="utf-8")
    check("####" in skill_md and "不算交接" in skill_md, "SKILL.md must state #### and deeper headings do not count as handoffs")
    check("####" in status_tpl and "不算交接" in status_tpl, "assets/STATUS.md must state #### and deeper headings do not count as handoffs")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        for deep_head in ("#### Handoff（2026-09-15）", "##### 交接（2026-09-15）"):
            deep_status = (
                f"# STATUS\n\n{deep_head}\n"
                "- **谁做的**：执行方\n- **改了什么**：四级标题测试。\n- **怎么验证的**：脚本。\n- **没做什么**：无。\n- **不确定处**：无。\n"
            )
            write(line / "STATUS.md", deep_status)
            check(len(checker_mod.handoff_blocks(deep_status)) == 0, f"{deep_head} must not form a handoff block")
            rc, out = run(line)
            check(
                rc == 1 and "[H006] ❌" in out and "[A011] ⚠️" in out and "####" in out and "不算" in out,
                f"A011 warning on {deep_head} must note #### headings do not count, and V4 H006 must not fall back to heading date:\n{out}",
            )


def test_041_r2_adv3_changelog_notes_bare_jiaohui() -> None:
    """R2-Adv3: CHANGELOG.md records behavior change that bare '## 交回' no longer counts as a handoff heading."""
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    sec_041 = changelog.split("## 0.4.0", 1)[0]
    check(
        "## 交回" in sec_041 and "不再算交接" in sec_041,
        "CHANGELOG.md 0.4.1 section must document that bare '## 交回' no longer counts as a handoff:\n" + sec_041,
    )
    # Verify actual behavior matches CHANGELOG note (bare '## 交回（日期）' excluded, while '## T13c 交回（日期）' counts)
    for bare in ("## 交回", "## 交回（2026-09-15）", "### 交回备注"):
        s = f"# STATUS\n\n{bare}\n正文。\n"
        check(len(checker_mod.handoff_blocks(s)) == 0, f"bare '{bare}' without T<id>+date or leading date must not count")
    with_tid = "# STATUS\n\n## T13c 交回（2026-09-15）\n正文。\n"
    check(len(checker_mod.handoff_blocks(with_tid)) == 1, "'## T13c 交回（2026-09-15）' must still count as handoff")


def test_042_conv3_role() -> None:
    """0.4.2 Conv1 & Conv3: missing handoff_lib.py exits 2 with clear message; --role executor/reviewer skips AGENTS.md and checks STATUS + --card."""
    import shutil

    # Conv1: copying only the two CLI scripts without handoff_lib.py exits 2 with the exact prompt
    with tempfile.TemporaryDirectory() as temp:
        isolated = Path(temp) / "scripts"
        isolated.mkdir(parents=True)
        shutil.copy2(CHECKER, isolated / "check_handoff.py")
        shutil.copy2(ARCHIVER, isolated / "archive_status.py")
        for script_name in ("check_handoff.py", "archive_status.py"):
            res_no_lib = subprocess.run(
                [sys.executable, "-B", str(isolated / script_name)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )
            combined = (res_no_lib.stdout or "") + (res_no_lib.stderr or "")
            check(
                res_no_lib.returncode == 2 and "请把 handoff_lib.py 一起复制到同一目录" in combined,
                f"{script_name} without handoff_lib.py must exit 2 with copy hint:\nrc={res_no_lib.returncode}\n{combined}",
            )

    # Conv3: --role executor / reviewer skips all AGENTS.md checks, checks STATUS + optional --card
    with tempfile.TemporaryDirectory() as temp:
        proj = Path(temp)
        # Deliberately omit AGENTS.md completely (controller mode would fail H001/H003/H004/H006/H008)
        write(
            proj / "STATUS.md",
            "# STATUS.md\n\n"
            "## Handoff（2026-09-10，旧段故意缺节验证只查最近一段）\n"
            "- 旧段随便写写但超过五十个字，验证 executor 只查最近一段而不被历史旧段拖累。\n\n"
            "## Handoff（2026-09-15，T5 交回）\n"
            "- **谁做的**：工具 Antigravity / 模型 Gemini 4 Carbon / 家族 Google\n"
            "- **改了什么**：完成 T5 解析。\n"
            "- **怎么验证的**：测试全过。\n"
            "- **没做什么**：不推送。\n"
            "- **不确定处**：无。\n",
        )
        rc_ctrl, out_ctrl = run(proj)
        check(rc_ctrl == 1 and "[H001] ❌" in out_ctrl, "controller without AGENTS.md must fail H001")

        rc_exec, out_exec = run(proj, "--role", "executor")
        first_ln = out_exec.splitlines()[0] if out_exec.splitlines() else ""
        check(
            rc_exec == 0 and "角色=executor" in first_ln and "AGENTS.md" in first_ln and "[H001]" not in out_exec,
            f"--role executor must pass without AGENTS.md and explain skipped items on line 1:\n{out_exec}",
        )

        # Add card T5: executor filled, reviewer unfilled
        card_t5 = proj / "文档" / "任务卡" / "T5_解析模块.md"
        write(
            card_t5,
            "# T5 解析模块\n\n## 进度回写\n\n"
            "- 状态：🟡待复核\n"
            "- 执行方：工具【Antigravity】/ 模型【Gemini 4 Carbon】/ 家族【Google】/ 开工【2026-09-15】/ 交回【2026-09-15】；产物【handoff_lib.py】\n"
            "- 复核方：工具【】/ 模型【】/ 家族【】/ 日期【】；结论【】；报告【】\n",
        )
        rc_e_ok, out_e_ok = run(proj, "--role", "executor", "--card", "T5")
        check(rc_e_ok == 0 and "[A007] ✅" in out_e_ok and "[A009] ✅" in out_e_ok, f"executor with filled T5 must pass:\n{out_e_ok}")

        # Reviewer has not filled 工具/模型/家族 yet -> must fail A007
        rc_r_bad, out_r_bad = run(proj, "--role", "reviewer", "--card", "T5")
        check(
            rc_r_bad == 1 and "复核方未填" in out_r_bad and "角色=reviewer" in out_r_bad.splitlines()[0],
            f"reviewer with empty 工具/模型/家族 on T5 must fail:\n{out_r_bad}",
        )

        # Fill reviewer, then make progress row >400 chars -> must fail A009
        write(
            card_t5,
            "# T5 解析模块\n\n## 进度回写\n\n"
            "- 状态：🔵待收口\n"
            "- 执行方：工具【Antigravity】/ 模型【Gemini 4 Carbon】/ 家族【Google】\n"
            "- 复核方：工具【Devin】/ 模型【SWE-2 Max】/ 家族【Cognition】；说明【" + ("核" * 405) + "】\n",
        )
        rc_r_long, out_r_long = run(proj, "--role", "reviewer", "--card", "t5")
        check(rc_r_long == 1 and "[A009] ❌" in out_r_long and "行 " in out_r_long, f"reviewer >400 char row must fail A009:\n{out_r_long}")

        # Fix length, break state line -> must fail A007
        write(
            card_t5,
            "# T5 解析模块\n\n## 进度回写\n\n"
            "  - 状态：🔵待收口\n"
            "- 复核方：工具【Devin】/ 模型【SWE-2 Max】/ 家族【Cognition】\n",
        )
        rc_r_nostate, out_r_nostate = run(proj, "--role", "reviewer", "--card", "T5")
        check(rc_r_nostate == 1 and "状态行无法解析" in out_r_nostate, f"unparseable state line must fail A007:\n{out_r_nostate}")

        # Break latest STATUS handoff (>800 chars or missing section) -> must fail A011
        write(
            proj / "STATUS.md",
            "# STATUS.md\n\n## Handoff（2026-09-15，缺节交接）\n"
            "- **谁做的**：复核方\n- **改了什么**：写了超过五十个字的报告内容以通过非模板检查但故意漏掉后面三节。\n",
        )
        rc_bad_st, out_bad_st = run(proj, "--role", "reviewer")
        check(rc_bad_st == 1 and "[A011] ❌" in out_bad_st and "缺节" in out_bad_st, f"missing handoff sections must fail in reviewer role:\n{out_bad_st}")


def test_042_conv4_config() -> None:
    """0.4.2 Conv4: handoff_config.json configures docs_dir/cards_dir/index_file/review_dirs; bad JSON/keys warn & fallback without crashing."""
    import json

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "STATUS.md",
            "# STATUS\n\n"
            + "\n\n".join(
                f"## Handoff（2026-09-{d:02d}，T{d}）\n"
                f"- **谁做的**：主控\n- **改了什么**：第 {d} 轮。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。"
                for d in range(4, 16)
            )
            + "\n",
        )
        write(
            line / "文档" / "任务卡_README.md",
            "| 卡 | 做什么 | 状态 | 文件 |\n|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | `任务卡/T1_初稿.md` |\n| T2 | 方法 | ⬜可派 | `任务卡/T2_方法.md` |\n",
        )
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")
        write(
            line / "文档" / "任务卡" / "T2_方法.md",
            "# T2\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(line / "文档" / "T2_复核_SWE2_2026-09-15.md", "# T2 复核\n\n## 会出错\n无\n\n## 建议\n无\n\nPASS\n")
        write(line / "文档" / "协作规矩.md", (REPO / "assets" / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "关键数字.md", (REPO / "assets" / "关键数字.md").read_text(encoding="utf-8"))
        write(line / "文档" / "对外名称对照.md", (REPO / "assets" / "对外名称对照.md").read_text(encoding="utf-8"))

        rc_before, out_before = run(line)
        check(rc_before == 0, f"fixture before rename must pass:\n{out_before}")

        # Rename 文档 -> docs and write handoff_config.json -> byte-identical check_handoff output
        (line / "文档").rename(line / "docs")
        (line / "handoff_config.json").write_text(
            json.dumps(
                {
                    "docs_dir": "docs",
                    "cards_dir": "docs/任务卡",
                    "index_file": "docs/任务卡_README.md",
                    "review_dirs": ["docs", "reports"],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rc_after, out_after = run(line)
        check(
            rc_after == rc_before and out_after == out_before,
            f"check_handoff output after renaming 文档 -> docs with handoff_config.json must be byte-identical!\nBEFORE:\n{out_before}\nAFTER:\n{out_after}",
        )

        # archive_status writes archive files into configured docs_dir ("docs/")
        arc_rc, arc_out, _ = run_archiver(line, "--keep", "10")
        check(arc_rc == 0 and "docs/STATUS_归档_至2026-09-05.md" in arc_out, f"archiver must write to docs/:\n{arc_out}")
        check((line / "docs" / "STATUS_归档_至2026-09-05.md").is_file(), "archive file must be created inside docs/")
        check(not (line / "文档").exists(), "archiver must not recreate hardcoded 文档/")

        # Unknown key in handoff_config.json -> prints warning and uses default for missing keys, never crashes
        (line / "docs").rename(line / "文档")
        (line / "handoff_config.json").write_text('{"typo_key": "abc"}', encoding="utf-8")
        rc_unk, out_unk = run(line)
        check(rc_unk == 0 and "提示：handoff_config.json" in out_unk and "typo_key" in out_unk, f"unknown key must warn and fallback:\n{out_unk}")

        # Broken JSON -> prints warning and uses defaults, never crashes
        (line / "handoff_config.json").write_text("{broken json!!!", encoding="utf-8")
        rc_bad, out_bad = run(line)
        check(rc_bad == 0 and "提示：handoff_config.json 解析失败" in out_bad, f"broken JSON must warn and fallback:\n{out_bad}")
        arc_bad_rc, arc_bad_out, _ = run_archiver(line, "--dry-run")
        check(arc_bad_rc == 0 and "提示：handoff_config.json 解析失败" in arc_bad_out, f"archiver on broken JSON must warn and fallback:\n{arc_bad_out}")


def test_042_conv5_archive_keep_active_cards() -> None:
    """0.4.2 Conv5: archive_status keeps older handoff blocks mentioning active cards without consuming --keep N slots."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        segs = [
            f"## Handoff（2026-09-{d:02d}，{'T2 样张交回' if d in (2, 4) else f'T1 第{d}轮'}）\n"
            f"- **谁做的**：执行方\n- **改了什么**：第 {d} 轮内容 MARK_{d:02d}。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。"
            for d in range(1, 15)
        ]
        orig_status = "# STATUS\n\n" + "\n\n".join(segs) + "\n"
        write(line / "STATUS.md", orig_status)

        # Case 1: T1 ✅ closed, T2 🔵 active -> --keep 10 keeps 10 newest (05..14) + 2 active T2 blocks (02, 04) = 12 kept, 2 archived (01, 03)
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_已收口.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")
        write(cards_dir / "T2_图集.md", "# T2\n\n## 进度回写\n- 状态：🔵待收口\n")

        arc_rc, arc_out, _ = run_archiver(line, "--keep", "10")
        check(
            arc_rc == 0 and "已归档 2 段" in arc_out and "保留 12 段" in arc_out and "多留了 2 段" in arc_out,
            f"active T2 blocks must stay without eating keep=10 quota:\n{arc_out}",
        )
        new_st = (line / "STATUS.md").read_text(encoding="utf-8")
        arch_text = (line / "文档" / "STATUS_归档_至2026-09-03.md").read_text(encoding="utf-8")
        for d in (2, 4, *range(5, 15)):
            check(f"MARK_{d:02d}" in new_st and f"MARK_{d:02d}" not in arch_text, f"day {d} must remain in STATUS.md")
        for d in (1, 3):
            check(f"MARK_{d:02d}" in arch_text and f"MARK_{d:02d}" not in new_st, f"closed day {d} must move to archive")

        # Case 2: No task cards directory -> behaves identically to 0.4.1 (archives 4 oldest, keeps 10)
        line2 = build(Path(temp) / "nocards")
        write(line2 / "STATUS.md", orig_status)
        arc2_rc, arc2_out, _ = run_archiver(line2, "--keep", "10")
        check(
            arc2_rc == 0 and "已归档 4 段" in arc2_out and "保留 10 段" in arc2_out and "多留" not in arc2_out,
            f"missing cards dir must behave identically to 0.4.1:\n{arc2_out}",
        )


def test_042_v1_comment_boundaries() -> None:
    """0.4.2 V1: inline-code `<!--`, empty comments <!--> / <!--->, and unclosed <!-- never swallow subsequent 状态 lines."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_初稿.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")

        for label, snippet in (
            ("inline code `<!--`", "- 说明：行内反引号里的 `<!--` 不是注释起点\n- 状态：⬜可派\n"),
            ("empty comment <!-->", "<!-->\n- 状态：⬜可派\n"),
            ("empty comment <!--->", "<!--->\n- 状态：⬜可派\n"),
            ("unclosed <!--", "备注：手滑写了没闭合的 <!-- 注释头\n- 状态：⬜可派\n"),
            (
                "bt_wrongread (`<!--` before real ⬜ and closed comment before fake ✅)",
                "- 说明：先出现 `<!--`\n- 状态：⬜可派\n<!-- 正常闭合 -->\n- 状态：✅已收口\n",
            ),
        ):
            write(
                cards_dir / "T2_方法.md",
                f"# T2 方法\n\n## 进度回写\n{snippet}\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
            )
            rc, out = run(line)
            check(
                rc == 0 and "[A007] ✅" in out and "[A005] ✅" in out and "1 张在用卡" in out,
                f"V1 failed on {label}:\n{out}",
            )


def test_042_v2_bare_placeholder_dates() -> None:
    """0.4.2 V2: bare template-example dates (e.g. '例 T3 进行中（2026-06-15）', '例 2026-06-15：数据集 X...') excluded from §3 and TL;DR dates."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-11-11，最新交接）\n"
            "- **谁做的**：主控\n- **改了什么**：更新。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        # Exact R2 S2-g scenario: TL;DR has bare '例 T3 进行中（2026-06-15）', §3 has real 2026-11-10 -> H009 must NOT read 2026-06-15
        agents_s2g = (
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
            "> - **当前阶段**：例 T3 进行中（2026-06-15）\n> - **下一步**：派 T4\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- ✅ 2026-11-10：底座完成\n\n"
            "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(line / "AGENTS.md", agents_s2g)
        res = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            "[H009] ✅" in res.stdout and "2026-06-15" not in res.stdout,
            f"bare '例 T3 进行中（2026-06-15）' must not leak 2026-06-15 into H009:\n{res.stdout}",
        )

        # Bare §3 template sentence without 【待填】 brackets -> §3 date must be None ('§3 还是模板占位'), not 2026-06-15
        agents_sec3_bare = (
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
            "> - **当前阶段**：底座推进中\n> - **下一步**：清洗数据\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- ✅ 最近完成的事，带日期。例 2026-06-15：数据集 X 已下载清洗，落在 data/\n\n"
            "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(line / "AGENTS.md", agents_sec3_bare)
        res2 = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-11-11"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            "2026-06-15" not in res2.stdout and "§3 还是模板占位" in res2.stdout,
            f"bare §3 example sentence must report 还是模板占位 without 2026-06-15:\n{res2.stdout}",
        )


def test_042_v3_commented_handoff_headings() -> None:
    """0.4.2 V3: commented-out handoff headings in STATUS.md are not counted as segments by checker or archiver."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        segs = [
            f"## Handoff（2026-09-{d:02d}，T1 第{d}轮）\n"
            f"- **谁做的**：主控\n- **改了什么**：完成第 {d} 轮。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。"
            for d in range(6, 16)  # exactly 10 real segments
        ]
        status_txt = (
            "# STATUS.md\n\n"
            "<!--\n## Handoff（2020-01-01，注释里的模板旧段）\n- 缺四节也不该报错\n-->\n\n"
            "<!-- ## Handoff（2099-12-31，单行注释里的未来段） -->\n\n"
            + "\n\n".join(segs)
            + "\n"
        )
        write(line / "STATUS.md", status_txt)

        check(len(checker_mod.handoff_blocks(status_txt)) == 10, "checker must ignore commented handoff headings (count=10)")
        check(len(archiver_mod.parse_status(status_txt)[1]) == 10, "archiver must ignore commented handoff headings (count=10)")

        rc, out = run(line)
        check(
            rc == 0 and "[H003] ✅" in out and "[H006] ✅" in out and "[A011] ✅" in out,
            f"commented handoff headings must not pollute H003/H006/A011:\n{out}",
        )

        # With --keep 10 and 10 real segments (+ 2 commented phantom headings), archiver must treat as <=10 and no-op!
        arc_rc, arc_out, _ = run_archiver(line, "--keep", "10")
        check(
            arc_rc == 0 and "共 10 段交接（≤ 10），无需归档" in arc_out,
            f"archiver must count 10 segments and no-op instead of archiving commented heading:\n{arc_out}",
        )


def test_042_v4_h006_fallback_body_only() -> None:
    """0.4.2 V4: When STATUS has no handoff blocks, H006 fallback ignores non-handoff headings and labels body fallback source."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Case 1: Only non-handoff heading '## 附录（2026-09-15）' has >= §3 date; body has older 2026-09-01 -> H006 MUST FAIL
        write(
            line / "STATUS.md",
            "# STATUS.md\n\n## 附录（2026-09-15）\n"
            "本节只是背景附录文字，建档正文日期是 2026-09-01，用来验证非交接小节标题里的日期不能顶替交接日期通过检查。\n",
        )
        rc1, out1 = run(line)
        check(
            rc1 == 1 and "[H006] ❌" in out1 and "STATUS 正文" in out1 and "2026-09-01" in out1,
            f"non-handoff heading date 2026-09-15 must not satisfy H006 fallback:\n{out1}",
        )

        # Case 2: Body has valid >= §3 date 2026-09-15 without handoff blocks -> H006 passes and explicitly states source
        write(
            line / "STATUS.md",
            "# STATUS.md\n\n## 背景说明\n"
            "本文件尚无交接段标题，但在正文里记录了最新建档推进日期 2026-09-15，应走正文兜底并写明来源。\n",
        )
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[H006] ✅" in out2 and "来自 STATUS 正文兜底" in out2,
            f"H006 fallback pass must explicitly state date comes from STATUS 正文:\n{out2}",
        )


def test_042_v5_h3_progress_section() -> None:
    """0.4.2 V5: '### 进度回写' is recognized identically to '## 进度回写' across A005/A006/A007/A009 and --role."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(cards_dir / "T1_初稿.md", "# T1\n\n### 进度回写\n- 状态：✅已收口\n")
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n\n### 进度回写（三级标题）\n"
            "- 状态：⬜可派\n"
            "- 执行方：工具【Antigravity】/ 模型【Gemini 4 Carbon】/ 家族【Google】\n\n"
            "### 📋 执行方派发提示词\n```text\n做\n```\n\n### 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        rc, out = run(line)
        check(
            rc == 0 and "[A005] ✅" in out and "[A007] ✅" in out and "2 张卡有“进度回写”" in out,
            f"### 进度回写 must be parsed cleanly without 状态行无法解析:\n{out}",
        )


def test_042_v6_card_id_case_and_collision() -> None:
    """0.4.2 V6: card ID comparison is case-insensitive; colliding card IDs warn and name both files."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        # Lowercase filename t1_初稿.md closed ✅ while §4 has unticked '- [ ] T1 初稿' and index has 'T1 | ⬜' -> case-insensitive drift!
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        write(line / "AGENTS.md", base_agents.replace("- [x] T1 初稿", "- [ ] T1 初稿"))
        write(line / "文档" / "任务卡_README.md", "| 卡号 | 状态 |\n|---|---|\n| T1 | ⬜ |\n")
        write(cards_dir / "t1_初稿.md", "# t1\n\n## 进度回写\n- 状态：✅已收口\n")
        rc1, out1 = run(line)
        check(
            rc1 == 0
            and "[A007] ⚠️" in out1
            and "t1 卡面 ✅／§4 未勾" in out1
            and "t1 卡面 ✅／索引 ⬜" in out1,
            f"lowercase card file t1_初稿.md must match uppercase T1 in §4 and index:\n{out1}",
        )

        # Fix §4 & index, then add colliding card file T1_补充.md -> must warn and name both t1_初稿.md and T1_补充.md!
        write(line / "AGENTS.md", base_agents)
        write(line / "文档" / "任务卡_README.md", "| 卡号 | 状态 |\n|---|---|\n| T1 | ✅ |\n")
        write(cards_dir / "T1_补充.md", "# T1 补充\n\n## 进度回写\n- 状态：✅已收口\n")
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[A007] ⚠️" in out2 and "卡号重复" in out2 and "t1_初稿.md" in out2 and "T1_补充.md" in out2,
            f"duplicate card ID across files must warn and name both files:\n{out2}",
        )


def test_042_v7_misplaced_review_in_cards_dir() -> None:
    """0.4.2 V7: files containing '复核' inside cards_dir are not checked as cards, and emit a misplaced-review hint."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        write(
            cards_dir / "T1_初稿.md",
            "# T1 初稿\n\n## 进度回写\n- 状态：✅已收口\n\n## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
        )
        # Put a review report (no prompts, no 进度回写) into 文档/任务卡/ by mistake
        write(cards_dir / "T1_复核_SWE2_2026-09-15.md", "# T1 复核\n\n## 会出错\n无\n\n## 建议\n无\n\nPASS\n")
        rc, out = run(line)
        check(
            rc == 0
            and "[A005] ✅" in out
            and "[A007] ✅" in out
            and "[A015] ⚠️" in out
            and "复核报告放错目录" in out
            and "T1_复核_SWE2_2026-09-15.md" in out,
            f"misplaced review in cards_dir must not fail A005/A007 and must warn on A015:\n{out}",
        )


def test_042_v8_multiple_decision_tables() -> None:
    """0.4.2 V8: multiple decision tables in AGENTS.md emit a warning AND both tables have replacement chains checked."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        two_tables_agents = (
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
            "> - **当前阶段**：初稿（2026-09-15）\n> - **下一步**：写方法\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- 2026-09-15：初稿完成\n\n"
            "## 3.5 决策登记表\n"
            "| ID | 状态 | 决策 | 取代了谁 | 被谁取代 |\n"
            "|---|---|---|---|---|\n"
            "| D-01 | ACTIVE | 初版口径 | -- | -- |\n\n"
            "## 3.5 补充决策登记表\n"
            "| ID | 状态 | 决策 | 取代了谁 | 被谁取代 |\n"
            "|---|---|---|---|---|\n"
            "| D-02 | SUPERSEDED | 二版口径 | -- | -- |\n\n"
            "## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(line / "AGENTS.md", two_tables_agents)
        rc, out = run(line)
        check(
            rc == 0
            and "[A013] ⚠️" in out
            and "2 张决策登记表" in out
            and "D-02 为 SUPERSEDED 但未填" in out,
            f"V8 must warn on 2 decision tables AND check replacement chain in 2nd table:\n{out}",
        )


def test_042_v9_a002_numeric_and_tuples() -> None:
    """0.4.2 V9: A002 detects numeric collections & tuples, and docstring states list/set/tuple literal scope."""
    doc_txt = (checker_mod.__doc__ or "") + "\n" + (getattr(checker_mod, "check_script_constants_a002", None).__doc__ or "")
    check(
        "只看列表、集合、元组字面量" in doc_txt,
        f"A002 docstring must explicitly state '只看列表、集合、元组字面量', got:\n{doc_txt}",
    )
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "scripts" / "s1.py", "YEARS = [2019, 2020]\nZONES = ('I', 'II')\n")
        write(line / "scripts" / "s2.py", "YEARS = [2019, 2020, 2021]\nZONES = ('I', 'II', 'III')\n")
        rc, out = run(line)
        check(
            rc == 0 and "[A002] ⚠️" in out and "YEARS:" in out and "ZONES:" in out,
            f"V9 A002 must detect drift in numeric list YEARS and tuple ZONES:\n{out}",
        )
        # Matching numeric set/tuple/list with identical elements must PASS A002
        write(line / "scripts" / "s2.py", "YEARS = (2020, 2019)\nZONES = ['II', 'I']\n")
        rc2, out2 = run(line)
        check(rc2 == 0 and "[A002] ✅" in out2, f"identical numeric/tuple sets must pass A002:\n{out2}")


def test_042_conv1_three_files_and_missing_lib() -> None:
    """0.4.2 Conv1 (updated in 0.6.1): docs list all 7 scripts; missing handoff_lib.py exits 2."""
    for rel in ("SKILL.md", "assets/scripts_README.md", "README.md", "README.en.md"):
        txt = (REPO / rel).read_text(encoding="utf-8")
        for fn in ("handoff_lib.py", "check_handoff.py", "archive_status.py", "sync_board.py", "upgrade.py", "fingerprint.py", "cloud_drop.py"):
            check(fn in txt, f"{rel} must list {fn}")

    with tempfile.TemporaryDirectory() as temp:
        tdir = Path(temp) / "scripts"
        tdir.mkdir(parents=True)
        for sname in ("check_handoff.py", "archive_status.py", "sync_board.py", "upgrade.py", "cloud_drop.py"):
            src = ASSETS_DIR / sname
            dst = tdir / src.name
            dst.write_bytes(src.read_bytes())
            res = subprocess.run(
                [sys.executable, "-B", str(dst), str(Path(temp))],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )
            combined = (res.stdout + res.stderr).strip()
            check(
                res.returncode == 2 and "请把 handoff_lib.py 一起复制到同一目录" in combined,
                f"{src.name} without handoff_lib.py must exit 2 with copy hint, got rc={res.returncode}: {combined}",
            )


def test_042_gate3_syntax_variants() -> None:
    """0.4.2 Gate 3: table-driven syntax variants (>=12 per entrypoint across all 6 entrypoints + all review bug examples)."""
    from datetime import date as d

    # 1. 取卡面状态 (hl_mod.parse_card_state) — 15 variants
    card_state_cases = [
        ("c01_h2_standard", "# T1\n## 进度回写\n- 状态：⏳执行中\n", "⏳"),
        ("c02_h3_progress_v5", "# T1\n### 进度回写（只改本节）\n- 状态：🟡待复核\n", "🟡"),
        ("c03_h4_ignored", "# T1\n#### 进度回写\n- 状态：✅已收口\n", None),
        ("c04_fenced_bt_dir1_rev0_bug2", "# T1\n## 进度回写\n```markdown\n- 状态：✅已收口\n```\n- 状态：⬜可派\n", "⬜"),
        ("c05_fenced_tilde_dir2_rev0_bug2", "# T1\n## 进度回写\n~~~\n- 状态：⬜可派\n~~~\n- 状态：✅已收口\n", "✅"),
        ("c06_indented_code_rev1_bug1", "# T1\n## 进度回写\n示例写法：\n\n    - 状态：✅已收口\n\n- 状态：⬜可派\n", "⬜"),
        ("c07_single_and_multi_comments_rev1_bug1", "# T1\n## 进度回写\n<!-- - 状态：✅ -->\n<!--\n- 状态：✅已收口\n-->\n- 状态：🔵待收口\n", "🔵"),
        ("c08_inline_code_comment_rev2_adv1", "# T1\n## 进度回写\n说明：勿写裸 `<!--` 标记\n- 状态：⬜可派\n", "⬜"),
        ("c09_empty_comments_rev2_adv1", "# T1\n## 进度回写\n<!-->\n<!--->\n- 状态：🟡待复核\n", "🟡"),
        ("c10_unclosed_comment_no_swallow", "# T1\n## 进度回写\n手滑 <!-- 未闭合\n- 状态：✅已收口\n", "✅"),
        ("c11_star_halfwidth_colon_spaces_rev0_adv1", "# T1\n## 进度回写\n* 状态 : ⏳执行中   \n", "⏳"),
        ("c12_plus_bold_fullwidth_colon", "# T1\n## 进度回写\n+ **状态** ： ⛔退回\n", "⛔"),
        ("c13_bare_no_bullet_rev0_adv1", "# T1\n## 进度回写\n状态：🗄️作废\n", "🗄"),
        ("c14_bom_crlf_trailing_ws", "\ufeff# T1\r\n## 进度回写   \r\n- 状态：✅已收口   \r\n", "✅"),
        ("c15_blockquote_and_sublist_ignored", "# T1\n## 进度回写\n> - 状态：✅已收口\n  - 状态：✅已收口\n- 状态：⬜可派\n", "⬜"),
        ("c16_unclosed_fence_swallows_code_sample", "# T1\n## 进度回写\n```python\nx = 1\n- 状态：✅已收口\n", None),
    ]
    check(len(card_state_cases) >= 12, "Entrypoint 1 must have >= 12 variants")
    for name, md, expected in card_state_cases:
        got = hl_mod.parse_card_state(md)
        check(got == expected, f"[Gate3:parse_card_state:{name}] expected {expected!r}, got {got!r}")

    # 2. 分交接段 (hl_mod.handoff_blocks + hl_mod.handoffs_latest_date) — 14 variants
    ref_today = d(2026, 11, 11)
    handoff_cases = [
        ("h01_mixed_h2_then_h3_rev0_bug1", "## Handoff（2026-11-05）\n旧\n\n### 交接（2026-11-11）\n新\n", 2, d(2026, 11, 11)),
        ("h02_mixed_h3_then_h2", "### 交接（2026-11-01）\n一\n\n## Handoff（2026-11-09）\n二\n", 2, d(2026, 11, 9)),
        ("h03_h4_excluded_rev1_adv2", "#### Handoff（2026-11-11）\n正文\n", 0, None),
        ("h04_slash_dot_cn_dates_rev0_bug3", "## 交接（2026/11/08）\nA\n## 交接（2026.11.09）\nB\n## 交接（2026年11月11日）\nC\n", 3, d(2026, 11, 11)),
        ("h05_fenced_bt_and_tilde_fake", "## Handoff（2026-11-05）\n```md\n## Handoff（2026-11-11）\n```\n~~~\n### 交接（2026-11-10）\n~~~\n", 1, d(2026, 11, 5)),
        ("h06_indented_code_fake", "## Handoff（2026-11-05）\n示例：\n\n    ## Handoff（2026-11-11）\n", 1, d(2026, 11, 5)),
        ("h07_commented_out_handoff_rev2_adv3", "<!-- ## Handoff（2020-01-01） -->\n<!--\n## Handoff（2026-11-11）\n-->\n## Handoff（2026-11-08）\n真\n", 1, d(2026, 11, 8)),
        ("h08_unclosed_comment_no_swallow", "前言 <!-- 未闭合\n## Handoff（2026-11-10）\n真\n", 1, d(2026, 11, 10)),
        ("h08b_unclosed_fence_swallows_heading", "前言\n```\n## Handoff（2026-11-10）\n示例\n", 0, None),
        ("h09_inline_code_dates_and_comment", "## Handoff `<!-- 2026-12-01`（2026-11-09）\n正文 `2026-11-11`\n", 1, d(2026, 11, 9)),
        ("h10_jiaohui_shuoming_excluded_rev0_adv7", "## 交回说明\nA\n## 交回（2026-11-05）\nB\n## T13c 交回（2026-11-10）\nC\n", 1, d(2026, 11, 10)),
        ("h11_inner_4sec_subheadings", "## Handoff: 2026-11-10\n### 改了什么\nA\n### 怎么验证的\nB\n### 没做什么\nC\n### 不确定处\nD\n", 1, d(2026, 11, 10)),
        ("h12_colons_bullets_trailing_ws", "## 交接 : 2026-11-07   \n* 改了什么：A\n+ 怎么验证的: B\n- 没做什么：C\n- 不确定处: D\n", 1, d(2026, 11, 7)),
        ("h13_bom_crlf_trailing_note", "\ufeff# STATUS\r\n\r\n## Handoff（2026-11-09）\r\n正文\r\n\r\n> ⚠️ 提示\r\n", 1, d(2026, 11, 9)),
        ("h14_table_with_blank_line_inside_seg", "## 2026-11-06 收工\n| 项 | 值 |\n|---|---|\n| A | 1 |\n\n| B | 2 |\n", 1, d(2026, 11, 6)),
    ]
    check(len(handoff_cases) >= 12, "Entrypoint 2 must have >= 12 variants")
    for name, md, exp_cnt, exp_dt in handoff_cases:
        blks = hl_mod.handoff_blocks(md)
        _, arch_blks, _ = hl_mod.parse_status(md)
        got_dt = hl_mod.handoffs_latest_date(blks, ref_today)
        check(
            len(blks) == exp_cnt and len(arch_blks) == exp_cnt and got_dt == exp_dt,
            f"[Gate3:handoff:{name}] expected ({exp_cnt}, {exp_dt}), got ({len(blks)}/{len(arch_blks)}, {got_dt})",
        )

    # 3. 取 §3 日期 (hl_mod.extract_sec3_info) — 14 variants
    sec3_cases = [
        ("s01_template_example_rev0_bug4", "## 3. 现在在哪\n- 【待填：例 2026-06-15 完成底座】\n", None, True),
        ("s02_bare_example_rev2_adv2", "## 3. 现在在哪\n- 例 T3 进行中（2026-06-15）\n- 2026-11-07：底座完成\n", d(2026, 11, 7), False),
        ("s03_heading_date_rev1_bug2", "## 3. 现在在哪（截至 2026-11-10）\n- 2026-10-01：旧条\n", d(2026, 11, 10), False),
        ("s04_inline_placeholder_rev1_bug3a", "## 3. 现在在哪\n- 2026-10-01：旧\n- 🔶 交付（2026-11-10）：报告已发【待填：页数】\n", d(2026, 11, 10), False),
        ("s05_literal_ymd_rev1_bug3b", "## 3. 现在在哪\n- 2026-10-01：旧\n- ✅ 2026-11-10：日期写 YYYY-MM-DD 格式\n", d(2026, 11, 10), False),
        ("s06_fenced_bt_and_tilde", "## 3. 现在在哪\n- 2026-11-05：真\n```\n2026-11-11\n```\n~~~\n2026-11-10\n~~~\n", d(2026, 11, 5), False),
        ("s07_indented_code_vs_continuation", "## 3. 现在在哪\n- 2026-11-05：真\n  续行 2026-11-08\n\n    2026-11-11 缩进代码\n", d(2026, 11, 8), False),
        ("s08_single_and_multi_comments", "## 3. 现在在哪\n<!-- 2026-11-11 -->\n<!--\n2026-11-10\n-->\n- 2026-11-06：真\n", d(2026, 11, 6), False),
        ("s09_unclosed_comment_no_swallow", "## 3. 现在在哪\n<!-- 未闭合\n- 2026-11-09：真\n", d(2026, 11, 9), False),
        ("s09b_unclosed_fence_swallows_date", "## 3. 现在在哪\n```\n- 2026-11-09：示例\n", None, False),
        ("s10_inline_code_date_ignored", "## 3. 现在在哪\n- 2026-11-06：跑 `--today 2026-11-11` 通过\n", d(2026, 11, 6), False),
        ("s11_h3_h4_subheadings_kept", "## 3. 现在在哪\n### 阶段一\n* 2026-11-04 : A\n#### 细节\n+ 2026-11-09：B\n## 4. 任务看板\n- 2026-11-11\n", d(2026, 11, 9), False),
        ("s12_slash_dot_cn_bom_crlf", "\ufeff## 3. 现在在哪   \r\n* 2026/11/03: A   \r\n+ 2026.11.06：B\r\n- 2026年11月10日：C\r\n", d(2026, 11, 10), False),
        ("s13_archive_quote_excluded", "## 3. 现在在哪\n> 更早快照见 `文档/AGENTS_归档_至2026-11-11.md`。\n- 2026-11-07：真\n", d(2026, 11, 7), False),
        ("s14_english_title_table_blank_line", "## Where We Are Now\n| 阶段 | 日期 |\n|---|---|\n| T1 | 2026-11-05 |\n\n| T2 | 2026-11-08 |\n", d(2026, 11, 8), False),
    ]
    check(len(sec3_cases) >= 12, "Entrypoint 3 must have >= 12 variants")
    for name, md, exp_dt, exp_ph in sec3_cases:
        info = hl_mod.extract_sec3_info(md, ref_today)
        check(
            info.latest_date == exp_dt and info.is_placeholder == exp_ph,
            f"[Gate3:sec3:{name}] expected ({exp_dt}, {exp_ph}), got ({info.latest_date}, {info.is_placeholder})",
        )

    # 4. 取 TL;DR (hl_mod.extract_tldr_info) — 14 variants
    tldr_cases = [
        ("t01_blockquote_standard", "> ⚡ **TL;DR**\n> - **当前阶段**：T1–T9 ✅（2026-11-07）\n> - **下一步**：T10\n\n## 1. 北极星\n", True, True, d(2026, 11, 7)),
        ("t02_bare_example_rev2_adv2", "> ⚡ **TL;DR**\n> - **当前阶段**：例 T3 进行中（2026-06-15）\n> - **下一步**：待定\n", True, False, None),
        ("t03_inline_placeholder_rev1_bug3", "> ⚡ **TL;DR**\n> - **当前阶段**：2026-11-10 已交稿【待填：页码】\n", True, False, d(2026, 11, 10)),
        ("t04_prose_eg_todo_ok", "> ⚡ **TL;DR**\n> - **当前阶段**：清 TODO（例：标准边界，2026-11-09，e.g. check）\n", True, True, d(2026, 11, 9)),
        ("t05_h3_tldr_heading", "### ⚡ TL;DR\n* 当前阶段 : 完成（2026/11/08）\n+ 下一步：收口\n## 1. 北极星\n2026-11-11\n", True, True, d(2026, 11, 8)),
        ("t06_h2_with_h4_sub_colons_bullets", "## TL;DR\n#### 摘要\n- 当前阶段: 2026.11.06\n* 下一步：2026年11月09日\n+ 阻塞: 无\n---\n", True, True, d(2026, 11, 9)),
        ("t07_fenced_bt_and_tilde_ignored", "```md\n> ⚡ **TL;DR**\n> - 2026-11-11\n```\n> ⚡ **TL;DR**\n> - **当前阶段**：真（2026-11-06）\n~~~\n2026-11-10\n~~~\n---\n", True, True, d(2026, 11, 6)),
        ("t08_indented_code_ignored", "    > ⚡ **TL;DR**\n    > - 2026-11-11\n\n> ⚡ **TL;DR**\n> - **当前阶段**：真（2026-11-05）\n", True, True, d(2026, 11, 5)),
        ("t09_single_and_multi_comments", "<!-- > ⚡ **TL;DR** 2026-11-11 -->\n> ⚡ **TL;DR**\n<!--\n2026-11-10\n-->\n> - **当前阶段**：真（2026-11-07）\n", True, True, d(2026, 11, 7)),
        ("t10_unclosed_comment_no_swallow", "<!-- 未闭合\n> ⚡ **TL;DR**\n> - **当前阶段**：真（2026-11-08）\n", True, True, d(2026, 11, 8)),
        ("t10b_unclosed_fence_swallows_tldr", "```\n> ⚡ **TL;DR**\n> - **当前阶段**：示例（2026-11-08）\n", False, False, None),
        ("t11_inline_code_ignored", "> ⚡ **TL;DR**\n> - **当前阶段**：修 `<!-- 2026-11-11`（2026-11-09）\n", True, True, d(2026, 11, 9)),
        ("t12_bom_crlf_trailing_ws", "\ufeff> ⚡ **TL;DR**   \r\n> - **当前阶段**：完成（2026-11-08）   \r\n\r\n## 1. 北极星\r\n", True, True, d(2026, 11, 8)),
        ("t13_table_with_blank_line", "## TL;DR\n| 项 | 值 |\n|---|---|\n| 阶段 | 2026-11-04 |\n\n| 更新 | 2026-11-09 |\n## 1. 北极星\n", True, True, d(2026, 11, 9)),
        ("t14_missing_tldr", "# AGENTS\n\n## 1. 北极星\n2026-11-10\n", False, False, None),
    ]
    check(len(tldr_cases) >= 12, "Entrypoint 4 must have >= 12 variants")
    for name, md, exp_found, exp_filled, exp_dt in tldr_cases:
        ti = hl_mod.extract_tldr_info(md, ref_today)
        got_filled = ti.exists and not ti.unfilled
        check(
            ti.exists == exp_found and got_filled == exp_filled and ti.latest_date == exp_dt,
            f"[Gate3:tldr:{name}] expected ({exp_found}, {exp_filled}, {exp_dt}), got ({ti.exists}, {got_filled}, {ti.latest_date})",
        )

    # 5. 读决策表 (hl_mod.parse_decision_tables) — 14 variants
    decision_cases = [
        ("d01_h2_standard", "## 3.5 决策登记表\n| ID | 状态 | 决策 | 取代了谁 | 被谁取代 |\n|---|---|---|---|---|\n| D-01 | ACTIVE | 口径 | -- | -- |\n", 1, ["D-1"]),
        ("d02_h3_title", "### 决策登记表（权威）\n| ID | 状态 | 决策 |\n|---|---|---|\n| D-02 | ACTIVE | 口径 |\n", 1, ["D-2"]),
        ("d03_h4_inside_not_stopping", "## 3.5 决策登记表\n#### 子表\n| ID | 状态 | 决策 |\n|---|---|---|\n| D-03 | ACTIVE | 口径 |\n", 1, ["D-3"]),
        ("d04_two_sections_rev0_adv6_v8", "## 3.5 决策登记表\n| ID | 状态 |\n|---|---|\n| D-01 | ACTIVE |\n\n## 3.5 补充表\n| ID | 状态 |\n|---|---|\n| D-02 | ACTIVE |\n", 2, ["D-1", "D-2"]),
        ("d05_two_tables_same_sec_v8", "## 3.5 决策登记表\n| ID | 状态 |\n|---|---|\n| D-01 | ACTIVE |\n\n说明段落\n\n| ID | 状态 |\n|---|---|\n| D-02 | ACTIVE |\n", 2, ["D-1", "D-2"]),
        ("d06_blank_lines_in_table", "## 3.5 决策登记表\n| ID | 状态 |\n\n|---|---|\n| D-01 | ACTIVE |\n\n| D-02 | SUPERSEDED |\n", 1, ["D-1", "D-2"]),
        ("d07_id_norm_rev0_adv3", "## 3.5 决策登记表\n| ID | 状态 | 取代了谁 | 被谁取代 |\n|---|---|---|---|\n| d-038 | SUPERSEDED | -- | D51 |\n| D-51 | ACTIVE | D38 | -- |\n", 1, ["D-38", "D-51"]),
        ("d08_inline_code_and_escaped_pipes", "## 3.5 决策登记表\n| ID | 状态 | 决策 | 取代了谁 | 被谁取代 |\n|---|---|---|---|---|\n| D-09 | ACTIVE | 含 `x|y` 与 a\\|b | -- | -- |\n", 1, ["D-9"]),
        ("d09_fenced_bt_and_tilde_ignored", "## 3.5 决策登记表\n```\n| ID | 状态 |\n|---|---|\n| D-99 | ACTIVE |\n```\n~~~\n| ID | 状态 |\n|---|---|\n| D-98 | ACTIVE |\n~~~\n| ID | 状态 |\n|---|---|\n| D-01 | ACTIVE |\n", 1, ["D-1"]),
        ("d10_indented_table_supported", "## 3.5 决策登记表\n    | ID | 状态 |\n    |---|---|\n    | D-04 | ACTIVE |\n", 1, ["D-4"]),
        ("d11_single_and_multi_comments", "## 3.5 决策登记表\n<!-- | D-99 | ACTIVE | -->\n<!--\n| ID | 状态 |\n|---|---|\n| D-98 | ACTIVE |\n-->\n| ID | 状态 |\n|---|---|\n| D-05 | ACTIVE <!-- 注释 --> |\n", 1, ["D-5"]),
        ("d12_unclosed_comment_no_swallow", "## 3.5 决策登记表\n备注 <!-- 未闭合\n| ID | 状态 |\n|---|---|\n| D-06 | ACTIVE |\n", 1, ["D-6"]),
        ("d12b_unclosed_fence_swallows_table", "## 3.5 决策登记表\n```\n| ID | 状态 |\n|---|---|\n| D-06 | ACTIVE |\n", 0, []),
        ("d13_cn_headers_colons_bullets", "## 3.5 决策登记表\n| 编号 | 状态 | 说明: 含 -/*/+ | 取代了谁 | 被谁取代 |\n|---|---|---|---|---|\n| D-07 | ACTIVE | a:b：c   | D-01、D-02 | — |\n", 1, ["D-7"]),
        ("d14_bom_crlf_placeholder_skipped", "\ufeff## 3.5 决策登记表   \r\n| ID | 状态 |\r\n|---|---|\r\n| 【待填：D-01】 | ACTIVE |\r\n| D-08 | ACTIVE |   \r\n", 1, ["D-8"]),
    ]
    check(len(decision_cases) >= 12, "Entrypoint 5 must have >= 12 variants")
    for name, md, exp_tcnt, exp_ids in decision_cases:
        tbls = hl_mod.parse_decision_tables(md, all_sections=True)
        got_ids = [r.norm_id for t in tbls for r in t.rows]
        check(
            len(tbls) == exp_tcnt and got_ids == exp_ids,
            f"[Gate3:decision:{name}] expected ({exp_tcnt}, {exp_ids}), got ({len(tbls)}, {got_ids})",
        )

    # 6. 读看板行 (hl_mod.parse_board_items + checker_mod.sec4_card_drifts) — 14 variants
    board_cases = [
        ("b01_dash_star_plus_bullets", "## 4. 任务看板\n- [x] **T1**\n* [ ] **T2**\n+ [X] **T3**\n", [True, False, True], {"T1": ("✅", "T1.md"), "T2": ("⬜", "T2.md"), "T3": ("🗄", "T3.md")}, []),
        ("b02_multi_cards_inline_emoji", "## 4. 任务看板\n- [ ] **T10g**✅、**T10b**⬜　- [x] **T11**\n", [False], {"T10g": ("✅", "T10g.md"), "T10b": ("⬜", "T10b.md"), "T11": ("✅", "T11.md")}, []),
        ("b03_case_insensitive_slash_rev0_adv2_v6", "## 4. 任务看板\n- [ ] **T12a/b**✅\n- [ ] **T1 初稿**\n", [False, False], {"t12a": ("✅", "t12a.md"), "T12B": ("✅", "T12B.md"), "t1": ("✅", "t1.md")}, ["t1 卡面 ✅／§4 未勾"]),
        ("b04_parens_dependency_masked", "## 4. 任务看板\n- [ ] **T11 二期**（依赖 T10，由 T12g 接续）\n", [False], {"T10": ("✅", "T10.md"), "T12g": ("✅", "T12g.md"), "T11": ("⬜", "T11.md")}, []),
        ("b05_template_placeholders", "## 4. 任务看板\n- [ ] **T1 【待填】**\n- [ ] Tx 示例：任务\n- [x] **T2 真任务**\n", [False, False, True], {"T2": ("✅", "T2.md")}, []),
        ("b06_h3_h4_kept_stops_at_h2", "## 4. 任务看板\n### 一期\n- [x] **T1**\n#### 细节\n- [ ] **T2**\n## 5. 铁律\n- [x] **T99**\n", [True, False], {"T1": ("✅", "T1.md"), "T2": ("⏳", "T2.md"), "T99": ("⬜", "T99.md")}, []),
        ("b07_fenced_bt_and_tilde_ignored", "## 4. 任务看板\n```\n- [x] **T99**\n```\n~~~\n- [ ] **T98**\n~~~\n- [x] **T1**\n", [True], {"T99": ("⬜", "T99.md"), "T1": ("✅", "T1.md")}, []),
        ("b08_indented_code_and_sublist_ignored", "## 4. 任务看板\n- [x] **T1**\n    - [ ] **T99 子项**\n\n    - [x] **T98 缩进代码**\n", [True], {"T1": ("✅", "T1.md"), "T99": ("✅", "T99.md"), "T98": ("⬜", "T98.md")}, []),
        ("b09_single_and_multi_comments", "## 4. 任务看板\n<!-- - [x] **T99** -->\n<!--\n- [x] **T98**\n-->\n- [x] **T1** <!-- 备注 -->\n", [True], {"T99": ("⬜", "T99.md"), "T1": ("✅", "T1.md")}, []),
        ("b10_unclosed_comment_no_swallow", "## 4. 任务看板\n<!-- 未闭合\n- [x] **T1**\n", [True], {"T1": ("✅", "T1.md")}, []),
        ("b10b_unclosed_fence_swallows_board", "## 4. 任务看板\n```\n- [x] **T1**\n", [], {"T1": ("✅", "T1.md")}, []),
        ("b11_inline_code_card_ignored", "## 4. 任务看板\n- [x] **T1** —— 参看 `T2` 脚本\n", [True], {"T1": ("✅", "T1.md"), "T2": ("⬜", "T2.md")}, []),
        ("b12_colons_trailing_ws", "## 4. 任务看板\n- [x] **T1**：初稿   \n* [ ] **T2**: 方法   \n", [True, False], {"T1": ("✅", "T1.md"), "T2": ("⬜", "T2.md")}, []),
        ("b13_bom_crlf_continuation", "\ufeff## 4. 任务看板\r\n- [x] **T1**   \r\n  续行说明\r\n", [True], {"T1": ("✅", "T1.md")}, []),
        ("b14_table_with_blank_line_alongside", "## 4. 任务看板\n| 批 | 说明 |\n|---|---|\n| 1 | A |\n\n| 2 | B |\n\n- [x] **T1**\n", [True], {"T1": ("✅", "T1.md")}, []),
    ]
    check(len(board_cases) >= 12, "Entrypoint 6 must have >= 12 variants")
    for name, md, exp_checked, st_map, exp_drifts in board_cases:
        items = hl_mod.parse_board_items(md)
        got_checked = [it.checked for it in items]
        got_drifts = checker_mod.sec4_card_drifts(items, st_map)
        check(
            got_checked == exp_checked and got_drifts == exp_drifts,
            f"[Gate3:board:{name}] expected ({exp_checked}, {exp_drifts}), got ({got_checked}, {got_drifts})",
        )


def test_042_gate4_fuzz_mutations() -> None:
    """0.4.2 Gate 4: fixed seed, 200 random mutations x 7 files (AGENTS.md, STATUS.md, 5 cards) -> no crash, <=5s, line conservation."""
    import contextlib
    import random
    import time
    from io import StringIO

    rng = random.Random(20261111)
    tokens = ["<!--", "-->", "<!-->", "```", "~~~", "## 乱改小节", "### 交接（2026-09-15）", "- 状态：⬜可派", "`<!--`"]

    def _mutate(text: str) -> str:
        ls = text.splitlines()
        for _ in range(rng.randint(1, 5)):
            op = rng.choice(("delete", "swap", "insert", "append"))
            if op == "delete" and ls:
                del ls[rng.randrange(len(ls))]
            elif op == "swap" and len(ls) >= 2:
                i, j = rng.sample(range(len(ls)), 2)
                ls[i], ls[j] = ls[j], ls[i]
            elif op == "insert":
                ls.insert(rng.randint(0, len(ls)), rng.choice(tokens))
            elif op == "append" and ls:
                idx = rng.randrange(len(ls))
                ls[idx] = ls[idx] + " " + rng.choice(tokens)
        return "\n".join(ls) + "\n"

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Enrich AGENTS.md (7 §3 entries) and STATUS.md (12 handoff blocks) + 5 cards so archiver actively archives!
        sec3_items = "\n".join(f"- 2026-09-{d_i:02d}：阶段快照 {d_i}" for d_i in range(8, 16))
        write(
            line / "AGENTS.md",
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n"
            "> - **当前阶段**：T5 进行中（2026-09-15）\n> - **下一步**：推进 T5\n> - **阻塞**：无\n\n"
            f"## 3. 现在在哪\n{sec3_items}\n- `→ 本轮增量见 STATUS.md`\n\n"
            "## 3.5 决策登记表\n| ID | 状态 | 决策 | 取代了谁 | 被谁取代 |\n|---|---|---|---|---|\n"
            "| D-01 | SUPERSEDED | 旧 | -- | D-02 |\n| D-02 | ACTIVE | 新 | D-01 | -- |\n\n"
            "## 4. 任务看板\n- [x] **T1**\n- [x] **T2**\n- [ ] **T3**\n- [ ] **T4**\n- [ ] **T5**\n",
        )
        segs = [
            f"## Handoff（2026-09-{d_i:02d}，T{(d_i % 5) + 1}）\n"
            "- **谁做的**：执行方\n- **改了什么**：改动。\n- **怎么验证的**：自检。\n- **没做什么**：无。\n- **不确定处**：无。"
            for d_i in range(4, 16)
        ]
        write(line / "STATUS.md", "# STATUS\n\n> 更早的交接段已归档到 `文档/STATUS_归档_至2026-09-01.md`。\n\n" + "\n\n".join(segs) + "\n")
        cards_dir = line / "文档" / "任务卡"
        card_rels: list[Path] = []
        for idx_c, st_c in enumerate(("✅已收口", "✅已收口", "⬜可派", "⏳执行中", "🟡待复核"), 1):
            rel = Path("文档") / "任务卡" / f"T{idx_c}_卡{idx_c}.md"
            card_rels.append(rel)
            write(
                line / rel,
                f"# T{idx_c}\n\n## 进度回写\n- 状态：{st_c}\n- 执行方：工具【A】/ 模型【B】/ 家族【C】\n\n"
                "## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n",
            )

        targets = [Path("AGENTS.md"), Path("STATUS.md"), *card_rels]
        orig = {rel: (line / rel).read_text(encoding="utf-8") for rel in targets}

        for rel in targets:
            for it in range(200):
                for r2, txt2 in orig.items():
                    (line / r2).write_text(txt2, encoding="utf-8")
                for af in (line / "文档").glob("*_归档_*.md"):
                    af.unlink()

                (line / rel).write_text(_mutate(orig[rel]), encoding="utf-8")
                before_st = [ln for ln in (line / "STATUS.md").read_text(encoding="utf-8").splitlines() if ln.strip()]
                before_ag = [ln for ln in (line / "AGENTS.md").read_text(encoding="utf-8").splitlines() if ln.strip()]

                t0 = time.perf_counter()
                buf = StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc_c = checker_mod.main([str(line), "--scope", "line", "--today", TODAY])
                dt_c = time.perf_counter() - t0
                check(rc_c in (0, 1) and dt_c <= 5.0, f"Gate4 checker failed/slow on {rel}#{it}: rc={rc_c}, dt={dt_c:.2f}s")

                t1 = time.perf_counter()
                buf2 = StringIO()
                with contextlib.redirect_stdout(buf2), contextlib.redirect_stderr(buf2):
                    rc_a = archiver_mod.main([str(line), "--keep", "6", "--agents-keep", "4", "--today", TODAY])
                dt_a = time.perf_counter() - t1
                check(rc_a == 0 and dt_a <= 5.0, f"Gate4 archiver failed/slow on {rel}#{it}: rc={rc_a}, dt={dt_a:.2f}s")

                after_st = [ln.rstrip() for ln in (line / "STATUS.md").read_text(encoding="utf-8").splitlines()]
                for af in (line / "文档").glob("STATUS_归档_*.md"):
                    after_st.extend(ln.rstrip() for ln in af.read_text(encoding="utf-8").splitlines())
                after_st_set = set(after_st)
                lost_st = [
                    ln for ln in before_st
                    if ln.rstrip() not in after_st_set
                    and not (ln.lstrip().startswith(">") and "STATUS_归档_" in ln and any(a.startswith(ln.rstrip().rstrip("。")) for a in after_st))
                ]
                check(not lost_st, f"Gate4 STATUS lost lines on {rel}#{it}: {lost_st[:3]}")

                after_ag = [ln.rstrip() for ln in (line / "AGENTS.md").read_text(encoding="utf-8").splitlines()]
                for af in (line / "文档").glob("AGENTS_归档_*.md"):
                    after_ag.extend(ln.rstrip() for ln in af.read_text(encoding="utf-8").splitlines())
                after_ag_set = set(after_ag)
                lost_ag = [
                    ln for ln in before_ag
                    if ln.rstrip() not in after_ag_set
                    and not (ln.lstrip().startswith(">") and "AGENTS_归档_" in ln and any(a.startswith(ln.rstrip().rstrip("。")) for a in after_ag))
                ]
                check(not lost_ag, f"Gate4 AGENTS lost lines on {rel}#{it}: {lost_ag[:3]}")


def test_050_conv1_collab_rules() -> None:
    """0.5.0 Conv1: assets/协作规矩.md header/hash/6 sections, pointer in 任务卡_README.md, and A016 missing/version/tamper checks."""
    rules_fp = ASSETS_DIR / "协作规矩.md"
    check(rules_fp.is_file(), "assets/协作规矩.md must exist")
    raw_rules = rules_fp.read_bytes().decode("utf-8")
    first_ln, sep, _ = raw_rules.replace("\r\n", "\n").partition("\n")
    m = hl_mod.RULES_HEADER_RE.match(first_ln)
    check(bool(m and sep), f"assets/协作规矩.md line 1 must match fixed header format, got: {first_ln!r}")
    decl_ver, decl_sha = m.group(1), m.group(2).lower()
    check(decl_ver == "0.6.1", f"assets/协作规矩.md line 1 version must be 0.6.1, got: {decl_ver}")
    actual_sha = hl_mod.compute_rules_body_sha256(raw_rules)
    check(actual_sha == decl_sha, f"assets/协作规矩.md body sha256 mismatch: header={decl_sha}, actual={actual_sha}")

    doc = hl_mod.parse_markdown(raw_rules)
    h2_titles = [b.title for b in doc.blocks if b.kind == "heading" and b.level == 2]
    expected_h2 = list(hl_mod.RULES_REQUIRED_SECTIONS)
    check(h2_titles == expected_h2, f"assets/协作规矩.md level-2 headings must be exact {expected_h2}, got {h2_titles}")

    readme_txt = (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8")
    readme_rules_sec = readme_txt.split("## 卡面规矩", 1)[1].split("## 例行签核提示词", 1)[0].strip()
    non_empty_ptr = [ln for ln in readme_rules_sec.splitlines() if ln.strip() and not ln.startswith("（")]
    check(
        len(non_empty_ptr) <= 2 and "文档/协作规矩.md" in readme_rules_sec and "谁改卡面哪里" not in readme_rules_sec,
        f"assets/任务卡_README.md ## 卡面规矩 must retain only pointer to 文档/协作规矩.md, got:\n{readme_rules_sec}",
    )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # 1. Missing 协作规矩.md -> A016 advisory warn (rc == 0, 0 FAIL)
        rc_miss, out_miss = run(line)
        check(
            rc_miss == 0 and "[A016] ⚠️" in out_miss and "未找到 文档/协作规矩.md" in out_miss,
            f"missing 协作规矩.md must warn A016 without failing:\n{out_miss}",
        )

        # 2. Intact 协作规矩.md (both LF and CRLF) -> A016 passes
        for eol in ("\n", "\r\n"):
            write_bytes_eol(line / "文档" / "协作规矩.md", raw_rules, eol)
            rc_ok, out_ok = run(line)
            check(rc_ok == 0 and "[A016] ✅" in out_ok, f"intact 协作规矩.md ({eol!r}) must pass A016:\n{out_ok}")

        # 3. Version lower than script version (v0.4.0 with valid hash) -> A016 warns '版本低于脚本版本'
        old_ver_rules = hl_mod.stamp_rules_header(raw_rules, "0.4.0")
        write(line / "文档" / "协作规矩.md", old_ver_rules)
        rc_old, out_old = run(line)
        check(
            rc_old == 0 and "[A016] ⚠️" in out_old and "版本低于脚本版本" in out_old,
            f"older rules version must warn A016 '版本低于脚本版本':\n{out_old}",
        )

        # 4. Modifying 1 character in body -> A016 warns '被改过'
        tampered = raw_rules.replace("谁改卡面哪里", "谁改卡面何处", 1)
        write(line / "文档" / "协作规矩.md", tampered)
        rc_tamp, out_tamp = run(line)
        check(
            rc_tamp == 0 and "[A016] ⚠️" in out_tamp and "被改过" in out_tamp,
            f"1-char modification in 协作规矩.md body must warn A016 '被改过':\n{out_tamp}",
        )


def test_050_conv2_card_template_and_a017() -> None:
    """0.5.0 Convention 2: assets/任务卡_模板.md (<=6KB, 3-line header, <=8-line prompts) + A017 reviewer family check."""
    tpl_path = ASSETS_DIR / "任务卡_模板.md"
    check(tpl_path.is_file(), "assets/任务卡_模板.md must exist")
    check(not (ASSETS_DIR / "任务规划_模板.md").exists(), "old assets/任务规划_模板.md must be renamed away")

    readme_root = (REPO / "README.md").read_text(encoding="utf-8")
    check(
        "任务规划_模板.md" in readme_root and "任务卡_模板.md" in readme_root,
        "README.md must retain 1-line note explaining old name 任务规划_模板.md -> 任务卡_模板.md",
    )

    raw_bytes = tpl_path.read_bytes()
    check(len(raw_bytes) <= 6_000, f"assets/任务卡_模板.md must be <= 6000B, got {len(raw_bytes)}B")
    tpl_text = raw_bytes.decode("utf-8").replace("\r\n", "\n")
    top3 = tpl_text.splitlines()[:3]
    check(
        len(top3) == 3
        and top3[0].startswith("# T1 ")
        and top3[1].startswith("> 依赖：")
        and top3[2].startswith("> 产物类型：")
        and "成品给谁看：" in top3[2],
        f"assets/任务卡_模板.md must start with fixed 3-line header, got: {top3}",
    )

    prompts = list(re.finditer(r"````text\n(.*?)\n````", tpl_text, re.S))
    check(len(prompts) == 2, f"assets/任务卡_模板.md must have exact 2 prompt blocks, got {len(prompts)}")
    exec_lines = prompts[0].group(1).splitlines()
    rev_lines = prompts[1].group(1).splitlines()
    check(len(exec_lines) + 2 <= 8, f"executor prompt must be <= 8 lines (even with fences), got {len(exec_lines) + 2}")
    check(len(rev_lines) + 2 <= 8, f"reviewer prompt must be <= 8 lines (even with fences), got {len(rev_lines) + 2}")
    check(
        any(ln.startswith("先读：文档/协作规矩.md 的执行方须知") for ln in exec_lines),
        f"executor prompt 先读 must begin with 文档/协作规矩.md 的执行方须知:\n{prompts[0].group(1)}",
    )
    check(
        any(ln.startswith("先读：文档/协作规矩.md 的复核方须知") for ln in rev_lines),
        f"reviewer prompt 先读 must begin with 文档/协作规矩.md 的复核方须知:\n{prompts[1].group(1)}",
    )

    # Verify parse_card_header on filled vs template cards
    hdr_tpl = hl_mod.parse_card_header(tpl_text, "T1_示例")
    check(hdr_tpl.card_id == "T1" and hdr_tpl.artifact_type == "", f"unfilled template header should leave artifact_type empty: {hdr_tpl}")
    hdr_filled = hl_mod.parse_card_header(
        "# T8 OPGD归因\n> 依赖：T2、T7\n> 产物类型：头条数字　成品给谁看：对外\n\n## 进度回写\n- 状态：✅已收口\n",
        "T8_OPGD归因",
    )
    check(
        hdr_filled.card_id == "T8"
        and hdr_filled.task_name == "OPGD归因"
        and hdr_filled.depends == "T2、T7"
        and hdr_filled.artifact_type == "头条数字"
        and hdr_filled.audience == "对外",
        f"filled header parse mismatch: {hdr_filled}",
    )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # 1. 分析建模 closed card with empty reviewer family -> A017 warn (rc==0, advisory only)
        write(
            c1,
            "# T1 初稿\n> 依赖：无\n> 产物类型：分析建模　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Codex】/ 模型【GPT-6】/ 家族【OpenAI】\n"
            "- 复核方：工具【】/ 模型【】/ 家族【】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ⚠️" in out and "T1（分析建模）复核方家族为空" in out, f"missing reviewer family on 分析建模 must warn A017:\n{out}")

        # 2. 分析建模 closed card with UNKNOWN reviewer family -> A017 hard-blocks (0.5.3 rc==1)
        write(
            c1,
            "# T1 初稿\n> 依赖：无\n> 产物类型：分析建模　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Codex】/ 模型【GPT-6】/ 家族【OpenAI】\n"
            "- 复核方：工具【Cursor】/ 模型【未知】/ 家族【UNKNOWN】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "UNKNOWN" in out, f"UNKNOWN reviewer family must hard-block A017 (rc==1):\n{out}")

        # 3. 分析建模 closed card with same non-empty family -> A017 passes (cross-family only required for 头条数字)
        write(
            c1,
            "# T1 初稿\n> 依赖：无\n> 产物类型：分析建模　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Codex】/ 模型【GPT-6】/ 家族【OpenAI】\n"
            "- 复核方：工具【Cursor】/ 模型【GPT-6-mini】/ 家族【OpenAI】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"分析建模 with non-empty reviewer family must pass A017:\n{out}")

        # 4. 头条数字 closed card with same family (case-insensitive) -> A017 hard-blocks (0.5.3 rc==1)
        write(
            c1,
            "# T1 初稿\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Codex】/ 模型【GPT-6】/ 家族【OpenAI】\n"
            "- 复核方：工具【Cursor】/ 模型【o4】/ 家族【openai】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "同家族" in out, f"头条数字 with same family must hard-block A017 (rc==1):\n{out}")

        # 5. 头条数字 closed card with cross-family reviewer -> A017 passes
        write(
            c1,
            "# T1 初稿\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Codex】/ 模型【GPT-6】/ 家族【OpenAI】\n"
            "- 复核方：工具【Claude Code】/ 模型【GLM-5.3】/ 家族【智谱】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"头条数字 with cross-family reviewer must pass A017:\n{out}")

        # 6. Deprecated 🗄️ or active ⏳ 头条数字 card without reviewer -> A017 skips (passes)
        write(
            c1,
            "# T1 初稿\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：🗄️作废\n- 执行方：略\n- 复核方：\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"deprecated 🗄️ card must not trigger A017:\n{out}")


def test_050_conv3_sync_board() -> None:
    """0.5.0 Convention 3: sync_board.py byte-exact marker splicing, natural sort, >30-char truncation, legacy/edge headers, --check & A007."""
    sync_script = ASSETS_DIR / "sync_board.py"
    check(sync_script.is_file(), "assets/sync_board.py must exist")

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))

        # 1. Missing markers -> touches 0 bytes, prints how to add markers, exits 0
        ag_no_mark = (line / "AGENTS.md").read_bytes()
        write(line / "文档" / "任务卡_README.md", "# 索引\n\n| 编号 | 任务名 |\n|---|---|\n")
        idx_no_mark = (line / "文档" / "任务卡_README.md").read_bytes()
        write(line / "文档" / "任务卡" / "T1_清洗.md", "# T1 清洗\n\n## 进度回写\n- 状态：✅已收口\n")
        r_miss = run_sb(line)
        check(
            r_miss.returncode == 0
            and "board:start" in r_miss.stdout
            and "cards:start" in r_miss.stdout
            and (line / "AGENTS.md").read_bytes() == ag_no_mark
            and (line / "文档" / "任务卡_README.md").read_bytes() == idx_no_mark,
            f"missing markers must leave files byte-identical and print hints:\n{r_miss.stdout}\n{r_miss.stderr}",
        )

        # 2. Malformed marker (start without end) -> refuses to write, 100% byte-identical, exits 1, A007 warns
        malformed_ag = ag_no_mark + b"\n<!-- board:start -->\n- [ ] broken\n"
        (line / "AGENTS.md").write_bytes(malformed_ag)
        r_mal = run_sb(line)
        check(
            r_mal.returncode == 1
            and "缺少闭合" in (r_mal.stdout + r_mal.stderr)
            and (line / "AGENTS.md").read_bytes() == malformed_ag,
            f"unclosed marker must fail with rc=1 and touch 0 bytes:\n{r_mal.stdout}\n{r_mal.stderr}",
        )
        rc_chk_mal, out_chk_mal = run(line)
        check(rc_chk_mal == 0 and "[A007] ⚠️" in out_chk_mal and "标记错误" in out_chk_mal, f"A007 must warn on unclosed marker:\n{out_chk_mal}")

        # 3. Diverse card headers: natural order (T1a < T2 < T10 < T10b), >30-char truncation, pipe & star, empty dep, legacy H1 without ID
        cards_dir = line / "文档" / "任务卡"
        (cards_dir / "T1_清洗.md").unlink()
        write(
            cards_dir / "T10b_配图.md",
            "# T10b：超长任务名称测试一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳\n"
            "> 依赖：T2、T10\n"
            "> 产物类型：数据与出图　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：⏳执行中（进行一半）\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        write(
            cards_dir / "T10_打包.md",
            "# T10 含竖线|和*星号*的任务\n> 依赖：\n> 产物类型：格式整理　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：🗄️作废（由 T10b 接续）\n",
        )
        write(
            cards_dir / "T2_预处理.md",
            "# 没有卡号前缀的旧版一级标题\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        write(
            cards_dir / "T1a_盘点.md",
            "# T1a 盘点数据源\n> 依赖：无\n> 产物类型：数据与出图　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口（D-01）\n",
        )

        # Put CRLF + exact custom bytes outside markers in AGENTS.md and LF in 任务卡_README.md
        ag_prefix = (
            "\ufeff# AGENTS\r\n\r\n> **Scope: line**\r\n\r\n> ⚡ **TL;DR**\r\n"
            "> - **当前阶段**：初稿（2026-09-15）\r\n> - **下一步**：写 T10b\r\n> - **阻塞**：无\r\n\r\n"
            "## 3. 现在在哪\r\n- 2026-09-15：初稿完成\r\n\r\n## 3.5 决策登记表\r\n| ID | 决策 |\r\n|---|---|\r\n\r\n"
            "## 4. 任务看板（前缀保留奇特空白  \t）\r\n<!-- board:start -->\r\n"
        ).encode("utf-8")
        ag_suffix = (
            "<!-- board:end -->\r\n> 尾部说明保留逐字节不动   \r\n"
            "## 5. 铁律\r\n- **不可混用的维度**：CGCS2000 Albers 250 m。\r\n"
        ).encode("utf-8")
        (line / "AGENTS.md").write_bytes(ag_prefix + b"- [ ] old\r\n" + ag_suffix)

        idx_prefix = b"# \xe7\xb4\xa2\xe5\xbc\x95\n\n<!-- cards:start -->\n"
        idx_suffix = b"<!-- cards:end -->\n\n## \xe5\xb0\xbe\xe6\xb3\xa8\n\xe4\xbf\x9d\xe7\x95\x99\xe4\xb8\x8d\xe5\x8a\xa8\xe3\x80\x82\n"
        idx_old_inner = "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T0 | old | ⬜可派 | — | x |\n".encode("utf-8")
        (line / "文档" / "任务卡_README.md").write_bytes(idx_prefix + idx_old_inner + idx_suffix)

        r_sync1 = run_sb(line)
        check(r_sync1.returncode == 0, f"sync_board must succeed:\n{r_sync1.stdout}\n{r_sync1.stderr}")

        ag_after1 = (line / "AGENTS.md").read_bytes()
        idx_after1 = (line / "文档" / "任务卡_README.md").read_bytes()
        check(ag_after1.startswith(ag_prefix) and ag_after1.endswith(ag_suffix), "AGENTS.md bytes outside board markers must be 100% identical!")
        check(idx_after1.startswith(idx_prefix) and idx_after1.endswith(idx_suffix), "任务卡_README.md bytes outside cards markers must be 100% identical!")

        # Consecutive 2nd run produces 0 diff
        r_sync2 = run_sb(line)
        check(
            r_sync2.returncode == 0
            and (line / "AGENTS.md").read_bytes() == ag_after1
            and (line / "文档" / "任务卡_README.md").read_bytes() == idx_after1,
            "running sync_board twice must produce identical bytes",
        )

        # Verify natural order (T1a, T2, T10, T10b), untruncated task names, legacy filename fallback, pipe escaping, and checkbox state
        board_inner = ag_after1[len(ag_prefix) : len(ag_after1) - len(ag_suffix)].decode("utf-8")
        board_lines = board_inner.split("\r\n")[:-1]
        check(len(board_lines) == 4, f"expected 4 board lines, got {board_lines}")
        check(
            board_lines[0] == "- [x] **T1a 盘点数据源** —— ✅已收口"
            and board_lines[1] == "- [x] **T2 预处理** —— ✅已收口"
            and board_lines[2] == "- [x] **T10 含竖线|和*星号*的任务** —— 🗄️作废"
            and board_lines[3] == "- [ ] **T10b 超长任务名称测试一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳** —— ⏳执行中",
            f"unexpected board lines:\n{board_inner}",
        )

        cards_inner = idx_after1[len(idx_prefix) : len(idx_after1) - len(idx_suffix)].decode("utf-8")
        cards_lines = cards_inner.splitlines()
        check(len(cards_lines) == 6, f"expected header + sep + 4 rows = 6 lines, got {len(cards_lines)}")
        check("\\|" in cards_lines[4] and "| — |" in cards_lines[4], f"pipe must be escaped and empty dep rendered as —:\n{cards_lines[4]}")

        # --check passes and A007 passes
        check(run_sb(line, "--check").returncode == 0, "--check must return 0 when synced")
        rc_ok, out_ok = run(line)
        check(rc_ok == 0 and "[A007] ✅" in out_ok, f"A007 must pass after sync_board:\n{out_ok}")

        # 4. Mutate 1 card status (⏳执行中 -> 🟡待复核): --check fails (rc=1) and A007 warns; re-running sync_board fixes both
        t10b_fp = cards_dir / "T10b_配图.md"
        write(t10b_fp, t10b_fp.read_text(encoding="utf-8").replace("⏳执行中", "🟡待复核"))
        r_chk_drift = run_sb(line, "--check")
        check(r_chk_drift.returncode == 1 and "不一致" in r_chk_drift.stdout, f"--check must exit 1 on status change:\n{r_chk_drift.stdout}")
        rc_drift, out_drift = run(line)
        check(rc_drift == 0 and "[A007] ⚠️" in out_drift, f"A007 must warn via sync_board when status word changes:\n{out_drift}")
        check(run_sb(line).returncode == 0 and run_sb(line, "--check").returncode == 0, "re-running sync_board must restore sync")

        # 5. Duplicate card IDs: does not crash, warns on stderr, --check exits 1
        write(cards_dir / "T1a_重复卡.md", "# T1a 另一张同号卡\n\n## 进度回写\n- 状态：✅已收口\n")
        r_dup = run_sb(line)
        check(r_dup.returncode == 0 and "卡号重复" in r_dup.stderr, f"duplicate card IDs must warn without crashing:\n{r_dup.stderr}")
        check(run_sb(line, "--check").returncode == 1, "--check must exit 1 when duplicate card IDs exist")


def test_050_conv4_agents_template() -> None:
    """0.5.0 Convention 4: assets/AGENTS.md <=6KB & <=70 lines, keeps §1–§7/§3.5/§5.5, §4 board markers, §5 slim + 本项目例外, §6 pointers."""
    ag_fp = ASSETS_DIR / "AGENTS.md"
    raw = ag_fp.read_bytes()
    txt = raw.decode("utf-8")
    lines = txt.splitlines()
    check(len(raw) <= 6_000, f"assets/AGENTS.md must be <= 6000B, got {len(raw)}B")
    check(len(lines) <= 70, f"assets/AGENTS.md must be <= 70 lines, got {len(lines)} lines")

    doc = hl_mod.parse_markdown(txt, strip_comments=False)
    h2_nums = [re.match(r"^(\d+(?:\.\d+)?)\b", b.title).group(1) for b in doc.blocks if b.kind == "heading" and b.level == 2 and re.match(r"^(\d+(?:\.\d+)?)\b", b.title)]
    expected_secs = ["1", "2", "3", "3.5", "4", "5", "5.5", "6", "7"]
    check(h2_nums == expected_secs, f"assets/AGENTS.md section numbers must stay {expected_secs}, got {h2_nums}")

    sec4 = checker_mod.section(txt, "4", {"下一步任务看板", "任务看板"})
    check("<!-- board:start -->" in sec4 and "<!-- board:end -->" in sec4, f"assets/AGENTS.md §4 must include board markers:\n{sec4}")

    sec5 = checker_mod.section(txt, "5", {"铁律 / 约定", "铁律"})
    check(
        "不可混用的维度" in sec5 and "本项目例外" in sec5 and "文档/协作规矩.md" in sec5,
        f"assets/AGENTS.md §5 must retain 不可混用的维度, 本项目例外, and pointer to 文档/协作规矩.md:\n{sec5}",
    )
    for moved_item in ("- **代码归位**", "- **收工规矩**", "- **独立复核分级阀门**", "- **坏产物退役隔离**"):
        check(moved_item not in sec5, f"assets/AGENTS.md §5 must move universal rule {moved_item} out to 协作规矩.md")

    sec6 = checker_mod.section(txt, "6", {"深读指针"})
    check(
        "文档/协作规矩.md" in sec6 and "文档/关键数字.md" in sec6,
        f"assets/AGENTS.md §6 must link 文档/协作规矩.md and 文档/关键数字.md:\n{sec6}",
    )


def test_050_conv5_upgrade() -> None:
    """0.5.0 Convention 5: upgrade.py preview/--apply, backup, 4 actions, SHA-256 invariance of AGENTS/STATUS/cards, idempotence & crash recovery."""
    import hashlib

    upg_script = ASSETS_DIR / "upgrade.py"
    check(upg_script.is_file(), "assets/upgrade.py must exist")
    skill_md = (REPO / "SKILL.md").read_text(encoding="utf-8")
    check("模式 C" in skill_md and "upgrade.py" in skill_md, "SKILL.md must document 模式 C and upgrade.py")
    check(len((REPO / "SKILL.md").read_bytes()) <= 15_000, "SKILL.md must stay <= 15 KB")

    def sha256_file(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Populate an old-layout (0.4.x) project with universal §5 items, old 任务卡_README.md (2 tables!), old scripts, and 2 task cards
        old_agents = (
            (line / "AGENTS.md").read_text(encoding="utf-8")
            + "\n## 5. 铁律 / 约定\n"
            + "- **不可混用的维度**：CGCS2000 Albers 250 m。\n"
            + "- **代码归位**：脚本进 `scripts/`。\n"
            + "- **收工规矩**：收工跑 check_handoff.py。\n"
            + "- **独立复核分级阀门**：分析建模必须独立复核。\n"
            + "- **坏产物退役隔离**：错产物移入 `_作废/`。\n"
        )
        write(line / "AGENTS.md", old_agents)
        old_rules_sec = (
            "## 卡面规矩（所有卡共用，单卡内不重复）\n\n"
            "**谁改卡面哪里**：\n\n"
            "| 角色 | 可写 |\n|---|---|\n| 执行方 | 进度回写 |\n\n"
            "**停止条件分两类**：遇到实质错停下问。\n"
        )
        old_index = (
            "# 任务卡索引\n\n"
            "## 任务卡清单\n\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1 | 初稿 | ✅已收口 | — | `任务卡/T1_初稿.md` |\n"
            "| T2 | 方法 | ⬜可派 | T1 | `任务卡/T2_方法.md` |\n\n"
            + old_rules_sec
        )
        write(line / "文档" / "任务卡_README.md", old_index)
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n\n## 进度回写\n- 状态：✅已收口\n- 执行方：略\n")
        write(
            line / "文档" / "任务卡" / "T2_方法.md",
            "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        old_check_bytes = b"# old check_handoff v0.4.2 stub\n"
        (line / "scripts").mkdir(parents=True, exist_ok=True)
        (line / "scripts" / "check_handoff.py").write_bytes(old_check_bytes)
        write(line / "scripts" / "my_analysis.py", "X = 1\n")

        protected_paths = [
            line / "AGENTS.md",
            line / "STATUS.md",
            line / "文档" / "任务卡" / "T1_初稿.md",
            line / "文档" / "任务卡" / "T2_方法.md",
            line / "scripts" / "my_analysis.py",
        ]
        hashes_before = {p: sha256_file(p) for p in protected_paths}
        idx_hash_before = sha256_file(line / "文档" / "任务卡_README.md")

        # 1. Default dry-run: writes nothing, prints checklist
        r_prev = run_upg(line)
        check(r_prev.returncode == 0 and "升级预览" in r_prev.stdout, f"preview must succeed:\n{r_prev.stdout}\n{r_prev.stderr}")
        check(
            "代码归位" in r_prev.stdout and "独立复核分级阀门" in r_prev.stdout and "board:start" in r_prev.stdout,
            f"preview must print AGENTS.md §5 duplicate items and §4 board marker hint:\n{r_prev.stdout}",
        )
        check(not (line / "文档" / "协作规矩.md").exists(), "preview must not create 协作规矩.md")
        check(sha256_file(line / "文档" / "任务卡_README.md") == idx_hash_before, "preview must not modify 任务卡_README.md")
        check({p: sha256_file(p) for p in protected_paths} == hashes_before, "preview must not touch protected files")

        # 2. --apply: performs 4 actions + backup, leaves protected files byte-for-byte identical
        r_app1 = run_upg(line, "--apply")
        check(r_app1.returncode == 0 and "已执行升级" in r_app1.stdout, f"--apply must succeed:\n{r_app1.stdout}\n{r_app1.stderr}")
        check({p: sha256_file(p) for p in protected_paths} == hashes_before, "--apply MUST NOT touch AGENTS.md, STATUS.md, cards, or user scripts!")

        # Check backups exist and match pre-upgrade bytes
        bdir = line / "文档" / "_作废" / f"升级前_{TODAY}"
        check((bdir / "scripts" / "check_handoff.py").read_bytes() == old_check_bytes, "backup of check_handoff.py must match pre-upgrade bytes")
        check(sha256_file(bdir / "文档" / "任务卡_README.md") == idx_hash_before, "backup of 任务卡_README.md must match pre-upgrade SHA-256")

        # Check 4 actions
        for sname in ("handoff_lib.py", "check_handoff.py", "archive_status.py", "sync_board.py", "upgrade.py"):
            check((line / "scripts" / sname).read_bytes() == (ASSETS_DIR / sname).read_bytes(), f"scripts/{sname} must match assets/{sname}")
        check((line / "文档" / "协作规矩.md").read_bytes() == (ASSETS_DIR / "协作规矩.md").read_bytes(), "文档/协作规矩.md must match assets")
        old_archived = (line / "文档" / "_作废" / "卡面规矩_旧.md").read_text(encoding="utf-8")
        check("谁改卡面哪里" in old_archived and "停止条件分两类" in old_archived, f"old 卡面规矩 must be preserved verbatim:\n{old_archived}")
        new_idx = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")
        check(
            "<!-- cards:start -->" in new_idx
            and "<!-- cards:end -->" in new_idx
            and "文档/协作规矩.md" in new_idx
            and "谁改卡面哪里" not in new_idx,
            f"upgraded 任务卡_README.md must have cards markers and pointer without old rules body:\n{new_idx}",
        )

        # Checker passes with 0 FAILs
        rc_chk, out_chk = run(line)
        check(rc_chk == 0 and "[A016] ✅" in out_chk, f"upgraded project must have 0 FAILs and pass A016:\n{out_chk}")

        # 3. Consecutive 2nd and 3rd runs: 0 changes
        snapshot_after1 = {p.relative_to(line).as_posix(): sha256_file(p) for p in line.rglob("*") if p.is_file()}
        for run_no in (2, 3):
            r_again = run_upg(line, "--apply")
            check(r_again.returncode == 0 and "0 项" in r_again.stdout, f"run #{run_no} must report 0 changes:\n{r_again.stdout}")
            snapshot_now = {p.relative_to(line).as_posix(): sha256_file(p) for p in line.rglob("*") if p.is_file()}
            check(snapshot_now == snapshot_after1, f"run #{run_no} must leave every file hash unchanged")

        # 4. Simulated mid-run interruption: revert 任务卡_README.md to pre-upgrade & delete 协作规矩.md while keeping 卡面规矩_旧.md & backup
        write(line / "文档" / "任务卡_README.md", old_index)
        (line / "文档" / "协作规矩.md").unlink()
        r_recover = run_upg(line, "--apply")
        check(r_recover.returncode == 0, f"recovery --apply must succeed:\n{r_recover.stdout}\n{r_recover.stderr}")
        snapshot_recovered = {p.relative_to(line).as_posix(): sha256_file(p) for p in line.rglob("*") if p.is_file()}
        check(snapshot_recovered == snapshot_after1, "recovery --apply after partial state must converge to identical hashes and preserve initial backup")


def test_050_conv6_extras_and_parsing_edge_cases() -> None:
    """0.5.0 Convention 6: 关键数字/对外名称对照 templates + A018, fingerprint.py, .gitattributes LF, and handoff/config edge cases."""
    import json
    # 1. Templates 关键数字.md & 对外名称对照.md + 权威层 wording
    key_nums_txt = (ASSETS_DIR / "关键数字.md").read_text(encoding="utf-8")
    for col in ("数字", "值", "单位", "口径", "来源脚本或文件", "日期"):
        check(col in key_nums_txt, f"assets/关键数字.md missing column '{col}'")
    ext_names_txt = (ASSETS_DIR / "对外名称对照.md").read_text(encoding="utf-8")
    for col in ("内部名", "对外名"):
        check(col in ext_names_txt, f"assets/对外名称对照.md missing column '{col}'")

    rules_txt = (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8")
    check("文档/关键数字.md" in rules_txt and "决策登记表" in rules_txt, "协作规矩.md must define 权威层 as 文档/关键数字.md and 决策登记表")

    # 2. .gitattributes enforces LF on *.py and *.md
    gitattr = (REPO / ".gitattributes").read_text(encoding="utf-8")
    check("*.py text eol=lf" in gitattr and "*.md text eol=lf" in gitattr, f".gitattributes must enforce eol=lf:\n{gitattr}")
    for p in list(REPO.rglob("*.py")) + list(REPO.rglob("*.md")):
        if ".git" in p.parts or ".pytest_cache" in p.parts:
            continue
        check(b"\r\n" not in p.read_bytes(), f"{p.relative_to(REPO)} must use LF line endings (no CRLF)")

    # 3. fingerprint.py snapshot & compare (added, deleted, modified, unchanged, --check)
    fp_script = ASSETS_DIR / "fingerprint.py"
    check(fp_script.is_file(), "assets/fingerprint.py must exist")
    with tempfile.TemporaryDirectory() as temp:
        troot = Path(temp)
        d1 = troot / "data"
        write(d1 / "a.csv", "id,val\n1,10\n")
        write(d1 / "b.csv", "id,val\n2,20\n")
        snap1 = troot / "snap1.json"
        snap2 = troot / "snap2.json"

        r_s1 = subprocess.run(
            [sys.executable, "-B", str(fp_script), "snapshot", str(d1), "-o", str(snap1)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_s1.returncode == 0 and snap1.is_file(), f"fingerprint snapshot failed:\n{r_s1.stdout}\n{r_s1.stderr}")

        # Unchanged compare (--check exits 0)
        r_eq = subprocess.run(
            [sys.executable, "-B", str(fp_script), "compare", str(snap1), str(d1), "--check"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_eq.returncode == 0 and "新增 0，删除 0，改动 0" in r_eq.stdout, f"unchanged compare must exit 0:\n{r_eq.stdout}")

        # Mutate: modify a.csv, delete b.csv, add c.csv
        write(d1 / "a.csv", "id,val\n1,99\n")
        (d1 / "b.csv").unlink()
        write(d1 / "c.csv", "id,val\n3,30\n")
        subprocess.run(
            [sys.executable, "-B", str(fp_script), "snapshot", str(d1), "-o", str(snap2)],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        r_cmp = subprocess.run(
            [sys.executable, "-B", str(fp_script), "compare", str(snap1), str(snap2), "--check"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            r_cmp.returncode == 1
            and "新增 1，删除 1，改动 1" in r_cmp.stdout
            and "[新增] c.csv" in r_cmp.stdout
            and "[删除] b.csv" in r_cmp.stdout
            and "[改动] a.csv" in r_cmp.stdout,
            f"fingerprint compare must report added/deleted/modified and exit 1 with --check:\n{r_cmp.stdout}",
        )

    # 4. A018 advisory + handoff/config/import edge cases
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", rules_txt)
        rc0, out0 = run(line)
        check(
            rc0 == 0 and "[A018] ⚠️" in out0 and "关键数字.md" in out0 and "对外名称对照.md" in out0,
            f"missing 关键数字.md / 对外名称对照.md must warn A018 without failing:\n{out0}",
        )
        write(line / "文档" / "关键数字.md", key_nums_txt)
        write(line / "文档" / "对外名称对照.md", ext_names_txt)
        rc1, out1 = run(line)
        check(rc1 == 0 and "[A018] ✅" in out1, f"present 关键数字.md & 对外名称对照.md must pass A018:\n{out1}")

        # Real handoff heading containing '归档' in topic is recognized, while archive notice is excluded
        check(hl_mod.is_handoff_heading("Handoff（2026-09-15，T5 归档整理）") is True, "real handoff mentioning 归档 must be recognized")
        check(hl_mod.is_handoff_heading("2026-09-15 交接：状态归档与校验") is True, "date + 交接 mentioning 归档 must be recognized")
        check(hl_mod.is_handoff_heading("归档说明（旧段已移至 2026-09-15 归档文件）") is False, "归档说明 heading must remain excluded")
        check(hl_mod.is_handoff_heading("2026-09-15 归档说明") is False, "date + 归档说明 notice must remain excluded")
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-10，初稿）\n- 旧段。\n\n"
            "## Handoff（2026-09-15，T5 归档整理）\n"
            "- **谁做的**：执行方\n- **改了什么**：整理归档。\n- **怎么验证的**：全过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        rc_s1, out_s1 = run(line)
        check(rc_s1 == 0 and "[H006] ✅" in out_s1, f"Handoff with 归档 in topic must count for H006:\n{out_s1}")

        # Undated handoff heading with newer date in body beats older dated heading
        write(
            line / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-10，旧段）\n- 旧段。\n\n"
            "## Handoff（最新无标题日期段）\n"
            "- **谁做的**：主控（2026-09-15）\n- **改了什么**：更新。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        rc_s3, out_s3 = run(line)
        check(rc_s3 == 0 and "[H006] ✅" in out_s3, f"per-segment body date 2026-09-15 must beat older heading date 2026-09-10:\n{out_s3}")

        # handoff_config.json rejects absolute paths and '..' traversal with warnings
        for bad_cfg in (
            {"docs_dir": "F:/abs_outside"},
            {"docs_dir": "/etc/outside"},
            {"cards_dir": "../escape/cards"},
            {"index_file": "docs/../../escape.md"},
            {"review_dirs": ["docs", "../escape_rev"]},
        ):
            (line / "handoff_config.json").write_text(json.dumps(bad_cfg, ensure_ascii=False), encoding="utf-8")
            loaded = hl_mod.load_handoff_config(line)
            check(
                loaded.docs_dir == "文档"
                and loaded.cards_dir == "文档/任务卡"
                and loaded.index_file == "文档/任务卡_README.md"
                and loaded.review_dirs == ("文档", "reports")
                and len(loaded.warnings) >= 1,
                f"unsafe config {bad_cfg} must warn and fall back to defaults, got {loaded}",
            )
            rc_cfg, out_cfg = run(line)
            check(rc_cfg == 0 and "提示：handoff_config.json" in out_cfg, f"checker must print config warning:\n{out_cfg}")

    # Internal ImportError inside handoff_lib.py re-raises instead of falsely claiming missing handoff_lib.py
    with tempfile.TemporaryDirectory() as temp:
        sdir = Path(temp) / "scripts"
        sdir.mkdir(parents=True)
        (sdir / "check_handoff.py").write_bytes(CHECKER.read_bytes())
        (sdir / "handoff_lib.py").write_text("import _nonexistent_internal_dep_xyz_050\n", encoding="utf-8")
        r_imp = subprocess.run(
            [sys.executable, "-B", str(sdir / "check_handoff.py"), str(Path(temp))],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        combined_imp = r_imp.stdout + r_imp.stderr
        check(
            r_imp.returncode != 0
            and "_nonexistent_internal_dep_xyz_050" in combined_imp
            and "请把 handoff_lib.py 一起复制到同一目录" not in combined_imp,
            f"internal ImportError in handoff_lib must not print copy hint:\n{combined_imp}",
        )


def test_050_r1_f1_cards_table_header_validation() -> None:
    """0.5.0 R1-F1: upgrade.py & sync_board.py validate card checklist header ('编号'+'任务名'+'状态'), report header/lines, and never overwrite wrong tables."""
    upg_script = ASSETS_DIR / "upgrade.py"
    sync_script = ASSETS_DIR / "sync_board.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1. Exact Sample D from review report: stat table `| 状态 | 数量 |` placed before card checklist table
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1a_盘点.md", "# T1a NAS 已有数据盘点\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        write(line / "文档" / "任务卡" / "T1b_获取.md", "# T1b GEE 缺口数据获取\n> 依赖：T1a\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n")
        sample_d_index = (
            "# 任务卡目录索引\n"                  # L1
            "\n"                                   # L2
            "## 任务卡清单\n"                       # L3
            "| 状态 | 数量 |\n"                    # L4
            "|---|---|\n"                          # L5
            "| ✅ | 40 |\n"                        # L6
            "\n"                                   # L7
            "（每卡一行，任务名 ≤30 字；细节在卡里）\n"  # L8
            "\n"                                   # L9
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"  # L10
            "|---|---|---|---|---|\n"              # L11
            "| T1a | 旧名 | ✅已收口 | 无 | `任务卡/T1a_盘点.md` |\n"  # L12
            "\n"                                   # L13
            "## 卡面规矩（主控出卡、改卡时照做）\n\n**谁改卡面哪里**\n\n| 位置 | 执行方 |\n|---|---|\n| 进度回写 | 改 |\n"
        )
        write(line / "文档" / "任务卡_README.md", sample_d_index)

        r_prev = run_upg(line)
        check(
            r_prev.returncode == 0
            and "| 编号 | 任务名 | 状态 | 依赖 | 文件 |" in r_prev.stdout
            and "第 10–12 行" in r_prev.stdout
            and "表头第 10 行" in r_prev.stdout,
            f"F1 preview must state verbatim header and 1-based line numbers (L10-L12):\n{r_prev.stdout}",
        )
        r_app = run_upg(line, "--apply")
        check(
            r_app.returncode == 0
            and "| 编号 | 任务名 | 状态 | 依赖 | 文件 |" in r_app.stdout
            and "第 10–12 行" in r_app.stdout
            and "表头第 10 行" in r_app.stdout,
            f"F1 --apply must state verbatim header and 1-based line numbers (L10-L12):\n{r_app.stdout}",
        )

        r_sb = run_sb(line)
        check(r_sb.returncode == 0, f"sync_board after Sample D upgrade must succeed:\n{r_sb.stdout}\n{r_sb.stderr}")
        after_idx = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")
        check(
            "| 状态 | 数量 |\n|---|---|\n| ✅ | 40 |" in after_idx
            and "NAS 已有数据盘点" in after_idx
            and "GEE 缺口数据获取" in after_idx,
            f"F1 Sample D stat table MUST survive upgrade + sync_board intact while card table updates:\n{after_idx}",
        )

    # 2. Variant F1-a: reordered & bold/inline-code header (`| **状态** | `任务名称` | **编号** | 文件 | 依赖 |`) after legend table
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_清洗.md", "# T1 数据清洗\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        reordered_hdr = "| **状态** | `任务名称` | **编号** | 文件 | 依赖 |"
        var_a_index = (
            "# 索引\n\n## 任务卡清单\n"
            "| 图标 | 说明 |\n|---|---|\n| ⬜ | 可派 |\n\n"
            f"{reordered_hdr}\n"
            "|---|---|---|---|---|\n"
            "| ⬜ | 旧 | T1 | x | 无 |\n"
        )
        write(line / "文档" / "任务卡_README.md", var_a_index)
        r_app_a = run_upg(line, "--apply")
        check(
            r_app_a.returncode == 0 and reordered_hdr in r_app_a.stdout and "表头第 8 行" in r_app_a.stdout,
            f"F1 variant (reordered + bold header) must be recognized with exact line 8:\n{r_app_a.stdout}",
        )
        r_sb_a = run_sb(line)
        check(r_sb_a.returncode == 0, f"sync_board must accept reordered+bold card table header:\n{r_sb_a.stderr}")
        after_a = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")
        check("| 图标 | 说明 |\n|---|---|\n| ⬜ | 可派 |" in after_a and "| T1 | 数据清洗 |" in after_a, f"legend table lost:\n{after_a}")

    # 3. Variant F1-b: no table matches ('编号'+'任务名'+'状态') -> adds NO markers, prints manual hint & marker syntax
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_清洗.md", "# T1 清洗\n\n## 进度回写\n- 状态：✅已收口\n")
        no_match_idx = (
            "# 索引\n\n## 任务卡清单\n"
            "| 状态 | 数量 |\n|---|---|\n| ✅ | 1 |\n\n"
            "| 卡 | 做什么 | 状态 | 文件 |\n|---|---|---|---|\n| T1 | 清洗 | ✅ | x |\n"
        )
        write(line / "文档" / "任务卡_README.md", no_match_idx)
        r_prev_b = run_upg(line)
        r_app_b = run_upg(line, "--apply")
        for mode_lbl, r_out in (("preview", r_prev_b.stdout), ("apply", r_app_b.stdout)):
            check(
                "未找到卡清单表，请人工加标记" in r_out and "<!-- cards:start -->" in r_out and "<!-- cards:end -->" in r_out,
                f"F1 ({mode_lbl}) must print '未找到卡清单表，请人工加标记' and marker syntax:\n{r_out}",
            )
        check(
            (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8") == no_match_idx,
            "F1 must NOT add cards markers when no table header has 编号+任务名+状态",
        )

    # 4. sync_board.py pre-write header check: wrong table inside cards markers -> refuses to write (rc=1, 0 bytes changed)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "任务卡" / "T1_清洗.md", "# T1 清洗\n\n## 进度回写\n- 状态：✅已收口\n")
        wrong_wrapped = (
            "# 索引\n\n## 任务卡清单\n"
            "<!-- cards:start -->\n"
            "| 状态 | 数量 |\n"
            "|---|---|\n"
            "| ✅ | 40 |\n"
            "<!-- cards:end -->\n"
        ).encode("utf-8")
        idx_fp = line / "文档" / "任务卡_README.md"
        idx_fp.write_bytes(wrong_wrapped)

        r_bad_write = run_sb(line)
        r_bad_chk = run_sb(line, "--check")
        combined_bad = r_bad_write.stdout + r_bad_write.stderr
        check(
            r_bad_write.returncode == 1
            and r_bad_chk.returncode == 1
            and idx_fp.read_bytes() == wrong_wrapped
            and "| 状态 | 数量 |" in combined_bad
            and "拒绝写入" in combined_bad,
            f"F1 sync_board must refuse overwriting wrong table inside cards markers:\n{combined_bad}",
        )
        rc_a007, out_a007 = run(line)
        check(rc_a007 == 0 and "[A007] ⚠️" in out_a007 and "不符合卡清单表要求" in out_a007, f"A007 must warn on wrong cards header:\n{out_a007}")

        # Empty <!-- cards:start -->\n<!-- cards:end --> (0 content at risk) populates cleanly
        idx_fp.write_text("# 索引\n\n<!-- cards:start -->\n<!-- cards:end -->\n", encoding="utf-8")
        r_empty = run_sb(line)
        check(r_empty.returncode == 0 and "| 编号 | 任务名 | 状态 | 依赖 | 文件 |" in idx_fp.read_text(encoding="utf-8"), f"empty markers must populate:\n{r_empty.stderr}")


def test_050_r1_f2_missing_rules_warning_and_checker() -> None:
    """0.5.0 R1-F2: upgrade.py warns loudly when ## 卡面规矩 is missing (Sample E + H3/keyword variants) & A016 warns on residual 谁改卡面哪里 table."""
    upg_script = ASSETS_DIR / "upgrade.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1. Exact Sample E from review report: `## 卡面规范（主控出卡、改卡时照做）` + `**谁改卡面哪里**` table
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        sample_e_index = (
            "# 任务卡目录索引\n\n"
            "## 任务卡清单\n\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n\n"
            "## 卡面规范（主控出卡、改卡时照做）\n\n"
            "**谁改卡面哪里**\n\n"
            "| 位置 | 执行方 | 复核方 | 主控 |\n"
            "|:--|:--|:--|:--|\n"
            "| 卡面“进度回写” | 自己那一行 | 自己那一行 | 主控行 |\n"
        )
        write(line / "文档" / "任务卡_README.md", sample_e_index)

        r_prev = run_upg(line)
        r_app = run_upg(line, "--apply")
        for mode_lbl, r_out in (("preview", r_prev.stdout), ("apply", r_app.stdout)):
            check(
                "旧规矩未迁出" in r_out
                and "## 卡面规范（主控出卡、改卡时照做）" in r_out
                and "请主控人工移走" in r_out
                and "规矩迁移：未做" in r_out,
                f"F2 Sample E ({mode_lbl}) must warn '旧规矩未迁出', list '## 卡面规范...', instruct manual move, and show '规矩迁移：未做':\n{r_out}",
            )

        # After --apply, 协作规矩.md exists AND 任务卡_README.md still has 谁改卡面哪里 table -> A016 warns!
        rc_chk, out_chk = run(line)
        check(
            rc_chk == 0 and "[A016] ⚠️" in out_chk and "谁改卡面哪里" in out_chk,
            f"F2 checker must warn in A016 when 协作规矩.md exists and index still has 谁改卡面哪里 table:\n{out_chk}",
        )

    # 2. Variant F2-a: Level-3 heading `### 卡面规矩（主控出卡、改卡时照做）` + Variant F2-b: `## 谁改哪里与协作约定`
    for var_heading, expect_sub in (
        ("### 卡面规矩（主控出卡、改卡时照做）", "三级标题"),
        ("## 谁改哪里与协作约定", "## 谁改哪里与协作约定"),
    ):
        with tempfile.TemporaryDirectory() as temp:
            line = build(Path(temp))
            write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n\n## 进度回写\n- 状态：✅已收口\n")
            var_idx = (
                "# 索引\n\n## 任务卡清单\n"
                "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n\n"
                f"{var_heading}\n\n**谁改卡面哪里**\n\n| 位置 | 执行方 | 复核方 |\n|---|---|---|\n| 进度回写 | 改 | 改 |\n"
            )
            write(line / "文档" / "任务卡_README.md", var_idx)
            r_var = run_upg(line, "--apply")
            check(
                "旧规矩未迁出" in r_var.stdout
                and var_heading in r_var.stdout
                and expect_sub in r_var.stdout
                and "规矩迁移：未做" in r_var.stdout,
                f"F2 variant {var_heading!r} must be listed in warning:\n{r_var.stdout}",
            )
            rc_v, out_v = run(line)
            check(rc_v == 0 and "[A016] ⚠️" in out_v and "谁改卡面哪里" in out_v, f"F2 variant A016 must warn:\n{out_v}")

    # 3. Clean 0.5.0 index (pointer only, no table) -> NO F2 warning and A016 passes
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n\n## 进度回写\n- 状态：✅已收口\n")
        r_clean = run_upg(line)
        check(
            "旧规矩未迁出" not in r_clean.stdout and "规矩迁移：已完成" in r_clean.stdout,
            f"clean 0.5.0 index must NOT trigger F2 warning:\n{r_clean.stdout}",
        )
        rc_clean, out_clean = run(line)
        check(rc_clean == 0 and "[A016] ✅" in out_clean, f"clean 0.5.0 index must pass A016:\n{out_clean}")


def test_050_template_prompts_and_rules_wording() -> None:
    """0.5.0 template prompts, 协作规矩.md wording & hash, upgrade checklist note, and SKILL.md Mode A note."""
    tpl_txt = (ASSETS_DIR / "任务卡_模板.md").read_text(encoding="utf-8")
    prompts = list(re.finditer(r"````text\n(.*?)\n````", tpl_txt, re.S))
    check(len(prompts) == 2, f"expected 2 prompts in 任务卡_模板.md, got {len(prompts)}")
    exec_p, rev_p = prompts[0].group(1), prompts[1].group(1)

    # Dispatch prompt wording checks
    check("卡面标 🔒 的不得改动" in exec_p, f"locked-section guard missing in executor prompt:\n{exec_p}")
    check("【写明用哪个不同的来源或方法】" in rev_p, f"independent-source prompt placeholder missing in reviewer prompt:\n{rev_p}")
    check("用几句大白话告诉我" in exec_p and "用几句大白话告诉我" in rev_p, "plain-language reply cue missing in dispatch prompts")

    # 协作规矩.md clauses + SHA-256 header match
    rules_txt = (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8")
    check("其他项目删掉" in rules_txt, "optional multi-tree clause ('其他项目删掉') missing in 协作规矩.md")
    check("任务卡文件名不得含“复核”" in rules_txt, "card filename guard ('任务卡文件名不得含“复核”') missing in 协作规矩.md")
    ok_sha, msg_sha = hl_mod.verify_rules_file(ASSETS_DIR / "协作规矩.md", "0.5.4")
    check(ok_sha, f"协作规矩.md SHA-256 header invalid: {msg_sha}")

    # upgrade.py manual checklist reminder
    upg_txt = (ASSETS_DIR / "upgrade.py").read_text(encoding="utf-8")
    check("措辞相近的重复条目请主控自查" in upg_txt, "manual dedup reminder missing in upgrade.py checklist")

    # SKILL.md Mode A placeholder reminder
    skill_txt = (REPO / "SKILL.md").read_text(encoding="utf-8")
    mode_a_sec = skill_txt.split("### 模式 A", 1)[1].split("### 模式 B", 1)[0]
    check("填完前" in mode_a_sec and "有【待填】提示属正常" in mode_a_sec, f"Mode A placeholder reminder missing in SKILL.md:\n{mode_a_sec}")


def test_051_conv1_legacy_cards() -> None:
    """0.5.1 Convention 1: Legacy card compatibility with varied synthetic card headers + 3-step priority + verbatim state notes + edge cases."""
    sync_script = ASSETS_DIR / "sync_board.py"

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        cards_dir = line / "文档" / "任务卡"

        # Varied synthetic legacy card headers + 1 new-format card (T13f) + 1 unindexed legacy card (T99)
        write(
            cards_dir / "T1a_已有数据盘点.md",
            "# T1a 盘点本地已有的公开数据：哪些能直接用于示例项目、哪些还得补下载\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：略\n",
        )
        write(
            cards_dir / "T1d_耕地分类核对.md",
            "# T1d 从遥感数据提取灌溉/雨养耕地图（示例区），只用来核对“分类边界”判定\n\n"
            "## 进度回写\n- 状态：🗄️作废（2026-11-07，取消备选分类边界）\n- 执行方：略\n",
        )
        write(
            cards_dir / "T5c_土壤保持模型.md",
            "# T5c 接 T5b：K 按某文献（2007）原文（国际单位换算后再修正），K 闸门按原文范围，沿用 T5b 已核实的 R 与地形输入，跑模型得土壤保持量\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：略\n",
        )
        write(
            cards_dir / "T13a_文档与画图工具评估.md",
            "# T13a 评估处理文档、画图用什么软件和方式最好（工具评估示例）\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：略\n",
        )
        write(
            cards_dir / "T13b_协作骨架升级示例.md",
            "# T13b 把项目协作骨架升级到 0.4.0：让脚本替人执行规矩，模板瘦身（接 T13 专项）\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：略\n",
        )
        # Legacy card whose card-face state changed while index still had stale ⬜可派 with escaped pipe remark -> state word from card face, note from index!
        write(
            cards_dir / "T12f_汇总页两图.md",
            "# T12f 汇报幻灯片补一页“分类汇总”两张图\n\n"
            "## 进度回写\n- 状态：🔵待收口\n- 执行方：略\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        # New-format card header (Priority 1 beats existing index row short name!)
        write(
            cards_dir / "T13f_multi-agent-project技能0.5.1旧卡兼容.md",
            "# T13f 把 multi-agent-project 升级到 0.5.1：看板生成兼容旧卡，升级补备份并加固标记区校验\n"
            "> 依赖：T13e\n"
            "> 产物类型：数据与出图　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：⏳执行中\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        # Legacy card absent from index (Priority 3: filename after '_', depends='—') + H1 with brackets + letter card ID
        write(
            cards_dir / "T99_索引外新增旧卡.md",
            "# （T99）这是一句很长的旧卡标题但索引里还没有登记\n\n"
            "## 进度回写\n- 状态：✅已收口\n",
        )
        write(
            cards_dir / "T10h_字母后缀清洗.md",
            "# 【T10h】字母后缀旧卡带未转义竖线备注测试\n\n"
            "## 进度回写\n- 状态：✅已收口\n",
        )

        handwritten_index = (
            "# 任务卡目录索引\n\n"
            "## 任务卡清单\n\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1a | 已有数据盘点 | ✅已收口 | 无 | `任务卡/T1a_已有数据盘点.md` |\n"
            "| T1d | 耕地分类核对（旁证） | 🗄️作废（D-21） | T1b | `任务卡/T1d_耕地分类核对.md` |\n"
            "| T5c | 土壤保持模型（K 顺序更正） | ✅已收口（中间产物，由 T5d 接续） | T5b 输入 | `任务卡/T5c_土壤保持模型.md` |\n"
            "| T12f | 汇报幻灯片补分类汇总页两图（分布图＋统计图） | ⬜可派（已发审阅\\|待确认） | T1c | `任务卡/T12f_汇总页两图.md` |\n"
            "| T13a | 文档处理与画图工具实测评估（工具评估示例） | ✅已收口（报告 `文档/工具评估/`） | 无 | `任务卡/T13a_文档与画图工具评估.md` |\n"
            "| T13b | 协作骨架升级 0.4.0（模板与脚本示例） | ✅已收口（2026-11-10 归档样例） | 无 | `任务卡/T13b_协作骨架升级示例.md` |\n"
            "| T13f | multi-agent-project 技能 0.5.1 旧卡兼容（看板生成读旧卡） | ⬜可派 | T13e | `任务卡/T13f_multi-agent-project技能0.5.1旧卡兼容.md` |\n"
            "| T10h | 字母后缀数据清洗 | ✅已收口（方案A | 方案B） | T1a | `任务卡/T10h_字母后缀清洗.md` |\n"
            "<!-- cards:end -->\n"
        )
        write(line / "文档" / "任务卡_README.md", handwritten_index)

        ag_txt = (line / "AGENTS.md").read_text(encoding="utf-8").replace(
            "- [x] T1 初稿\n- [ ] T2 方法",
            "<!-- board:start -->\n- [x] T1 初稿\n<!-- board:end -->",
        )
        write(line / "AGENTS.md", ag_txt)

        r1 = run_sb(line)
        check(r1.returncode == 0, f"Conv1 sync_board failed:\n{r1.stdout}\n{r1.stderr}")
        gen_idx = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")

        expected_rows = [
            "| T1a | 已有数据盘点 | ✅已收口 | 无 | `任务卡/T1a_已有数据盘点.md` |",
            "| T1d | 耕地分类核对（旁证） | 🗄️作废（D-21） | T1b | `任务卡/T1d_耕地分类核对.md` |",
            "| T5c | 土壤保持模型（K 顺序更正） | ✅已收口（中间产物，由 T5d 接续） | T5b 输入 | `任务卡/T5c_土壤保持模型.md` |",
            "| T10h | 字母后缀数据清洗 | ✅已收口（方案A \\| 方案B） | T1a | `任务卡/T10h_字母后缀清洗.md` |",
            "| T12f | 汇报幻灯片补分类汇总页两图（分布图＋统计图） | 🔵待收口（已发审阅\\|待确认） | T1c | `任务卡/T12f_汇总页两图.md` |",
            "| T13a | 文档处理与画图工具实测评估（工具评估示例） | ✅已收口（报告 `文档/工具评估/`） | 无 | `任务卡/T13a_文档与画图工具评估.md` |",
            "| T13b | 协作骨架升级 0.4.0（模板与脚本示例） | ✅已收口（2026-11-10 归档样例） | 无 | `任务卡/T13b_协作骨架升级示例.md` |",
            "| T13f | 把 multi-agent-project 升级到 0.5.1：看板生成兼容旧卡，升级补备份并加固标记区校验 | ⏳执行中 | T13e | `任务卡/T13f_multi-agent-project技能0.5.1旧卡兼容.md` |",
            "| T99 | 索引外新增旧卡 | ✅已收口 | — | `任务卡/T99_索引外新增旧卡.md` |",
        ]
        for exp_r in expected_rows:
            check(exp_r in gen_idx, f"Conv1 missing expected generated row:\n  expected: {exp_r}\n  got:\n{gen_idx}")

        # Idempotent 2nd run & --check
        idx_bytes_1 = (line / "文档" / "任务卡_README.md").read_bytes()
        r2 = run_sb(line)
        check(r2.returncode == 0 and (line / "文档" / "任务卡_README.md").read_bytes() == idx_bytes_1, "Conv1 2nd sync_board must produce 0 diff")
        check(run_sb(line, "--check").returncode == 0, "Conv1 --check must pass with rc=0")

        # v0.5.0 project swapping ONLY scripts (协作规矩.md stays stamped v0.5.0) -> 0 FAILs (rc == 0)
        v050_rules = hl_mod.stamp_rules_header((ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"), "0.5.0")
        write(line / "文档" / "协作规矩.md", v050_rules)
        rc_v050, out_v050 = run(line)
        check(
            rc_v050 == 0 and "0 项失败" in out_v050 and "[A016] ⚠️" in out_v050,
            f"v0.5.0 project swapping only scripts must have 0 FAILs:\n{out_v050}",
        )

        # Duplicate card IDs (`两张卡同号`: T1a_已有数据盘点.md + T1a_补充补测.md) -> no crash, warn on stderr, no note/dep stealing
        write(
            cards_dir / "T1a_补充补测.md",
            "# T1a 同号补充卡（索引中尚未登记）\n\n## 进度回写\n- 状态：⏳执行中\n",
        )
        r_dup = run_sb(line)
        gen_dup = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")
        check(
            r_dup.returncode == 0
            and "卡号重复（T1a）" in r_dup.stderr
            and "| T1a | 已有数据盘点 | ✅已收口 | 无 | `任务卡/T1a_已有数据盘点.md` |" in gen_dup
            and "| T1a | 补充补测 | ⏳执行中 | — | `任务卡/T1a_补充补测.md` |" in gen_dup,
            f"Conv1 duplicate card ID handling failed:\nstdout={r_dup.stdout}\nstderr={r_dup.stderr}\nidx=\n{gen_dup}",
        )
        r_dup_chk = run_sb(line, "--check")
        check(r_dup_chk.returncode == 1 and "卡号重复（T1a）" in r_dup_chk.stderr, "duplicate card ID must fail sync_board --check")


def test_051_conv2_migrate_card_heads() -> None:
    """0.5.1 Convention 2: upgrade.py --migrate-card-heads preview/--apply, backup, exact 2-line byte diff (LF & CRLF+BOM), and indexless sync."""
    upg_script = ASSETS_DIR / "upgrade.py"
    sync_script = ASSETS_DIR / "sync_board.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        cards_dir.mkdir(parents=True, exist_ok=True)
        c_lf = cards_dir / "T1a_NAS已有数据盘点.md"
        c_crlf = cards_dir / "T5c_土壤保持SDR.md"
        c_unidx = cards_dir / "T9_未入索引旧卡.md"
        c_new = cards_dir / "T13f_新格式卡.md"

        orig_lf = (
            "# T1a 盘点 NAS 上已有的 GIS 数据：哪些能直接用于示例项目、哪些还得补下载\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：略  \n"
        ).encode("utf-8")
        orig_crlf = (
            "\ufeff# T5c 接 T5b：K 按某文献（2007）原文重算 SDR\r\n\r\n"
            "## 进度回写\r\n- 状态：✅已收口\r\n- 执行方：保留CRLF与BOM\r\n"
        ).encode("utf-8")
        orig_unidx = (
            "# T9 这张卡不在索引表里\n\n## 进度回写\n- 状态：✅已收口\n"
        ).encode("utf-8")
        orig_new = (
            "# T13f 已是新格式卡头\n> 依赖：T5c\n> 产物类型：数据与出图　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
        ).encode("utf-8")

        c_lf.write_bytes(orig_lf)
        c_crlf.write_bytes(orig_crlf)
        c_unidx.write_bytes(orig_unidx)
        c_new.write_bytes(orig_new)

        write(
            line / "文档" / "任务卡_README.md",
            "# 索引\n\n## 任务卡清单\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1a | NAS 已有数据盘点 | ✅已收口 | 无 | `任务卡/T1a_NAS已有数据盘点.md` |\n"
            "| T5c | 土壤保持 SDR（K 顺序更正） | ✅已收口（由 T5d 接续） | T5b 输入 | `任务卡/T5c_土壤保持SDR.md` |\n"
            "| T13f | 已是新格式卡头 | ✅已收口 | T5c | `任务卡/T13f_新格式卡.md` |\n",
        )

        # 1. Normal `upgrade.py --apply` MUST NOT call migrate_card_headers or touch any card
        r_norm = run_upg(line, "--apply")
        check(r_norm.returncode == 0, f"normal upgrade failed:\n{r_norm.stderr}")
        check(
            c_lf.read_bytes() == orig_lf and c_crlf.read_bytes() == orig_crlf and c_unidx.read_bytes() == orig_unidx and c_new.read_bytes() == orig_new,
            "default upgrade.py --apply MUST NOT modify any task card",
        )

        # 2. `--migrate-card-heads` preview: lists 3 legacy cards (skips T13f), writes 0 bytes
        r_prev = run_upg(line, "--migrate-card-heads")
        check(
            r_prev.returncode == 0
            and "共 3 张旧卡" in r_prev.stdout
            and "跳过已有新卡头 1 张" in r_prev.stdout
            and "> 依赖：无" in r_prev.stdout
            and "> 依赖：T5b 输入" in r_prev.stdout
            and "> 依赖：未标注" in r_prev.stdout
            and "> 产物类型：未标注" in r_prev.stdout,
            f"migrate preview output mismatch:\n{r_prev.stdout}",
        )
        check(
            c_lf.read_bytes() == orig_lf and c_crlf.read_bytes() == orig_crlf and c_unidx.read_bytes() == orig_unidx,
            "--migrate-card-heads preview must touch 0 bytes",
        )

        # 3. `--migrate-card-heads --apply`: backs up originals, inserts ONLY 2 lines per legacy card, leaves T13f untouched
        r_app = run_upg(line, "--migrate-card-heads", "--apply")
        check(r_app.returncode == 0 and "共 3 张旧卡" in r_app.stdout, f"migrate --apply failed:\n{r_app.stdout}\n{r_app.stderr}")
        check(c_new.read_bytes() == orig_new, "--migrate-card-heads --apply must not touch cards that already have new headers")

        bdir = line / "文档" / "_作废" / f"升级前_{TODAY}"
        for fp, expected_orig, eol_b in ((c_lf, orig_lf, b"\n"), (c_crlf, orig_crlf, b"\r\n"), (c_unidx, orig_unidx, b"\n")):
            bak = bdir / fp.relative_to(line)
            check(bak.is_file() and bak.read_bytes() == expected_orig, f"backup of {fp.name} must match original byte-for-byte")
            after_lines = fp.read_bytes().splitlines(keepends=True)
            orig_lines = expected_orig.splitlines(keepends=True)
            check(len(after_lines) == len(orig_lines) + 2, f"{fp.name} must gain exact 2 lines")
            check(
                after_lines[1].endswith(eol_b)
                and after_lines[2].endswith(eol_b)
                and after_lines[1].decode("utf-8").startswith("> 依赖：")
                and after_lines[2].decode("utf-8").rstrip("\r\n") == "> 产物类型：未标注",
                f"{fp.name} inserted lines malformed: {after_lines[1:3]!r}",
            )
            reconstructed = b"".join(after_lines[:1] + after_lines[3:])
            check(reconstructed == expected_orig, f"{fp.name} bytes outside the 2 inserted lines MUST be 100% identical!")

        # 4. Idempotent 2nd `--migrate-card-heads --apply`: 0 cards to migrate
        r_app2 = run_upg(line, "--migrate-card-heads", "--apply")
        check(r_app2.returncode == 0 and "0 张" in r_app2.stdout, f"2nd migrate --apply must report 0 cards:\n{r_app2.stdout}")

        # 5. Delete index table completely, leave empty markers, run sync_board.py -> 任务名 and 依赖 still exact!
        write(line / "文档" / "任务卡_README.md", "# 索引\n\n## 任务卡清单\n<!-- cards:start -->\n<!-- cards:end -->\n")
        r_sb = run_sb(line)
        check(r_sb.returncode == 0, f"sync_board after deleting index table failed:\n{r_sb.stderr}")
        rebuilt_idx = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")
        check(
            "| T1a | NAS 已有数据盘点 | ✅已收口 | 无 | `任务卡/T1a_NAS已有数据盘点.md` |" in rebuilt_idx
            and "| T5c | 土壤保持 SDR（K 顺序更正） | ✅已收口 | T5b 输入 | `任务卡/T5c_土壤保持SDR.md` |" in rebuilt_idx
            and "| T9 | 未入索引旧卡 | ✅已收口 | 未标注 | `任务卡/T9_未入索引旧卡.md` |" in rebuilt_idx
            and "| T13f | 已是新格式卡头 | ✅已收口 | T5c | `任务卡/T13f_新格式卡.md` |" in rebuilt_idx,
            f"rebuilt index after deleting index table lost task_name or depends:\n{rebuilt_idx}",
        )


def test_051_conv3_backup_agents_md() -> None:
    """0.5.1 Convention 3: upgrade.py --apply copies AGENTS.md into backup directory without modifying AGENTS.md."""
    upg_script = ASSETS_DIR / "upgrade.py"

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        ag_fp = line / "AGENTS.md"
        ag_orig = ag_fp.read_bytes()
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n\n## 进度回写\n- 状态：✅已收口\n")

        # Preview writes nothing
        r_prev = subprocess.run(
            [sys.executable, "-B", str(upg_script), str(line), "--skill-dir", str(ASSETS_DIR), "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        bdir = line / "文档" / "_作废" / f"升级前_{TODAY}"
        check(r_prev.returncode == 0 and not bdir.exists(), "preview must not create backup_dir")

        # --apply copies AGENTS.md to backup_dir/AGENTS.md while leaving root/AGENTS.md untouched
        r_app = subprocess.run(
            [sys.executable, "-B", str(upg_script), str(line), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, "--apply"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_app.returncode == 0, f"upgrade --apply failed:\n{r_app.stderr}")
        check(ag_fp.read_bytes() == ag_orig, "upgrade --apply MUST NOT modify root AGENTS.md")
        bak_ag = bdir / "AGENTS.md"
        check(bak_ag.is_file() and bak_ag.read_bytes() == ag_orig, "upgrade --apply MUST copy AGENTS.md byte-for-byte into backup directory")


def test_051_conv4_sec35_migration_hint() -> None:
    """0.5.1 Convention 4: upgrade checklist prints §3.5 full-table migration hint iff AGENTS.md >25KB and §3.5 is largest section."""
    upg_script = ASSETS_DIR / "upgrade.py"
    target_phrase = "按 §3.5 规矩把决策表全文迁到 `文档/决策记录/决策登记表_全文.md`"

    def run_upg_preview(target: Path) -> str:
        res = subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res.returncode == 0, f"upgrade preview failed:\n{res.stderr}")
        return res.stdout

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        base_ag = (line / "AGENTS.md").read_text(encoding="utf-8")

        # 1. Small AGENTS.md (<25 KB) -> no §3.5 migration hint
        out_small = run_upg_preview(line)
        check(target_phrase not in out_small, f"small AGENTS.md must NOT trigger §3.5 migration hint:\n{out_small}")

        # 2. AGENTS.md >25 KB AND §3.5 is largest section -> MUST print exact migration hint
        big_rows = "".join(
            f"| D-{i:02d} | ACTIVE | 决策项{i} | 统一采用 CGCS2000 Albers 250m 与 OPGD 寻优口径说明文本填充 | 保证口径一致 | 2026-09-15 | 方案附录 | -- | -- |\n"
            for i in range(1, 160)
        )
        big_sec35_ag = base_ag.replace(
            "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n",
            "## 3.5 决策登记表\n| ID | 状态 | 决策 | 取值/口径 | 理由 | 日期 | 证据文档 | 取代了谁 | 被谁取代 |\n|---|---|---|---|---|---|---|---|---|\n" + big_rows,
        )
        write(line / "AGENTS.md", big_sec35_ag)
        check(len((line / "AGENTS.md").read_bytes()) > 25_000, "fixture AGENTS.md must exceed 25 KB")
        out_big35 = run_upg_preview(line)
        check(target_phrase in out_big35, f"AGENTS.md >25KB with §3.5 largest MUST print '{target_phrase}':\n{out_big35}")

        # 3. AGENTS.md >25 KB because §5 is huge (while §3.5 is tiny) -> must NOT print §3.5 migration hint
        big_sec5_ag = base_ag + "\n## 5. 铁律\n- **不可混用的维度**：" + ("领域铁律详述内容" * 1200) + "\n"
        write(line / "AGENTS.md", big_sec5_ag)
        check(len((line / "AGENTS.md").read_bytes()) > 25_000, "fixture big-sec5 AGENTS.md must exceed 25 KB")
        out_big5 = run_upg_preview(line)
        check(target_phrase not in out_big5, f"AGENTS.md >25KB with §5 largest must NOT blame §3.5:\n{out_big5}")


def test_051_conv5_marker_and_rules_detection() -> None:
    """0.5.1 Convention 5: 规则/要求 & H1 suspect rules, board region validation, malformed marker -> sync_board --check hint, and misplaced cards table section hint."""
    upg_script = ASSETS_DIR / "upgrade.py"
    sync_script = ASSETS_DIR / "sync_board.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # (a) Suspected rules keywords ('规则', '要求') + H1 heading (`# 卡面规矩`)
    for heading_str, expect_piece in (
        ("## 卡面规则", "`## 卡面规则`"),
        ("## 提交要求", "`## 提交要求`"),
        ("# 卡面规矩", "一级标题"),
    ):
        with tempfile.TemporaryDirectory() as temp:
            line = build(Path(temp))
            idx_txt = (
                "# 任务卡目录索引\n\n## 任务卡清单\n"
                "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n"
                "| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n\n"
                f"{heading_str}\n\n自定义改写后的条文内容。\n"
            )
            write(line / "文档" / "任务卡_README.md", idx_txt)
            r_a = run_upg(line)
            check(
                "旧规矩未迁出" in r_a.stdout and heading_str in r_a.stdout and expect_piece in r_a.stdout,
                f"Conv5(a) failed for {heading_str!r}:\n{r_a.stdout}",
            )

    # (b) `board` marker region pre-write check rejects non-board content (table, heading, paragraph, non-checkbox bullet)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        base_ag = (line / "AGENTS.md").read_text(encoding="utf-8")

        for bad_inner in (
            "| 阶段 | 任务 |\n|---|---|\n| 一期 | T1 |\n",
            "### 4.1 子标题\n",
            "这是一段手写说明文字。\n",
            "- 没有勾选框的普通列表项\n",
        ):
            ag_bad = base_ag.replace("- [x] T1 初稿\n- [ ] T2 方法", f"<!-- board:start -->\n- [x] T1 初稿\n{bad_inner}<!-- board:end -->")
            write(line / "AGENTS.md", ag_bad)
            raw_before = (line / "AGENTS.md").read_bytes()
            r_b = run_sb(line)
            r_b_chk = run_sb(line, "--check")
            combined_b = r_b.stdout + r_b.stderr
            check(
                r_b.returncode == 1
                and r_b_chk.returncode == 1
                and (line / "AGENTS.md").read_bytes() == raw_before
                and "拒绝写入" in combined_b,
                f"Conv5(b) must reject non-board content {bad_inner!r} inside board markers:\n{combined_b}",
            )
            rc_chk, out_chk = run(line)
            check(rc_chk == 0 and "[A007] ⚠️" in out_chk and "拒绝写入" in out_chk, f"Conv5(b) A007 must warn on bad board content:\n{out_chk}")

        # Empty board markers populate cleanly
        write(line / "AGENTS.md", base_ag.replace("- [x] T1 初稿\n- [ ] T2 方法", "<!-- board:start -->\n<!-- board:end -->"))
        check(run_sb(line).returncode == 0 and "**T1 初稿**" in (line / "AGENTS.md").read_text(encoding="utf-8"), "empty board markers must populate")

    # (c) Upgrade summary prompts `sync_board.py --check` when `cards` or `board` markers are malformed
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(
            line / "文档" / "任务卡_README.md",
            "# 索引\n\n## 任务卡清单\n<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n",
        )
        r_c = run_upg(line)
        check(
            any(ln.startswith("汇总：") and "已有标记但格式有误" in ln and "sync_board.py --check" in ln for ln in r_c.stdout.splitlines()),
            f"Conv5(c) malformed cards marker summary line must prompt sync_board.py --check:\n{r_c.stdout}",
        )

    # (d) Card checklist table NOT in `任务卡清单` section -> prints hint naming which section it is in
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # Subcase d1: `## 任务卡清单` has only stat table, real card table is in `## 附录总表`
        idx_d1 = (
            "# 索引\n\n"
            "## 任务卡清单\n"
            "| 状态 | 数量 |\n|---|---|\n| ✅ | 1 |\n\n"
            "## 附录总表\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n"
            "| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n"
        )
        write(line / "文档" / "任务卡_README.md", idx_d1)
        r_d1 = run_upg(line)
        check(
            "## 附录总表" in r_d1.stdout and "不在“任务卡清单”节" in r_d1.stdout,
            f"Conv5(d1) must point out card table is in `## 附录总表`:\n{r_d1.stdout}",
        )

        # Subcase d2: No `## 任务卡清单` heading at all; card table is under `## 任务总览`
        idx_d2 = (
            "# 索引\n\n"
            "## 任务总览\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n"
            "| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n"
        )
        write(line / "文档" / "任务卡_README.md", idx_d2)
        r_d2 = run_upg(line)
        check(
            "## 任务总览" in r_d2.stdout and "任务卡清单" in r_d2.stdout,
            f"Conv5(d2) must point out card table is in `## 任务总览`:\n{r_d2.stdout}",
        )


def test_051_r1_g1_card_id_and_mismatch() -> None:
    """0.5.1 R1 G1: Card ID only accepts 'T + digits + optional letter suffix'; TODO/TIP/TBD/TA in H1 never hijack card ID; H1 vs filename mismatch uses filename and prompts."""
    sync_script = ASSETS_DIR / "sync_board.py"
    upg_script = ASSETS_DIR / "upgrade.py"

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        cards_dir.mkdir(parents=True, exist_ok=True)

        # Exact review report samples (`会出错 1`): T9x (`# TODO 待办说明写法`) & T9y (`# TIP 普通开头`)
        write(
            cards_dir / "T9x_T字单词劫持.md",
            "# TODO 待办说明写法\n\n## 进度回写\n- 状态：⬜可派\n",
        )
        write(
            cards_dir / "T9y_普通开头.md",
            "# TIP 普通开头\n\n## 进度回写\n- 状态：⬜可派\n",
        )
        # Near variants: bracketed T-words (`# 【TBD】...`, `# （TA）...`), `# TOP：...` with new header, plus real letter-suffixed IDs `T12a` / `T10h`
        write(
            cards_dir / "T12a_老师结构版.md",
            "# 【TBD】待定方案说明但真卡号是T12a\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        write(
            cards_dir / "T10h_图集子卡.md",
            "# （TA）T1–T9 阶段图集汇总\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        write(
            cards_dir / "T9z_置顶新卡头.md",
            "# TOP：置顶新卡头说明\n> 依赖：T12a\n\n## 进度回写\n- 状态：⏳执行中\n",
        )
        # H1 card ID disagrees with filename card ID -> filename wins + prompt on stderr
        write(
            cards_dir / "T20a_真文件名卡号.md",
            "# T20b 一级标题误写成另一个卡号\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        write(
            cards_dir / "T21_括号错卡号.md",
            "# 【T99】括号内卡号与文件名不一致\n> 依赖：T20a\n\n## 进度回写\n- 状态：✅已收口\n",
        )

        idx_txt = (
            "# 任务卡索引\n\n## 任务卡清单\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T9x | T9x索引任务名 | ⏳执行中（T9x索引备注） | T1a | `任务卡/T9x_T字单词劫持.md` |\n"
            "| T9y | T9y索引任务名 | ⬜可派（T9y索引备注） | T50 | `任务卡/T9y_普通开头.md` |\n"
            "| T10h | 图集代表子卡 | ✅已收口（D-57） | T10a | `任务卡/T10h_图集子卡.md` |\n"
            "| T12a | 老师结构版改写 | ✅已收口 | T10g | `任务卡/T12a_老师结构版.md` |\n"
            "| T20a | 文件名卡号优先任务 | ✅已收口（保住T20a备注） | T12a | `任务卡/T20a_真文件名卡号.md` |\n"
            "<!-- cards:end -->\n"
        )
        write(line / "文档" / "任务卡_README.md", idx_txt)

        res = run_sb(line)
        check(res.returncode == 0, f"G1 sync_board failed:\n{res.stdout}\n{res.stderr}")
        gen = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")

        for must_have in (
            "| T9x | T9x索引任务名 | ⬜可派（T9x索引备注） | T1a | `任务卡/T9x_T字单词劫持.md` |",
            "| T9y | T9y索引任务名 | ⬜可派（T9y索引备注） | T50 | `任务卡/T9y_普通开头.md` |",
            "| T9z | TOP：置顶新卡头说明 | ⏳执行中 | T12a | `任务卡/T9z_置顶新卡头.md` |",
            "| T10h | 图集代表子卡 | ✅已收口（D-57） | T10a | `任务卡/T10h_图集子卡.md` |",
            "| T12a | 老师结构版改写 | ✅已收口 | T10g | `任务卡/T12a_老师结构版.md` |",
            "| T20a | 文件名卡号优先任务 | ✅已收口（保住T20a备注） | T12a | `任务卡/T20a_真文件名卡号.md` |",
            "| T21 | 括号内卡号与文件名不一致 | ✅已收口 | T20a | `任务卡/T21_括号错卡号.md` |",
        ):
            check(must_have in gen, f"G1 missing expected row:\n  expected: {must_have}\n  got:\n{gen}")

        for forbidden_id in ("| TODO |", "| TIP |", "| TBD |", "| TA |", "| TOP |", "| T20b |", "| T99 |", "| T1 |"):
            check(forbidden_id not in gen, f"G1 hijacked card ID {forbidden_id} appeared in generated table:\n{gen}")

        check(
            "T20a_真文件名卡号.md" in res.stderr
            and "T20b" in res.stderr
            and "已以文件名卡号「T20a」为准" in res.stderr
            and "T21_括号错卡号.md" in res.stderr
            and "T99" in res.stderr
            and "已以文件名卡号「T21」为准" in res.stderr,
            f"G1 must prompt when H1 card ID != filename card ID:\n{res.stderr}",
        )
        check(
            "T9x_T字单词劫持.md" not in res.stderr and "T9y_普通开头.md" not in res.stderr,
            f"G1 must not treat TODO/TIP as mismatched card IDs:\n{res.stderr}",
        )

        # Also verify `--migrate-card-heads` uses filename card ID `T20a` and emits the same mismatch prompt
        r_mig = subprocess.run(
            [sys.executable, "-B", str(upg_script), str(line), "--migrate-card-heads", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(
            r_mig.returncode == 0
            and "[T20a]" in r_mig.stdout
            and "[T9x]" in r_mig.stdout
            and "[TODO]" not in r_mig.stdout
            and "已以文件名卡号「T20a」为准" in r_mig.stderr,
            f"G1 --migrate-card-heads mismatch:\nstdout={r_mig.stdout}\nstderr={r_mig.stderr}",
        )


def test_051_r1_g2_column_mismatch_fallback() -> None:
    """0.5.1 R1 G2: Index row whose column count still differs from header after paren-rejoin warns line # + extra/missing cells, writes whole table, and falls back to card header / filename."""
    sync_script = ASSETS_DIR / "sync_board.py"

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        cards_dir.mkdir(parents=True, exist_ok=True)

        # Normal control card
        write(
            cards_dir / "T1a_正常对照.md",
            "# T1a 一句很长的旧卡说明\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        # Exact review report sample (`会出错 2`): bare `|` outside closed parens -> 6 cells (`多了 1 格`), legacy card falls back to filename
        write(
            cards_dir / "T8c_竖线裸奔.md",
            "# T8c 生态产品归因长句说明但没有新卡头依赖行\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        # Near variant 1: bare `|` inside 任务名 cell -> 6 cells (`多了 1 格`), card has new header -> falls back to card header
        write(
            cards_dir / "T8d_卡头兜底.md",
            "# T8d 卡头标准任务名\n> 依赖：T1a\n\n## 进度回写\n- 状态：✅已收口\n",
        )
        # Near variant 2: missing 1 column (4 cells instead of 5 -> `少了 1 格`), legacy card -> falls back to filename & '—' (never leaks file path into 依赖!)
        write(
            cards_dir / "T8e_少一格兜底.md",
            "# T8e 少了一列的旧卡长标题说明\n\n## 进度回写\n- 状态：✅已收口\n",
        )

        # Line numbers in 任务卡_README.md:
        # 1: # 索引
        # 2: (blank)
        # 3: ## 任务卡清单
        # 4: <!-- cards:start -->
        # 5: | 编号 | 任务名 | 状态 | 依赖 | 文件 |
        # 6: |---|---|---|---|---|
        # 7: T1a (5 cols - ok)
        # 8: T8c (6 cols - 多了 1 格)
        # 9: T8d (6 cols - 多了 1 格)
        # 10: T8e (4 cols - 少了 1 格)
        idx_txt = (
            "# 索引\n\n"
            "## 任务卡清单\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1a | 索引里的正常短名 | ✅已收口 | 无 | `任务卡/T1a_正常对照.md` |\n"
            "| T8c | 竖线在括号外 | ✅已收口（备注）|尾巴 | — | `任务卡/T8c_竖线裸奔.md` |\n"
            "| T8d | 前半名|后半名 | ✅已收口（T8d备注） | 错位依赖 | `任务卡/T8d_卡头兜底.md` |\n"
            "| T8e | 少列手写名 | ✅已收口（少列备注） | `任务卡/T8e_少一格兜底.md` |\n"
            "<!-- cards:end -->\n"
        )
        write(line / "文档" / "任务卡_README.md", idx_txt)

        res = run_sb(line)
        # Pitfall 2: MUST NOT refuse to write the whole table (rc == 0)
        check(res.returncode == 0, f"G2 must prompt and fall back without refusing to write table:\n{res.stdout}\n{res.stderr}")
        gen = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")

        check(
            "第 8 行" in res.stderr and "T8c" in res.stderr and "多了 1 格" in res.stderr
            and "第 9 行" in res.stderr and "T8d" in res.stderr and "多了 1 格" in res.stderr
            and "第 10 行" in res.stderr and "T8e" in res.stderr and "少了 1 格" in res.stderr,
            f"G2 must warn exact line numbers and extra/missing cell counts:\n{res.stderr}",
        )
        check("第 7 行" not in res.stderr, f"G2 must not warn on valid 5-col row T1a:\n{res.stderr}")

        for exp_row in (
            "| T1a | 索引里的正常短名 | ✅已收口 | 无 | `任务卡/T1a_正常对照.md` |",
            "| T8c | 竖线裸奔 | ✅已收口（备注） | — | `任务卡/T8c_竖线裸奔.md` |",
            "| T8d | 卡头标准任务名 | ✅已收口（T8d备注） | T1a | `任务卡/T8d_卡头兜底.md` |",
            "| T8e | 少一格兜底 | ✅已收口（少列备注） | — | `任务卡/T8e_少一格兜底.md` |",
        ):
            check(exp_row in gen, f"G2 expected fallback row missing:\n  expected: {exp_row}\n  got:\n{gen}")

        check("尾巴" not in gen and "竖线在括号外" not in gen and "少列手写名" not in gen, f"G2 leaked positional value from broken row:\n{gen}")


def test_051_unclaimed_rows_state_note_diff_and_docs_note() -> None:
    """0.5.1 unclaimed index row prompts (T11 placeholder & file-col typo), card-vs-index state note diff prompt (T12h), and CHANGELOG/upgrade note."""
    sync_script = ASSETS_DIR / "sync_board.py"
    upg_script = ASSETS_DIR / "upgrade.py"

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sync_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cards_dir = line / "文档" / "任务卡"
        cards_dir.mkdir(parents=True, exist_ok=True)

        # T1a: card has NO state parens, index HAS remark -> normal steady state, must NOT emit state-note diff prompt
        write(cards_dir / "T1a_盘点.md", "# T1a 盘点\n\n## 进度回写\n- 状态：✅已收口\n")
        # T12h: card state parens != index remark -> must prompt naming T12h, keep index remark, and pass --check
        write(cards_dir / "T12h_图集正式版.md", "# T12h 图集正式版\n\n## 进度回写\n- 状态：🔵待收口（独立复核 PASS）\n")
        # T66 & T77: index row T66 mistakenly points its file column to `任务卡/T77_孤儿卡.md`
        write(cards_dir / "T66_文件指错.md", "# T66 文件指错长标题\n\n## 进度回写\n- 状态：⬜可派\n")
        write(cards_dir / "T77_孤儿卡.md", "# T77 孤儿卡长标题\n\n## 进度回写\n- 状态：⬜可派\n")

        idx_txt = (
            "# 索引\n\n## 任务卡清单\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1a | 数据盘点 | ✅已收口（11-06 收口） | 无 | `任务卡/T1a_盘点.md` |\n"
            "| T11 | 二期扩展 | ⬜未建卡（等审阅反馈） | T10 | — |\n"
            "| T12h | 图集正式版 | 🔵待收口（复核 NEEDS_FIX，图 2-10；用户另行处理） | T12g | `任务卡/T12h_图集正式版.md` |\n"
            "| T66 | T66手写短名 | ⬜可派 | T1a | `任务卡/T77_孤儿卡.md` |\n"
            "<!-- cards:end -->\n"
        )
        write(line / "文档" / "任务卡_README.md", idx_txt)

        res = run_sb(line)
        check(res.returncode == 0, f"unclaimed/state-diff sync_board failed:\n{res.stderr}")
        gen = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")

        # Unclaimed rows (`T11` placeholder and `T66` pointing to `T77_孤儿卡.md`) prompted line by line
        check(
            "第 8 行" in res.stderr and "T11" in res.stderr and "无任何任务卡认领" in res.stderr
            and "第 10 行" in res.stderr and "T66" in res.stderr and "T77_孤儿卡.md" in res.stderr,
            f"unclaimed index rows must be prompted line by line:\n{res.stderr}",
        )
        # Card-vs-index state note diff: T12h prompted, T1a NOT prompted, index remark kept, and --check exits 0
        check(
            "T12h（T12h_图集正式版.md）" in res.stderr
            and "（独立复核 PASS）" in res.stderr
            and "（复核 NEEDS_FIX，图 2-10；用户另行处理）" in res.stderr
            and "T1a_盘点.md" not in res.stderr,
            f"state-note diff prompt mismatch:\n{res.stderr}",
        )
        check(
            "| T12h | 图集正式版 | 🔵待收口（复核 NEEDS_FIX，图 2-10；用户另行处理） | T12g | `任务卡/T12h_图集正式版.md` |" in gen,
            f"T12h row must preserve index remark:\n{gen}",
        )
        r_chk = run_sb(line, "--check")
        check(r_chk.returncode == 0, f"state-note diff prompt must not fail --check once synced:\n{r_chk.stdout}\n{r_chk.stderr}")

        # Migrate-card-heads note phrase in CHANGELOG.md and upgrade.py outputs
        req_phrase = "状态备注只存在索引表里，回写卡头不带它"
        changelog_txt = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
        check(req_phrase in changelog_txt, f"state-remark migration note missing in CHANGELOG.md")

        r_upg = subprocess.run(
            [sys.executable, "-B", str(upg_script), str(line), "--skill-dir", str(ASSETS_DIR), "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        r_mig = subprocess.run(
            [sys.executable, "-B", str(upg_script), str(line), "--migrate-card-heads", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(req_phrase in r_upg.stdout, f"state-remark migration note missing in upgrade.py output:\n{r_upg.stdout}")
        check(req_phrase in r_mig.stdout, f"state-remark migration note missing in upgrade.py --migrate-card-heads output:\n{r_mig.stdout}")


def main(argv: list[str] | None = None) -> int:
    global _DUMP_DIR
    parser = argparse.ArgumentParser(description="Run multi-agent-project skill self-tests")
    parser.add_argument("--dump-dir", help="Optional directory to dump every temp-project checker/archiver output")
    args = parser.parse_args(argv)
    _DUMP_COUNTERS.clear()
    _DUMP_DIR = Path(args.dump_dir).expanduser().resolve() if args.dump_dir else None

    test_asset_sizes()

    test_041_a1_board_template()
    test_041_a2_status_placeholder_scope()
    test_041_a3_h003_vs_handoff_date()
    test_041_a4_skip_closed_cards_and_reviews()
    test_041_a5_a002_display_constants()
    test_041_a6_a011_recent_five_handoffs()
    test_041_a7_a013_decision_chain()
    test_041_a8_a014_agents_placeholders()
    test_041_a9_a015_missing_or_empty_cards_dir()
    test_041_a10_summary_counts()
    test_041_b1_archive_preserves_eol()
    test_041_c1_agents_cross_family_review()
    test_041_c2_example_filled_agents()
    test_041_c3_readme_dedup_no_progress_log()
    test_041_c4_skill_description_and_size()
    test_041_c5_claude_import_and_copilot_cli()
    test_041_c6_status_template_and_compat()
    test_041_c7_staged_sample_handoff_rule()
    test_041_c8_english_files_cleanup()
    test_041_d1_github_actions_ci()
    test_041_d2_no_assets_pycache()
    test_041_d3_versions_and_changelog()
    test_041_r1_mixed_heading_levels_and_archive()
    test_041_r2_card_state_ignores_fenced_blocks()
    test_041_r3_non_hyphen_handoff_dates_and_clear_h005_h006()
    test_041_r4_sec3_placeholder_dates_ignored()
    test_041_s1_relaxed_state_line_and_unparsed_warning()
    test_041_s3_decision_id_normalization()
    test_041_s7_handoff_heading_words_and_docs()
    test_041_s8_subprocess_utf8_no_gbk_error()
    test_041_s10_index_template_a011_recent_five()
    test_041_r2_s1_sec3_heading_date_counted()
    test_041_r2_s2_inline_placeholder_span_stripping()
    test_041_r2_s3_top_level_card_state_and_html_comments()
    test_041_r2_adv1_archive_nonempty_line_conservation()
    test_041_r2_adv2_7_h4_excluded_in_docs_and_a011()
    test_041_r2_adv3_changelog_notes_bare_jiaohui()

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        line = build(root)

        rc, out = run(root, "--scope", "index")
        check(rc == 0, "root index should pass:\n" + out)
        rc, out = run(line)
        check(rc == 0, "filled line should pass:\n" + out)

        write(line / "STATUS.md", "# STATUS\n\n## Handoff（2026-09-14）\n- 旧交接。\n\n## 2026-09-15 主控：补一段\n- 本次做了什么：改了看板。\n")
        rc, out = run(line)
        check(rc == 0, "newer non-Handoff heading must count for H006:\n" + out)
        write(line / "STATUS.md", "# STATUS\n\n## Handoff（2026-09-14）\n- 只有旧交接，内容写满五十个字以上，免得被当成模板。本次做了什么：写完初稿。\n")
        rc, out = run(line)
        check(rc == 1 and "[H006] ❌" in out, "STATUS older than §3 must fail:\n" + out)
        write(line / "STATUS.md", "# STATUS\n\n## 归档说明（旧段已移至 2026-09-15 归档文件）\n- 见归档。\n\n## Handoff（2026-09-14）\n- 只有旧交接，内容写满五十个字以上，免得被当成模板。本次做了什么：写完初稿。\n")
        rc, out = run(line)
        check(rc == 1 and "[H006] ❌" in out, "archive-note heading must not count as a handoff date:\n" + out)
        write(line / "STATUS.md", "# STATUS\n\n## Handoff（2026-09-15）\n- 本次做了什么：写完初稿，动了草稿文件，没有阻塞。\n")

        rc, out = run(line, "--scope", "index")
        check(rc == 1 and "[I002] ❌" in out, "line misused as index must fail:\n" + out)
        rc, out = run(root)
        check(rc == 1 and "[H002] ❌" in out, "root misused as line must fail:\n" + out)

        # 0.4.1 A3: paused project passes on later calendar date; §3 lagging behind newer STATUS handoff fails
        res_paused = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--today", "2026-10-20"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_paused.returncode == 0, "paused project must pass H003 under 0.4.1:\n" + res_paused.stdout)

        card = line / "文档" / "任务卡" / "T2_方法.md"
        write(card, "# T2 方法\n\n## 📋 执行方派发提示词\n```text\n做\n```\n")
        rc, out = run(line)
        check(rc == 0 and "[A005] ⚠️" in out and "T2_方法.md" in out, "card without reviewer prompt must warn A005:\n" + out)
        write(card, "# T2 方法\n\n## 📋 执行方派发提示词\n```text\n做\n```\n\n## 📋 独立复核方派发提示词\n```text\n核\n```\n")
        rc, out = run(line)
        check(rc == 0 and "[A005] ✅" in out, "card with both prompts must pass A005:\n" + out)
        check("[A006] ✅" in out, "small card with two prompts must pass A006:\n" + out)
        extra = "".join(f"\n## 📋 返修提示词 {i}\n```text\n改\n```\n" for i in range(2))
        write(card, card.read_text(encoding="utf-8") + extra)
        rc, out = run(line)
        check(rc == 0 and "[A006] ⚠️" in out and "4 段提示词" in out, "card with 4 prompts must warn A006:\n" + out)
        write(card, "# T2 方法\n\n## 📋 执行方提示词（整段复制）\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n"
              "\n## 📋 续跑执行方提示词\n```text\n续\n```\n\n## 📋 签核指令（整段复制）\n```text\n签\n```\n")
        rc, out = run(line)
        check("[A005] ✅" in out, "prompt headings without 派发 must still count for A005:\n" + out)
        check("[A006] ⚠️" in out and "4 段提示词" in out, "📋 heading without 提示词 must count for A006:\n" + out)

        agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        write(card, "# T2 方法\n\n## 进度回写（执行方、复核方只改这一节）\n\n- 状态：✅已收口（D-02）\n- 执行方：略\n\n"
              "## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n")
        write(line / "文档" / "任务卡_README.md", "| 卡 | 做什么 | 状态 | 文件 |\n|---|---|---|---|\n"
              "| T2 | 方法 | ✅已收口（D-02） | `任务卡/T2_方法.md` |\n")
        write(line / "AGENTS.md", agents.replace("- [ ] T2 方法", "- [x] **T2 方法** —— 已收口（D-02）"))
        rc, out = run(line)
        check(rc == 0 and "[A007] ✅" in out and "[A008] ✅" in out, "closed card synced everywhere must pass A007/A008:\n" + out)
        check("[A009] ✅" in out and "[A010] ✅" in out, "short 进度回写 rows and short §3 must pass A009/A010:\n" + out)
        write(line / "AGENTS.md", agents.replace("- [ ] T2 方法", "- [ ] 🟡 **T2 方法** —— 已交回").replace(
            "- 2026-09-15：初稿完成\n", "- 2026-09-15：初稿完成\n- 🟡 **T2 已交回待审查**（2026-09-14）\n"
            + "".join(f"- 2026-09-1{i}：第 {i} 条\n" for i in range(5))))
        rc, out = run(line)
        check(rc == 0 and "[A007] ⚠️" in out and "T2 卡面 ✅／§4 未勾" in out, "closed card unticked on §4 must warn A007:\n" + out)
        check("[A008] ⚠️" in out and "§3 7 条" in out and "待审查：T2" in out, "long §3 with stale 待审查 must warn A008:\n" + out)
        synced = agents.replace("- [ ] T2 方法", "- [x] **T2 方法** —— 已收口（D-02）")
        write(line / "AGENTS.md", synced)
        write(line / "文档" / "任务卡_README.md", "| 卡 | 做什么 | 状态 | 文件 |\n|---|---|---|---|\n"
              "| T2 | 方法 | ⬜可派（D-02） | `任务卡/T2_方法.md` |\n")
        rc, out = run(line)
        check(rc == 0 and "[A007] ⚠️" in out and "索引" in out and "[A008] ✅" in out, "index-only drift must warn A007 only:\n" + out)
        write(line / "文档" / "任务卡_README.md", "| 卡 | 做什么 | 状态 | 文件 |\n|---|---|---|---|\n"
              "| T2 | 方法 | ✅已收口（D-02） | `任务卡/T2_方法.md` |\n")
        write(line / "AGENTS.md", synced.replace("- 2026-09-15：初稿完成\n", "- 2026-09-15：初稿完成\n"
              + "".join(f"- 2026-09-1{i}：第 {i} 条\n" for i in range(5))))
        rc, out = run(line)
        check(rc == 0 and "[A008] ⚠️" in out and "§3 6 条" in out and "待审查：" not in out and "[A007] ✅" in out,
              "long §3 alone must warn A008 only:\n" + out)
        for stale_line in ("- 🟡 **T2 已交回待审查**（2026-09-14）\n", "- 2026-10-24：T2 已交回待审查\n"):
            write(line / "AGENTS.md", synced.replace("- 2026-09-15：初稿完成\n", "- 2026-09-15：初稿完成\n" + stale_line))
            rc, out = run(line)
            check(rc == 0 and "[A008] ⚠️" in out and "§3 2 条" in out and "待审查：T2" in out and "[A007] ✅" in out,
                  "stale 待审查 alone must warn A008 only:\n" + out)
        card_base = card.read_text(encoding="utf-8")
        active_card_base = card_base.replace("✅已收口", "⏳执行中")
        row = "- 执行方："
        for size, expect in ((400, "✅"), (401, "⚠️")):
            write(card, active_card_base.replace("- 执行方：略", row + "字" * (size - len(row))))
            rc, out = run(line)
            check(rc == 0 and f"[A009] {expect}" in out and ("T2_方法.md「执行方」行 401 字" in out) == (size == 401),
                  f"进度回写 row of {size} chars on active card must give A009 {expect} only above 400:\n" + out)
        write(card, card_base)

        base = "- 2026-09-15：初稿完成"
        for size, expect in ((600, "✅"), (601, "⚠️")):
            write(line / "AGENTS.md", agents.replace(base, base + "字" * (size - len(base))))
            rc, out = run(line)
            check(rc == 0 and f"[A010] {expect}" in out and ("第 1 条" in out) == (size == 601),
                  f"§3 item of {size} chars must give A010 {expect} only above 600:\n" + out)
        write(line / "AGENTS.md", agents.replace(base, base + "\n  - 缩进续行" + "字" * 590))
        rc, out = run(line)
        check(rc == 0 and "[A010] ⚠️" in out, "indented continuation lines must count toward the §3 item:\n" + out)

        write(line / "AGENTS.md", agents)
        write(line / "文档" / "任务卡_README.md", "# 索引\n" + "| T | 很长的说明 |\n" * 1200)
        rc, out = run(line)
        check(rc == 0 and "[A003] ⚠️" in out and "任务卡_README.md" in out, "oversized card index must warn A003:\n" + out)

        write(line / "STATUS.md", "# STATUS\n\n## Handoff（YYYY-MM-DD）\n- 【待填】\n")
        rc, out = run(line)
        check(rc == 1 and "[H005] ❌" in out, "template STATUS must fail:\n" + out)

        (line / "CLAUDE.md").write_text("以 README.md 为准，AGENTS.md 已废弃。\n", encoding="utf-8")
        rc, out = run(line)
        check("[H007] ❌" in out, "retired pointer must fail:\n" + out)

    test_040_features()
    test_r1_a007_merged_inline_states()
    test_r1_index_template_no_collision()
    test_r1_a005_skips_closed_and_deprecated()
    test_r1_h004_prose_vs_template_placeholders()
    test_r1_asset_keywords_and_restored_refs()
    test_r1_a003_distinguishes_status_vs_agents()

    test_042_conv3_role()
    test_042_conv4_config()
    test_042_conv5_archive_keep_active_cards()
    test_042_v1_comment_boundaries()
    test_042_v2_bare_placeholder_dates()
    test_042_v3_commented_handoff_headings()
    test_042_v4_h006_fallback_body_only()
    test_042_v5_h3_progress_section()
    test_042_v6_card_id_case_and_collision()
    test_042_v7_misplaced_review_in_cards_dir()
    test_042_v8_multiple_decision_tables()
    test_042_v9_a002_numeric_and_tuples()
    test_042_conv1_three_files_and_missing_lib()
    test_042_gate3_syntax_variants()
    test_042_gate4_fuzz_mutations()

    test_050_conv1_collab_rules()
    test_050_conv2_card_template_and_a017()
    test_050_conv3_sync_board()
    test_050_conv4_agents_template()
    test_050_conv5_upgrade()
    test_050_conv6_extras_and_parsing_edge_cases()
    test_050_r1_f1_cards_table_header_validation()
    test_050_r1_f2_missing_rules_warning_and_checker()
    test_050_template_prompts_and_rules_wording()

    test_051_conv1_legacy_cards()
    test_051_conv2_migrate_card_heads()
    test_051_conv3_backup_agents_md()
    test_051_conv4_sec35_migration_hint()
    test_051_conv5_marker_and_rules_detection()
    test_051_r1_g1_card_id_and_mismatch()
    test_051_r1_g2_column_mismatch_fallback()
    test_051_unclaimed_rows_state_note_diff_and_docs_note()

    test_052_paused_and_single_prompt_tier()
    test_052_archive_decisions_and_rules_alignment()

    test_053_multifamily_parsing_and_a017_precision()
    test_053_member_snapshot_superset_and_upgrade_isolation()
    test_053_r2_a017_hard_block_and_negation_matrix()
    test_053_r3_a017_clause_polarity_adversarial()

    test_054_upgrade_pointer_fix_all_lines_and_handoff_draft()
    test_054_structured_review_req_a017_and_double_neg()
    test_054_handoff_max_chars_and_rules_dedup_changelog()
    test_054_r2_adversarial_fixes()
    test_054_r3_adversarial_fixes()
    test_054_r4_practical_and_commonmark_guards()
    test_054_grill_interview_compat_and_legacy_054_upgrade()

    test_060_builtin_and_custom_families()
    test_060_multiline_reviewer_records()
    test_060_cold_hot_tiering_and_a002_globs()
    test_060_template_rules_docs_and_hygiene()
    test_060_r2_adversarial_fixes()
    test_061_fence_prefix_reviewer_and_h002_guards()
    test_061_anti_bloat_and_graded_a003()
    test_061_archive_fault_injection_and_edge_fixes()
    test_061_archive_interrupt_and_crash_recovery()

    check(not (ASSETS_DIR / "__pycache__").exists(), "assets/__pycache__ must not exist at end of test suite")
    print("All skill self-tests passed.")
    return 0


def test_052_paused_and_single_prompt_tier() -> None:
    """0.5.2: ⏸️暂缓 cards skipped in A005/A006/A009 & archive pinning while staying unchecked in A007; 格式整理/数据与出图 allow single executor prompt."""
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        ag_txt = (line / "AGENTS.md").read_text(encoding="utf-8")
        ag_txt = ag_txt.replace("## 4. 任务看板\n- [x] T1 初稿\n- [ ] T2 方法", "## 4. 任务看板\n<!-- board:start -->\n- [x] T1 初稿\n<!-- board:end -->")
        write(line / "AGENTS.md", ag_txt)
        write(line / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        cards_dir = line / "文档" / "任务卡"
        for old_fp in cards_dir.glob("*.md"):
            old_fp.unlink()

        # 1. Paused bloated card without prompts -> skipped by A005/A006/A009, unchecked in sync_board/A007
        write(
            cards_dir / "T1_旧挂起卡.md",
            "# T1 旧挂起卡\n> 依赖：无\n> 产物类型：分析建模　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：⏸️暂缓\n- 执行方：" + ("长" * 500) + "\n\n## 背景\n" + ("字" * 10000) + "\n",
        )
        # 2. 格式整理 card with ONLY executor prompt -> passes A005
        write(
            cards_dir / "T2_格式重排.md",
            "# T2 格式重排\n> 依赖：无\n> 产物类型：格式整理　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方派发提示词\n````text\n请执行 T2。\n````\n",
        )
        # 3. 数据与出图 card with ONLY executor prompt -> passes A005
        write(
            cards_dir / "T3_图表导出.md",
            "# T3 图表导出\n> 依赖：无\n> 产物类型：数据与出图　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：⏳执行中\n\n## 📋 执行方派发提示词\n````text\n请执行 T3。\n````\n",
        )
        res_sb = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(line)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_sb.returncode == 0, f"sync_board failed on 0.5.2 cards:\n{res_sb.stdout}\n{res_sb.stderr}")
        agents_synced = (line / "AGENTS.md").read_text(encoding="utf-8")
        check("- [ ] **T1 旧挂起卡** —— ⏸️暂缓" in agents_synced, f"T1 paused must be unchecked ⏸️暂缓:\n{agents_synced}")

        rc, out = run(line)
        check(
            rc == 0 and "[A005] ✅" in out and "[A006] ✅" in out and "[A007] ✅" in out and "[A009] ✅" in out and "1 张暂缓" in out,
            f"0.5.2 paused + 格式整理/数据与出图 single-prompt cards must pass A005/A006/A007/A009:\n{out}",
        )

        # 4. 分析建模 card with ONLY executor prompt -> still warns A005!
        write(
            cards_dir / "T4_参数率定.md",
            "# T4 参数率定\n> 依赖：无\n> 产物类型：分析建模　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方派发提示词\n````text\n请执行 T4。\n````\n",
        )
        rc2, out2 = run(line)
        check(
            rc2 == 0 and "[A005] ⚠️" in out2 and "T4_参数率定.md" in out2 and "T2_格式重排.md" not in out2,
            f"分析建模 card missing reviewer prompt must still warn A005:\n{out2}",
        )

        # 5. collect_active_card_ids skips ⏸️暂缓 so old handoff blocks mentioning T1 are not pinned forever
        active_ids = hl_mod.collect_active_card_ids(line, hl_mod.load_handoff_config(line))
        check("T1" not in active_ids and "T2" in active_ids, f"collect_active_card_ids must exclude T1 (⏸️): {active_ids}")


def test_052_archive_decisions_and_rules_alignment() -> None:
    """0.5.2: archive_status.py --archive-decisions moves SUPERSEDED rows verbatim, keeps ACTIVE rows, and preserves A013; rules cover 受众/方向/不新开D-xx."""
    rules_txt = (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8")
    for kw in ("受众叙事区分", "已登记否决的事项", "不新开决策号", "主控小改与直办", "⏸️暂缓"):
        check(kw in rules_txt, f"0.5.2 协作规矩.md missing keyword {kw!r}")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        agents_p = line / "AGENTS.md"
        orig = agents_p.read_text(encoding="utf-8")
        table_with_sup = (
            "| ID | 日期 | 状态 | 决策摘要 | 依据 | 取代了谁 | 被谁取代 |\n"
            "|---|---|---|---|---|---|---|\n"
            "| D-01 | 2026-09-01 | SUPERSEDED | 初版参数 | 试算 | — | D-02 |\n"
            "| D-02 | 2026-09-10 | ACTIVE | 修正参数 | 实测验证 | D-01 | — |\n"
        )
        patched = orig.replace("| ID | 决策 |\n|---|---|", table_with_sup.rstrip("\n"))
        write(agents_p, patched)

        # --dry-run does not modify AGENTS.md or create archive
        res_dry = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "archive_status.py"), str(line), "--archive-decisions", "--dry-run", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_dry.returncode == 0 and "[DRY-RUN] AGENTS.md §3.5" in res_dry.stdout, f"dry-run failed:\n{res_dry.stdout}")
        check("D-01" in agents_p.read_text(encoding="utf-8"), "dry-run must not modify AGENTS.md")

        # Live --archive-decisions moves D-01 to 文档/决策记录/决策登记表_已取代归档_至2026-09-01.md and keeps D-02
        res_live = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "archive_status.py"), str(line), "--archive-decisions", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_live.returncode == 0 and "已归档 1 条 SUPERSEDED" in res_live.stdout, f"live archive-decisions failed:\n{res_live.stdout}")
        after_ag = agents_p.read_text(encoding="utf-8")
        arch_fp = line / "文档" / "决策记录" / "决策登记表_已取代归档_至2026-09-01.md"
        check(arch_fp.is_file(), "archived superseded decisions file must exist")
        arch_txt = arch_fp.read_text(encoding="utf-8")
        check(not re.search(r"(?m)^\|\s*D-01\s*\|", after_ag) and "| D-02 |" in after_ag and "决策登记表_已取代归档_至2026-09-01.md" in after_ag, f"AGENTS §3.5 mismatch:\n{after_ag}")
        check("| D-01 | 2026-09-01 | SUPERSEDED |" in arch_txt, f"archived table missing D-01 verbatim row:\n{arch_txt}")

        rc_chk, out_chk = run(line)
        check(rc_chk == 0 and "[A013] ✅" in out_chk, f"A013 must pass after archiving SUPERSEDED row:\n{out_chk}")


def test_053_multifamily_parsing_and_a017_precision() -> None:
    """0.5.3: Multi-family set parsing, tiered dual-trigger A017, UNKNOWN default block, and zero false positives on legacy dual-prompt cards."""
    # 1. Unit tests for extract_card_role_families & backward-compatible extract_card_role_family
    c_multi = (
        "# T1 多家族测试\n\n## 进度回写\n- 状态：✅已收口\n"
        "- 执行方：已完成（工具：CLI｜模型：Gemini + Claude｜家族：【Google+Anthropic、智谱/阿里千问】｜日期：2026-12-04）\n"
        "- 复核方：工具【Devin】/ 模型【SWE-2.1】/ 家族【Cognition；kimi|grok】\n"
    )
    ef = hl_mod.extract_card_role_families(c_multi, "executor")
    rf = hl_mod.extract_card_role_families(c_multi, "reviewer")
    check(ef == {"Google", "Anthropic", "GLM", "Alibaba"}, f"multi-family executor parse mismatch: {ef}")
    check(rf == {"Cognition", "Moonshot", "xAI"}, f"multi-family reviewer parse mismatch: {rf}")
    check(bool(hl_mod.extract_card_role_family(c_multi, "executor")), "legacy extract_card_role_family must still work")

    c_unk = "# T2\n## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google+MysteryLLM】\n"
    check(hl_mod.extract_card_role_families(c_unk, "executor") == {"Google", "UNKNOWN"}, "unrecognized family must map to UNKNOWN")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # 2. Legacy ordinary card (no artifact_type, no snapshot, WITH both executor & reviewer prompts including 建议【不同家族的模型】) -> ZERO false positive!
        write(
            c1,
            "# T1 整理旧资料\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Cursor】/ 模型【Claude Sonnet】/ 家族【Anthropic】\n"
            "- 复核方：未开始\n\n"
            "## 📋 执行方派发提示词\n````text\n请整理旧资料。\n````\n\n"
            "## 📋 独立复核方派发提示词（建议【不同家族的模型】）\n````text\n请独立复核。\n````\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"legacy ordinary dual-prompt card without snapshot must NOT false-positive A017:\n{out}")

        # 3. Negated declaration ('无需独立复核 / 非头条数字') -> ZERO false positive!
        write(
            c1,
            "# T1 常规排版\n> 依赖：无\n> 产物类型：格式整理（非头条数字，无需独立复核）\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族【OpenAI】\n- 复核方：\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"negated declaration must not trigger A017:\n{out}")

        # 4. Multi-family overlap on 论文结论: Google+Anthropic vs Anthropic -> HARD BLOCK (rc==1, ❌ FAIL)
        write(
            c1,
            "# T1 核心结论\n> 依赖：无\n> 产物类型：论文结论　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Multi】/ 模型【Gemini + Claude】/ 家族：【Google+Anthropic】\n"
            "- 复核方：工具【CLI】/ 模型【Claude Opus】/ 家族：【Anthropic】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "同家族" in out and "Anthropic" in out, f"Google+Anthropic vs Anthropic must hard-block A017 (rc==1):\n{out}")

        # 5. Multi-family disjoint on 论文结论: Google+Anthropic vs Cognition -> PASS
        write(
            c1,
            "# T1 核心结论\n> 依赖：无\n> 产物类型：论文结论　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Multi】/ 模型【Gemini + Claude】/ 家族：【Google+Anthropic】\n"
            "- 复核方：工具【CLI】/ 模型【SWE-2】/ 家族：【Cognition】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"disjoint multi-family vs Cognition must pass A017:\n{out}")

        # 6. Custom long artifact_type with natural-language cross-family declaration (no structured 复核要求) -> 0.5.4 advisory WARN (rc==0)
        write(
            c1,
            "# T1 评估报告\n> 依赖：无\n> 产物类型：全工作区只读盘点与评估报告（须跨模型家族独立复核）\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini + Claude】/ 家族：【Google+Anthropic】\n"
            "- 复核方：工具【CLI】/ 模型【Gemini】/ 家族：【Google】\n",
        )
        rc, out = run(line)
        check(
            rc == 0 and "[A017] ⚠️" in out and "同家族" in out and "Google" in out and "自然语言探测仅提示" in out,
            f"natural-language-only cross-family declaration must warn A017 (rc==0) in 0.5.4:\n{out}",
        )

        # 7. Explicit '须独立复核' (non-cross-family) & '参数选定': empty reviewer warns (rc==0), same family allowed
        write(
            c1,
            "# T1 参数率定\n> 依赖：无\n> 产物类型：参数选定　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【Google】\n- 复核方：家族：【】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ⚠️" in out and "复核方家族为空" in out, f"参数选定 missing reviewer must warn A017 (rc==0):\n{out}")

        write(
            c1,
            "# T1 参数率定\n> 依赖：无\n> 产物类型：参数选定　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"参数选定 with same non-empty family must pass A017:\n{out}")

        # 8. UNKNOWN default hard-block (rc==1, ❌ FAIL) on both executor and reviewer
        write(
            c1,
            "# T1 评估\n> 依赖：无\n> 产物类型：头条数字\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【Google+UnknownVendor】\n- 复核方：家族：【DeepSeek】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "UNKNOWN" in out, f"UNKNOWN in executor family must hard-block A017 (rc==1):\n{out}")


def test_053_member_snapshot_superset_and_upgrade_isolation() -> None:
    """0.5.3: Optional 成员快照 superset check, alias compatibility, host-agnostic rules, SKILL.md conditional route, and upgrade.py isolation."""
    import json as _json

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"
        snap_dir = line / "runs" / "T1"
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_fp = snap_dir / "members.json"

        # 1. Missing snapshot file when explicitly declared -> hard-blocked by A017 (rc==1)
        write(
            c1,
            "# T1 多代理计算\n> 依赖：无\n> 产物类型：头条数字\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Multi】｜模型【Gemini + Claude】｜家族：【Google+Anthropic】｜成员快照：runs/T1/missing.json\n"
            "- 复核方：家族：【Cognition】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "成员快照文件不存在" in out, f"missing snapshot file must hard-block (rc==1):\n{out}")

        # 2. Under-reported family (snapshot has Anthropic worker, executor only declared Google) -> hard-blocked with member & model named
        snap_fp.write_text(
            _json.dumps(
                {
                    "coordinator_model": "gemini-4-neon-high",
                    "members": [
                        {"name": "worker-code", "model": "claude-opus-5-5-high", "family": "Anthropic"},
                        {"name": "worker-scan", "model": "gemini-4-hydrogen-low", "family": "Google"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        write(
            c1,
            "# T1 多代理计算\n> 依赖：无\n> 产物类型：头条数字\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Multi】｜模型【Gemini】｜家族：【Google】｜成员快照：runs/T1/members.json\n"
            "- 复核方：家族：【Cognition】\n",
        )
        rc, out = run(line)
        check(
            rc == 1 and "[A017] ❌" in out and "漏报" in out and "Anthropic" in out and "worker-code" in out and "claude-opus-5-5-high" in out,
            f"under-reported snapshot family must hard-block and name member & model (rc==1):\n{out}",
        )

        # 3. Valid superset (declared Google+Anthropic+OpenAI >= evidence Google+Anthropic) & alias 'Swarm快照' -> PASS
        write(
            c1,
            "# T1 多代理计算\n> 依赖：无\n> 产物类型：头条数字\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【Multi】｜模型【Gemini + Claude】｜家族：【Google+Anthropic+OpenAI】｜Swarm快照：runs/T1/members.json\n"
            "- 复核方：家族：【Cognition】\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"valid superset snapshot with alias must pass A017:\n{out}")

        # 4. Snapshot with unrecognized model (UNKNOWN) -> hard-blocked by default (rc==1)
        snap_fp.write_text(
            _json.dumps(
                {"members": [{"name": "worker-x", "model": "mystery-llm-99", "family": ""}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "UNKNOWN" in out and "worker-x" in out, f"UNKNOWN model in snapshot must hard-block (rc==1):\n{out}")

        # 5. Host-agnostic rules & SKILL.md conditional route check
        rules_txt = (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8")
        for kw in ("受控开窗派发", "成员快照", "绝不替代外部冷读独立复核"):
            check(kw in rules_txt, f"0.5.3 协作规矩.md missing keyword {kw!r}")
        forbidden_re = re.compile(r"mirasim|ui-cli|4970|trigger_review|dispatch_executor|/swarm|antigravity", re.I)
        for p in sorted(ASSETS_DIR.rglob("*")):
            if p.is_file() and "mirasim" not in p.relative_to(ASSETS_DIR).parts:
                check(not forbidden_re.search(p.read_text(encoding="utf-8")), f"host-specific token leaked into {p.name}")

        skill_txt = (REPO / "SKILL.md").read_text(encoding="utf-8")
        check("references/mirasim.md" in skill_txt and "其他工具跳过" in skill_txt, "SKILL.md must have conditional route pointer with skip clause")
        check(len((REPO / "SKILL.md").read_bytes()) <= 15_000, "SKILL.md must remain <= 15 KB")

        # 6. upgrade.py must NEVER copy assets/mirasim/ even if present in a skill assets dir, and remains idempotent
        fake_assets = Path(temp) / "fake_skill_assets"
        fake_assets.mkdir()
        for src in ASSETS_DIR.iterdir():
            if src.is_file():
                (fake_assets / src.name).write_bytes(src.read_bytes())
        (fake_assets / "mirasim").mkdir()
        (fake_assets / "mirasim" / "host_only.py").write_text("# host only\n", encoding="utf-8")

        target_proj = build(Path(temp) / "proj_upg")
        res_u1 = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "upgrade.py"), str(target_proj), "--skill-dir", str(fake_assets), "--today", TODAY, "--apply"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_u1.returncode == 0, f"upgrade.py --apply failed:\n{res_u1.stdout}\n{res_u1.stderr}")
        check(not (target_proj / "scripts" / "mirasim").exists(), "upgrade.py must NEVER copy assets/mirasim/ into scripts/")
        check(not (target_proj / "scripts" / "host_only.py").exists(), "upgrade.py must NEVER copy files inside assets/mirasim/")
        res_u2 = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "upgrade.py"), str(target_proj), "--skill-dir", str(fake_assets), "--today", TODAY, "--apply"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_u2.returncode == 0 and "文件变更：0 项" in res_u2.stdout, f"second upgrade.py --apply must be idempotent:\n{res_u2.stdout}")


def test_053_r2_a017_hard_block_and_negation_matrix() -> None:
    """0.5.3 r2: A017 hard-block exit code (rc==1) on redlines, full Chinese negation/advisory stripping matrix, and end-to-end same-family negated cards."""
    # 1. Full Cartesian negation & advisory matrix (zero false positives)
    neg_prefixes = (
        "无需", "无须", "不需", "不需要", "不必", "不用", "不要求",
        "免于", "免", "非", "建议", "可选", "推荐",
    )
    modals = ("", "须", "需", "要", "必须")
    targets = ("跨家族", "跨模型家族", "异家族", "不同模型家族", "跨模型家族独立复核", "独立复核")
    for pref in neg_prefixes:
        for mod in modals:
            for tgt in targets:
                phrase = f"格式整理（{pref}{mod}{tgt}）"
                card_txt = f"# T1 矩阵用例\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
                hdr = hl_mod.parse_card_header(card_txt, "T1_矩阵用例")
                in_scope, need_cross, _ = checker_mod.classify_card_a017(card_txt, hdr)
                check(
                    not in_scope and not need_cross,
                    f"negated/advisory phrase must NOT trigger A017: {phrase!r} -> ({in_scope}, {need_cross})",
                )

    # 2. Specific regression cases X01-X04 & coordinated / colon variants
    extra_neg_cases = (
        "格式整理（无需跨家族）",
        "格式整理（无须跨模型家族独立复核）",
        "格式整理（不要求跨家族）",
        "格式整理（建议必须独立复核）",
        "格式整理（无需独立复核或跨家族复核）",
        "格式整理（不要求跨家族与独立复核）",
        "格式整理（建议：必须跨模型家族独立复核）",
        "格式整理（可选（非强制）跨家族复核）",
    )
    for phrase in extra_neg_cases:
        card_txt = f"# T1 回归用例\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
        hdr = hl_mod.parse_card_header(card_txt, "T1_回归用例")
        in_scope, need_cross, _ = checker_mod.classify_card_a017(card_txt, hdr)
        check(not in_scope and not need_cross, f"extra negated/advisory case falsely triggered A017: {phrase!r}")

    # 3. Mixed clauses & multi-line boundary: negative clause must NOT erase sibling positive clause
    mixed_cases = (
        ("格式整理（无需跨家族，但须独立复核）", True, False),
        ("自定义报告（必须独立复核，建议跨家族）", True, False),
        ("自定义报告（非头条数字，须跨模型家族独立复核）", True, True),
        ("自定义报告（本卡免去格式重排，必须独立复核）", True, False),
    )
    for phrase, exp_scope, exp_cross in mixed_cases:
        card_txt = f"# T1 混合用例\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
        hdr = hl_mod.parse_card_header(card_txt, "T1_混合用例")
        in_scope, need_cross, _ = checker_mod.classify_card_a017(card_txt, hdr)
        check(
            (in_scope, need_cross) == (exp_scope, exp_cross),
            f"mixed clause mismatch for {phrase!r}: got ({in_scope}, {need_cross}), expected ({exp_scope}, {exp_cross})",
        )

    multiline_card = (
        "# T1 跨行边界\n> 依赖：无\n> 产物类型：自定义报告\n\n"
        "## 进度回写\n- 状态：✅已收口\n\n"
        "## 3. 🔒 硬约束\n变更前请先参考导师建议\n必须独立复核\n"
    )
    hdr_ml = hl_mod.parse_card_header(multiline_card, "T1_跨行边界")
    check(
        checker_mod.classify_card_a017(multiline_card, hdr_ml)[:2] == (True, False),
        "negation/advisory stripper must never cross line breaks into next-line positive requirement",
    )

    # 4. Positive explicit declaration matrix (zero false negatives)
    pos_cases = (
        ("自定义报告（须跨家族）", True, True),
        ("自定义报告（必须跨模型家族独立复核）", True, True),
        ("自定义报告（异家族复核）", True, True),
        ("自定义报告（不同模型家族独立复核）", True, True),
        ("自定义报告（跨家族）", True, True),
        ("自定义报告（须独立复核）", True, False),
        ("自定义报告（必须独立复核）", True, False),
    )
    for phrase, exp_scope, exp_cross in pos_cases:
        card_txt = f"# T1 正向用例\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
        hdr = hl_mod.parse_card_header(card_txt, "T1_正向用例")
        in_scope, need_cross, _ = checker_mod.classify_card_a017(card_txt, hdr)
        check(
            (in_scope, need_cross) == (exp_scope, exp_cross),
            f"positive declaration missed for {phrase!r}: got ({in_scope}, {need_cross}), expected ({exp_scope}, {exp_cross})",
        )

    # 5. End-to-end subprocess tests: negated same-family passes rc==0; redlines fail rc==1; malformed snapshot fails rc==1
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # 5a. Same-family executor & reviewer + explicit '无需跨家族' / '无须跨模型家族独立复核' / '不要求跨家族' / '建议必须独立复核' -> rc==0, A017 PASS
        for phrase in (
            "格式整理（无需跨家族）",
            "格式整理（无须跨模型家族独立复核）",
            "格式整理（不要求跨家族）",
            "格式整理（建议必须独立复核）",
            "格式整理（无需跨家族，但须独立复核）",
        ):
            write(
                c1,
                f"# T1 同家族否定测试\n> 依赖：无\n> 产物类型：{phrase}\n\n"
                "## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族：【Google】\n"
                "- 复核方：工具【CLI】/ 模型【Gemini】/ 家族：【Google】\n",
            )
            rc, out = run(line)
            check(
                rc == 0 and "[A017] ✅" in out,
                f"same-family card with {phrase!r} must pass A017 with rc==0:\n{out}",
            )

        # 5b. Empty reviewer on negated card ('格式整理（无需跨家族）') -> rc==0, A017 PASS
        write(
            c1,
            "# T1 无需复核\n> 依赖：无\n> 产物类型：格式整理（无需跨家族）\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【Google】\n- 复核方：\n",
        )
        rc, out = run(line)
        check(rc == 0 and "[A017] ✅" in out, f"empty reviewer on '格式整理（无需跨家族）' must pass with rc==0:\n{out}")

        # 5c. Malformed snapshot JSON -> hard-block rc==1, [A017] ❌ FAIL
        bad_snap = line / "runs" / "bad.json"
        bad_snap.parent.mkdir(parents=True, exist_ok=True)
        bad_snap.write_text("{not valid json", encoding="utf-8")
        write(
            c1,
            "# T1 坏快照\n> 依赖：无\n> 产物类型：头条数字\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【Google】｜成员快照：runs/bad.json\n"
            "- 复核方：家族：【Cognition】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "JSON 读取失败" in out, f"malformed snapshot JSON must hard-block (rc==1):\n{out}")

        # 5d. Historical empty family (WARN) + hard UNKNOWN on another card -> hard-block dominates (rc==1, ❌ FAIL)
        ag_two = (line / "AGENTS.md").read_text(encoding="utf-8").replace("- [ ] T2 方法", "- [x] T2 方法")
        write(line / "AGENTS.md", ag_two)
        write(
            c1,
            "# T1 历史空家族\n> 依赖：无\n> 产物类型：分析建模\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【】\n",
        )
        write(
            line / "文档" / "任务卡" / "T2_方法.md",
            "# T2 未知家族\n> 依赖：无\n> 产物类型：头条数字\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【UNKNOWN】\n",
        )
        rc, out = run(line)
        check(rc == 1 and "[A017] ❌" in out and "UNKNOWN" in out, f"hard UNKNOWN alongside historical empty family must fail rc==1:\n{out}")


def test_053_r3_a017_clause_polarity_adversarial() -> None:
    """0.5.3 r3: Clause-level polarity for A017 closing inserted-adverb negations, prohibition operators, positive predicates, and slash/mixed clauses."""
    # 1. Extended Cartesian matrix with prohibition operators + arbitrary inserted adverbs -> 0 false positives
    neg_ops = (
        "无需", "无须", "无需要", "不需", "不需要", "不须", "不必", "不用", "不要求", "不强制",
        "免于", "免除", "免去", "免", "非", "非强制", "非必须",
        "严禁", "禁止", "不得", "不要", "切勿", "请勿", "勿", "别",
        "建议", "可选", "推荐",
    )
    adverbs = ("", "另行", "再次", "再", "也", "亦", "额外", "先", "必须", "须", "须进行", "开展")
    targets = ("跨家族", "跨模型家族", "异家族", "不同模型家族", "跨家族复核", "跨模型家族独立复核", "独立复核")
    for op in neg_ops:
        for adv in adverbs:
            for tgt in targets:
                phrase = f"格式整理（{op}{adv}{tgt}）"
                card_txt = f"# T1 极性矩阵\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
                hdr = hl_mod.parse_card_header(card_txt, "T1_极性矩阵")
                in_scope, need_cross, _ = checker_mod.classify_card_a017(card_txt, hdr)
                check(
                    not in_scope and not need_cross,
                    f"clause polarity must negate {phrase!r}, got ({in_scope}, {need_cross})",
                )

    # 2. Targeted adversarial negative / slash / enumeration / trailing-neg cases -> (False, False)
    adv_neg_cases = (
        "格式整理（无需另行跨家族复核）",
        "格式整理（无需再次另行安排跨模型家族独立复核）",
        "格式整理（严禁跨家族复核）",
        "格式整理（禁止跨家族复核）",
        "格式整理（不得跨家族复核）",
        "格式整理（勿跨家族复核）",
        "格式整理（别跨家族复核）",
        "格式整理（建议必须独立复核）",
        "格式整理（建议须进行独立复核）",
        "格式整理（无需跨家族/独立复核）",
        "格式整理（无需独立复核、跨家族复核）",
        "格式整理（严禁跨家族、异家族复核）",
        "格式整理（无需【跨家族】复核）",
        "格式整理（跨家族复核（可选））",
        "格式整理（跨家族复核：无需）",
    )
    for phrase in adv_neg_cases:
        card_txt = f"# T1 对抗负向\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
        hdr = hl_mod.parse_card_header(card_txt, "T1_对抗负向")
        got = checker_mod.classify_card_a017(card_txt, hdr)[:2]
        check(got == (False, False), f"adversarial negated case must be (False, False): {phrase!r} -> {got}")

    # 3. Positive explicit independent review with natural mandatory predicates + slash & non-negation homographs
    adv_pos_cases = (
        ("自定义报告（须进行独立复核）", True, False),
        ("自定义报告（须开展独立复核）", True, False),
        ("自定义报告（须实施独立复核）", True, False),
        ("自定义报告（须做独立复核）", True, False),
        ("自定义报告（须经独立复核）", True, False),
        ("自定义报告（须要独立复核）", True, False),
        ("自定义报告（必须进行独立复核）", True, False),
        ("自定义报告（需要独立复核）", True, False),
        ("自定义报告（需要开展独立复核）", True, False),
        ("自定义报告（必须跨家族/独立复核）", True, True),
        ("自定义报告（须进行跨家族/独立复核）", True, True),
        ("自定义报告（须/必须独立复核）", True, False),
        ("自定义报告（为避免口径偏差须进行独立复核）", True, False),
        ("自定义报告（特别要求必须开展独立复核）", True, False),
        ("自定义报告（识别异常后须跨家族复核）", True, True),
        ("自定义报告（非常关键必须跨家族复核）", True, True),
    )
    for phrase, exp_scope, exp_cross in adv_pos_cases:
        card_txt = f"# T1 对抗正向\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
        hdr = hl_mod.parse_card_header(card_txt, "T1_对抗正向")
        got = checker_mod.classify_card_a017(card_txt, hdr)[:2]
        check(got == (exp_scope, exp_cross), f"adversarial positive case mismatch for {phrase!r}: got {got}, expected {(exp_scope, exp_cross)}")

    # 4. Positive + negative coexisting in the same sentence/line
    coexist_cases = (
        ("格式整理（无需另行跨家族复核，须进行独立复核）", True, False),
        ("格式整理（严禁跨家族复核；须开展独立复核）", True, False),
        ("格式整理（不得跨家族复核，但须要独立复核）", True, False),
        ("格式整理（无需跨家族但须进行独立复核）", True, False),
        ("自定义报告（必须独立复核且无需跨家族）", True, False),
        ("自定义报告（须进行独立复核，禁止跨家族复核）", True, False),
        ("自定义报告（非头条数字、须跨模型家族独立复核）", True, True),
        ("自定义报告（无需跨家族、须独立复核）", True, False),
    )
    for phrase, exp_scope, exp_cross in coexist_cases:
        card_txt = f"# T1 正负共存\n> 依赖：无\n> 产物类型：{phrase}\n\n## 进度回写\n- 状态：✅已收口\n"
        hdr = hl_mod.parse_card_header(card_txt, "T1_正负共存")
        got = checker_mod.classify_card_a017(card_txt, hdr)[:2]
        check(got == (exp_scope, exp_cross), f"coexisting polarity mismatch for {phrase!r}: got {got}, expected {(exp_scope, exp_cross)}")

    # 5. End-to-end subprocess checks
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # 5a. Same-family executor & reviewer on negated/prohibited cards -> rc==0, A017 PASS
        for phrase in (
            "格式整理（无需另行跨家族复核）",
            "格式整理（严禁跨家族复核）",
            "格式整理（禁止跨家族复核）",
            "格式整理（不得跨家族复核）",
        ):
            write(
                c1,
                f"# T1 同家族对抗\n> 依赖：无\n> 产物类型：{phrase}\n\n"
                "## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
            )
            rc, out = run(line)
            check(rc == 0 and "[A017] ✅" in out, f"end-to-end same-family {phrase!r} must pass rc==0:\n{out}")

        # 5b. Positive independent review predicates: empty reviewer -> WARN (rc==0); UNKNOWN reviewer -> FAIL (rc==1)
        for phrase in (
            "自定义报告（须进行独立复核）",
            "自定义报告（须开展独立复核）",
            "自定义报告（须要独立复核）",
        ):
            write(
                c1,
                f"# T1 正向空复核\n> 依赖：无\n> 产物类型：{phrase}\n\n"
                "## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：家族：【Google】\n- 复核方：家族：【】\n",
            )
            rc_w, out_w = run(line)
            check(
                rc_w == 0 and "[A017] ⚠️" in out_w and "复核方家族为空" in out_w,
                f"end-to-end empty reviewer on {phrase!r} must warn A017 (rc==0):\n{out_w}",
            )

            write(
                c1,
                f"# T1 正向未知复核\n> 依赖：无\n> 产物类型：{phrase}\n\n"
                "## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：家族：【Google】\n- 复核方：家族：【UNKNOWN】\n",
            )
            rc_f, out_f = run(line)
            check(
                rc_f == 0 and "[A017] ⚠️" in out_f and "UNKNOWN" in out_f and "自然语言探测仅提示" in out_f,
                f"end-to-end NLP-only UNKNOWN reviewer on {phrase!r} must advise WARN A017 (rc==0) in 0.5.4:\n{out_f}",
            )


def test_054_upgrade_pointer_fix_all_lines_and_handoff_draft() -> None:
    """0.5.4 (#1 & #5): upgrade.py eliminates false-positive missing-rules warning when index already points to 协作规矩.md, supports root --all-lines, and prints STATUS handoff draft."""
    upg_script = ASSETS_DIR / "upgrade.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1. Index without `## 卡面规矩` section, but with top-level pointer under H1 -> already_pointer (NO false positive!)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        write(
            line / "文档" / "任务卡_README.md",
            "# 任务卡目录索引\n\n"
            "> 卡面规矩、通用铁律与各角色须知统一见 `文档/协作规矩.md`（唯一出处）。\n\n"
            "## 任务卡清单\n\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n"
            "<!-- cards:end -->\n",
        )
        r_prev = run_upg(line)
        check(
            r_prev.returncode == 0 and "旧规矩未迁出" not in r_prev.stdout and "规矩迁移：已完成" in r_prev.stdout,
            f"top-level pointer without ## 卡面规矩 must NOT false-positive:\n{r_prev.stdout}",
        )
        check("STATUS.md 交接段草稿" not in r_prev.stdout, "preview mode must NOT print handoff draft")

        # Apply prints a valid ready-to-paste STATUS.md handoff draft; 2nd run is idempotent and omits draft
        r_app = run_upg(line, "--apply")
        check(r_app.returncode == 0 and "STATUS.md 交接段草稿" in r_app.stdout, f"apply with writes must print handoff draft:\n{r_app.stdout}")
        draft_part = r_app.stdout.split("--- 可直接粘贴的 STATUS.md 交接段草稿 ---\n", 1)[1].strip()
        check(not hl_mod.missing_handoff_sections(draft_part) and len(draft_part) <= 800, f"generated handoff draft must pass A011:\n{draft_part}")
        r_app2 = run_upg(line, "--apply")
        check(r_app2.returncode == 0 and "文件变更：0 项" in r_app2.stdout and "STATUS.md 交接段草稿" not in r_app2.stdout, f"idempotent 2nd apply must omit draft:\n{r_app2.stdout}")

        # Pointer ONLY inside fenced code block or HTML comment -> still warns 旧规矩未迁出!
        write(
            line / "文档" / "任务卡_README.md",
            "# 任务卡目录索引\n\n"
            "<!-- 协作规矩.md -->\n\n"
            "```markdown\n见 文档/协作规矩.md\n```\n\n"
            "## 任务卡清单\n\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n"
            "<!-- cards:end -->\n",
        )
        r_code_only = run_upg(line)
        check("旧规矩未迁出" in r_code_only.stdout and "规矩迁移：未做" in r_code_only.stdout, f"pointer only in code/comment must still warn:\n{r_code_only.stdout}")

        # Top-level pointer + residual renamed legacy rules section -> STILL warns 旧规矩未迁出!
        write(
            line / "文档" / "任务卡_README.md",
            "# 任务卡目录索引\n\n"
            "> 卡面规矩见 `文档/协作规矩.md`。\n\n"
            "## 任务卡清单\n\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n"
            "<!-- cards:end -->\n\n"
            "## 卡面规范\n\n**谁改卡面哪里**\n\n| 位置 | 执行方 | 复核方 |\n|---|---|---|\n| 进度回写 | 改 | 改 |\n",
        )
        r_resid = run_upg(line)
        check("旧规矩未迁出" in r_resid.stdout and "规矩迁移：未做" in r_resid.stdout, f"top-level pointer with residual legacy rules must STILL warn:\n{r_resid.stdout}")

    # 2. Multi-line root index --all-lines preview, apply, idempotency, missing line, and error guards
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        line_a = root / "01_线A"
        line_b = root / "02_线B"
        for ldir in (line_a, line_b):
            write(
                ldir / "AGENTS.md",
                "# AGENTS\n\n> **Scope: line**\n\n## 3. 现在在哪\n- 2026-09-15：初稿\n\n## 4. 任务看板\n- [x] T1 初稿\n",
            )
            write(ldir / "STATUS.md", "# STATUS\n\n## Handoff（2026-09-15）\n- **改了什么**：初稿。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n")
            write(ldir / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(
            root / "AGENTS.md",
            "# AGENTS.md — 课题根索引\n\n"
            "> **Scope: index**。本文件只做跨线导航。\n\n"
            "## 线目录索引\n\n"
            "| 线 | 目录 | 线级入口 |\n"
            "|---|---|---|\n"
            "| 线A | `01_线A/` | [`01_线A/AGENTS.md`](01_线A/AGENTS.md) |\n"
            "| 线B | `02_线B/` | [`02_线B/AGENTS.md`](02_线B/AGENTS.md) |\n"
            "| 缺失线 | `03_缺失/` | [`03_缺失/AGENTS.md`](03_缺失/AGENTS.md) |\n",
        )

        # Single-line preview on root index prints --all-lines hint and omits single-line write plan
        r_hint = run_upg(root)
        check(
            r_hint.returncode == 0
            and "--all-lines" in r_hint.stdout
            and "文件变更（共" not in r_hint.stdout,
            f"running on root index without --all-lines must print hint without single-line plan:\n{r_hint.stdout}",
        )
        # Single-line --apply on root index (without --all-lines) must be blocked with rc == 2 and zero writes
        r_root_apply = run_upg(root, "--apply")
        check(
            r_root_apply.returncode == 2
            and "--all-lines" in r_root_apply.stderr
            and not (root / "scripts").exists()
            and not (root / "文档" / "协作规矩.md").exists()
            and not (root / "文档" / "_作废").exists(),
            f"--apply on root index without --all-lines must fail rc==2 with 0 writes:\nstdout={r_root_apply.stdout}\nstderr={r_root_apply.stderr}",
        )

        # Root index WITH cross-line STATUS.md must STILL print --all-lines hint and block --apply
        write(root / "STATUS.md", "# STATUS\n\n## Handoff（2026-09-15）\n- **改了什么**：跨线同步。\n")
        r_hint_st = run_upg(root)
        check(
            r_hint_st.returncode == 0
            and "--all-lines" in r_hint_st.stdout
            and "文件变更（共" not in r_hint_st.stdout,
            f"root index with STATUS.md must still print --all-lines hint without single-line plan:\n{r_hint_st.stdout}",
        )
        r_root_apply_st = run_upg(root, "--apply")
        check(
            r_root_apply_st.returncode == 2
            and "--all-lines" in r_root_apply_st.stderr
            and not (root / "scripts").exists()
            and not (root / "文档" / "协作规矩.md").exists()
            and not (root / "文档" / "_作废").exists(),
            f"--apply on root index with STATUS.md must fail rc==2 with 0 writes:\nstdout={r_root_apply_st.stdout}\nstderr={r_root_apply_st.stderr}",
        )

        # Root index with only missing lines or no registered lines yet must also refuse single-line writes
        with tempfile.TemporaryDirectory() as temp_empty_idx:
            eroot = Path(temp_empty_idx)
            write(
                eroot / "AGENTS.md",
                "# AGENTS.md — 空根索引\n\n> **Scope: index**\n\n| 线 | 入口 |\n|---|---|\n| 缺失 | [`09_缺失/AGENTS.md`](09_缺失/AGENTS.md) |\n",
            )
            r_ep = run_upg(eroot)
            check(
                r_ep.returncode == 0 and "--all-lines" in r_ep.stdout and "文件变更（共" not in r_ep.stdout,
                f"root index with only missing lines preview failed:\n{r_ep.stdout}",
            )
            r_ea = run_upg(eroot, "--apply")
            check(
                r_ea.returncode == 2
                and not (eroot / "scripts").exists()
                and not (eroot / "文档").exists(),
                f"root index with only missing lines --apply must fail rc==2 with 0 writes:\n{r_ea.stderr}",
            )
            write(eroot / "AGENTS.md", "# AGENTS.md — 暂未建线\n\n> **Scope: index**\n")
            r_ea2 = run_upg(eroot, "--apply")
            check(
                r_ea2.returncode == 2
                and not (eroot / "scripts").exists()
                and not (eroot / "文档").exists(),
                f"Scope: index with 0 lines --apply must fail rc==2 with 0 writes:\n{r_ea2.stderr}",
            )

        # --all-lines preview touches 0 files and lists both lines + missing line
        r_bp = run_upg(root, "--all-lines")
        check(
            r_bp.returncode == 0
            and "`01_线A`" in r_bp.stdout
            and "`02_线B`" in r_bp.stdout
            and "03_缺失/AGENTS.md" in r_bp.stdout
            and not (line_a / "文档" / "协作规矩.md").exists()
            and not (line_b / "文档" / "协作规矩.md").exists(),
            f"--all-lines preview must report all lines without writing:\n{r_bp.stdout}",
        )

        # --all-lines --apply upgrades both lines and prints handoff draft
        r_ba = run_upg(root, "--all-lines", "--apply")
        check(
            r_ba.returncode == 0
            and (line_a / "文档" / "协作规矩.md").is_file()
            and (line_b / "文档" / "协作规矩.md").is_file()
            and "STATUS.md 交接段草稿" in r_ba.stdout,
            f"--all-lines --apply must upgrade all existing lines and print draft:\n{r_ba.stdout}",
        )
        # 2nd run is idempotent (0 writes, no draft)
        r_ba2 = run_upg(root, "--all-lines", "--apply")
        check(
            r_ba2.returncode == 0 and "累计文件变更 0 项" in r_ba2.stdout and "STATUS.md 交接段草稿" not in r_ba2.stdout,
            f"2nd --all-lines --apply must be idempotent:\n{r_ba2.stdout}",
        )

        # Error guards: --all-lines on non-index dir or combined with --migrate-card-heads -> rc == 2
        r_bad_dir = run_upg(line_a, "--all-lines")
        check(r_bad_dir.returncode == 2, f"--all-lines on line dir must fail rc==2, got {r_bad_dir.returncode}")
        r_bad_combo = run_upg(root, "--all-lines", "--migrate-card-heads")
        check(r_bad_combo.returncode == 2, f"--all-lines + --migrate-card-heads must fail rc==2, got {r_bad_combo.returncode}")

    # 3. Multi-line Layout B: shared root/scripts/ -> upgrades root/scripts/ and each line's 协作规矩.md WITHOUT creating duplicate line/scripts/
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        write(root / "scripts" / "check_handoff.py", "# old shared script\n")
        line_x = root / "01_线X"
        write(line_x / "AGENTS.md", "# AGENTS\n\n> **Scope: line**\n\n## 3. 现在在哪\n- 2026-09-15：初稿\n")
        write(line_x / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(
            root / "AGENTS.md",
            "# AGENTS\n\n> **Scope: index**\n\n| 线 | 入口 |\n|---|---|\n| X | [`01_线X/AGENTS.md`](01_线X/AGENTS.md) |\n",
        )
        r_sh = run_upg(root, "--all-lines", "--apply")
        check(
            r_sh.returncode == 0
            and "`scripts/`（根共享）" in r_sh.stdout
            and (root / "scripts" / "handoff_lib.py").is_file()
            and (line_x / "文档" / "协作规矩.md").is_file()
            and not (line_x / "scripts").exists()
            and not (root / "文档" / "协作规矩.md").exists(),
            f"shared root/scripts/ layout must upgrade root scripts without duplicating line/scripts/:\n{r_sh.stdout}",
        )


def test_054_structured_review_req_a017_and_double_neg() -> None:
    """0.5.4 (#2): Structured card-header `复核要求` drives A017 hard-block & A005; NLP fallback is WARN-only and handles double negations."""
    # 1. Header parsing for 复核要求 & template placeholder safety
    tpl_txt = (ASSETS_DIR / "任务卡_模板.md").read_text(encoding="utf-8")
    check("复核要求：" in tpl_txt.splitlines()[2], "任务卡_模板.md line 3 must include 复核要求：")
    hdr_tpl = hl_mod.parse_card_header(tpl_txt, "T1_示例")
    check(hdr_tpl.artifact_type == "" and hdr_tpl.review_requirement == "" and hdr_tpl.audience == "", f"unfilled template must parse empty choices: {hdr_tpl}")

    hdr_cf = hl_mod.parse_card_header(
        "# T9 数据图件\n> 依赖：T1\n> 产物类型：数据与出图　复核要求：跨家族　成品给谁看：对外\n\n## 进度回写\n- 状态：⬜可派\n",
        "T9_数据图件",
    )
    check(
        hdr_cf.artifact_type == "数据与出图" and hdr_cf.review_requirement == "跨家族" and hdr_cf.audience == "对外",
        f"structured 复核要求 parse mismatch: {hdr_cf}",
    )
    for raw_val, exp_norm in (("跨模型家族", "跨家族"), ("独立复核", "独立"), ("无需复核", "可选"), ("可选", "可选")):
        h = hl_mod.parse_card_header(f"# T1 卡\n> 依赖：无\n> 产物类型：格式整理　复核要求：{raw_val}\n", "T1_卡")
        check(h.review_requirement == exp_norm, f"review_requirement alias {raw_val!r} -> {h.review_requirement!r}, expected {exp_norm!r}")

    # 2. Double-negation polarity fix in _eval_a017_clause_polarity
    for phrase, exp in (
        ("不得跳过跨家族复核", (True, False)),
        ("不能不做跨家族复核", (True, False)),
        ("不可省略跨家族复核", (True, False)),
        ("不得省略独立复核", (False, True)),
        ("不得跨家族复核", (False, False)),
        ("建议不得跳过跨家族复核", (False, False)),
        ("无需跨家族，但不得跳过独立复核", (False, True)),
    ):
        got = checker_mod._eval_a017_clause_polarity(phrase)
        check(got == exp, f"double-neg polarity mismatch for {phrase!r}: got {got}, expected {exp}")

    # 3. End-to-end A005 + A017 hard-block vs advisory WARN
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"
        c2 = line / "文档" / "任务卡" / "T2_方法.md"

        # 3a. Active card: 数据与出图 + 复核要求：跨家族 WITHOUT reviewer prompt -> A005 warns!
        write(
            c2,
            "# T2 方法\n> 依赖：无\n> 产物类型：数据与出图　复核要求：跨家族　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方派发提示词\n```text\n做。\n```\n",
        )
        rc_a5, out_a5 = run(line)
        check(rc_a5 == 0 and "[A005] ⚠️" in out_a5 and "T2_方法.md" in out_a5, f"A005 must require reviewer prompt when 复核要求：跨家族:\n{out_a5}")

        # Active card: 自定义报告 + 复核要求：可选 with ONLY executor prompt -> A005 passes!
        write(
            c2,
            "# T2 方法\n> 依赖：无\n> 产物类型：自定义报告　复核要求：可选　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方派发提示词\n```text\n做。\n```\n",
        )
        rc_a5_ok, out_a5_ok = run(line)
        check(rc_a5_ok == 0 and "[A005] ✅" in out_a5_ok, f"A005 must allow single executor prompt when 复核要求：可选:\n{out_a5_ok}")

        # 3b. Closed card: 数据与出图 + 复核要求：跨家族 + same-family -> HARD BLOCK (rc==1, ❌ FAIL)
        write(
            c1,
            "# T1 出图\n> 依赖：无\n> 产物类型：数据与出图　复核要求：跨家族　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
        )
        rc_hb, out_hb = run(line)
        check(rc_hb == 1 and "[A017] ❌" in out_hb and "同家族" in out_hb, f"structured 复核要求：跨家族 same-family must hard-block rc==1:\n{out_hb}")

        # Cross-family reviewer -> PASS (rc==0)
        write(
            c1,
            "# T1 出图\n> 依赖：无\n> 产物类型：数据与出图　复核要求：跨家族　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Cognition】\n",
        )
        rc_ok, out_ok = run(line)
        check(rc_ok == 0 and "[A017] ✅" in out_ok, f"structured 复核要求：跨家族 disjoint must pass:\n{out_ok}")

        # 3c. Closed card: 格式整理 + 复核要求：独立 + UNKNOWN -> HARD BLOCK (rc==1)
        write(
            c1,
            "# T1 排版\n> 依赖：无\n> 产物类型：格式整理　复核要求：独立　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【UNKNOWN】\n",
        )
        rc_ind_u, out_ind_u = run(line)
        check(rc_ind_u == 1 and "[A017] ❌" in out_ind_u and "UNKNOWN" in out_ind_u, f"structured 复核要求：独立 UNKNOWN must hard-block rc==1:\n{out_ind_u}")

        # 3d. Redline enum 头条数字 CANNOT be weakened by 复核要求：可选 -> still HARD BLOCK (rc==1)
        write(
            c1,
            "# T1 头条\n> 依赖：无\n> 产物类型：头条数字　复核要求：可选　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
        )
        rc_red, out_red = run(line)
        check(rc_red == 1 and "[A017] ❌" in out_red and "同家族" in out_red, f"头条数字 must not be weakened by 复核要求：可选:\n{out_red}")

        # 3e. Non-enum card with 复核要求：可选 silences NLP fallback -> PASS (rc==0)
        write(
            c1,
            "# T1 说明\n> 依赖：无\n> 产物类型：自定义说明　复核要求：可选\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n\n"
            "## 🔒 说明\n不得跳过跨家族复核（示例引述）\n",
        )
        rc_opt, out_opt = run(line)
        check(rc_opt == 0 and "[A017] ✅" in out_opt, f"复核要求：可选 on non-enum card must silence NLP fallback:\n{out_opt}")

        # 3f. NLP-only double-negation card (no structured field) -> WARN only (rc==0), never hard-block
        write(
            c1,
            "# T1 运维\n> 依赖：无\n> 产物类型：自定义运维（不得跳过跨家族复核）\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
        )
        rc_nlp, out_nlp = run(line)
        check(
            rc_nlp == 0 and "[A017] ⚠️" in out_nlp and "同家族" in out_nlp and "自然语言探测仅提示" in out_nlp,
            f"NLP-only double-negation must advise WARN (rc==0):\n{out_nlp}",
        )


def test_054_handoff_max_chars_and_rules_dedup_changelog() -> None:
    """0.5.4 (#4, #6, #7): handoff_config.json handoff_max_chars (default 800, custom 1200, invalid fallback), deduped self-contained 协作规矩.md <=16KB, and CHANGELOG 升级速览."""
    import json as _json

    # 1. 协作规矩.md slimmed & 100% self-contained
    rules_bytes = (ASSETS_DIR / "协作规矩.md").read_bytes()
    check(len(rules_bytes) <= 16_000, f"0.5.4 deduplicated 协作规矩.md must be <=16000B, got {len(rules_bytes)}B")
    rules_txt = rules_bytes.decode("utf-8")
    check("references/" not in rules_txt, "协作规矩.md must remain self-contained without links to skill references/")

    # 2. CHANGELOG.md has 升级速览 for both 0.5.4 and 0.5.3
    cl_txt = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    sec_054 = cl_txt.split("## 0.5.4", 1)[1].split("## 0.5.3", 1)[0]
    sec_053 = cl_txt.split("## 0.5.3", 1)[1].split("## 0.5.2", 1)[0]
    check("升级速览" in sec_054 and "升级速览" in sec_053, "CHANGELOG 0.5.4 and 0.5.3 must both have 升级速览")

    # 3. handoff_max_chars in handoff_config.json (line mode + role mode + invalid fallback)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", rules_txt)
        long_body = "详细运维核对记录。" * 95  # ~950 chars total (>800, <=1200)
        write(
            line / "STATUS.md",
            f"# STATUS\n\n## Handoff（{TODAY}，T1）\n"
            f"- **谁做的**：主控\n- **改了什么**：{long_body}\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        # Default 800 -> warns in line mode & fails in role mode
        rc_def, out_def = run(line)
        check(rc_def == 0 and "[A011] ⚠️" in out_def and "超 800 字" in out_def, f"default 800 must warn on 950-char handoff:\n{out_def}")
        res_role_def = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "check_handoff.py"), str(line), "--role", "executor", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_role_def.returncode == 1 and "[A011] ❌" in res_role_def.stdout, f"role mode default 800 must fail on 950-char handoff:\n{res_role_def.stdout}")

        # Custom 1200 -> passes both line mode and role mode!
        (line / "handoff_config.json").write_text(_json.dumps({"handoff_max_chars": 1200}), encoding="utf-8")
        rc_1200, out_1200 = run(line)
        check(rc_1200 == 0 and "[A011] ✅" in out_1200 and "≤1200 字" in out_1200, f"handoff_max_chars=1200 must pass A011:\n{out_1200}")
        res_role_1200 = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "check_handoff.py"), str(line), "--role", "executor", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_role_1200.returncode == 0 and "[A011] ✅" in res_role_1200.stdout, f"role mode handoff_max_chars=1200 must pass A011:\n{res_role_1200.stdout}")

        # Invalid values (bool True, out-of-range 50 / 99999, string) -> warn & fallback to 800
        for bad_val in (True, 50, 99999, "1200"):
            (line / "handoff_config.json").write_text(_json.dumps({"handoff_max_chars": bad_val}), encoding="utf-8")
            rc_inv, out_inv = run(line)
            check(
                rc_inv == 0 and "handoff_max_chars" in out_inv and "[A011] ⚠️" in out_inv and "超 800 字" in out_inv,
                f"invalid handoff_max_chars={bad_val!r} must warn and fallback to 800:\n{out_inv}",
            )


def test_054_r2_adversarial_fixes() -> None:
    """0.5.4 adversarial guards: path traversal/decoy, <space> links, MD inline header choices, typo hard-block, migration-note pointers, draft facts, restored rules clauses, and double negations."""
    import json as _json

    upg_script = ASSETS_DIR / "upgrade.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1 & 5: Path traversal / absolute / UNC / drive / encoded traversal must NEVER match root decoys; <space> links & %20 must resolve cleanly
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        root = base / "proj"
        # Create sibling outside & in-root decoys
        write(base / "outside" / "AGENTS.md", "# outside\n")
        for decoy in ("outside", "tmp/x", "server/share", "x", "线A"):
            write(root / decoy / "AGENTS.md", "# decoy\n> **Scope: line**\n")
        # Create legitimate spaced line & percent-encoded spaced line
        sp_line = root / "01 线A"
        write(sp_line / "AGENTS.md", "# AGENTS\n> **Scope: line**\n## 3. 现在在哪\n- 2026-09-15：ok\n")
        write(sp_line / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        pct_line = root / "02 线B"
        write(pct_line / "AGENTS.md", "# AGENTS\n> **Scope: line**\n## 3. 现在在哪\n- 2026-09-15：ok\n")
        write(pct_line / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(
            root / "AGENTS.md",
            "# Root\n> **Scope: index**\n\n"
            "| 线 | 入口 |\n|---|---|\n"
            "| 越界 | [bad](../outside/AGENTS.md) |\n"
            "| 编码越界 | [bad2](%2e%2e/outside/AGENTS.md) |\n"
            "| 绝对 | [abs](/tmp/x/AGENTS.md) |\n"
            "| UNC | [unc](//server/share/AGENTS.md) |\n"
            "| 盘符 | [drv](C:/x/AGENTS.md) |\n"
            "| 空格尖括号 | [sp](<01 线A/AGENTS.md>) |\n"
            "| 空格百分号 | [pct](02%20线B/AGENTS.md) |\n",
        )
        r_adv = run_upg(root, "--all-lines", "--apply")
        check(
            r_adv.returncode == 0
            and (sp_line / "文档" / "协作规矩.md").is_file()
            and (pct_line / "文档" / "协作规矩.md").is_file()
            and not (root / "outside" / "文档" / "协作规矩.md").exists()
            and not (root / "tmp" / "x" / "文档" / "协作规矩.md").exists()
            and not (root / "server" / "share" / "文档" / "协作规矩.md").exists()
            and not (root / "x" / "文档" / "协作规矩.md").exists()
            and not (root / "线A" / "文档" / "协作规矩.md").exists()
            and "x/AGENTS.md" not in r_adv.stdout
            and "线A/AGENTS.md" not in r_adv.stdout,
            f"unsafe paths must not touch decoys or leak truncated missing entries, and spaced links must resolve:\n{r_adv.stdout}",
        )

    # 2, 3, 4: Markdown inline formatting on controlled header fields + invalid typo hard-block + A005 sync
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"
        c2 = line / "文档" / "任务卡" / "T2_方法.md"

        # Bold/code 产物类型：**头条数字** with 复核要求：可选 CANNOT bypass redline!
        for hdr_line in (
            "> 产物类型：**头条数字**　复核要求：可选　成品给谁看：对外",
            "> 产物类型：`头条数字`　复核要求：可选　成品给谁看：对外",
            "> `产物类型`：**头条数字**　`复核要求`：可选",
            "> 产物类型：数据与出图　复核要求：**跨家族**　成品给谁看：对外",
            "> 产物类型：数据与出图　复核要求：`跨家族`　成品给谁看：对外",
        ):
            write(
                c1,
                f"# T1 格式对抗\n> 依赖：无\n{hdr_line}\n\n"
                "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
            )
            rc_m, out_m = run(line)
            check(rc_m == 1 and "[A017] ❌" in out_m and "同家族" in out_m, f"MD-formatted controlled header must still hard-block:\n{hdr_line}\n{out_m}")

        # Typo in 复核要求 (e.g. 跨家簇) -> HARD BLOCK (rc==1) on closed card AND A005 requires reviewer on active card
        write(
            c1,
            "# T1 错别字\n> 依赖：无\n> 产物类型：格式整理　复核要求：跨家簇\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
        )
        rc_typo, out_typo = run(line)
        check(rc_typo == 1 and "[A017] ❌" in out_typo and "不在受控枚举" in out_typo, f"invalid 复核要求 typo must hard-block A017:\n{out_typo}")

        # Active card with bold 复核要求：**跨家族** or typo without reviewer prompt -> A005 warns!
        for active_hdr in (
            "> 产物类型：数据与出图　复核要求：**跨家族**",
            "> 产物类型：数据与出图　复核要求：`跨家族`",
            "> 产物类型：格式整理　复核要求：跨家簇",
        ):
            write(c1, "# T1\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：✅已收口\n")
            write(c2, f"# T2 方法\n> 依赖：无\n{active_hdr}\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做。\n```\n")
            rc_a5, out_a5 = run(line)
            check(rc_a5 == 0 and "[A005] ⚠️" in out_a5 and "T2_方法.md" in out_a5, f"A005 must require reviewer prompt for {active_hdr}:\n{out_a5}")

    # 6: Migration-note sentences mentioning old rule names must NOT false-positive as 旧规矩未迁出
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        for note in (
            "> 卡面规矩见 `文档/协作规矩.md`；旧“谁改卡面哪里”表已删除。",
            "> 停止条件分两类等规则统一见 `文档/协作规矩.md`。",
        ):
            write(
                line / "文档" / "任务卡_README.md",
                f"# 任务卡目录索引\n\n{note}\n\n## 任务卡清单\n\n"
                "<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n<!-- cards:end -->\n",
            )
            r_note = run_upg(line)
            check(
                r_note.returncode == 0 and "旧规矩未迁出" not in r_note.stdout and "规矩迁移：已完成" in r_note.stdout,
                f"migration note must NOT false-positive:\n{note}\n{r_note.stdout}",
            )

    # 7: Handoff draft reflects custom docs_dir and Layout B ../scripts/ check command
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        (line / "handoff_config.json").write_text(
            _json.dumps({"docs_dir": "docs", "cards_dir": "docs/cards", "index_file": "docs/index.md"}),
            encoding="utf-8",
        )
        r_cust = run_upg(line, "--apply")
        check(
            r_cust.returncode == 0
            and "`docs/协作规矩.md`" in r_cust.stdout
            and "`文档/协作规矩.md`" not in r_cust.stdout.split("STATUS.md 交接段草稿", 1)[1],
            f"custom docs_dir draft must reference docs/协作规矩.md:\n{r_cust.stdout}",
        )

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        write(root / "scripts" / "check_handoff.py", "# old\n")
        lx = root / "01_线X"
        write(lx / "AGENTS.md", "# AGENTS\n> **Scope: line**\n## 3. 现在在哪\n- 2026-09-15：ok\n")
        write(lx / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(root / "AGENTS.md", "# Root\n> **Scope: index**\n| 线 | 入口 |\n|---|---|\n| X | [`01_线X/AGENTS.md`](01_线X/AGENTS.md) |\n")
        r_lb = run_upg(root, "--all-lines", "--apply")
        draft_lb = r_lb.stdout.split("STATUS.md 交接段草稿", 1)[1]
        check("python ../scripts/check_handoff.py --scope line" in draft_lb, f"Layout B draft must use ../scripts/check_handoff.py:\n{draft_lb}")

    # 8: Restored critical operational clauses in 协作规矩.md
    rules_txt = (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8")
    for clause in ("“会出错”有条目就写 `NEEDS_FIX`", "python ../scripts/check_handoff.py --scope line", "不依赖聊天记录"):
        check(clause in rules_txt, f"协作规矩.md must retain critical operational clause {clause!r}")

    # 9: Extended double-negation coverage
    for phrase, exp in (
        ("不能不进行跨家族复核", (True, False)),
        ("不得不进行跨家族复核", (True, False)),
        ("不应跳过跨家族复核", (True, False)),
        ("不可不独立复核", (False, True)),
    ):
        got = checker_mod._eval_a017_clause_polarity(phrase)
        check(got == exp, f"extended double-negation mismatch for {phrase!r}: got {got}, expected {exp}")


def test_054_r3_adversarial_fixes() -> None:
    """0.5.4 header & link guards: underscore/fragment MD headers, duplicate controlled fields, trailing empty family slot, paren link titles, inline HTML comments, canonical %20 decode, fail-closed legacy rules, per-line Layout B drafts, and negative-verb double-neg."""
    import json as _json

    upg_script = ASSETS_DIR / "upgrade.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1. Card header underscore/fragment MD, duplicate fields, and trailing empty family slot
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # Underscore labels, fragmented bold/code values, bold-wrapped code, bold label+colon, duplicate controlled fields -> ALL hard-block rc==1
        for case_name, hdr_lines in (
            ("underscore_art", "> _产物类型_：头条数字　复核要求：可选　成品给谁看：对外"),
            ("fragment_bold", "> 产物类型：**头**条数字　复核要求：可选　成品给谁看：对外"),
            ("fragment_code", "> 产物类型：`头条`数字　复核要求：可选　成品给谁看：对外"),
            ("bold_code", "> 产物类型：**`头条数字`**　复核要求：可选　成品给谁看：对外"),
            ("bold_colon_label", "> **产物类型：**头条数字　复核要求：可选"),
            ("underscore_req", "> 产物类型：数据与出图　_复核要求_：跨家族"),
            ("dup_art_same_line", "> 产物类型：格式整理　成品给谁看：内部　产物类型：头条数字　复核要求：可选"),
            ("dup_req_same_line", "> 产物类型：数据与出图　复核要求：可选　成品给谁看：内部　复核要求：跨家族"),
            ("dup_art_two_lines", "> 产物类型：格式整理\n> 产物类型：头条数字　复核要求：可选"),
        ):
            write(
                c1,
                f"# T1 {case_name}\n> 依赖：无\n{hdr_lines}\n\n"
                "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
            )
            rc_h, out_h = run(line)
            check(rc_h == 1 and "[A017] ❌" in out_h, f"r3 header adversarial case {case_name} must hard-block rc==1:\n{out_h}")

        # Code literal `**头条数字**` keeps literal asterisks (distinct from visible **`头条数字`**)
        hdr_lit = hl_mod.parse_card_header("# T1 字面\n> 依赖：无\n> 产物类型：`**头条数字**`\n", "T1_字面")
        check(hdr_lit.artifact_type == "**头条数字**", f"code literal asterisks must be preserved, got {hdr_lit.artifact_type!r}")

        # Trailing empty family slot MUST NOT erase prior valid family on reviewer or executor!
        for fam_case, exec_ln, rev_ln in (
            ("rev_empty", "- 执行方：家族：【Google】", "- 复核方：家族：【Google】；家族：【】"),
            ("rev_space", "- 执行方：家族：【Google】", "- 复核方：家族：【Google】；家族：【 】"),
            ("rev_dash", "- 执行方：家族：【Google】", "- 复核方：家族：【Google】；模型家族：【—】"),
            ("exec_empty", "- 执行方：家族：【Google】；家族：【】", "- 复核方：家族：【Google】"),
        ):
            write(
                c1,
                f"# T1 {fam_case}\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
                f"## 进度回写\n- 状态：✅已收口\n{exec_ln}\n{rev_ln}\n",
            )
            rc_f, out_f = run(line)
            check(rc_f == 1 and "[A017] ❌" in out_f and "同家族" in out_f, f"trailing empty slot {fam_case} must not erase valid family:\n{out_f}")

    # 2, 3, 4. Parenthesized link titles, inline HTML comments, canonical %20 URL decode, and .// / .\/ collapse
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        real_sp = root / "01 线A"
        decoy_sp = root / "线A"
        real_pct = root / "02 线B"
        decoy_pct = root / "02%20线B"
        commented = root / "commented_line"
        dot_line = root / "03_dot"
        for d in (real_sp, decoy_sp, real_pct, decoy_pct, commented, dot_line):
            write(d / "AGENTS.md", "# AGENTS\n> **Scope: line**\n## 3. 现在在哪\n- 2026-09-15：ok\n")
            write(d / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(
            root / "AGENTS.md",
            "# Root\n> **Scope: index**\n\n"
            "线清单：<!-- [c](commented_line/AGENTS.md) -->\n\n"
            "| 线 | 入口 |\n|---|---|\n"
            "| 括号标题 | [sp](<01 线A/AGENTS.md> (标题)) |\n"
            "| 百分号 | [pct](02%20线B/AGENTS.md) |\n"
            "| 重复点斜杠 | [dot](.//03_dot/AGENTS.md) |\n",
        )
        r_p = run_upg(root, "--all-lines", "--apply")
        check(
            r_p.returncode == 0
            and (real_sp / "文档" / "协作规矩.md").is_file()
            and not (decoy_sp / "文档" / "协作规矩.md").exists()
            and (real_pct / "文档" / "协作规矩.md").is_file()
            and not (decoy_pct / "文档" / "协作规矩.md").exists()
            and not (commented / "文档" / "协作规矩.md").exists()
            and (dot_line / "文档" / "协作规矩.md").is_file(),
            f"paren title / %20 canonical / inline comment / .// failed:\n{r_p.stdout}",
        )

    # 5. Fail-closed legacy rules detection: live rule ending with 详见/协作规矩.md must STILL warn / migrate!
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        for live_line in (
            "- 停止条件分两类：执行方跑完不得擅自收口，复核报告出来才停；详见 `文档/协作规矩.md`。",
            "- 复核意见分两节：会出错与建议；协作规矩.md 只是补充。",
        ):
            write(
                line / "文档" / "任务卡_README.md",
                f"# 索引\n\n> 卡面规矩见 `文档/协作规矩.md`。\n\n{live_line}\n\n## 任务卡清单\n\n"
                "<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n<!-- cards:end -->\n",
            )
            r_live = run_upg(line)
            check("旧规矩未迁出" in r_live.stdout and "规矩迁移：未做" in r_live.stdout, f"disguised live rule must STILL warn:\n{live_line}\n{r_live.stdout}")

        # Inside ## 卡面规矩 section: pointer + live rule text must migrate (NOT already_pointer)
        write(
            line / "文档" / "任务卡_README.md",
            "# 索引\n\n## 卡面规矩\n\n> 卡面规矩见 `文档/协作规矩.md`；停止条件分两类：执行方跑完不得擅自收口。\n\n"
            "## 任务卡清单\n\n<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n<!-- cards:end -->\n",
        )
        r_sec = run_upg(line)
        check("规矩迁移：待迁出" in r_sec.stdout, f"disguised ## 卡面规矩 with live rule must be migrated:\n{r_sec.stdout}")

    # 6. Layout B multi-line per-line drafts with custom docs_dir=docs: exact per-line counts, root backup noted separately, no contradictory verify commands
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        write(root / "scripts" / "check_handoff.py", "# old shared\n")
        for lname in ("01_线A", "02_线B"):
            ld = root / lname
            write(ld / "AGENTS.md", "# AGENTS\n> **Scope: line**\n## 3. 现在在哪\n- 2026-09-15：ok\n")
            write(ld / "docs" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
            (ld / "handoff_config.json").write_text(
                _json.dumps({"docs_dir": "docs", "cards_dir": "docs/任务卡", "index_file": "docs/任务卡_README.md"}),
                encoding="utf-8",
            )
        write(
            root / "AGENTS.md",
            "# Root\n> **Scope: index**\n| 线 | 入口 |\n|---|---|\n"
            "| A | [`01_线A/AGENTS.md`](01_线A/AGENTS.md) |\n"
            "| B | [`02_线B/AGENTS.md`](02_线B/AGENTS.md) |\n",
        )
        r_d = run_upg(root, "--all-lines", "--apply")
        check(
            r_d.returncode == 0
            and "供 `01_线A/STATUS.md` 粘贴" in r_d.stdout
            and "供 `02_线B/STATUS.md` 粘贴" in r_d.stdout
            and "`docs/协作规矩.md`" in r_d.stdout
            and "本线变更 1 项" in r_d.stdout
            and "根共享 scripts/ 同步升级 7 项" in r_d.stdout
            and "根目录共享脚本说明" in r_d.stdout
            and "`python ../scripts/check_handoff.py --scope line`（确认" in r_d.stdout,
            f"Layout B per-line drafts must be factually exact:\n{r_d.stdout}",
        )

    # 7. Negative-verb double-negations MUST remain (False, False)
    for neg_phrase in ("不得不跳过跨家族复核", "不得不放弃跨家族复核", "不能不跳过跨家族复核", "非得跳过跨家族复核"):
        got_neg = checker_mod._eval_a017_clause_polarity(neg_phrase)
        check(got_neg == (False, False), f"negative-verb phrase must stay (False, False): {neg_phrase!r} -> {got_neg}")


def test_054_r4_practical_and_commonmark_guards() -> None:
    """0.5.4 CommonMark & header guards: formatted role family labels, overlapping emphasis/zero-width comments/entities/links/HTML in headers, intraword CJK underscore preservation, multiline/reference/unterminated root links, strict legacy rules guard, and explicit pos/neg verb polarity."""
    upg_script = ASSETS_DIR / "upgrade.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1 & 2. Formatted role family labels + overlapping emphasis / zero-width comments / entities / links / HTML in card headers
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        for fam_label in ("**家族**", "_家族_", "`家族`", "***家族***", "家<!--x-->族", "家&#26063;", "[家族](x)"):
            write(
                c1,
                "# T1 格式化家族\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
                f"## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：{fam_label}：【Google】\n",
            )
            rc_f, out_f = run(line)
            check(rc_f == 1 and "[A017] ❌" in out_f and "同家族" in out_f, f"formatted family label {fam_label!r} must hard-block:\n{out_f}")

        for cname, hdr_line in (
            ("overlap_val", "> 产物类型：头***条*数字**　复核要求：可选　成品给谁看：对外"),
            ("overlap_lbl", "> 产***物*类型**：头条数字　复核要求：可选　成品给谁看：对外"),
            ("dup_overlap", "> 产物类型：格式整理　成品给谁看：内部　产***物*类型**：头条数字　复核要求：可选"),
            ("zw_comment", "> 产<!--x-->物类型：头条数字　复核要求：可选"),
            ("entity_lbl", "> 产物类&#22411;：头条数字　复核要求：可选"),
            ("link_lbl", "> [产物类型](x)：头条数字　复核要求：可选"),
            ("link_val", "> 产物类型：[头条数字](x)　复核要求：可选"),
            ("html_lbl", "> <u>产物类型</u>：头条数字　复核要求：可选"),
        ):
            write(
                c1,
                f"# T1 {cname}\n> 依赖：无\n{hdr_line}\n\n"
                "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
            )
            rc_h, out_h = run(line)
            check(rc_h == 1 and "[A017] ❌" in out_h, f"r4 header case {cname} must hard-block rc==1:\n{out_h}")

        # Intraword CJK underscores MUST remain literal (not over-normalized into 头条数字)
        hdr_uw = hl_mod.parse_card_header("# T1 词内下划线\n> 依赖：无\n> 产物类型：头_条_数字\n", "T1_词内下划线")
        check(hdr_uw.artifact_type == "头_条_数字", f"intraword CJK underscore must stay literal, got {hdr_uw.artifact_type!r}")

    # 3. Multiline link title, reference-style, shortcut reference, and unterminated malformed link (never hit decoy 线A)
    for case_name, link_body, expect_real in (
        ("multiline_title", "[sp](<01 线A/AGENTS.md>\n (标题))\n", True),
        ("reference_style", "[sp][r]\n\n[r]: <01 线A/AGENTS.md>\n", True),
        ("shortcut_ref", "[sp]\n\n[sp]: <01 线A/AGENTS.md>\n", True),
        ("unterminated_title", "[sp](<01 线A/AGENTS.md> (标题\n", False),
    ):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            real_l = root / "01 线A"
            decoy_l = root / "线A"
            for d in (real_l, decoy_l):
                write(d / "AGENTS.md", "# AGENTS\n> **Scope: line**\n## 3. 现在在哪\n- 2026-09-15：ok\n")
                write(d / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
            write(root / "AGENTS.md", f"# Root\n> **Scope: index**\n\n{link_body}")
            r_l = run_upg(root, "--all-lines", "--apply")
            if expect_real:
                check(
                    r_l.returncode == 0 and (real_l / "文档" / "协作规矩.md").is_file() and not (decoy_l / "文档" / "协作规矩.md").exists(),
                    f"root link case {case_name} must hit real line and never decoy:\n{r_l.stdout}\n{r_l.stderr}",
                )
            else:
                check(
                    not (decoy_l / "文档" / "协作规矩.md").exists() and not (real_l / "文档" / "协作规矩.md").exists(),
                    f"malformed link {case_name} must touch neither real nor decoy:\n{r_l.stdout}",
                )

    # 4. Strict legacy rules guard: parenthesized/copula definitions & bare 见 inside 复核意见 must STILL warn
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        for tricky_live in (
            "停止条件分两类（执行方跑完、复核报告出来），详见 `文档/协作规矩.md`。",
            "停止条件分两类为执行方跑完与复核报告出来，详见 `文档/协作规矩.md`。",
            "复核意见分两节（问题、建议），`文档/协作规矩.md` 有模板。",
        ):
            write(
                line / "文档" / "任务卡_README.md",
                f"# 索引\n\n> 卡面规矩见 `文档/协作规矩.md`。\n\n{tricky_live}\n\n## 任务卡清单\n\n"
                "<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n<!-- cards:end -->\n",
            )
            r_lv = run_upg(line)
            check("旧规矩未迁出" in r_lv.stdout and "规矩迁移：未做" in r_lv.stdout, f"tricky live rule must warn:\n{tricky_live}\n{r_lv.stdout}")

    # 5. Explicit positive/negative verb double-negation polarity matrix
    for phrase, exp in (
        ("不能不取消跨家族复核", (False, False)),
        ("不能不忽略跨家族复核", (False, False)),
        ("不能不省去跨家族复核", (False, False)),
        ("非得进行跨家族复核", (True, False)),
        ("不得放弃跨家族复核", (True, False)),
        ("不应放弃跨家族复核", (True, False)),
        ("非得跳过跨家族复核", (False, False)),
    ):
        got = checker_mod._eval_a017_clause_polarity(phrase)
        check(got == exp, f"r4 verb polarity mismatch for {phrase!r}: got {got}, expected {exp}")


def test_054_grill_interview_compat_and_legacy_054_upgrade() -> None:
    """0.5.4 revision: cross-tool Grill interview protocol checks, doc links/EOL hygiene, and self-contained legacy 0.5.4 zero-break + byte-level upgrade (single-line & --all-lines)."""
    upg_script = ASSETS_DIR / "upgrade.py"

    def run_upg(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(upg_script), str(target), "--skill-dir", str(ASSETS_DIR), "--today", TODAY, *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1. File existence, UTF-8 without BOM, pure LF, size limits, cross-tool neutrality, and relative links
    checked_rels = (
        "SKILL.md",
        "references/interview.md",
        "assets/协作规矩.md",
        "README.md",
        "README.en.md",
        "CHANGELOG.md",
    )
    texts: dict[str, str] = {}
    for rel in checked_rels:
        fp = REPO / rel
        check(fp.is_file(), f"required file missing: {rel}")
        raw = fp.read_bytes()
        check(not raw.startswith(b"\xef\xbb\xbf"), f"{rel} must be UTF-8 without BOM")
        check(b"\r\n" not in raw, f"{rel} must use pure LF (found CRLF)")
        texts[rel] = raw.decode("utf-8")

    check(len((REPO / "SKILL.md").read_bytes()) <= 15_000, "SKILL.md must stay <= 15000B")
    check(len((ASSETS_DIR / "协作规矩.md").read_bytes()) <= 16_000, "assets/协作规矩.md must stay <= 16000B")

    iv_txt = texts["references/interview.md"]
    check("/grill-me" not in iv_txt, "references/interview.md must not bind to /grill-me")
    for kw in (
        "Claude Code",
        "Codex",
        "Cursor",
        "Copilot",
        "ZCode",
        "Antigravity",
        "AskUserQuestion",
        "ask_question",
        "纯文本编号选项",
        "快路径",
        "逐题拷问",
        "一次只问 1 个关键决策",
    ):
        check(kw in iv_txt, f"references/interview.md missing cross-tool/protocol clause: {kw!r}")

    skill_txt = texts["SKILL.md"]
    check("/grill-me" not in skill_txt, "SKILL.md must not bind to /grill-me")
    for kw in ("references/interview.md", "先读后问（双轨）", "逐题拷问", "逐题对齐", "逐题拍板"):
        check(kw in skill_txt, f"SKILL.md missing interview integration clause: {kw!r}")

    rules_txt = texts["assets/协作规矩.md"]
    check("references/" not in rules_txt, "assets/协作规矩.md must remain 100% self-contained without references/ links")
    check("/grill-me" not in rules_txt, "assets/协作规矩.md must not bind to /grill-me")
    for kw in ("模糊需求与写死卡先逐题拍板", "一次 1 题＋推荐项", "纯文本编号选项", "不另建访谈文件"):
        check(kw in rules_txt, f"assets/协作规矩.md missing clause: {kw!r}")
    ok_rules, detail_rules = hl_mod.verify_rules_file(ASSETS_DIR / "协作规矩.md", "0.6.1")
    check(ok_rules and "v0.6.1" in detail_rules, f"assets/协作规矩.md verify_rules_file failed: {detail_rules}")

    for doc_rel in ("README.md", "README.en.md"):
        check("(references/interview.md)" in texts[doc_rel], f"{doc_rel} must link to references/interview.md")
    sec_061 = texts["CHANGELOG.md"].split("## 0.6.1", 1)[1].split("## 0.6.0", 1)[0]
    check("升级速览" in sec_061, "CHANGELOG.md 0.6.1 section must include 升级速览")
    sec_060 = texts["CHANGELOG.md"].split("## 0.6.0", 1)[1].split("## 0.5.4", 1)[0]
    check("升级速览" in sec_060, "CHANGELOG.md 0.6.0 section must include 升级速览")
    sec_054 = texts["CHANGELOG.md"].split("## 0.5.4", 1)[1].split("## 0.5.3", 1)[0]
    check("references/interview.md" in sec_054, "CHANGELOG.md 0.5.4 section must document references/interview.md")

    # 2. Construct a strictly self-contained legacy 0.5.4 协作规矩.md (v0.5.4 header + valid body sha256)
    legacy_lines = [ln for ln in rules_txt.splitlines() if "模糊需求与写死卡先逐题拍板" not in ln]
    check(len(legacy_lines) == len(rules_txt.splitlines()) - 1, "failed to derive legacy 0.5.4 rules body")
    legacy_rules_txt = hl_mod.stamp_rules_header("\n".join(legacy_lines) + "\n", "0.5.4")
    legacy_rules_bytes = legacy_rules_txt.encode("utf-8")
    current_rules_bytes = (ASSETS_DIR / "协作规矩.md").read_bytes()
    check(legacy_rules_bytes != current_rules_bytes, "legacy 0.5.4 rules bytes must differ from current 0.6.1 bytes")
    legacy_sha = hl_mod.compute_rules_body_sha256(legacy_rules_txt)
    current_sha = hl_mod.compute_rules_body_sha256(rules_txt)
    check(legacy_sha != current_sha, "legacy 0.5.4 and current 0.6.1 rules body sha256 must differ")

    def _install_current_scripts(target_dir: Path) -> None:
        for fn in ("handoff_lib.py", "check_handoff.py", "archive_status.py", "sync_board.py", "upgrade.py", "fingerprint.py", "cloud_drop.py"):
            dst = target_dir / "scripts" / fn
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((ASSETS_DIR / fn).read_bytes())

    def _make_clean_line(line_dir: Path, *, with_scripts: bool = True) -> None:
        write(
            line_dir / "AGENTS.md",
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n> - **当前阶段**：初稿（2026-09-15）\n> - **下一步**：继续\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- 2026-09-15：初稿完成\n\n## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n<!-- board:start -->\n- [x] **T1 初稿** —— ✅已收口\n<!-- board:end -->\n\n"
            "## 5. 铁律 / 约定\n### 本项目例外\n- 无\n",
        )
        write(
            line_dir / "STATUS.md",
            "# STATUS\n\n## Handoff（2026-09-15，T1）\n"
            "- **谁做的**：工具 Antigravity / 模型 Gemini / 家族 Google；角色：主控\n"
            "- **改了什么**：初稿。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        write(line_dir / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n> 产物类型：格式整理　成品给谁看：内部\n\n## 进度回写\n- 状态：✅已收口\n")
        write(
            line_dir / "文档" / "任务卡_README.md",
            "# 任务卡目录索引\n\n> 卡面规矩见 `文档/协作规矩.md`。\n\n## 任务卡清单\n\n"
            "<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n"
            "| T1 | 初稿 | ✅已收口 | 无 | `任务卡/T1_初稿.md` |\n<!-- cards:end -->\n",
        )
        write(line_dir / "文档" / "关键数字.md", "# 关键数字\n")
        write(line_dir / "文档" / "对外名称对照.md", "# 对外名称对照\n")
        (line_dir / "文档" / "协作规矩.md").write_bytes(legacy_rules_bytes)
        if with_scripts:
            _install_current_scripts(line_dir)

    # 3. Single-line project: zero-break with 0.6.0 scripts (only expected A016 version advisory) + upgrade + idempotency
    with tempfile.TemporaryDirectory() as temp:
        line = Path(temp) / "single_proj"
        _make_clean_line(line, with_scripts=True)
        agents_before = (line / "AGENTS.md").read_bytes()
        status_before = (line / "STATUS.md").read_bytes()
        card_before = (line / "文档" / "任务卡" / "T1_初稿.md").read_bytes()

        # 3a. Before upgrade: rc==0, 0 failures, only expected [A016] ⚠️ version-upgrade advisory
        rc_pre, out_pre = run(line, "--scope", "line")
        pre_warns = [ln for ln in out_pre.splitlines() if "⚠️" in ln]
        check(
            rc_pre == 0
            and "❌" not in out_pre
            and len(pre_warns) == 1
            and "[A016] ⚠️" in pre_warns[0]
            and "版本低于脚本版本" in out_pre,
            f"legacy 0.5.4 project under 0.6.0 scripts must pass rc==0 with ONLY A016 version-upgrade advisory:\n{out_pre}",
        )

        # 3b. upgrade.py preview detects exact 1 change (协作规矩.md) without writing
        r_prev = run_upg(line)
        check(
            r_prev.returncode == 0
            and "文件变更（共 1 项）" in r_prev.stdout
            and "更新规矩文件 文档/协作规矩.md" in r_prev.stdout
            and (line / "文档" / "协作规矩.md").read_bytes() == legacy_rules_bytes,
            f"upgrade.py preview must detect legacy 0.5.4 协作规矩.md without writing:\n{r_prev.stdout}",
        )

        # 3c. upgrade.py --apply backs up legacy file, writes current v0.6.0 bytes, leaves protected files untouched
        r_app = run_upg(line, "--apply")
        bak_fp = line / "文档" / "_作废" / f"升级前_{TODAY}" / "文档" / "协作规矩.md"
        check(
            r_app.returncode == 0
            and bak_fp.is_file()
            and bak_fp.read_bytes() == legacy_rules_bytes
            and (line / "文档" / "协作规矩.md").read_bytes() == current_rules_bytes
            and (line / "AGENTS.md").read_bytes() == agents_before
            and (line / "STATUS.md").read_bytes() == status_before
            and (line / "文档" / "任务卡" / "T1_初稿.md").read_bytes() == card_before,
            f"upgrade.py --apply failed to backup/replace cleanly:\n{r_app.stdout}\n{r_app.stderr}",
        )

        # 3d. Second upgrade.py --apply is idempotent (0 pending writes)
        r_app2 = run_upg(line, "--apply")
        check(
            r_app2.returncode == 0 and "文件变更：0 项" in r_app2.stdout,
            f"second upgrade.py --apply must be idempotent (0 writes):\n{r_app2.stdout}",
        )

        # 3e. Post-upgrade check_handoff.py passes all checks with v0.6.1 & 0 warnings
        rc_post, out_post = run(line, "--scope", "line")
        check(
            rc_post == 0
            and "[A016] ✅" in out_post
            and "v0.6.1" in out_post
            and current_sha[:12] in out_post
            and "❌" not in out_post
            and "⚠️" not in out_post,
            f"post-upgrade single-line project must be completely green (v0.6.1, 0 warnings):\n{out_post}",
        )

    # 4. Multi-line --all-lines scenario: upgrades both lines from legacy 0.5.4 to current 0.6.0 without touching root index
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "multi_proj"
        line_a = root / "01_线A"
        line_b = root / "02_线B"
        _install_current_scripts(root)
        _make_clean_line(line_a, with_scripts=False)
        _make_clean_line(line_b, with_scripts=False)
        write(
            root / "AGENTS.md",
            "# AGENTS.md — 课题根索引\n\n> **Scope: index**。本文件只做跨线导航。\n\n"
            "## 线目录索引\n\n| 线 | 目录 | 入口 |\n|---|---|---|\n"
            "| 线A | `01_线A/` | [`01_线A/AGENTS.md`](01_线A/AGENTS.md) |\n"
            "| 线B | `02_线B/` | [`02_线B/AGENTS.md`](02_线B/AGENTS.md) |\n",
        )
        root_agents_before = (root / "AGENTS.md").read_bytes()

        # Pre-upgrade: root index passes and both legacy 0.5.4 lines have rc==0 with ONLY A016 version advisory
        rc_ri, out_ri = run(root, "--scope", "index")
        check(rc_ri == 0 and "❌" not in out_ri, f"multi-line root index pre-upgrade failed:\n{out_ri}")
        for ld in (line_a, line_b):
            rc_l, out_l = run(ld, "--scope", "line")
            l_warns = [ln for ln in out_l.splitlines() if "⚠️" in ln]
            check(
                rc_l == 0
                and "❌" not in out_l
                and len(l_warns) == 1
                and "[A016] ⚠️" in l_warns[0]
                and "版本低于脚本版本" in out_l,
                f"legacy line {ld.name} pre-upgrade must have rc==0 and ONLY A016 version advisory:\n{out_l}",
            )

        # Preview --all-lines detects 2 changes without writing
        r_mp = run_upg(root, "--all-lines")
        check(
            r_mp.returncode == 0
            and "累计文件变更 2 项" in r_mp.stdout
            and (line_a / "文档" / "协作规矩.md").read_bytes() == legacy_rules_bytes
            and (line_b / "文档" / "协作规矩.md").read_bytes() == legacy_rules_bytes,
            f"multi-line --all-lines preview failed:\n{r_mp.stdout}",
        )

        # Apply --all-lines upgrades both lines, preserves root AGENTS.md, never creates root 协作规矩.md
        r_ma = run_upg(root, "--all-lines", "--apply")
        check(
            r_ma.returncode == 0
            and "累计文件变更 2 项" in r_ma.stdout
            and (root / "AGENTS.md").read_bytes() == root_agents_before
            and not (root / "文档" / "协作规矩.md").exists(),
            f"multi-line --all-lines --apply failed or touched root:\n{r_ma.stdout}\n{r_ma.stderr}",
        )
        for ld in (line_a, line_b):
            bak_l = ld / "文档" / "_作废" / f"升级前_{TODAY}" / "文档" / "协作规矩.md"
            check(
                bak_l.is_file()
                and bak_l.read_bytes() == legacy_rules_bytes
                and (ld / "文档" / "协作规矩.md").read_bytes() == current_rules_bytes,
                f"multi-line upgrade did not backup/replace {ld.name} cleanly",
            )

        # Idempotent 2nd run
        r_ma2 = run_upg(root, "--all-lines", "--apply")
        check(
            r_ma2.returncode == 0 and "累计文件变更 0 项" in r_ma2.stdout and "全部已是最新状态" in r_ma2.stdout,
            f"multi-line second --all-lines --apply must be idempotent:\n{r_ma2.stdout}",
        )

        # Post-upgrade root index and both lines pass with v0.6.1 & 0 warnings
        rc_ri2, out_ri2 = run(root, "--scope", "index")
        check(rc_ri2 == 0 and "❌" not in out_ri2, f"multi-line root index post-upgrade failed:\n{out_ri2}")
        for ld in (line_a, line_b):
            rc_l2, out_l2 = run(ld, "--scope", "line")
            check(
                rc_l2 == 0
                and "[A016] ✅" in out_l2
                and "v0.6.1" in out_l2
                and current_sha[:12] in out_l2
                and "❌" not in out_l2
                and "⚠️" not in out_l2,
                f"multi-line {ld.name} post-upgrade check failed:\n{out_l2}",
            )


# =====================================================================
# 0.6.0 Regression & Adversarial Tests
# =====================================================================


def test_060_builtin_and_custom_families() -> None:
    """0.6.0 (a): 5 new built-in families + handoff_config.json custom_families (positive, anti-spoofing, full-chain propagation, & 9-key config validation)."""
    import json as _json

    # 1. Built-in 14 families (including 5 new: MiniMax/Xiaomi/Mistral/Meta/Cohere)
    for fam in ("MiniMax", "Xiaomi", "Mistral", "Meta", "Cohere"):
        check(fam in hl_mod.CANONICAL_FAMILIES, f"CANONICAL_FAMILIES missing {fam}")
    check(len(hl_mod.CANONICAL_FAMILIES) == 14, f"expected 14 canonical families, got {len(hl_mod.CANONICAL_FAMILIES)}")

    for raw, exp in (
        ("MiniMax-M4", "MiniMax"),
        ("稀宇科技", "MiniMax"),
        ("海螺AI", "MiniMax"),
        ("hailuo-pro", "MiniMax"),
        ("abab6.5-chat", "MiniMax"),
        ("Xiaomi", "Xiaomi"),
        ("MiMo-7B", "Xiaomi"),
        ("小米大模型", "Xiaomi"),
        ("mistral-large", "Mistral"),
        ("Mixtral-8x22B", "Mistral"),
        ("codestral-latest", "Mistral"),
        ("pixtral-12b", "Mistral"),
        ("ministral-8b", "Mistral"),
        ("meta-llama-3.3", "Meta"),
        ("Meta", "Meta"),
        ("Llama-4-Maverick", "Meta"),
        ("Cohere", "Cohere"),
        ("command-r-plus", "Cohere"),
    ):
        got = hl_mod.normalize_family_name(raw)
        check(got == exp, f"normalize_family_name({raw!r}) -> {got!r}, expected {exp!r}")

    # 2. Direct custom_families API + anti-spoofing (UNKNOWN can NEVER be overridden; 0-valid-alias skipped; literal re.escape + ASCII boundaries)
    custom_ok = {
        "AcmeLab": ["acme-pro", "星辰大模型", "acme.pro"],
        "google": ["my-custom-gem"],  # normalizes to built-in Google
        "Evil": ["UNKNOWN", "未知", "不明"],  # 0 valid aliases -> skipped
        "UNKNOWN": ["sneaky-model"],  # forbidden canonical name -> skipped
        "Bad+Split": ["split-alias"],  # delimiter in canonical name -> skipped
    }
    check(hl_mod.normalize_family_name("acme-pro", custom_ok) == "AcmeLab", "custom alias must normalize to AcmeLab")
    check(hl_mod.normalize_family_name("星辰大模型-v2", custom_ok) == "AcmeLab", "CJK custom alias must match without ASCII boundary")
    check(hl_mod.normalize_family_name("acme.pro", custom_ok) == "AcmeLab", "regex metacharacters in custom alias must be escaped literally")
    check(hl_mod.normalize_family_name("acmeXpro", custom_ok) == "UNKNOWN", "dot in custom alias must be literal, not regex wildcard")
    check(hl_mod.normalize_family_name("my-custom-gem", custom_ok) == "Google", "built-in casefold key must normalize to Google")
    check(hl_mod.normalize_family_name("UNKNOWN", {"AcmeLab": ["UNKNOWN", "acme-pro"]}) == "UNKNOWN", "UNKNOWN must NEVER be overridden")
    check(hl_mod.normalize_family_name("未知", {"AcmeLab": ["未知", "acme-pro"]}) == "UNKNOWN", "未知 must NEVER be overridden")
    check(hl_mod.normalize_family_name("不明", {"AcmeLab": ["不明", "acme-pro"]}) == "UNKNOWN", "不明 must NEVER be overridden")
    check(hl_mod.normalize_family_name("Evil", custom_ok) == "UNKNOWN", "0-valid-alias family must never register even by canonical name")
    check(hl_mod.normalize_family_name("sneaky-model", custom_ok) == "UNKNOWN", "UNKNOWN canonical key must be ignored")
    check(hl_mod.normalize_family_name("split-alias", custom_ok) == "UNKNOWN", "delimiter canonical key must be ignored")
    # ASCII boundary checks
    check(hl_mod.normalize_family_name("notacme-pro", custom_ok) == "UNKNOWN", "ASCII left boundary must prevent substring spoofing")
    check(hl_mod.normalize_family_name("v10", {"NumLab": ["v1"]}) == "UNKNOWN", "ASCII digit right boundary must prevent v1 matching v10")
    check(hl_mod.normalize_family_name("v1-beta", {"NumLab": ["v1"]}) == "NumLab", "ASCII digit boundary must allow hyphenated v1-beta")

    # 3. Config loading & validation for all 4 new keys + 9-key unknown-key warning
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))

        # 3a. Valid + invalid mixed config entries
        (line / "handoff_config.json").write_text(
            _json.dumps(
                {
                    "custom_families": {
                        "AcmeLab": ["acme-pro", "UNKNOWN", "未知", "", "【待填】", 123],
                        "google": ["my-gem-ext"],
                        "Evil": ["UNKNOWN", "未知"],
                        "EmptyLab": [],
                        "UNKNOWN": ["x"],
                        "未知": ["y"],
                        "Bad+Name": ["z"],
                        "   ": ["w"],
                    },
                    "archived_cards_dir": "文档/任务卡",  # invalid: equals cards_dir -> fallback
                    "board_recent_closed": True,  # invalid bool -> fallback 0
                    "a002_ignore_globs": ["scripts\\legacy\\**\\*.py", "/abs/*.py", "C:/win/*.py", "../up/*.py", ""],
                    "extra_unknown_key": 1,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cfg = hl_mod.load_handoff_config(line)
        check(cfg.custom_families == {"AcmeLab": ["acme-pro"], "Google": ["my-gem-ext"]}, f"unexpected custom_families: {cfg.custom_families}")
        check(cfg.archived_cards_dir == "文档/任务卡/_归档", f"same-as-cards_dir must fallback, got {cfg.archived_cards_dir!r}")
        check(cfg.board_recent_closed == 0, f"bool board_recent_closed must fallback to 0, got {cfg.board_recent_closed!r}")
        check(cfg.a002_ignore_globs == ("scripts/legacy/**/*.py",), f"normalized globs mismatch: {cfg.a002_ignore_globs}")
        joined_w = "\n".join(cfg.warnings)
        for key_name in ("custom_families", "archived_cards_dir", "board_recent_closed", "a002_ignore_globs"):
            check(key_name in joined_w, f"warnings must mention {key_name}:\n{joined_w}")
        check("0 条" in joined_w and "Evil" in joined_w and "EmptyLab" in joined_w, f"0-valid-alias warning missing:\n{joined_w}")

        # 3b. End-to-end A017 with built-in new families, custom_families, and member snapshots
        (line / "handoff_config.json").write_text(
            _json.dumps({"custom_families": {"AcmeLab": ["acme-pro"], "google": ["my-gem-ext"]}}, ensure_ascii=False),
            encoding="utf-8",
        )
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"
        snap_fp = line / "runs" / "T1" / "members.json"
        snap_fp.parent.mkdir(parents=True, exist_ok=True)
        snap_fp.write_text(
            _json.dumps(
                {
                    "coordinator_model": "MiniMax-M4",
                    "members": [
                        {"name": "w1", "model": "acme-pro", "family": ""},
                        {"name": "w2", "model": "MiMo-7B", "family": ""},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # Declared MiniMax + AcmeLab + Xiaomi vs Reviewer Cohere -> PASS
        write(
            c1,
            "# T1 家族全链路\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：模型【MiniMax-M4 + acme-pro + MiMo-7B】｜家族：【MiniMax+AcmeLab+Xiaomi】｜成员快照：runs/T1/members.json\n"
            "- 复核方：模型【command-r-plus】｜家族：【Cohere】\n",
        )
        rc_ok, out_ok = run(line)
        check(rc_ok == 0 and "[A017] ✅" in out_ok, f"new built-in + custom family + snapshot superset must pass A017:\n{out_ok}")

        # Under-reporting custom family AcmeLab from snapshot -> HARD FAIL rc==1
        write(
            c1,
            "# T1 漏报自定义家族\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【MiniMax+Xiaomi】｜成员快照：runs/T1/members.json\n"
            "- 复核方：家族：【Mistral】\n",
        )
        rc_under, out_under = run(line)
        check(rc_under == 1 and "[A017] ❌" in out_under and "AcmeLab" in out_under and "漏报" in out_under,
              f"under-reported custom family from snapshot must hard-block A017:\n{out_under}")

        # Built-in alias extension catches same-family overlap (my-gem-ext -> Google vs Gemini -> Google) -> HARD FAIL rc==1
        write(
            c1,
            "# T1 内置扩展同家族\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【my-gem-ext】\n"
            "- 复核方：家族：【Gemini】\n",
        )
        rc_same, out_same = run(line)
        check(rc_same == 1 and "[A017] ❌" in out_same and "同家族" in out_same and "Google" in out_same,
              f"extended built-in Google alias vs Gemini must hard-block A017:\n{out_same}")


def test_060_multiline_reviewer_records() -> None:
    """0.6.0 (b): Native multi-line reviewer records (union, UNKNOWN/overlap hard-fail, anti-spoofing, per-line A009, & --role reviewer identity)."""
    # 1. Union across labeled multi-line rows & anti-spoofing
    card_union = (
        "# T1 多轮复核\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
        "## 进度回写\n"
        "- 状态：✅已收口\n"
        "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
        "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
        "- 复核方（二审）：工具【CLI】/ 模型【DeepSeek-V4】/ 家族【DeepSeek】\n"
        "- 复核方(R2)：工具【CLI】/ 模型【MiniMax-M4】/ 家族【MiniMax】\n"
        "- **复核方（复验）**：工具【CLI】/ 模型【Claude】/ 家族【Anthropic】\n"
        "- 复核方案：工具【假】/ 模型【GPT】/ 家族【OpenAI】\n"
        "- 复核方式：工具【假】/ 模型【Qwen】/ 家族【Alibaba】\n"
        "  - 复核方（缩进子项）：家族【xAI】\n"
        "> - 复核方（引用块）：家族【Meta】\n"
        "<!-- - 复核方（注释）：家族【Mistral】 -->\n"
        "```markdown\n- 复核方（代码块）：家族【Cohere】\n```\n\n"
        "## 其他节\n"
        "- 复核方（节外）：家族【Cognition】\n"
    )
    fams = hl_mod.extract_card_role_families(card_union, "reviewer")
    check(
        fams == {"GLM", "DeepSeek", "MiniMax", "Anthropic"},
        f"multi-line reviewer union must include only valid in-section top-level rows, got {fams}",
    )

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"
        c2 = line / "文档" / "任务卡" / "T2_方法.md"

        # 2. End-to-end A017 with multi-line reviewers: disjoint PASS, overlap FAIL, UNKNOWN FAIL, placeholder ignored
        write(c1, card_union)
        rc_ok, out_ok = run(line)
        check(rc_ok == 0 and "[A017] ✅" in out_ok, f"disjoint multi-line reviewers must pass A017:\n{out_ok}")

        # Overlap on R2 -> HARD FAIL rc==1
        write(
            c1,
            "# T1 二审同家族\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：工具【CLI】/ 模型【Gemini-Pro】/ 家族【Google】\n",
        )
        rc_ov, out_ov = run(line)
        check(rc_ov == 1 and "[A017] ❌" in out_ov and "同家族" in out_ov, f"multi-line reviewer overlap on R2 must hard-block:\n{out_ov}")

        # UNKNOWN on R2 -> HARD FAIL rc==1
        write(
            c1,
            "# T1 二审未知\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方(R2)：工具【CLI】/ 模型【未知】/ 家族【UNKNOWN】\n",
        )
        rc_unk, out_unk = run(line)
        check(rc_unk == 1 and "[A017] ❌" in out_unk and "UNKNOWN" in out_unk, f"multi-line reviewer UNKNOWN on R2 must hard-block:\n{out_unk}")

        # R1 filled + R2 untouched placeholder -> A017 PASS
        write(
            c1,
            "# T1 二审占位\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：待触发\n",
        )
        rc_ph, out_ph = run(line)
        check(rc_ph == 0 and "[A017] ✅" in out_ph, f"placeholder R2 row alongside valid R1 must pass A017:\n{out_ph}")

        # 3. Per-line A009 <= 400 chars: two 300-char rows PASS; one 420-char row WARN; bare top-level >400 WARN
        row1 = "- 复核方（一审）：" + "甲" * (300 - len("- 复核方（一审）："))
        row2 = "- 复核方（二审）：" + "乙" * (300 - len("- 复核方（二审）："))
        write(
            c2,
            f"# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🟡待复核\n{row1}\n{row2}\n\n"
            "## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc_a9_ok, out_a9_ok = run(line)
        check(rc_a9_ok == 0 and "[A009] ✅" in out_a9_ok, f"two 300-char reviewer rows must pass A009:\n{out_a9_ok}")

        row2_long = "- 复核方（二审）：" + "乙" * (420 - len("- 复核方（二审）："))
        write(
            c2,
            f"# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🟡待复核\n{row1}\n{row2_long}\n\n"
            "## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc_a9_bad, out_a9_bad = run(line)
        check(
            rc_a9_bad == 0 and "[A009] ⚠️" in out_a9_bad and "复核方（二审）" in out_a9_bad and "420 字" in out_a9_bad,
            f"420-char multi-line reviewer row must warn A009 with full label:\n{out_a9_bad}",
        )

        # Bare (non-bullet) top-level row > 400 chars must also be caught by A009
        bare_long = "复核方（一审）：" + "丙" * (410 - len("复核方（一审）："))
        write(
            c2,
            f"# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🟡待复核\n{bare_long}\n\n"
            "## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc_bare, out_bare = run(line)
        check(rc_bare == 0 and "[A009] ⚠️" in out_bare and "410 字" in out_bare, f"bare >400-char reviewer row must not bypass A009:\n{out_bare}")

        # 4. --role reviewer identity check on multi-line cards
        write(
            line / "STATUS.md",
            f"# STATUS\n\n## Handoff（{TODAY}，T2 复核）\n"
            "- **谁做的**：工具 CLI / 模型 GLM-5.3 / 家族 智谱；角色：复核方\n"
            "- **改了什么**：完成复核。\n- **怎么验证的**：独立重算通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        # 4a. R1 filled + R2 pure placeholder -> PASS
        write(
            c2,
            "# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🔵待收口\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】；结论：PASS\n"
            "- 复核方（二审）：待触发\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc_r1, out_r1 = run(line, "--role", "reviewer", "--card", "T2")
        check(rc_r1 == 0 and "[A007] ✅" in out_r1, f"filled R1 + placeholder R2 must pass --role reviewer:\n{out_r1}")

        # 4b. R1 filled + R2 partial (missing 模型/家族) -> FAIL
        write(
            c2,
            "# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🔵待收口\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：工具【CLI】/ 模型【】/ 家族【】\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n",
        )
        rc_r2, out_r2 = run(line, "--role", "reviewer", "--card", "T2")
        check(rc_r2 == 1 and "[A007] ❌" in out_r2, f"partial R2 reviewer row must fail --role reviewer:\n{out_r2}")

        # 4c. 0 reviewer rows -> FAIL '缺少“复核方”行'
        write(
            c2,
            "# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🔵待收口\n- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n",
        )
        rc_r0, out_r0 = run(line, "--role", "reviewer", "--card", "T2")
        check(rc_r0 == 1 and "[A007] ❌" in out_r0 and "缺少“复核方”行" in out_r0, f"missing reviewer row must fail --role reviewer:\n{out_r0}")


def test_060_cold_hot_tiering_and_a002_globs() -> None:
    """0.6.0 (c): --archive-cards, --split-decisions, sync_board --recent-closed, --include-archived, and a002_ignore_globs."""
    import json as _json

    sb_script = ASSETS_DIR / "sync_board.py"

    def run_sb(target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(sb_script), str(target), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )

    # 1. archive_status.py --archive-cards (safety invariant on ALL non-closed states, dry-run, collision skip, idempotency)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        cards_dir = line / "文档" / "任务卡"
        # 8 closed cards (dated 09-01..09-08)
        for i in range(1, 9):
            st = "🗄️作废" if i == 2 else "✅已收口"
            write(
                cards_dir / f"T{i}_旧任务{i}.md",
                f"# T{i} 旧任务{i}\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：{st}\n- 主控收口：2026-09-{i:02d} 收口\n",
            )
        # All 8 non-closed states that MUST NEVER be moved
        non_closed_specs = [
            ("T20_可派.md", "- 状态：⬜可派"),
            ("T21_执行中.md", "- 状态：⏳执行中"),
            ("T22_待复核.md", "- 状态：🟡待复核"),
            ("T23_待收口.md", "- 状态：🔵待收口"),
            ("T24_退回.md", "- 状态：⛔退回"),
            ("T25_待裁定.md", "- 状态：🟠待裁定"),
            ("T26_暂缓.md", "- 状态：⏸️暂缓"),
            ("T27_无状态.md", "- 执行方：未填状态行"),
        ]
        for fname, st_line in non_closed_specs:
            write(cards_dir / fname, f"# {fname.split('_')[0]} 非收口\n> 依赖：无\n\n## 进度回写\n{st_line}\n\n## 📋 执行方提示词\n```text\n做\n```\n\n## 📋 复核方提示词\n```text\n核\n```\n")

        # Invalid --keep-closed < 0 -> rc==2
        rc_neg, _, _ = run_archiver(line, "--archive-cards", "--keep-closed", "-1")
        check(rc_neg == 2, f"--keep-closed -1 must exit 2, got {rc_neg}")

        # Dry-run moves 0 files
        rc_dry, out_dry, _ = run_archiver(line, "--archive-cards", "--keep-closed", "3", "--dry-run")
        check(rc_dry == 0 and "[DRY-RUN]" in out_dry and "将移动 5 张" in out_dry, f"dry-run archive-cards mismatch:\n{out_dry}")
        check(not (cards_dir / "_归档").exists(), "dry-run must not create _归档 dir")

        # Real run: moves T1..T5, keeps T6..T8 + all 8 non-closed cards, writes 归档索引.md
        rc_mv, out_mv, _ = run_archiver(line, "--archive-cards", "--keep-closed", "3")
        check(rc_mv == 0 and "已移动 5 张" in out_mv, f"archive-cards failed:\n{out_mv}")
        arch_dir = cards_dir / "_归档"
        for i in range(1, 6):
            check((arch_dir / f"T{i}_旧任务{i}.md").is_file() and not (cards_dir / f"T{i}_旧任务{i}.md").exists(), f"T{i} must be archived")
        for i in range(6, 9):
            check((cards_dir / f"T{i}_旧任务{i}.md").is_file(), f"newest closed T{i} must stay in hot dir")
        for fname, _ in non_closed_specs:
            check((cards_dir / fname).is_file() and not (arch_dir / fname).exists(), f"non-closed card {fname} must NEVER be archived")
        idx_fp = arch_dir / "归档索引.md"
        check(idx_fp.is_file(), "归档索引.md must be created")
        idx_txt = idx_fp.read_text(encoding="utf-8")
        check("共归档 5 张" in idx_txt and "| T1 |" in idx_txt and "| T5 |" in idx_txt, f"归档索引.md content unexpected:\n{idx_txt}")

        # Idempotent 2nd run
        idx_before = idx_fp.read_bytes()
        rc_mv2, out_mv2, _ = run_archiver(line, "--archive-cards", "--keep-closed", "3")
        check(rc_mv2 == 0 and "已是最新" in out_mv2 and idx_fp.read_bytes() == idx_before, f"2nd archive-cards run must be idempotent:\n{out_mv2}")

        # Filename collision protection: never overwrite existing archived file
        orig_t1_bytes = (arch_dir / "T1_旧任务1.md").read_bytes()
        write(cards_dir / "T1_旧任务1.md", "# T1 冲突新版\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n- 主控收口：2026-09-01\n")
        rc_col, _, err_col = run_archiver(line, "--archive-cards", "--keep-closed", "0")
        check(
            rc_col == 0
            and "跳过以避免覆盖" in err_col
            and (arch_dir / "T1_旧任务1.md").read_bytes() == orig_t1_bytes
            and (cards_dir / "T1_旧任务1.md").is_file(),
            f"collision must warn and never overwrite archived file:\nstderr={err_col}",
        )

    # 2. archive_status.py --split-decisions (from AGENTS.md §3.5 AND from 决策登记表_全文.md)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "关键数字.md", "# 关键数字\n")
        write(line / "文档" / "对外名称对照.md", "# 对外名称对照\n")
        dec_rows = []
        for i in range(1, 13):
            if i == 1:
                dec_rows.append(f"| D-{i:02d} | SUPERSEDED | 旧方案{i} | 旧值{i} | 2026-09-01 | -- | D-02 |")
            elif i == 2:
                dec_rows.append(f"| D-{i:02d} | ACTIVE | 新方案{i} | 新值{i} | 2026-09-02 | D-01 | -- |")
            else:
                dec_rows.append(f"| D-{i:02d} | ACTIVE | 方案{i} | 口径{i} | 2026-09-{min(i, 15):02d} | -- | -- |")
        ag_text = (
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n> - **当前阶段**：分卷（2026-09-15）\n> - **下一步**：推进\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- 2026-09-15：完成\n\n"
            "## 3.5 决策登记表\n"
            "| ID | 状态 | 决策 | 取值/口径 | 日期 | 取代了谁 | 被谁取代 |\n"
            "|---|---|---|---|---|---|---|\n"
            + "\n".join(dec_rows)
            + "\n\n## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(line / "AGENTS.md", ag_text)
        ag_before_bytes = (line / "AGENTS.md").read_bytes()

        # Invalid --decisions-per-volume < 1 -> rc==2
        rc_bad_dpv, _, _ = run_archiver(line, "--split-decisions", "--decisions-per-volume", "0")
        check(rc_bad_dpv == 2, f"--decisions-per-volume 0 must exit 2, got {rc_bad_dpv}")

        # Dry-run from AGENTS.md §3.5
        rc_sd_dry, out_sd_dry, _ = run_archiver(line, "--split-decisions", "--decisions-per-volume", "5", "--dry-run")
        check(rc_sd_dry == 0 and "[DRY-RUN]" in out_sd_dry and "3 卷" in out_sd_dry, f"split-decisions dry-run mismatch:\n{out_sd_dry}")
        check((line / "AGENTS.md").read_bytes() == ag_before_bytes, "dry-run must not modify AGENTS.md")

        # Real split from AGENTS.md §3.5
        rc_sd, out_sd, _ = run_archiver(line, "--split-decisions", "--decisions-per-volume", "5")
        check(rc_sd == 0 and "已拆分 12 条决策" in out_sd and "3 卷" in out_sd, f"split-decisions failed:\n{out_sd}")
        dec_dir = line / "文档" / "决策记录"
        for v in ("01", "02", "03"):
            check((dec_dir / f"决策登记表_第{v}卷.md").is_file(), f"volume {v} must exist")
        act_idx = (dec_dir / "决策登记表_活跃索引.md").read_text(encoding="utf-8")
        check(
            "## 分卷目录" in act_idx
            and "## 当前有效决策（ACTIVE）" in act_idx
            and "| D-02 |" in act_idx
            and "| D-12 |" in act_idx
            and "| D-01 |" not in act_idx.split("## 当前有效决策（ACTIVE）", 1)[1],
            f"活跃索引 must list only ACTIVE rows in ACTIVE table:\n{act_idx}",
        )
        ag_after_bytes = (line / "AGENTS.md").read_bytes()
        check(len(ag_after_bytes) < len(ag_before_bytes), "AGENTS.md must shrink after --split-decisions")
        rc_chk, out_chk = run(line)
        check(rc_chk == 0 and "[A001] ✅" in out_chk and "[A013] ✅" in out_chk, f"post-split AGENTS must pass A001 & A013:\n{out_chk}")

        # Idempotent 2nd run on AGENTS.md
        rc_sd2, out_sd2, _ = run_archiver(line, "--split-decisions", "--decisions-per-volume", "5")
        check(rc_sd2 == 0 and "跳过" in out_sd2 and (line / "AGENTS.md").read_bytes() == ag_after_bytes, f"2nd split-decisions must be idempotent:\n{out_sd2}")

        # Source 2: split from 决策登记表_全文.md (preserves full file & does not touch AGENTS.md)
        full_fp = dec_dir / "决策登记表_全文.md"
        full_txt = (
            "# 决策登记表全文\n\n"
            "| ID | 状态 | 决策 | 取值/口径 | 日期 |\n"
            "|---|---|---|---|---|\n"
            + "\n".join(f"| D-{i:02d} | ACTIVE | 全文决策{i} | 值{i} | 2026-09-10 |" for i in range(1, 8))
            + "\n"
        )
        write(full_fp, full_txt)
        full_bytes = full_fp.read_bytes()
        rc_full, out_full, _ = run_archiver(line, "--split-decisions", "--decisions-per-volume", "3")
        check(
            rc_full == 0
            and "决策登记表_全文.md" in out_full
            and "3 卷" in out_full
            and full_fp.read_bytes() == full_bytes
            and (line / "AGENTS.md").read_bytes() == ag_after_bytes,
            f"split from 决策登记表_全文.md failed or touched AGENTS.md:\n{out_full}",
        )

    # 3. sync_board.py --recent-closed + A007 + check_handoff --include-archived + a002_ignore_globs
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "关键数字.md", "# 关键数字\n")
        write(line / "文档" / "对外名称对照.md", "# 对外名称对照\n")
        write(
            line / "STATUS.md",
            f"# STATUS\n\n## Handoff（{TODAY}，冷热同步）\n"
            "- **谁做的**：主控\n- **改了什么**：归档旧卡并同步看板。\n- **怎么验证的**：脚本全绿。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        write(
            line / "AGENTS.md",
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n> - **当前阶段**：冷热分层（2026-09-15）\n> - **下一步**：推进 T20\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- 2026-09-15：归档完成\n\n## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n<!-- board:start -->\n<!-- board:end -->\n",
        )
        write(
            line / "文档" / "任务卡_README.md",
            "# 任务卡目录索引\n\n> 卡面规矩见 `文档/协作规矩.md`。\n\n## 任务卡清单\n\n"
            "<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n<!-- cards:end -->\n",
        )
        cards_dir = line / "文档" / "任务卡"
        arch_dir = cards_dir / "_归档"
        # 5 hot closed cards + 2 active cards
        for i in range(5, 10):
            write(cards_dir / f"T{i}_已收口{i}.md", f"# T{i} 已收口{i}\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：✅已收口\n")
        for i in (20, 21):
            write(cards_dir / f"T{i}_活跃{i}.md", f"# T{i} 活跃{i}\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n")
        # 4 archived closed cards (T1 has an intentional A017 same-family violation to test default skip vs --include-archived!)
        write(
            arch_dir / "T1_历史头条.md",
            "# T1 历史头条\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n- 执行方：家族：【Google】\n- 复核方：家族：【Google】\n",
        )
        for i in range(2, 5):
            write(arch_dir / f"T{i}_历史{i}.md", f"# T{i} 历史{i}\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：✅已收口\n")
        # Historical review report for archived card T2 lacking trailing PASS/NEEDS_FIX (in 文档/)
        write(line / "文档" / "T2_复核_旧模型_2026-08-01.md", "# T2 旧复核\n结论：通过，无单独末行。\n")

        # Configure board_recent_closed=2 and a002_ignore_globs
        (line / "handoff_config.json").write_text(
            _json.dumps({"board_recent_closed": 2, "a002_ignore_globs": ["scripts/legacy/**/*.py"]}, ensure_ascii=False),
            encoding="utf-8",
        )
        # Scripts for a002_ignore_globs test
        write(line / "scripts" / "main.py", "ZONES = ['A', 'B']\n")
        write(line / "scripts" / "active.py", "ZONES = ['A', 'B']\n")
        write(line / "scripts" / "legacy" / "top.py", "ZONES = ['A', 'X']\n")
        write(line / "scripts" / "legacy" / "sub" / "old.py", "ZONES = ['A', 'Y']\n")

        # Invalid --recent-closed < 0 -> rc==2
        r_neg_rc = run_sb(line, "--recent-closed", "-1")
        check(r_neg_rc.returncode == 2, f"--recent-closed -1 must exit 2, got {r_neg_rc.returncode}")

        # CLI precedence over config: --recent-closed 1 keeps 1 hot closed, folds 4 hot overflow + 4 archived = 8
        r_cli1 = run_sb(line, "--recent-closed", "1")
        check(r_cli1.returncode == 0, f"sync_board --recent-closed 1 failed:\n{r_cli1.stdout}\n{r_cli1.stderr}")
        ag1 = (line / "AGENTS.md").read_text(encoding="utf-8")
        check("共 8 张" in ag1 and "T9 已收口9" in ag1 and "T8 已收口8" not in ag1 and "T20 活跃20" in ag1, f"CLI --recent-closed 1 folding mismatch:\n{ag1}")

        # Sync with config board_recent_closed=2: folds 3 hot overflow + 4 archived = 7
        r_cfg = run_sb(line)
        check(r_cfg.returncode == 0, f"sync_board with cfg.board_recent_closed=2 failed:\n{r_cfg.stdout}\n{r_cfg.stderr}")
        ag2 = (line / "AGENTS.md").read_text(encoding="utf-8")
        idx2 = (line / "文档" / "任务卡_README.md").read_text(encoding="utf-8")
        check("共 7 张" in ag2 and "T8 已收口8" in ag2 and "T9 已收口9" in ag2 and "T7 已收口7" not in ag2, f"config board_recent_closed=2 mismatch:\n{ag2}")
        check("| 归档汇总 |" in idx2 and "共 7 张" in idx2, f"index summary row missing:\n{idx2}")

        # Re-run sync_board and --check: 0 noisy notices about 归档汇总, rc==0
        r_re = run_sb(line)
        check(r_re.returncode == 0 and "归档汇总" not in r_re.stdout and "归档汇总" not in r_re.stderr, f"归档汇总 must not emit noisy notices:\n{r_re.stdout}\n{r_re.stderr}")
        r_chk_sb = run_sb(line, "--check")
        check(r_chk_sb.returncode == 0, f"sync_board --check must pass:\n{r_chk_sb.stdout}\n{r_chk_sb.stderr}")

        # Default check_handoff: skips archived T1 A017, skips archived T2 old review A012, A002 ignores legacy globs, A007 passes -> 0 failures, 0 warnings!
        rc_def, out_def = run(line)
        check(
            rc_def == 0
            and "[A002] ✅" in out_def
            and "[A007] ✅" in out_def
            and "[A012] ✅" in out_def
            and "[A017] ✅" in out_def
            and "❌" not in out_def
            and "⚠️" not in out_def,
            f"default check_handoff with cold/hot tiering & a002_ignore_globs must be 100% green:\n{out_def}",
        )

        # check_handoff --include-archived: surfaces BOTH archived T1 A017 hard-fail AND archived T2 old review A012 warning!
        rc_inc, out_inc = run(line, "--include-archived")
        check(
            rc_inc == 1
            and "[A017] ❌" in out_inc
            and "T1" in out_inc
            and "[A012] ⚠️" in out_inc
            and "T2_复核_旧模型_2026-08-01.md" in out_inc,
            f"--include-archived must audit archived T1 A017 and archived T2 review A012:\n{out_inc}",
        )

        # Unignored script drift MUST still be caught by A002
        write(line / "scripts" / "active.py", "ZONES = ['A', 'D']\n")
        rc_dr, out_dr = run(line)
        check(
            rc_dr == 0 and "[A002] ⚠️" in out_dr and "ZONES" in out_dr and "legacy" not in out_dr,
            f"A002 must still catch drift in unignored scripts/active.py:\n{out_dr}",
        )


def test_060_template_rules_docs_and_hygiene() -> None:
    """0.6.0 (d): Card template ordering, rules/SKILL byte limits & clauses, zero ~/.mirasim & private paths in assets/*.py, and upgrade.py guards."""
    # 1. assets/任务卡_模板.md: ## 主控在立项前看过什么 AFTER all ## 🔒 and BEFORE ## 📋 执行方派发提示词
    tpl_txt = (ASSETS_DIR / "任务卡_模板.md").read_text(encoding="utf-8")
    pos_looked = tpl_txt.find("## 主控在立项前看过什么")
    pos_exec_prompt = tpl_txt.find("## 📋 执行方派发提示词")
    lock_positions = [m.start() for m in re.finditer(r"(?m)^## 🔒", tpl_txt)]
    check(pos_looked > 0 and pos_exec_prompt > 0 and len(lock_positions) >= 2, "template headings missing")
    check(
        all(pos_looked > lp for lp in lock_positions) and pos_looked < pos_exec_prompt,
        f"## 主控在立项前看过什么 ({pos_looked}) must appear after all ## 🔒 ({lock_positions}) and before ## 📋 执行方派发提示词 ({pos_exec_prompt})",
    )

    # 2. assets/协作规矩.md <= 16,000 B, v0.6.0, --verify-rules PASS, zero references/, v0.6.0 clauses
    rules_bytes = (ASSETS_DIR / "协作规矩.md").read_bytes()
    check(len(rules_bytes) <= 16_000, f"assets/协作规矩.md exceeded 16000B: {len(rules_bytes)}B")
    rules_txt = rules_bytes.decode("utf-8")
    check("references/" not in rules_txt, "assets/协作规矩.md must have zero references/ links")
    for kw in ("复核方（一审）", "*_r1_frozen.json", "严禁截断或覆写历史交接段", "R3+", "custom_families", "--archive-cards", "--split-decisions", "--recent-closed"):
        check(kw in rules_txt, f"assets/协作规矩.md missing v0.6.0 clause: {kw!r}")
    res_vr = subprocess.run(
        [sys.executable, "-B", str(HANDOFF_LIB), "--verify-rules", str(ASSETS_DIR / "协作规矩.md"), "--rules-version", "0.6.1"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
    )
    check(res_vr.returncode == 0 and "PASS" in res_vr.stdout and "v0.6.1" in res_vr.stdout, f"handoff_lib --verify-rules failed:\n{res_vr.stdout}\n{res_vr.stderr}")

    # 3. SKILL.md <= 15,000 B and documents v0.6.0 universal config & tiering commands
    skill_bytes = (REPO / "SKILL.md").read_bytes()
    check(len(skill_bytes) <= 15_000, f"SKILL.md exceeded 15000B: {len(skill_bytes)}B")
    skill_txt = skill_bytes.decode("utf-8")
    for kw in ("custom_families", "archived_cards_dir", "board_recent_closed", "a002_ignore_globs", "--archive-cards", "--split-decisions", "--recent-closed"):
        check(kw in skill_txt, f"SKILL.md missing v0.6.0 keyword: {kw!r}")

    # 4. All assets/*.py have ZERO ~/.mirasim / .mirasim refs, ZERO private paths, UTF-8 no-BOM, 0 CRLF
    private_res = (
        re.compile(r"[A-Za-z]:[/\\](?:Users|OneDrive)[/\\]", re.I),
        re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/"),
        re.compile(r"~/.mirasim|\.mirasim", re.I),
    )
    for py_fp in sorted(ASSETS_DIR.glob("*.py")):
        raw = py_fp.read_bytes()
        check(not raw.startswith(b"\xef\xbb\xbf"), f"{py_fp.name} has UTF-8 BOM")
        check(b"\r\n" not in raw, f"{py_fp.name} contains CRLF")
        txt = raw.decode("utf-8")
        for pat in private_res:
            m = pat.search(txt)
            if m is not None:
                check(False, f"assets/{py_fp.name} matched forbidden path/host pattern {pat.pattern!r}: {m.group(0)!r}")

    # 5. upgrade.py protects archived_cards_dir & suggests --split-decisions when AGENTS.md §3.5 overflows
    import upgrade as upg_mod  # noqa: E402

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        cfg = hl_mod.load_handoff_config(line)
        blocked = False
        try:
            upg_mod._assert_never_protected(line / cfg.archived_cards_dir / "T1.md", line, cfg)
        except RuntimeError:
            blocked = True
        check(blocked, "upgrade.py _assert_never_protected must block writes inside archived_cards_dir")

        base_ag = (line / "AGENTS.md").read_text(encoding="utf-8")
        big_tbl = "".join(f"| D-{i:03d} | {'长决策内容' * 40} |\n" for i in range(1, 140))
        write(line / "AGENTS.md", base_ag.replace("| ID | 决策 |\n|---|---|\n", "| ID | 决策 |\n|---|---|\n" + big_tbl))
        r_hint = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "upgrade.py"), str(line), "--skill-dir", str(ASSETS_DIR), "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_hint.returncode == 0 and "--split-decisions" in r_hint.stdout, f"upgrade.py §3.5 overflow hint must suggest --split-decisions:\n{r_hint.stdout}")


def test_060_r2_adversarial_fixes() -> None:
    """0.6.0 R2 adversarial fixes: custom boundaries/longest-match, forbidden/strip chars, built-in key/alias conflicts, check_handoff --recent-closed, multi-line reviewer per-row completeness, and archived_cards_dir ancestor/docs_dir guard."""
    import io as _io
    import json as _json
    from contextlib import redirect_stderr as _redirect_stderr
    from datetime import date as _date

    # 1. Custom family boundaries & longest-match anti-preemption
    custom_boundary = {"AcmeLab": ["acme-pro"]}
    check(hl_mod.normalize_family_name("acme-pro2", custom_boundary) == "UNKNOWN", "acme-pro must not match acme-pro2")
    check(hl_mod.normalize_family_name("acme-pro_x", custom_boundary) == "UNKNOWN", "acme-pro must not match acme-pro_x")
    check(hl_mod.normalize_family_name("acme-pro-v2", custom_boundary) == "AcmeLab", "acme-pro must match hyphenated acme-pro-v2")
    check(hl_mod.normalize_family_name("ACME2", {"ACME": ["acme-base"]}) == "UNKNOWN", "ACME must not match ACME2")
    check(hl_mod.normalize_family_name("ACME_x", {"ACME": ["acme-base"]}) == "UNKNOWN", "ACME must not match ACME_x")

    custom_preempt = {
        "ACME": ["acme-pro"],
        "ACME2": ["acme2-lite"],
        "ACME-Pro": ["acme-pro-ultra"],
        "星辰": ["xingchen-base"],
        "星辰大模型": ["xingchen-llm"],
    }
    check(hl_mod.normalize_family_name("ACME2", custom_preempt) == "ACME2", "ACME must not preempt ACME2")
    check(hl_mod.normalize_family_name("ACME2-chat", custom_preempt) == "ACME2", "ACME must not preempt ACME2-chat")
    check(hl_mod.normalize_family_name("ACME-Pro", custom_preempt) == "ACME-Pro", "exact canonical ACME-Pro must win over alias acme-pro")
    check(hl_mod.normalize_family_name("ACME-Pro-v3", custom_preempt) == "ACME-Pro", "longest token ACME-Pro must win over ACME")
    check(hl_mod.normalize_family_name("星辰大模型", custom_preempt) == "星辰大模型", "星辰 must not preempt 星辰大模型")
    check(hl_mod.normalize_family_name("星辰大模型-v2", custom_preempt) == "星辰大模型", "longest CJK token 星辰大模型 must win over 星辰")
    check(hl_mod.normalize_family_name("星辰-mini", custom_preempt) == "星辰", "星辰 must still match 星辰-mini")

    # 2. Rejected forbidden / leading-trailing stripped chars in keys & aliases with explicit warnings
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        bad_aliases = ["a|b", "acme(ai)", "c++.pro", ".acme", "acme.", "(a+)+$", ".*"]
        (line / "handoff_config.json").write_text(
            _json.dumps(
                {
                    "custom_families": {
                        "ValidLab": ["good.alias", *bad_aliases],
                        "AllBadLab": bad_aliases,
                        ".DotKey": ["ok-alias"],
                        "Key(Bad)": ["ok-alias"],
                        "Key.": ["ok-alias"],
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cfg_bad = hl_mod.load_handoff_config(line)
        check(cfg_bad.custom_families == {"ValidLab": ["good.alias"]}, f"only good.alias should survive, got {cfg_bad.custom_families}")
        w_txt = "\n".join(cfg_bad.warnings)
        for ba in bad_aliases:
            check(repr(ba) in w_txt, f"rejected alias {ba!r} must emit explicit warning:\n{w_txt}")
        check("AllBadLab" in w_txt and "0 条" in w_txt, f"0-valid-alias family must emit skipped warning:\n{w_txt}")
        for bk in (".DotKey", "Key(Bad)", "Key."):
            check(repr(bk) in w_txt, f"rejected key {bk!r} must emit explicit warning:\n{w_txt}")

        # 3. Built-in alias key normalization & compound/conflict rejection
        (line / "handoff_config.json").write_text(
            _json.dumps(
                {
                    "custom_families": {
                        "Gemini": ["my-gem-alias"],
                        "Claude": ["my-cld-alias"],
                        "GPT": ["my-gpt-alias"],
                        "智谱": ["my-zhipu-alias"],
                        "Qwen": ["my-qwen-alias"],
                        "Meta-Internal": ["meta-priv"],
                        "Qwen-Fine": ["qwen-priv"],
                        "GPT-4o": ["gpt-priv"],
                        "AcmeLab": ["gemini-fork"],
                        "MiniMax": ["minimax-m4-private"],
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cfg_bi = hl_mod.load_handoff_config(line)
        check(
            cfg_bi.custom_families
            == {
                "Google": ["my-gem-alias"],
                "Anthropic": ["my-cld-alias"],
                "OpenAI": ["my-gpt-alias"],
                "GLM": ["my-zhipu-alias"],
                "Alibaba": ["my-qwen-alias"],
                "MiniMax": ["minimax-m4-private"],
            },
            f"built-in normalization & conflict filtering mismatch: {cfg_bi.custom_families}",
        )
        w_bi = "\n".join(cfg_bi.warnings)
        for norm_key in ("'Gemini'", "'Claude'", "'GPT'", "'智谱'", "'Qwen'"):
            check(norm_key in w_bi and "已规范化为内置家族" in w_bi, f"built-in alias key {norm_key} must emit normalization warning:\n{w_bi}")
        for rej_key in ("'Meta-Internal'", "'Qwen-Fine'", "'GPT-4o'"):
            check(rej_key in w_bi and "内置规则抢占" in w_bi, f"compound key {rej_key} must be rejected with warning:\n{w_bi}")
        check("'gemini-fork'" in w_bi and "冲突" in w_bi and "AcmeLab" in w_bi, f"conflicting alias gemini-fork must emit warning:\n{w_bi}")
        check("minimax-m4-private" not in w_bi, f"same-family built-in alias extension must emit 0 warnings:\n{w_bi}")

        # Direct API check: built-in alias key normalizes so direct callers cannot bypass A017
        check(hl_mod.normalize_family_name("my-gem-alias", {"Gemini": ["my-gem-alias"]}) == "Google", "direct API must normalize Gemini key -> Google")
        check(hl_mod.normalize_family_name("priv-model-1", {"Meta-Internal": ["priv-model-1"]}) == "UNKNOWN", "direct API must reject compound key Meta-Internal")
        check(hl_mod.normalize_family_name("gemini-fork", {"AcmeLab": ["gemini-fork"]}) == "Google", "conflicting alias must never map to AcmeLab")

        # End-to-end A017 hard-fail when custom_families uses key "Gemini" to try bypassing Google vs Gemini
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"
        write(
            c1,
            "# T1 别名键防绕过\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：家族：【my-gem-alias】\n"
            "- 复核方：家族：【Google】\n",
        )
        rc_bi, out_bi = run(line)
        check(rc_bi == 1 and "[A017] ❌" in out_bi and "同家族" in out_bi and "Google" in out_bi, f"Gemini key alias vs Google must hard-fail A017:\n{out_bi}")

        # Pure valid MiniMax extension emits 0 config warnings
        (line / "handoff_config.json").write_text(
            _json.dumps({"custom_families": {"MiniMax": ["minimax-m4-private"]}}, ensure_ascii=False),
            encoding="utf-8",
        )
        cfg_mm = hl_mod.load_handoff_config(line)
        check(cfg_mm.custom_families == {"MiniMax": ["minimax-m4-private"]} and not cfg_mm.warnings, f"MiniMax extension must have 0 warnings, got {cfg_mm.warnings}")

    # 4. check_handoff.py --recent-closed aligned with sync_board.py --recent-closed & rc=2 on negative
    sb_script = ASSETS_DIR / "sync_board.py"
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(line / "文档" / "关键数字.md", "# 关键数字\n")
        write(line / "文档" / "对外名称对照.md", "# 对外名称对照\n")
        write(
            line / "STATUS.md",
            f"# STATUS\n\n## Handoff（{TODAY}，对齐测试）\n"
            "- **谁做的**：主控\n- **改了什么**：测试 --recent-closed。\n- **怎么验证的**：脚本通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        write(
            line / "AGENTS.md",
            "# AGENTS\n\n> **Scope: line**\n\n> ⚡ **TL;DR**\n> - **当前阶段**：对齐（2026-09-15）\n> - **下一步**：推进\n> - **阻塞**：无\n\n"
            "## 3. 现在在哪\n- 2026-09-15：对齐\n\n## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n<!-- board:start -->\n<!-- board:end -->\n",
        )
        write(
            line / "文档" / "任务卡_README.md",
            "# 任务卡目录索引\n\n> 卡面规矩见 `文档/协作规矩.md`。\n\n## 任务卡清单\n\n"
            "<!-- cards:start -->\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n<!-- cards:end -->\n",
        )
        cards_dir = line / "文档" / "任务卡"
        for i in range(1, 5):
            write(cards_dir / f"T{i}_旧卡{i}.md", f"# T{i} 旧卡{i}\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：✅已收口\n")
        write(cards_dir / "T10_活跃.md", "# T10 活跃\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：⬜可派\n\n## 📋 执行方提示词\n```text\n做\n```\n")

        # Sync board with --recent-closed 1 (no config board_recent_closed set -> default 0)
        r_sb = subprocess.run(
            [sys.executable, "-B", str(sb_script), str(line), "--recent-closed", "1"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_sb.returncode == 0, f"sync_board --recent-closed 1 failed:\n{r_sb.stdout}\n{r_sb.stderr}")

        # Without --recent-closed flag -> A007 WARN (expects 0 = unfold all)
        rc_noflag, out_noflag = run(line)
        check(rc_noflag == 0 and "[A007] ⚠️" in out_noflag, f"check_handoff without --recent-closed must warn A007:\n{out_noflag}")

        # With --recent-closed 1 -> A007 PASS and banner prints | recent_closed=1
        rc_flag, out_flag = run(line, "--recent-closed", "1")
        check(
            rc_flag == 0
            and "[A007] ✅" in out_flag
            and " | recent_closed=1" in out_flag
            and "❌" not in out_flag
            and "⚠️" not in out_flag,
            f"check_handoff --recent-closed 1 must pass A007 and show banner:\n{out_flag}",
        )

        # Negative --recent-closed -1 -> rc == 2
        rc_neg, _ = run(line, "--recent-closed", "-1")
        check(rc_neg == 2, f"check_handoff --recent-closed -1 must exit 2, got {rc_neg}")

    # 5. Multi-line reviewer per-row completeness validation
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # 5a. Cross-family: R1 filled + R2 partial (filled tool/model, empty 家族【】) -> HARD FAIL rc==1
        write(
            c1,
            "# T1 多行半填跨家族\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：工具【CLI】/ 模型【DeepSeek-V4】/ 家族【】\n",
        )
        rc_p1, out_p1 = run(line)
        check(
            rc_p1 == 1 and "[A017] ❌" in out_p1 and "复核方（二审）" in out_p1 and "无法核验跨家族复核" in out_p1,
            f"partial R2 on cross-family must hard-fail A017:\n{out_p1}",
        )

        # 5b. Independent (分析建模): R1 filled + R2 partial -> WARN rc==0
        write(
            c1,
            "# T1 多行半填独立\n> 依赖：无\n> 产物类型：分析建模　成品给谁看：内部\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：工具【CLI】/ 模型【DeepSeek-V4】/ 家族【】\n",
        )
        rc_p2, out_p2 = run(line)
        check(
            rc_p2 == 0 and "[A017] ⚠️" in out_p2 and "复核方（二审）" in out_p2,
            f"partial R2 on independent card must warn A017 (rc==0):\n{out_p2}",
        )

        # 5c. Cross-family: R1 filled + R2 pure placeholder 待触发 -> PASS
        write(
            c1,
            "# T1 多行占位\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：待触发\n",
        )
        rc_p3, out_p3 = run(line)
        check(rc_p3 == 0 and "[A017] ✅" in out_p3, f"pure placeholder R2 must pass A017:\n{out_p3}")

        # 5d. Cross-family: R1 filled + R2 all-blank template without conclusion -> PASS
        write(
            c1,
            "# T1 多行全空无结论\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：工具【】/ 模型【】/ 家族【】\n",
        )
        rc_p4, out_p4 = run(line)
        check(rc_p4 == 0 and "[A017] ✅" in out_p4, f"all-blank R2 without conclusion must pass A017:\n{out_p4}")

        # 5e. Cross-family: R1 filled + R2 blank-family with PASS -> HARD FAIL rc==1
        write(
            c1,
            "# T1 多行空家族带PASS\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方（一审）：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】\n"
            "- 复核方（二审）：工具【】/ 模型【】/ 家族【】；结论：PASS\n",
        )
        rc_p5, out_p5 = run(line)
        check(
            rc_p5 == 1 and "[A017] ❌" in out_p5 and "复核方（二审）" in out_p5,
            f"blank-family R2 with PASS must hard-fail A017:\n{out_p5}",
        )

        # 5f. Backward compatibility: historical single-row empty-family card stays WARN rc==0
        write(
            c1,
            "# T1 历史单行空家族\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【】\n",
        )
        rc_p6, out_p6 = run(line)
        check(
            rc_p6 == 0 and "[A017] ⚠️" in out_p6 and "复核方家族为空" in out_p6,
            f"historical single-row empty-family card must stay WARN rc==0:\n{out_p6}",
        )

    # 6. archived_cards_dir ancestor & docs_dir guard (config + archive_status runtime guard)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        # 6a. Ancestor "文档" for cards_dir="文档/任务卡" -> rejected + fallback
        (line / "handoff_config.json").write_text(
            _json.dumps({"archived_cards_dir": "文档"}, ensure_ascii=False),
            encoding="utf-8",
        )
        cfg_anc = hl_mod.load_handoff_config(line)
        check(cfg_anc.archived_cards_dir == "文档/任务卡/_归档", f"ancestor archived_cards_dir must fallback, got {cfg_anc.archived_cards_dir!r}")
        check(any("上级目录" in w for w in cfg_anc.warnings), f"ancestor warning missing: {cfg_anc.warnings}")

        # 6b. archived_cards_dir == docs_dir (disjoint cards_dir) -> rejected + fallback
        (line / "handoff_config.json").write_text(
            _json.dumps({"docs_dir": "docs", "cards_dir": "cards", "archived_cards_dir": "docs"}, ensure_ascii=False),
            encoding="utf-8",
        )
        cfg_dd = hl_mod.load_handoff_config(line)
        check(cfg_dd.archived_cards_dir == "cards/_归档", f"docs_dir archived_cards_dir must fallback, got {cfg_dd.archived_cards_dir!r}")
        check(any("docs_dir" in w for w in cfg_dd.warnings), f"docs_dir warning missing: {cfg_dd.warnings}")

        # 6c. Runtime guard in archive_status.archive_closed_cards refuses ancestor & same-dir even if HandoffConfig constructed directly
        cards_dir = line / "文档" / "任务卡"
        c_old = cards_dir / "T1_旧卡.md"
        write(c_old, "# T1 旧卡\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n- 主控收口：2026-09-01\n")
        for bad_arch in ("文档", "文档/任务卡"):
            bad_cfg = hl_mod.HandoffConfig(cards_dir="文档/任务卡", archived_cards_dir=bad_arch)
            err_buf = _io.StringIO()
            with _redirect_stderr(err_buf):
                archiver_mod.archive_closed_cards(line, bad_cfg, keep_closed=0, today=_date(2026, 9, 15), dry_run=False)
            check(
                c_old.is_file() and "拒绝执行任务卡归档" in err_buf.getvalue(),
                f"archive_closed_cards runtime guard must refuse archived_cards_dir={bad_arch!r}, stderr={err_buf.getvalue()!r}",
            )


def test_061_fence_prefix_reviewer_and_h002_guards() -> None:
    """0.6.1 guards: A005 closed non-empty fence check, prefix multi-round reviewer rows, and H002 legacy root-index detection."""
    # 1. A005 closed non-empty fence validation (positive, negative, multi-section, and closed/paused skipping)
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        cards_dir = line / "文档" / "任务卡"
        c2 = cards_dir / "T2_方法.md"

        # 1a. Valid ```text, ~~~text, and 4-backtick fences pass A005
        for label, card_body in (
            (
                "backtick",
                "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
                "## 📋 执行方提示词\n```text\n执行步骤\n```\n\n"
                "## 📋 独立复核方提示词\n```text\n复核步骤\n```\n",
            ),
            (
                "tilde",
                "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
                "## 📋 执行方提示词\n~~~text\n执行步骤\n~~~\n\n"
                "## 📋 独立复核方提示词\n~~~\n复核步骤\n~~~\n",
            ),
            (
                "four-backtick",
                "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
                "## 📋 执行方提示词\n````markdown\n```py\nprint(1)\n```\n````\n\n"
                "## 📋 独立复核方提示词\n```text\n复核\n```\n",
            ),
        ):
            write(c2, card_body)
            rc, out = run(line)
            check(rc == 0 and "[A005] ✅" in out, f"valid {label} fence must pass A005:\n{out}")

        # 1b. Unclosed fence, empty fence, HTML-comment fake fence, heading-line comment fake fence, bare text, indented code -> WARN
        for label, bad_exec in (
            ("unclosed fence", "```text\n忘了闭合"),
            ("empty backtick fence", "```text\n\n   \t \n```"),
            ("empty tilde fence", "~~~\n~~~"),
            ("commented fake fence", "<!--\n```text\n注释里的假围栏\n```\n-->"),
            ("bare prose", "直接裸写的执行提示词正文"),
            ("indented code", "    缩进四格不算围栏代码块"),
            ("inline code only", "只有行内代码 `python a.py`"),
        ):
            write(
                c2,
                "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
                f"## 📋 执行方提示词\n{bad_exec}\n\n"
                "## 📋 独立复核方提示词\n```text\n合法复核提示词\n```\n",
            )
            rc, out = run(line)
            check(
                rc == 0 and "[A005] ⚠️" in out and ("提示词缺闭合非空围栏" in out or "T2_方法.md" in out),
                f"{label} must fail A005:\n{out}",
            )
            if label != "unclosed fence":
                check(
                    "提示词缺闭合非空围栏" in out and "📋 执行方提示词" in out and "📋 独立复核方提示词" not in out,
                    f"{label} must specifically name only 📋 执行方提示词 in A005:\n{out}",
                )

        # Heading line opening HTML comment that swallows a fake fence inside body -> must fail A005
        write(
            c2,
            "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方提示词 <!--\n```text\n被标题行注释吞掉的假围栏\n```\n-->\n\n"
            "## 📋 独立复核方提示词\n```text\n合法复核提示词\n```\n",
        )
        rc_hc, out_hc = run(line)
        check(
            rc_hc == 0 and "[A005] ⚠️" in out_hc and "提示词缺闭合非空围栏" in out_hc and "📋 执行方提示词" in out_hc,
            f"comment opened on heading line swallowing fence must warn A005:\n{out_hc}",
        )

        # Multi-section card: exec fenced, rev bare -> A005 flags ONLY rev heading
        write(
            c2,
            "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方提示词\n```text\n合法执行\n```\n\n"
            "## 📋 独立复核方提示词\n漏掉围栏的复核正文\n",
        )
        rc_ms, out_ms = run(line)
        check(
            rc_ms == 0
            and "[A005] ⚠️" in out_ms
            and "提示词缺闭合非空围栏" in out_ms
            and "📋 独立复核方提示词" in out_ms
            and "📋 执行方提示词" not in out_ms,
            f"multi-section missing rev fence must flag only rev heading:\n{out_ms}",
        )

        # Unclosed fence in last section -> must specifically report 提示词缺闭合非空围栏
        write(
            c2,
            "# T2 方法\n\n## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方提示词\n```text\n合法执行\n```\n\n"
            "## 📋 独立复核方提示词\n```text\n忘了闭合最后一段\n",
        )
        rc_ul, out_ul = run(line)
        check(
            rc_ul == 0 and "[A005] ⚠️" in out_ul and "提示词缺闭合非空围栏" in out_ul and "📋 独立复核方提示词" in out_ul,
            f"unclosed fence in last section must warn A005 with heading:\n{out_ul}",
        )

        # Closed (✅), deprecated (🗄️), and paused (⏸️) cards with bare/empty prompts -> skipped by A005
        write(c2, "# T2 方法\n\n## 进度回写\n- 状态：✅已收口\n\n## 📋 执行方提示词\n裸正文\n")
        write(cards_dir / "T3_作废.md", "# T3 作废\n\n## 进度回写\n- 状态：🗄️作废\n\n## 📋 执行方提示词\n```\n```\n")
        write(cards_dir / "T4_暂缓.md", "# T4 暂缓\n\n## 进度回写\n- 状态：⏸️暂缓\n\n## 📋 执行方提示词\n```text\n未闭合\n")
        rc_skip, out_skip = run(line)
        check(rc_skip == 0 and "[A005] ✅" in out_skip, f"closed/deprecated/paused cards must be skipped by A005:\n{out_skip}")

    # 2. Prefix multi-round reviewer lines (handoff_lib + A009 + A017 + --role reviewer)
    card_pref = (
        "# T9 前缀复核行\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族　成品给谁看：内部\n"
        "> 指定复核助手：@GLM\n\n"
        "## 进度回写\n"
        "- 状态：🔵待收口\n"
        "- 执行方：工具【CLI】/ 模型【Gemini 4 Neon】/ 家族【Google】\n"
        "- 一审复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【智谱】；结论【NEEDS_FIX】\n"
        "- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】；结论【PASS】\n"
        "- 终审复核方：工具【CLI】/ 模型【MiniMax-M4】/ 家族【MiniMax】；结论【PASS】\n"
        "- R2 复核方：工具【CLI】/ 模型【DeepSeek-V4】/ 家族【DeepSeek】；结论【PASS】\n"
        "- r3-复核方：工具【CLI】/ 模型【Claude】/ 家族【Anthropic】；结论【PASS】\n"
        "跨家族复核方：工具【CLI】/ 模型【Qwen】/ 家族【Alibaba】；结论【PASS】\n"
        "- 复核方（旧后缀）：工具【CLI】/ 模型【Kimi】/ 家族【Moonshot】\n"
        "- 复核报告：文档/T9_独立复核_Google.md\n"
        "- 指定复核助手：@Google\n"
        "- 复核要求：跨家族（Google）\n"
        "- 外部复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
        "<!-- - 初审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】 -->\n"
        "```markdown\n- 三审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n```\n\n"
        "## 节外说明\n- 二审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
    )
    got_fams = hl_mod.extract_card_role_families(card_pref, "reviewer")
    expected_fams = {"GLM", "OpenAI", "MiniMax", "DeepSeek", "Anthropic", "Alibaba", "Moonshot"}
    check(got_fams == expected_fams, f"prefix reviewer families mismatch: got {got_fams}, expected {expected_fams}")
    check("Google" not in got_fams, f"non-reviewer / uncontrolled-prefix / comment / fenced / outside lines must never match: {got_fams}")
    prog_labels = [lbl for lbl, _, _ in hl_mod.extract_card_progress_rows(card_pref)]
    check("跨家族复核方" in prog_labels and "二审复核方" in prog_labels and "R2 复核方" in prog_labels, f"bare/bullet prefix rows must appear in progress rows: {prog_labels}")

    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(
            line / "STATUS.md",
            f"# STATUS\n\n## Handoff（{TODAY}，T1 复核）\n"
            "- **谁做的**：复核方\n- **改了什么**：完成二审复核。\n- **怎么验证的**：脚本全绿。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        c1 = line / "文档" / "任务卡" / "T1_初稿.md"

        # 2a. Prefix reviewer same-family collision hard-blocks A017
        write(
            c1,
            "# T1 前缀碰撞\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 一审复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【GLM】\n"
            "- 二审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n",
        )
        rc_col, out_col = run(line)
        check(rc_col == 1 and "[A017] ❌" in out_col and "同家族" in out_col, f"prefix reviewer same-family must fail A017:\n{out_col}")

        # 2b. Prefix reviewer partial/empty family on cross-family card hard-blocks A017
        write(
            c1,
            "# T1 前缀漏填\n> 依赖：无\n> 产物类型：头条数字　成品给谁看：对外\n\n"
            "## 进度回写\n- 状态：✅已收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 一审复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【GLM】\n"
            "- R2 复核方：工具【CLI】/ 模型【GPT-6】/ 家族【】\n",
        )
        rc_inc, out_inc = run(line)
        check(rc_inc == 1 and "[A017] ❌" in out_inc and "R2 复核方" in out_inc, f"incomplete prefix reviewer must fail A017:\n{out_inc}")

        # 2c. --role reviewer passes when prefix reviewer row is filled, and A009 flags >400 bare prefix row
        write(
            c1,
            "# T1 前缀复核自检\n> 依赖：无\n> 产物类型：分析建模\n\n"
            "## 进度回写\n- 状态：🔵待收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "- 复核方：待触发\n"
            "- 终审复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【GLM】/ 日期【2026-09-15】\n",
        )
        rc_rev_ok, out_rev_ok = run(line, "--role", "reviewer", "--card", "T1")
        check(rc_rev_ok == 0 and "[A007] ✅" in out_rev_ok and "[A009] ✅" in out_rev_ok, f"--role reviewer must accept filled prefix row:\n{out_rev_ok}")

        write(
            c1,
            "# T1 裸前缀超长\n> 依赖：无\n> 产物类型：分析建模\n\n"
            "## 进度回写\n- 状态：🔵待收口\n"
            "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
            "二审复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【GLM】；说明【" + ("长" * 400) + "】\n",
        )
        rc_rev_long, out_rev_long = run(line, "--role", "reviewer", "--card", "T1")
        check(rc_rev_long == 1 and "[A009] ❌" in out_rev_long and "二审复核方" in out_rev_long, f"bare prefix row >400 must fail A009:\n{out_rev_long}")

    # 3. H002 legacy multi-line root index detection
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        no_scope_agents = base_agents.replace("> **Scope: line**\n\n", "")

        # 3a. Visible H1 with any of the 5 root-index keywords & without Scope: line -> H002 FAIL
        for kw in ("课题总索引", "多线根索引", "多线总索引", "项目总索引", "根索引"):
            write(line / "AGENTS.md", no_scope_agents.replace("# AGENTS", f"# 某研究项目 — {kw}"))
            rc_h2, out_h2 = run(line)
            check(
                rc_h2 == 1 and "[H002] ❌" in out_h2 and "Scope：index" in out_h2 and "--scope index" in out_h2,
                f"legacy root index H1 with {kw!r} must fail H002:\n{out_h2}",
            )

        # 3b. Explicit Scope: line / Scope：line with H1 mentioning 根索引 -> H002 PASS (no false positive)
        for scope_decl in ("> **Scope: line**", "> **Scope：line**。本文件是线级入口。"):
            write(
                line / "AGENTS.md",
                base_agents.replace("# AGENTS", "# 某研究线 — 根索引说明").replace("> **Scope: line**", scope_decl),
            )
            rc_h2_ok, out_h2_ok = run(line)
            check(rc_h2_ok == 0 and "[H002] ✅" in out_h2_ok, f"explicit {scope_decl!r} must never false-positive H002:\n{out_h2_ok}")

        # 3c. Commented / fenced / indented fake H1 or H2 with 课题总索引 -> H002 PASS
        write(
            line / "AGENTS.md",
            no_scope_agents.replace(
                "# AGENTS",
                "# 正常线级入口\n\n<!--\n# 注释里的课题总索引\n-->\n\n```markdown\n# 代码块里的多线根索引\n```",
            )
            + "\n## 课题总索引说明\n- 仅二级标题，非根索引。\n",
        )
        rc_h2_fake, out_h2_fake = run(line)
        check(rc_h2_fake == 0 and "[H002] ✅" in out_h2_fake, f"comment/fenced/H2 fake root-index heading must not fail H002:\n{out_h2_fake}")

        # 3d. R2: H002 accepts 0-3 leading spaces on > **Scope：line**, rejects 4-space/tab indented code & <pre> raw HTML
        for lead_sp in (" ", "  ", "   "):
            write(
                line / "AGENTS.md",
                no_scope_agents.replace("# AGENTS", f"# 根索引\n\n{lead_sp}> **Scope：line**"),
            )
            rc_sp, out_sp = run(line)
            check(rc_sp == 0 and "[H002] ✅" in out_sp, f"{len(lead_sp)}-space indented Scope：line must pass H002:\n{out_sp}")

        for code_indent in ("    ", "\t"):
            write(
                line / "AGENTS.md",
                no_scope_agents.replace("# AGENTS", f"# 根索引\n\n{code_indent}> **Scope：line**"),
            )
            rc_ci, out_ci = run(line)
            check(rc_ci == 1 and "[H002] ❌" in out_ci, f"4-col/tab indented Scope：line must stay indented_code and fail H002:\n{out_ci}")

        # <pre> wrapping > **Scope：line** MUST NOT silence real H002 alarm
        write(
            line / "AGENTS.md",
            no_scope_agents.replace("# AGENTS", "# 根索引\n\n<pre>\n> **Scope：line**\n</pre>"),
        )
        rc_pre_sil, out_pre_sil = run(line)
        check(rc_pre_sil == 1 and "[H002] ❌" in out_pre_sil, f"<pre> Scope：line must NOT silence H002:\n{out_pre_sil}")

        # <pre> wrapping # 根索引 MUST NOT trigger H002 false positive
        write(
            line / "AGENTS.md",
            no_scope_agents.replace("# AGENTS", "# 正常线级入口\n\n<pre>\n# 根索引\n</pre>"),
        )
        rc_pre_fp, out_pre_fp = run(line)
        check(rc_pre_fp == 0 and "[H002] ✅" in out_pre_fp, f"<pre> # 根索引 must NOT trigger H002:\n{out_pre_fp}")

        # 1-3 leading spaces on > **Scope：index** triggers H002 FAIL, while 4-space indented code does NOT
        write(
            line / "AGENTS.md",
            no_scope_agents.replace("# AGENTS", "# 正常线级入口\n\n   > **Scope：index**"),
        )
        rc_idx3, out_idx3 = run(line)
        check(rc_idx3 == 1 and "[H002] ❌" in out_idx3, f"3-space indented Scope：index must fail H002:\n{out_idx3}")
        write(
            line / "AGENTS.md",
            no_scope_agents.replace("# AGENTS", "# 正常线级入口\n\n    > **Scope：index**"),
        )
        rc_idx4, out_idx4 = run(line)
        check(rc_idx4 == 0 and "[H002] ✅" in out_idx4, f"4-space indented Scope：index must not trigger H002:\n{out_idx4}")

    # 4. R2: Unclosed outer 4-backtick fence, <pre> raw HTML, U+00A0 fake closing fence, and O(N) performance
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp))
        write(line / "文档" / "协作规矩.md", (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8"))
        write(
            line / "STATUS.md",
            f"# STATUS\n\n## Handoff（{TODAY}，T2 复核）\n"
            "- **谁做的**：复核方\n- **改了什么**：复核。\n- **怎么验证的**：脚本。\n- **没做什么**：无。\n- **不确定处**：无。\n",
        )
        cards_dir = line / "文档" / "任务卡"
        c2 = cards_dir / "T2_方法.md"

        # 4a. Unclosed 4-backtick fence containing closed 3-backtick example + later review prompt -> A005 warns!
        write(
            c2,
            "# T2 嵌套未闭合\n> 依赖：无\n> 产物类型：格式整理　复核要求：可选\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方提示词\n````markdown\n```text\n内部三反引号示例\n```\n\n"
            "## 📋 独立复核方提示词\n```text\n正常复核\n```\n",
        )
        rc_nest, out_nest = run(line)
        check(
            rc_nest == 0
            and "[A005] ⚠️" in out_nest
            and "提示词缺闭合非空围栏" in out_nest
            and "📋 执行方提示词" in out_nest,
            f"unclosed 4-backtick fence with inner 3-backtick example must warn A005:\n{out_nest}",
        )

        # 4b. <pre> wrapping ```text example in prompt section must NOT count as valid fenced code
        write(
            c2,
            "# T2 原始HTML示例\n> 依赖：无\n> 产物类型：格式整理　复核要求：可选\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方提示词\n<pre>\n```text\n原始HTML里的假围栏\n```\n</pre>\n",
        )
        rc_pre_p, out_pre_p = run(line)
        check(
            rc_pre_p == 0 and "[A005] ⚠️" in out_pre_p and "提示词缺闭合非空围栏" in out_pre_p,
            f"<pre> wrapped fake fence must warn A005:\n{out_pre_p}",
        )

        # 4c. Fake closing fence with U+00A0 (\u00a0) keeps fence open (both A005 and reviewer extraction)
        write(
            c2,
            "# T2 NBSP假闭栏\n> 依赖：无\n> 产物类型：格式整理　复核要求：可选\n\n"
            "## 进度回写\n- 状态：⬜可派\n\n"
            "## 📋 执行方提示词\n```text\n正文\n```\u00a0\n",
        )
        rc_nbsp_p, out_nbsp_p = run(line)
        check(
            rc_nbsp_p == 0 and "[A005] ⚠️" in out_nbsp_p and "提示词缺闭合非空围栏" in out_nbsp_p,
            f"U+00A0 trailing fake closing fence must warn A005:\n{out_nbsp_p}",
        )

        # 4d. Reviewer row inside unclosed 4-backtick, <pre>...</pre>, or after U+00A0 fake close -> 0 rows; A007 & A017 fail!
        for adv_lbl, hidden_rev in (
            (
                "unclosed_4bt",
                "````markdown\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-09-15】\n",
            ),
            (
                "raw_pre",
                "<pre>\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-09-15】\n</pre>\n",
            ),
            (
                "nbsp_fake_close",
                "```markdown\n示例\n```\u00a0\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-09-15】\n```\n",
            ),
        ):
            card_closed = (
                f"# T2 {adv_lbl}\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族　成品给谁看：对外\n\n"
                "## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
                f"{hidden_rev}"
            )
            check(
                hl_mod.extract_card_role_families(card_closed, "reviewer") == set(),
                f"{adv_lbl} must yield 0 reviewer families in handoff_lib",
            )
            write(c2, card_closed)
            rc_a17, out_a17 = run(line)
            check(
                "[A017] ⚠️" in out_a17 and "复核方家族为空" in out_a17,
                f"{adv_lbl} hidden reviewer row must NOT pass closed-card A017:\n{out_a17}",
            )
            card_rev_role = card_closed.replace("- 状态：✅已收口", "- 状态：🔵待收口")
            write(c2, card_rev_role)
            rc_rr, out_rr = run(line, "--role", "reviewer", "--card", "T2")
            check(
                rc_rr == 1 and "[A007] ❌" in out_rr,
                f"{adv_lbl} hidden reviewer row must NOT pass --role reviewer A007:\n{out_rr}",
            )

        # 4e. Single-pass linear performance on 1,000 unclosed tilde openers
        import time as _time
        t0 = _time.perf_counter()
        many_tildes = "~~~foo\n" * 1000
        doc_t = hl_mod.parse_markdown(many_tildes)
        elapsed_ms = (_time.perf_counter() - t0) * 1000.0
        check(
            len(doc_t.blocks) == 1 and doc_t.blocks[0].kind == "fenced_code" and not doc_t.blocks[0].is_closed,
            f"1000 unclosed tildes must produce 1 unclosed fenced_code block, got {len(doc_t.blocks)}",
        )
        check(elapsed_ms < 100.0, f"1000 unclosed tildes took {elapsed_ms:.1f}ms (must be linear <100ms)")

        # 5. R3: Unclosed `<!--` ambiguity zone rejects reviewer identity & prompt fences while keeping legacy body readable
        for uc_lbl, uc_hidden in (
            (
                "unclosed_html_comment_standalone",
                "<!--\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
            (
                "unclosed_html_comment_inline",
                "<!-- - 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
        ):
            card_uc = (
                f"# T2 {uc_lbl}\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族　成品给谁看：对外\n\n"
                "## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
                f"{uc_hidden}"
            )
            check(
                hl_mod.parse_card_state(card_uc) == "✅",
                f"{uc_lbl} must preserve legacy card state readability",
            )
            check(
                hl_mod.extract_card_role_families(card_uc, "reviewer") == set(),
                f"{uc_lbl} must yield 0 reviewer families",
            )
            check(
                all("复核方" not in lbl for lbl, _, _ in hl_mod.extract_card_progress_rows(card_uc)),
                f"{uc_lbl} must exclude unclosed-comment reviewer row from A009 progress rows",
            )
            write(c2, card_uc)
            rc_uc17, out_uc17 = run(line)
            check(
                "[A017] ⚠️" in out_uc17 and "复核方家族为空" in out_uc17,
                f"{uc_lbl} hidden reviewer row must NOT pass closed-card A017:\n{out_uc17}",
            )
            write(c2, card_uc.replace("- 状态：✅已收口", "- 状态：🔵待收口"))
            rc_uc07, out_uc07 = run(line, "--role", "reviewer", "--card", "T2")
            check(
                rc_uc07 == 1 and "[A007] ❌" in out_uc07,
                f"{uc_lbl} hidden reviewer row must NOT pass --role reviewer A007:\n{out_uc07}",
            )

        # Positive controls for unclosed `<!--` in progress section:
        # (a) valid reviewer before unclosed `<!--`, (b) trailing unclosed `<!--` on same line,
        # (c) escaped `\<!--`, (d) blockquote-scoped `> <!--`, (e) 4-space indented code `    <!--`
        for pos_lbl, rev_block in (
            (
                "reviewer_before_unclosed_comment",
                "- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n<!-- 后续备注\n",
            ),
            (
                "trailing_unclosed_comment_same_line",
                "- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】 <!-- 备注\n",
            ),
            (
                "escaped_comment_open",
                "说明 \\<!-- 字面量\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
            (
                "blockquote_scoped_unclosed_comment",
                "> <!--\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
            (
                "indented_code_unclosed_comment",
                "\n    <!-- 代码块示例\n\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
        ):
            card_pos = (
                f"# T2 {pos_lbl}\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族　成品给谁看：对外\n\n"
                "## 进度回写\n- 状态：🔵待收口\n"
                "- 执行方：工具【CLI】/ 模型【Gemini】/ 家族【Google】\n"
                f"{rev_block}"
            )
            check(
                hl_mod.extract_card_role_families(card_pos, "reviewer") == {"OpenAI"},
                f"{pos_lbl} must keep valid reviewer family OpenAI",
            )

        # Unclosed `<!--` before prompt fence (standalone line or heading line) MUST warn A005
        for p_lbl, p_section in (
            (
                "standalone_unclosed_comment_before_fence",
                "## 📋 独立复核方提示词\n<!--\n```text\n未闭合注释内的假围栏\n```\n",
            ),
            (
                "heading_line_unclosed_comment_before_fence",
                "## 📋 独立复核方提示词 <!--\n```text\n标题行未闭合注释内的假围栏\n```\n",
            ),
        ):
            write(
                c2,
                "# T2 围栏未闭合注释\n> 依赖：无\n> 产物类型：分析建模\n\n"
                "## 进度回写\n- 状态：⬜可派\n\n"
                "## 📋 执行方提示词\n```text\n合法执行围栏\n```\n\n"
                f"{p_section}",
            )
            rc_up, out_up = run(line)
            check(
                rc_up == 0
                and "[A005] ⚠️" in out_up
                and "提示词缺闭合非空围栏" in out_up
                and "📋 独立复核方提示词" in out_up
                and "📋 执行方提示词" not in out_up,
                f"{p_lbl} must flag ONLY rev prompt in A005:\n{out_up}",
            )

        # Positive controls for prompt fences: fence before unclosed `<!--`, `<!--` inside fenced code, escaped `\<!--`
        for p_ok_lbl, p_ok_body in (
            ("fence_before_unclosed_comment", "```text\n合法正文\n```\n<!-- 尾注\n"),
            ("unclosed_comment_inside_fence", "```html\n<!-- 代码内注释\n```\n"),
            ("escaped_comment_before_fence", "说明 \\<!-- 转义\n```text\n合法正文\n```\n"),
        ):
            write(
                c2,
                "# T2 合法围栏对照\n> 依赖：无\n> 产物类型：格式整理　复核要求：可选\n\n"
                "## 进度回写\n- 状态：⬜可派\n\n"
                f"## 📋 执行方提示词\n{p_ok_body}",
            )
            rc_pok, out_pok = run(line)
            check(rc_pok == 0 and "[A005] ✅" in out_pok, f"{p_ok_lbl} must pass A005:\n{out_pok}")

        # Linear O(N) check for find_prompt_sections_without_fence across 500 prompt sections
        t1 = _time.perf_counter()
        many_prompts = "\n".join(f"## 📋 提示词{i}\n```text\n正文{i}\n```\n" for i in range(500))
        miss_500 = hl_mod.find_prompt_sections_without_fence(many_prompts)
        elapsed_p500 = (_time.perf_counter() - t1) * 1000.0
        check(miss_500 == [], f"500 valid prompt sections must have 0 missing: {miss_500[:3]}")
        check(elapsed_p500 < 500.0, f"500 prompt sections took {elapsed_p500:.1f}ms (expected linear)")


def test_061_anti_bloat_and_graded_a003() -> None:
    """0.6.1 anti-bloat: 5 new HandoffConfig keys, dual-threshold lossless archive_status with min_keep total-block semantics,
    graded A003 soft/hard gate & role exemption, sync_board --auto-archive/--no-auto-archive, and docs/templates."""
    import json

    # --- 1. HandoffConfig 5 new optional keys: defaults, legacy zero-error compat, boundaries, invalid fallback ---
    def_cfg = hl_mod.HandoffConfig()
    check(def_cfg.status_keep_blocks == 5, f"default status_keep_blocks must be 5, got {def_cfg.status_keep_blocks}")
    check(def_cfg.status_max_bytes == 15000, f"default status_max_bytes must be 15000, got {def_cfg.status_max_bytes}")
    check(def_cfg.status_min_keep_blocks == 2, f"default status_min_keep_blocks must be 2, got {def_cfg.status_min_keep_blocks}")
    check(def_cfg.auto_archive_on_sync is False, f"default auto_archive_on_sync must be False, got {def_cfg.auto_archive_on_sync}")
    check(def_cfg.a003_strict is True, f"default a003_strict must be True, got {def_cfg.a003_strict}")

    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        # Legacy v0.5.4 / v0.6.0 / v0.6.1 configs without new keys -> 0 warnings, defaults applied
        for lbl, payload in (
            ("empty", {}),
            ("v054", {"docs_dir": "文档", "cards_dir": "文档/任务卡", "index_file": "文档/任务卡_README.md", "handoff_max_chars": 800}),
            ("v060", {"board_recent_closed": 10, "a002_ignore_globs": ["legacy/**"]}),
            ("v061", {"cloud_drop_dir": "文档/_云端投递", "cloud_inbox_dir": ""}),
        ):
            p = td / f"cfg_{lbl}"
            p.mkdir()
            (p / "handoff_config.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            c = hl_mod.load_handoff_config(p)
            check(not c.warnings, f"legacy {lbl} config must produce 0 warnings, got: {c.warnings}")
            check(
                c.status_keep_blocks == 5
                and c.status_max_bytes == 15000
                and c.status_min_keep_blocks == 2
                and c.auto_archive_on_sync is False
                and c.a003_strict is True,
                f"legacy {lbl} config must resolve T10 defaults: {c}",
            )

        # Valid boundaries
        for lbl, payload in (
            ("min_bounds", {"status_keep_blocks": 1, "status_max_bytes": 0, "status_min_keep_blocks": 1, "auto_archive_on_sync": True, "a003_strict": False}),
            ("low_bytes", {"status_keep_blocks": 500, "status_max_bytes": 2000, "status_min_keep_blocks": 50, "auto_archive_on_sync": False, "a003_strict": True}),
            ("max_bytes", {"status_max_bytes": 500000}),
        ):
            p = td / f"valid_{lbl}"
            p.mkdir()
            (p / "handoff_config.json").write_text(json.dumps(payload), encoding="utf-8")
            c = hl_mod.load_handoff_config(p)
            check(not c.warnings, f"valid boundary {lbl} must have 0 warnings: {c.warnings}")
            for k, v in payload.items():
                check(getattr(c, k) == v, f"valid boundary {lbl} {k}: expected {v!r}, got {getattr(c, k)!r}")

        # Invalid types / out-of-range values -> warnings + exact default fallback
        bad_cases = [
            ("keep_zero", {"status_keep_blocks": 0}, "status_keep_blocks", 5),
            ("keep_high", {"status_keep_blocks": 501}, "status_keep_blocks", 5),
            ("keep_bool", {"status_keep_blocks": True}, "status_keep_blocks", 5),
            ("keep_str", {"status_keep_blocks": "5"}, "status_keep_blocks", 5),
            ("bytes_1", {"status_max_bytes": 1}, "status_max_bytes", 15000),
            ("bytes_1999", {"status_max_bytes": 1999}, "status_max_bytes", 15000),
            ("bytes_500001", {"status_max_bytes": 500001}, "status_max_bytes", 15000),
            ("bytes_neg", {"status_max_bytes": -100}, "status_max_bytes", 15000),
            ("bytes_bool", {"status_max_bytes": False}, "status_max_bytes", 15000),
            ("min_zero", {"status_min_keep_blocks": 0}, "status_min_keep_blocks", 2),
            ("min_51", {"status_min_keep_blocks": 51}, "status_min_keep_blocks", 2),
            ("min_bool", {"status_min_keep_blocks": True}, "status_min_keep_blocks", 2),
            ("auto_int", {"auto_archive_on_sync": 1}, "auto_archive_on_sync", False),
            ("auto_str", {"auto_archive_on_sync": "true"}, "auto_archive_on_sync", False),
            ("strict_int", {"a003_strict": 0}, "a003_strict", True),
            ("strict_str", {"a003_strict": "false"}, "a003_strict", True),
            ("strict_null", {"a003_strict": None}, "a003_strict", True),
        ]
        for lbl, payload, attr, expected in bad_cases:
            p = td / f"bad_{lbl}"
            p.mkdir()
            (p / "handoff_config.json").write_text(json.dumps(payload), encoding="utf-8")
            c = hl_mod.load_handoff_config(p)
            check(bool(c.warnings) and attr in c.warnings[0], f"invalid {lbl} must emit warning naming {attr}: {c.warnings}")
            check(getattr(c, attr) == expected, f"invalid {lbl} must fallback {attr} to {expected!r}, got {getattr(c, attr)!r}")

    # --- 2. archive_status.py dual-threshold sliding window, min_keep total semantics, pinned_arch, CRLF/LF, dry-run ---
    def _mk_block(day: int, tag: str, pad_chars: int = 20) -> str:
        return (
            f"## Handoff（2026-09-{day:02d}，{tag}）\n"
            "- **谁做的**：执行方\n"
            f"- **改了什么**：第 {day} 轮 {tag} {'数' * pad_chars}\n"
            "- **怎么验证的**：脚本通过\n"
            "- **没做什么**：无\n"
            "- **不确定处**：无"
        )

    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)

        # 2a. CLI invalid args -> rc=2
        line = build(td / "cli_bad")
        rc_b1, _, _ = run_archiver(line, "--max-bytes", "-1")
        rc_b2, _, _ = run_archiver(line, "--min-keep", "0")
        check(rc_b1 == 2 and rc_b2 == 2, f"invalid --max-bytes / --min-keep must exit 2: {rc_b1}, {rc_b2}")

        # 2b. Default keep=5 on 8 small blocks -> archives 3 oldest, keeps 5 newest
        line_cnt = build(td / "default_keep5")
        segs_8 = [_mk_block(d, f"T1 第{d}轮", 20) for d in range(1, 9)]
        write(line_cnt / "STATUS.md", "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_8) + "\n")
        rc_c, out_c, _ = run_archiver(line_cnt)
        check(rc_c == 0 and "已归档 3 段" in out_c and "保留 5 段" in out_c, f"default keep=5 must archive 3/8:\n{out_c}")
        check(len(hl_mod.handoff_blocks((line_cnt / "STATUS.md").read_text(encoding="utf-8"))) == 5, "5 blocks must remain")

        # 2c. Byte threshold when count <= keep (4 blocks ~18KB > 15KB) + dry-run zero-write + --max-bytes 0 disable
        line_bytes = build(td / "byte_trim")
        segs_4 = [_mk_block(d, f"T1 字节轮{d}", 1450) for d in range(10, 14)]  # each ~4.5KB, total ~18KB
        orig_4 = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_4) + "\n"
        write(line_bytes / "STATUS.md", orig_4)
        before_nonempty_4 = [ln for ln in orig_4.splitlines() if ln.strip()]
        check(len((line_bytes / "STATUS.md").read_bytes()) > 15_000, "fixture must exceed 15KB")

        # --max-bytes 0 disables byte threshold -> no-op
        rc_z, out_z, _ = run_archiver(line_bytes, "--max-bytes", "0")
        check(rc_z == 0 and "无需归档" in out_z, f"--max-bytes 0 must no-op for 4<=5 blocks:\n{out_z}")
        check((line_bytes / "STATUS.md").read_text(encoding="utf-8") == orig_4, "--max-bytes 0 must not modify STATUS.md")

        # --dry-run strictly zero-write
        rc_dr, out_dr, _ = run_archiver(line_bytes, "--dry-run")
        check(rc_dr == 0 and "[DRY-RUN]" in out_dr and "将归档" in out_dr, f"dry-run must preview byte trim:\n{out_dr}")
        check((line_bytes / "STATUS.md").read_text(encoding="utf-8") == orig_4, "dry-run must not touch STATUS.md")
        check(not list((line_bytes / "文档").glob("STATUS_归档_*.md")), "dry-run must not create archive file")

        # Real byte trim -> <=15KB, conserved non-empty lines, idempotent re-run
        rc_bt, out_bt, _ = run_archiver(line_bytes)
        check(rc_bt == 0 and "已归档" in out_bt, f"byte trim must archive oldest block(s):\n{out_bt}")
        after_4_bytes = (line_bytes / "STATUS.md").read_bytes()
        check(len(after_4_bytes) <= 15_000, f"trimmed STATUS.md must be <=15000B, got {len(after_4_bytes)}")
        after_4_txt = after_4_bytes.decode("utf-8")
        arch_files_4 = list((line_bytes / "文档").glob("STATUS_归档_*.md"))
        check(len(arch_files_4) == 1, f"expected 1 archive file, got {arch_files_4}")
        arch_4_txt = arch_files_4[0].read_text(encoding="utf-8")
        combined_4 = set(after_4_txt.splitlines()) | set(arch_4_txt.splitlines())
        check(all(ln in combined_4 for ln in before_nonempty_4), "byte trim must conserve all non-empty lines")
        rc_bt2, out_bt2, _ = run_archiver(line_bytes)
        check(rc_bt2 == 0 and "无需归档" in out_bt2, f"second run must be idempotent:\n{out_bt2}")
        check((line_bytes / "STATUS.md").read_bytes() == after_4_bytes, "idempotent run must keep STATUS.md byte-identical")

        # 2d. Priority CLI > handoff_config.json > default
        line_prio = build(td / "priority")
        segs_7 = [_mk_block(d, f"T1 优先级{d}", 30) for d in range(1, 8)]
        write(line_prio / "STATUS.md", "# STATUS\n\n" + "\n\n".join(segs_7) + "\n")
        write(line_prio / "handoff_config.json", '{"status_keep_blocks": 7, "status_max_bytes": 0}\n')
        rc_p1, out_p1, _ = run_archiver(line_prio)
        check(rc_p1 == 0 and "无需归档" in out_p1, f"config keep=7 must override default 5:\n{out_p1}")
        rc_p2, out_p2, _ = run_archiver(line_prio, "--keep", "3")
        check(rc_p2 == 0 and "已归档 4 段" in out_p2 and "保留 3 段" in out_p2, f"CLI --keep 3 must override config 7:\n{out_p2}")

        # 2e. Giant 2 blocks (each ~10KB, total ~20KB) -> min_keep=2 prevents emptying, 0 archived, idempotent
        line_giant = build(td / "giant2")
        segs_2g = [_mk_block(14, "T1 大段1", 3400), _mk_block(15, "T1 大段2", 3400)]
        orig_2g = "# STATUS\n\n" + "\n\n".join(segs_2g) + "\n"
        write(line_giant / "STATUS.md", orig_2g)
        check(len((line_giant / "STATUS.md").read_bytes()) > 20_000, "2 giant blocks must exceed 20KB")
        rc_g, out_g, _ = run_archiver(line_giant)
        check(rc_g == 0 and "无需归档" in out_g and "--min-keep 2" in out_g, f"giant 2 blocks must hit min_keep=2:\n{out_g}")
        check((line_giant / "STATUS.md").read_text(encoding="utf-8") == orig_2g, "giant 2 blocks must never be emptied")

        # 2f. min_keep clamped to <= keep (--keep 1 --min-keep 3 on 3 giant blocks -> keeps 1, archives 2)
        line_clamp = build(td / "clamp_min")
        segs_3g = [_mk_block(d, f"T1 夹紧{d}", 3400) for d in (13, 14, 15)]
        write(line_clamp / "STATUS.md", "# STATUS\n\n" + "\n\n".join(segs_3g) + "\n")
        rc_cl, out_cl, _ = run_archiver(line_clamp, "--keep", "1", "--min-keep", "3")
        check(rc_cl == 0 and "已归档 2 段" in out_cl and "保留 1 段" in out_cl, f"min_keep must clamp to keep=1:\n{out_cl}")

        # 2g. pinned_arch + min_keep total-block semantics ("3 段钉住不额外多留") + CRLF preservation
        line_pin = build(td / "pin_total")
        cards_pin = line_pin / "文档" / "任务卡"
        write(cards_pin / "T1_已收口.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")
        write(cards_pin / "T2_在办.md", "# T2\n\n## 进度回写\n- 状态：⏳执行中\n")
        # 6 blocks: days 10,11,12 mention active T2 (pinned, ~6KB each); days 13,14,15 mention closed T1 (~6KB each)
        segs_pin = [
            _mk_block(10, "T2 在办段1", 1900),
            _mk_block(11, "T2 在办段2", 1900),
            _mk_block(12, "T2 在办段3", 1900),
            _mk_block(13, "T1 已收口1", 1900),
            _mk_block(14, "T1 已收口2", 1900),
            _mk_block(15, "T1 已收口3", 1900),
        ]
        orig_pin = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_pin) + "\n"
        write_bytes_eol(line_pin / "STATUS.md", orig_pin, "\r\n")
        rc_pin, out_pin, _ = run_archiver(line_pin, "--keep", "5", "--max-bytes", "15000", "--min-keep", "2")
        check(
            rc_pin == 0 and "已归档 3 段" in out_pin and "保留 3 段" in out_pin and "钉住段较多" in out_pin,
            f"3 pinned + 3 unpinned over 15KB must evict all 3 unpinned (total kept=3 >= min_keep=2, no extra unpinned):\n{out_pin}",
        )
        pin_raw = (line_pin / "STATUS.md").read_bytes()
        check(pin_raw.count(b"\r\n") > 0 and pin_raw.count(b"\r\n") == pin_raw.count(b"\n"), "CRLF must be preserved")
        pin_txt = pin_raw.decode("utf-8")
        for tag in ("T2 在办段1", "T2 在办段2", "T2 在办段3"):
            check(tag in pin_txt, f"pinned block {tag} must stay in STATUS.md")
        for tag in ("T1 已收口1", "T1 已收口2", "T1 已收口3"):
            check(tag not in pin_txt, f"unpinned block {tag} must be archived")
        rc_pin2, out_pin2, _ = run_archiver(line_pin, "--keep", "5", "--max-bytes", "15000", "--min-keep", "2")
        check(rc_pin2 == 0 and "无需归档" in out_pin2 and "钉住" in out_pin2, f"re-run on all-pinned must no-op:\n{out_pin2}")

        # 2h. Pinned block inside quota_kept (total <= keep, byte trim must skip pinned oldest block and evict next oldest unpinned)
        line_pin_q = build(td / "pin_in_quota")
        write(line_pin_q / "文档" / "任务卡" / "T1_已收口.md", "# T1\n\n## 进度回写\n- 状态：✅已收口\n")
        write(line_pin_q / "文档" / "任务卡" / "T2_在办.md", "# T2\n\n## 进度回写\n- 状态：🟡待复核\n")
        segs_pq = [
            _mk_block(10, "T2 最旧但钉住", 1450),
            _mk_block(11, "T1 次旧未钉住", 1450),
            _mk_block(12, "T1 较新1", 1450),
            _mk_block(13, "T1 最新2", 1450),
        ]
        write(line_pin_q / "STATUS.md", "# STATUS\n\n" + "\n\n".join(segs_pq) + "\n")
        rc_pq, out_pq, _ = run_archiver(line_pin_q, "--keep", "5", "--max-bytes", "15000", "--min-keep", "2")
        check(rc_pq == 0 and "已归档 1 段" in out_pq, f"byte trim must evict 1 unpinned block:\n{out_pq}")
        pq_txt = (line_pin_q / "STATUS.md").read_text(encoding="utf-8")
        check("T2 最旧但钉住" in pq_txt and "T1 次旧未钉住" not in pq_txt and "T1 最新2" in pq_txt,
              f"pinned oldest block inside quota_kept must be skipped:\n{pq_txt[:400]}")

        # 2i. Reverse-chronological (newest on top) byte trim preserves newest top blocks and non-empty lines
        line_rev = build(td / "rev_byte_trim")
        segs_rev = [_mk_block(d, f"T1 倒序{d}", 1450) for d in (15, 14, 13, 12)]
        orig_rev = "# STATUS\n\n" + "\n\n".join(segs_rev) + "\n"
        write(line_rev / "STATUS.md", orig_rev)
        rev_nonempty = [ln for ln in orig_rev.splitlines() if ln.strip()]
        rc_rv, out_rv, _ = run_archiver(line_rev, "--keep", "5", "--max-bytes", "15000", "--min-keep", "2")
        check(rc_rv == 0 and "已归档 1 段" in out_rv, f"reverse-chrono byte trim must archive bottom oldest:\n{out_rv}")
        rev_after = (line_rev / "STATUS.md").read_text(encoding="utf-8")
        rev_arch = list((line_rev / "文档").glob("STATUS_归档_*.md"))[0].read_text(encoding="utf-8")
        check("T1 倒序15" in rev_after and "T1 倒序12" in rev_arch and "T1 倒序12" not in rev_after,
              "reverse-chrono byte trim must archive oldest bottom block (day 12) and keep newest top blocks")
        check(all(ln in (set(rev_after.splitlines()) | set(rev_arch.splitlines())) for ln in rev_nonempty),
              "reverse-chrono byte trim must conserve all non-empty lines")

    # --- 3. check_handoff.py A003 graded soft/hard thresholds, a003_strict=false, executor/reviewer exemption ---
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp) / "a003_matrix")
        base_agents = (line / "AGENTS.md").read_text(encoding="utf-8")
        base_status = (line / "STATUS.md").read_text(encoding="utf-8")
        base_index = "# 任务卡索引\n\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n"
        write(line / "文档" / "任务卡_README.md", base_index)

        def _pad_to_bytes(text: str, target_bytes: int) -> bytes:
            norm = text.replace("\r\n", "\n")
            cur = len(norm.encode("utf-8"))
            need = target_bytes - cur
            check(need >= 0, f"base text already {cur}B > {target_bytes}B")
            if need == 0:
                out = norm
            elif need < 10:
                out = norm + (" " * need)
            else:
                out = norm + "\n<!-- " + ("x" * (need - 10)) + " -->"
            b = out.encode("utf-8")
            check(len(b) == target_bytes, f"expected {target_bytes}B, got {len(b)}B")
            return b

        # 3a. Exact soft boundary (15000 / 15000 / 10000 / 20000 / 20000) -> PASS
        (line / "AGENTS.md").write_bytes(_pad_to_bytes(base_agents, 15_000))
        (line / "STATUS.md").write_bytes(_pad_to_bytes(base_status, 15_000))
        (line / "文档" / "任务卡_README.md").write_bytes(_pad_to_bytes(base_index, 10_000))
        (line / "文档" / "关键数字.md").write_bytes(_pad_to_bytes("# 关键数字\n", 20_000))
        (line / "文档" / "环境坑.md").write_bytes(_pad_to_bytes("# 环境坑\n", 20_000))
        rc0, out0 = run(line)
        check(rc0 == 0 and "[A003] ✅" in out0, f"exact soft boundaries must PASS A003:\n{out0}")

        # 3b. Soft WARN only (rc=0): AGENTS 18KB (must NOT fail 15-25KB mature projects!), STATUS 18KB, index 12KB, 关键数字 22KB, 环境坑 22KB
        (line / "AGENTS.md").write_bytes(_pad_to_bytes(base_agents, 18_000))
        write(line / "STATUS.md", base_status)
        write(line / "文档" / "任务卡_README.md", base_index)
        (line / "文档" / "关键数字.md").unlink()
        (line / "文档" / "环境坑.md").unlink()
        rc_ag_soft, out_ag_soft = run(line)
        check(rc_ag_soft == 0 and "[A003] ⚠️" in out_ag_soft and "18000B" in out_ag_soft, f"AGENTS 18KB must soft-WARN:\n{out_ag_soft}")

        write(line / "AGENTS.md", base_agents)
        (line / "STATUS.md").write_bytes(_pad_to_bytes(base_status, 18_000))
        rc_st_soft, out_st_soft = run(line)
        check(rc_st_soft == 0 and "[A003] ⚠️" in out_st_soft and "18000B" in out_st_soft and "archive_status.py" in out_st_soft, f"STATUS 18KB must soft-WARN:\n{out_st_soft}")

        write(line / "STATUS.md", base_status)
        (line / "文档" / "任务卡_README.md").write_bytes(_pad_to_bytes(base_index, 12_000))
        rc_idx_soft, out_idx_soft = run(line)
        check(rc_idx_soft == 0 and "[A003] ⚠️" in out_idx_soft and "12000B" in out_idx_soft, f"index 12KB must soft-WARN:\n{out_idx_soft}")

        write(line / "文档" / "任务卡_README.md", base_index)
        (line / "文档" / "关键数字.md").write_bytes(_pad_to_bytes("# 关键数字\n", 22_000))
        rc_kn_soft, out_kn_soft = run(line)
        check(rc_kn_soft == 0 and "[A003] ⚠️" in out_kn_soft and "关键数字.md" in out_kn_soft and "冷热分片" in out_kn_soft, f"关键数字 22KB must soft-WARN:\n{out_kn_soft}")
        (line / "文档" / "关键数字.md").unlink()

        (line / "文档" / "环境坑.md").write_bytes(_pad_to_bytes("# 环境坑\n", 22_000))
        rc_ep_soft, out_ep_soft = run(line)
        check(rc_ep_soft == 0 and "[A003] ⚠️" in out_ep_soft and "环境坑.md" in out_ep_soft, f"环境坑 22KB must soft-WARN:\n{out_ep_soft}")
        (line / "文档" / "环境坑.md").unlink()

        # 3c. Hard FAIL on STATUS > 40KB and AGENTS > 25KB; role executor/reviewer NEVER blocked!
        old_hist = "\n\n".join(_mk_block(d, f"T1 历史{d}", 1200) for d in range(1, 13))
        valid_latest = (
            "## Handoff（2026-09-15，最新交接）\n"
            "- **谁做的**：执行方\n"
            "- **改了什么**：完成 T2 更新。\n"
            "- **怎么验证的**：脚本通过。\n"
            "- **没做什么**：无。\n"
            "- **不确定处**：无。\n"
        )
        big_status_41k = f"# STATUS.md — 增量 Handoff\n\n> 只记增量。\n\n{old_hist}\n\n{valid_latest}"
        check(len(big_status_41k.encode("utf-8")) > 40_000, "big_status_41k must exceed 40KB")
        (line / "STATUS.md").write_bytes(big_status_41k.encode("utf-8"))
        (line / "AGENTS.md").write_bytes(_pad_to_bytes(base_agents, 26_000))
        rc_hard, out_hard = run(line)
        check(
            rc_hard == 1 and "[A003] ❌" in out_hard and f"{len(big_status_41k.encode('utf-8'))}B" in out_hard and "26000B" in out_hard,
            f"STATUS>40KB & AGENTS>25KB must FAIL:\n{out_hard}",
        )

        # Executor & reviewer roles must NOT be blocked by A003 even when both STATUS>40KB and AGENTS>25KB
        cards_dir = line / "文档" / "任务卡"
        write(
            cards_dir / "T2_方法.md",
            "# T2 方法\n> 依赖：无\n\n## 进度回写\n- 状态：🟡待复核\n"
            "- 执行方：工具【CLI】/ 模型【Gemini 4 Neon】/ 家族【Google】/ 开工【2026-09-15】/ 交回【2026-09-15】；产物【a.md】；一句话结果【完成】；偏离或疑点【无】\n"
            "- 复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【GLM】/ 日期【2026-09-15】；结论【PASS】；报告【r.md】\n",
        )
        res_ex = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--role", "executor", "--card", "T2", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_ex.returncode == 0 and "[A003]" not in res_ex.stdout, f"executor role must not fail A003:\n{res_ex.stdout}")
        res_rv = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(line), "--role", "reviewer", "--card", "T2", "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(res_rv.returncode == 0 and "[A003]" not in res_rv.stdout, f"reviewer role must not fail A003:\n{res_rv.stdout}")

    # --- 4. sync_board.py --auto-archive / --no-auto-archive / --check zero-write / AGENTS §3 untouched ---
    with tempfile.TemporaryDirectory() as temp:
        line = build(Path(temp) / "sync_auto")
        ag_txt = (line / "AGENTS.md").read_text(encoding="utf-8")
        # Give §3 8 snapshots so we prove sync_board --auto-archive NEVER touches AGENTS §3
        sec3_8 = "\n".join(f"- ✅ 2026-09-{d:02d}：快照 {d}" for d in range(8, 16))
        ag_txt = ag_txt.replace("- 2026-09-15：初稿完成", sec3_8)
        ag_txt = ag_txt.replace("## 4. 任务看板\n- [x] T1 初稿\n- [ ] T2 方法", "## 4. 任务看板\n<!-- board:start -->\n- [x] T1 初稿\n<!-- board:end -->")
        write(line / "AGENTS.md", ag_txt)
        write(line / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
        write(line / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        segs_8 = [_mk_block(d, f"T1 联动{d}", 800) for d in range(8, 16)]  # 8 blocks ~20KB
        orig_st = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_8) + "\n"
        write(line / "STATUS.md", orig_st)

        def _run_sb(*extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(line), *extra],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )

        # Mutual exclusion -> rc=2
        r_mut = _run_sb("--auto-archive", "--no-auto-archive")
        check(r_mut.returncode == 2, f"--auto-archive + --no-auto-archive must exit 2: {r_mut.returncode}")

        # Default (auto_archive_on_sync=False) -> STATUS.md untouched
        r_def = _run_sb()
        check(r_def.returncode == 0, f"default sync_board failed:\n{r_def.stdout}\n{r_def.stderr}")
        check((line / "STATUS.md").read_text(encoding="utf-8") == orig_st, "default sync_board must NOT touch STATUS.md")
        check(not list((line / "文档").glob("STATUS_归档_*.md")), "default sync_board must not create STATUS archive")

        # --check --auto-archive -> strictly zero-write even with config auto_archive_on_sync=true
        write(line / "handoff_config.json", '{"auto_archive_on_sync": true}\n')
        r_chk = _run_sb("--check", "--auto-archive")
        check(r_chk.returncode == 0, f"--check --auto-archive failed:\n{r_chk.stdout}\n{r_chk.stderr}")
        check((line / "STATUS.md").read_text(encoding="utf-8") == orig_st, "--check must never write STATUS.md")
        check(not list((line / "文档").glob("STATUS_归档_*.md")), "--check must never create archive file")

        # --no-auto-archive overrides config auto_archive_on_sync=true
        r_no = _run_sb("--no-auto-archive")
        check(r_no.returncode == 0, f"--no-auto-archive failed:\n{r_no.stdout}\n{r_no.stderr}")
        check((line / "STATUS.md").read_text(encoding="utf-8") == orig_st, "--no-auto-archive must override config")

        # Config auto_archive_on_sync=true triggers STATUS.md archive while leaving AGENTS §3 untouched
        r_cfg = _run_sb()
        check(r_cfg.returncode == 0 and "STATUS.md：已归档" in r_cfg.stdout, f"config auto_archive_on_sync=true must archive STATUS:\n{r_cfg.stdout}")
        check(len((line / "STATUS.md").read_bytes()) <= 15_000, "synced auto-archived STATUS must be <=15KB")
        check(list((line / "文档").glob("STATUS_归档_*.md")), "STATUS archive must exist")
        check(not list((line / "文档").glob("AGENTS_归档_*.md")), "sync_board --auto-archive must NEVER archive AGENTS §3")
        check("快照 8" in (line / "AGENTS.md").read_text(encoding="utf-8"), "AGENTS §3 entries must remain untouched")

        # Malformed marker -> sync_board fails (rc=1) and must NOT archive STATUS.md
        write(line / "STATUS.md", orig_st)
        for old_a in (line / "文档").glob("STATUS_归档_*.md"):
            old_a.unlink()
        write(line / "AGENTS.md", ag_txt.replace("<!-- board:end -->", ""))
        r_bad = _run_sb("--auto-archive")
        check(r_bad.returncode == 1, "malformed marker must fail sync_board")
        check((line / "STATUS.md").read_text(encoding="utf-8") == orig_st, "failed sync_board must NOT archive STATUS.md")

    # --- 5. Docs & template keywords ---
    st_tpl = (REPO / "assets" / "STATUS.md").read_text(encoding="utf-8")
    for kw in ("原始事实直传", "相对路径", "SHA-256", "退出码", "双阈滑动窗口"):
        check(kw in st_tpl, f"assets/STATUS.md missing T10 keyword: {kw}")
    adv_md = (REPO / "references" / "advanced.md").read_text(encoding="utf-8")
    for kw in (
        "status_keep_blocks",
        "status_max_bytes",
        "status_min_keep_blocks",
        "auto_archive_on_sync",
        "a003_strict",
        "冷热分片",
        "原始事实直传",
        "协同锁",
    ):
        check(kw in adv_md, f"references/advanced.md missing T10 keyword: {kw}")


def test_061_archive_fault_injection_and_edge_fixes() -> None:
    """0.6.1 archive/sync fault injection and edge cases (Windows handle lock, txn crash recovery,
    misplaced board markers in §3/§3.5, sync anomaly auto-archive disable, mixed dates & H2+H3 Counter,
    BOM disk size on A003, extreme JSON configs & fdopen cleanup)."""
    import contextlib
    import io
    import json
    from collections import Counter
    from unittest import mock

    def _mk_block(day: int, tag: str, pad_chars: int = 20) -> str:
        return (
            f"## Handoff（2026-09-{day:02d}，{tag}）\n"
            "- **谁做的**：执行方\n"
            f"- **改了什么**：第 {day} 轮 {tag} {'数' * pad_chars}\n"
            "- **怎么验证的**：脚本通过\n"
            "- **没做什么**：无\n"
            "- **不确定处**：无"
        )

    # --- #2: Archive half-write failure (Windows read-only handle lock on STATUS.md), retry 0 dup,
    #         crash txn recovery, and preserving legitimate identical-body blocks ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        line = build(td / "half_write_lock")
        segs_7 = [_mk_block(d, f"T1 样本{d}", 25) for d in range(1, 8)]
        orig_7 = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_7) + "\n"
        status_fp = line / "STATUS.md"
        write(status_fp, orig_7)

        # 2a. Hold STATUS.md open on Windows (blocks os.replace with PermissionError); fallback monkeypatch on POSIX
        if os.name == "nt":
            with open(status_fp, "rb"):
                rc_fail, _, err_fail = run_archiver(line)
        else:
            real_replace = os.replace

            def _block_status(src: object, dst: object) -> None:
                if Path(str(dst)).resolve() == status_fp.resolve():
                    raise PermissionError("simulated STATUS.md lock")
                real_replace(src, dst)

            with mock.patch.object(os, "replace", side_effect=_block_status):
                buf_err = io.StringIO()
                with contextlib.redirect_stderr(buf_err), contextlib.redirect_stdout(io.StringIO()):
                    rc_fail = archiver_mod.main([str(line), "--today", TODAY])
                err_fail = buf_err.getvalue()

        check(rc_fail == 1, f"#2 locked STATUS.md archive must fail rc=1, got {rc_fail} ({err_fail})")
        check(status_fp.read_text(encoding="utf-8") == orig_7, "#2 STATUS.md must stay intact after failed archive")
        check(not list((line / "文档").glob("STATUS_归档_*.md")), "#2 half-written new archive must be rolled back & deleted")
        check(not (line / "文档" / ".archive_status.txn.json").exists(), "#2 txn journal must be cleaned after verified rollback")

        # Retry after releasing handle -> exactly 5 kept + 2 archived = 7 total (NEVER 9!)
        rc_ok, out_ok, _ = run_archiver(line)
        check(rc_ok == 0 and "已归档 2 段" in out_ok and "保留 5 段" in out_ok, f"#2 retry after unlock must archive 2/7:\n{out_ok}")
        kept_blks = hl_mod.handoff_blocks(status_fp.read_text(encoding="utf-8"))
        arch_files = list((line / "文档").glob("STATUS_归档_*.md"))
        check(len(arch_files) == 1, f"#2 expected 1 archive file, got {arch_files}")
        arch_blks = hl_mod.handoff_blocks(arch_files[0].read_text(encoding="utf-8"))
        check(len(kept_blks) == 5 and len(arch_blks) == 2, f"#2 total blocks must be 5+2=7, got {len(kept_blks)}+{len(arch_blks)}")

        # 2b. Existing archive with legitimate identical-body record + locked STATUS.md -> rollback restores exact original archive, retry keeps both identical records
        line_dup = build(td / "legit_same_body")
        same_body_seg = _mk_block(1, "T1 合法同文", 20)
        segs_dup = [same_body_seg, *[_mk_block(d, f"T1 后续{d}", 20) for d in range(2, 7)]]
        write(line_dup / "STATUS.md", "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_dup) + "\n")
        pre_arch = line_dup / "文档" / "STATUS_归档_至2026-09-01.md"
        pre_arch_content = f"# STATUS 归档（原样迁出，至 2026-09-01）\n\n> 历史。\n\n{same_body_seg}\n"
        write(pre_arch, pre_arch_content)
        pre_arch_bytes = pre_arch.read_bytes()

        if os.name == "nt":
            with open(line_dup / "STATUS.md", "rb"):
                rc_df, _, _ = run_archiver(line_dup)
        else:
            real_replace = os.replace

            def _block_dup(src: object, dst: object) -> None:
                if Path(str(dst)).resolve() == (line_dup / "STATUS.md").resolve():
                    raise PermissionError("simulated lock")
                real_replace(src, dst)

            with mock.patch.object(os, "replace", side_effect=_block_dup):
                with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    rc_df = archiver_mod.main([str(line_dup), "--today", TODAY])
        check(rc_df == 1, "#2b locked archive append must fail")
        check(pre_arch.read_bytes() == pre_arch_bytes, "#2b existing archive must roll back byte-identically")

        rc_dok, _, _ = run_archiver(line_dup)
        check(rc_dok == 0, "#2b retry after unlock must succeed")
        check(len(hl_mod.handoff_blocks(pre_arch.read_text(encoding="utf-8"))) == 2, "#2b legitimate identical-body block must NOT be deduplicated away")

        # 2c. Simulated SIGKILL crash after archive write (leaving txn + bak + half-written archive) -> next run recovers cleanly with 0 duplication
        line_crash = build(td / "crash_recovery")
        write(line_crash / "STATUS.md", orig_7)
        orig_st_b = (line_crash / "STATUS.md").read_bytes()
        # Run once on a copy to capture exact expected archive + status bytes
        line_ref = build(td / "crash_ref")
        write(line_ref / "STATUS.md", orig_7)
        check(run_archiver(line_ref)[0] == 0, "ref run must pass")
        ref_arch_fp = line_ref / "文档" / "STATUS_归档_至2026-09-02.md"
        exp_arch_b = ref_arch_fp.read_bytes()
        exp_st_b = (line_ref / "STATUS.md").read_bytes()

        # Plant crash state: arch file already written, STATUS.md still orig, txn journal present
        crash_arch_fp = line_crash / "文档" / "STATUS_归档_至2026-09-02.md"
        crash_arch_fp.parent.mkdir(parents=True, exist_ok=True)
        crash_arch_fp.write_bytes(exp_arch_b)
        import hashlib as _hl_hash
        (line_crash / "文档" / ".archive_status.txn.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "status_rel": "STATUS.md",
                    "arch_rel": "文档/STATUS_归档_至2026-09-02.md",
                    "orig_status_sha256": _hl_hash.sha256(orig_st_b).hexdigest(),
                    "expected_status_sha256": _hl_hash.sha256(exp_st_b).hexdigest(),
                    "orig_arch_existed": False,
                    "orig_arch_sha256": None,
                    "expected_arch_sha256": _hl_hash.sha256(exp_arch_b).hexdigest(),
                }
            ),
            encoding="utf-8",
        )
        rc_rec, out_rec, _ = run_archiver(line_crash)
        check(rc_rec == 0, f"#2c crash recovery must succeed:\n{out_rec}")
        check(len(hl_mod.handoff_blocks((line_crash / "STATUS.md").read_text(encoding="utf-8"))) == 5, "#2c 5 kept after crash recovery")
        check(len(hl_mod.handoff_blocks(crash_arch_fp.read_text(encoding="utf-8"))) == 2, "#2c 2 archived (0 dup) after crash recovery")
        check(not (line_crash / "文档" / ".archive_status.txn.json").exists(), "#2c txn journal must be cleaned")

    # --- #4: sync_board misplaced markers in §3 / §3.5 + disable --auto-archive on missing marker / dup card / unparsed card ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        segs_12 = [_mk_block(d, f"T8 第{d}轮" if d == 1 else f"T1 第{d}轮", 40) for d in range(1, 13)]
        big_st = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_12) + "\n"

        def _prep_sb_case(name: str) -> Path:
            lp = build(td / name)
            write(lp / "文档" / "任务卡_README.md", (ASSETS_DIR / "任务卡_README.md").read_text(encoding="utf-8"))
            write(lp / "STATUS.md", big_st)
            return lp

        def _run_sb_on(lp: Path, *extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(lp), *extra],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )

        # 4a. Valid board markers misplaced inside §3 -> rc=1, AGENTS §3 untouched, STATUS not archived
        lp3 = _prep_sb_case("misplaced_sec3")
        write(lp3 / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        ag3 = (
            "# AGENTS\n\n> **Scope: line**\n\n"
            "## 3. 现在在哪\n<!-- board:start -->\n- [x] T1 初稿\n<!-- board:end -->\n\n"
            "## 3.5 决策登记表\n| ID | 决策 |\n|---|---|\n\n"
            "## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(lp3 / "AGENTS.md", ag3)
        r3 = _run_sb_on(lp3, "--auto-archive")
        check(r3.returncode == 1 and "拒绝写入" in (r3.stdout + r3.stderr), f"#4a §3 misplaced marker must fail:\n{r3.stdout}\n{r3.stderr}")
        check((lp3 / "AGENTS.md").read_text(encoding="utf-8") == ag3, "#4a AGENTS §3 must stay byte-identical")
        check((lp3 / "STATUS.md").read_text(encoding="utf-8") == big_st, "#4a STATUS must NOT be archived")

        # 4b. Valid board markers misplaced inside §3.5 -> rc=1, AGENTS §3.5 untouched, STATUS not archived
        lp35 = _prep_sb_case("misplaced_sec35")
        write(lp35 / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        ag35 = (
            "# AGENTS\n\n> **Scope: line**\n\n"
            "## 3. 现在在哪\n- 2026-09-15：初稿\n\n"
            "## 3.5 决策登记表\n<!-- board:start -->\n- [x] T1 初稿\n<!-- board:end -->\n\n"
            "## 4. 任务看板\n- [x] T1 初稿\n"
        )
        write(lp35 / "AGENTS.md", ag35)
        r35 = _run_sb_on(lp35, "--auto-archive")
        check(r35.returncode == 1 and "拒绝写入" in (r35.stdout + r35.stderr), f"#4b §3.5 misplaced marker must fail:\n{r35.stdout}\n{r35.stderr}")
        check((lp35 / "AGENTS.md").read_text(encoding="utf-8") == ag35, "#4b AGENTS §3.5 must stay byte-identical")
        check((lp35 / "STATUS.md").read_text(encoding="utf-8") == big_st, "#4b STATUS must NOT be archived")

        # 4c. Missing board marker (legacy project) -> rc=0 compat preserved, but --auto-archive disabled!
        lp_miss = _prep_sb_case("missing_board_marker")
        write(lp_miss / "文档" / "任务卡" / "T1_初稿.md", "# T1 初稿\n> 依赖：无\n\n## 进度回写\n- 状态：✅已收口\n")
        r_miss = _run_sb_on(lp_miss, "--auto-archive")
        check(r_miss.returncode == 0 and "已禁用本次 STATUS.md 自动归档联动" in r_miss.stderr, f"#4c missing marker must keep rc=0 and disable auto-archive:\n{r_miss.stdout}\n{r_miss.stderr}")
        check((lp_miss / "STATUS.md").read_text(encoding="utf-8") == big_st, "#4c missing marker must NOT archive STATUS.md")

        # 4d. Duplicate card ID T8 -> --auto-archive disabled!
        lp_dup = _prep_sb_case("dup_card_t8")
        ag_ok = (lp_dup / "AGENTS.md").read_text(encoding="utf-8").replace(
            "## 4. 任务看板\n- [x] T1 初稿\n- [ ] T2 方法",
            "## 4. 任务看板\n<!-- board:start -->\n- [x] T1 初稿\n<!-- board:end -->",
        )
        write(lp_dup / "AGENTS.md", ag_ok)
        write(lp_dup / "文档" / "任务卡" / "T8_甲.md", "# T8 甲\n> 依赖：无\n\n## 进度回写\n- 状态：⏳执行中\n")
        write(lp_dup / "文档" / "任务卡" / "T8_乙.md", "# T8 乙\n> 依赖：无\n\n## 进度回写\n- 状态：⏳执行中\n")
        r_dup = _run_sb_on(lp_dup, "--auto-archive")
        check("已禁用本次 STATUS.md 自动归档联动" in r_dup.stderr and "重复卡号" in r_dup.stderr, f"#4d dup card must disable auto-archive:\n{r_dup.stderr}")
        check((lp_dup / "STATUS.md").read_text(encoding="utf-8") == big_st, "#4d dup card must NOT archive STATUS.md")

        # 4e. Unparsed card state on T8 -> --auto-archive disabled so active T8 block is never evicted!
        lp_unp = _prep_sb_case("unparsed_card_t8")
        write(lp_unp / "AGENTS.md", ag_ok)
        write(lp_unp / "文档" / "任务卡" / "T8_坏状态.md", "# T8 坏状态\n> 依赖：无\n\n## 进度回写\n- 状态：无法识别的文字\n")
        r_unp = _run_sb_on(lp_unp, "--auto-archive")
        check("已禁用本次 STATUS.md 自动归档联动" in r_unp.stderr and "状态行无法解析" in r_unp.stderr, f"#4e unparsed card must disable auto-archive:\n{r_unp.stderr}")
        check((lp_unp / "STATUS.md").read_text(encoding="utf-8") == big_st, "#4e unparsed card must NOT archive STATUS.md")

    # --- #5: Mixed dates (1, 5, 2, 3, 4) keeps newest 5 & 4 in original order; ambiguous order stops;
    #         cross-level H2+H3 container never duplicates prose & passes exact Counter conservation ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)

        # 5a. Mixed dates 1, 5, 2, 3, 4 with --keep 5 --max-bytes 2500 --min-keep 2 -> keeps 5 & 4 in original order (5 before 4)
        lp_mix = build(td / "mixed_dates")
        segs_mix = [_mk_block(d, f"T1 第{d}日", 260) for d in (1, 5, 2, 3, 4)]  # each ~950B
        write(lp_mix / "STATUS.md", "# STATUS\n\n> 增量。\n\n" + "\n\n".join(segs_mix) + "\n")
        rc_m, out_m, _ = run_archiver(lp_mix, "--keep", "5", "--max-bytes", "2500", "--min-keep", "2")
        check(rc_m == 0 and "已归档 3 段" in out_m and "保留 2 段" in out_m, f"#5a mixed dates archive mismatch:\n{out_m}")
        kept_m = hl_mod.handoff_blocks((lp_mix / "STATUS.md").read_text(encoding="utf-8"))
        check(len(kept_m) == 2 and "2026-09-05" in kept_m[0] and "2026-09-04" in kept_m[1],
              f"#5a must keep day 5 then day 4 in original order, got: {[b.splitlines()[0] for b in kept_m]}")
        arch_m_txt = list((lp_mix / "文档").glob("STATUS_归档_*.md"))[0].read_text(encoding="utf-8")
        check("2026-09-01" in arch_m_txt and "2026-09-02" in arch_m_txt and "2026-09-03" in arch_m_txt and "2026-09-05" not in arch_m_txt,
              "#5a archive must contain days 1, 2, 3 only")

        # 5b. Ambiguous direction (mixed dates + undated block) -> fails cleanly (rc=1) with zero writes
        lp_amb = build(td / "ambiguous_order")
        undated_blk = "## Handoff（无日期记录）\n- **谁做的**：执行方\n- **改了什么**：无日期\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无"
        amb_st = "# STATUS\n\n" + "\n\n".join([_mk_block(1, "T1 a", 20), undated_blk, _mk_block(5, "T1 b", 20), _mk_block(2, "T1 c", 20)]) + "\n"
        write(lp_amb / "STATUS.md", amb_st)
        rc_amb, _, err_amb = run_archiver(lp_amb, "--keep", "2", "--max-bytes", "0")
        check(rc_amb == 1 and "方向不明" in err_amb, f"#5b ambiguous undated+mixed must stop rc=1:\n{err_amb}")
        check((lp_amb / "STATUS.md").read_text(encoding="utf-8") == amb_st, "#5b STATUS must stay untouched")
        check(not list((lp_amb / "文档").glob("STATUS_归档_*.md")), "#5b no archive file may be created")

        # 5c. Cross-level H2 container + prose + two H3 handoffs, --keep 1 --max-bytes 0 -> container prose appears ONCE, exact Counter conservation
        lp_h23 = build(td / "h2_h3_container")
        h23_orig = (
            "# STATUS.md\n\n> 增量交接。\n\n"
            "## Handoff（2026-09-01，普通段）\n"
            "- **谁做的**：执行方\n- **改了什么**：普通段正文\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无\n\n"
            "## 阶段二分组容器\n\n"
            "这是阶段二分组的唯一说明文字，绝不能被复制到两份文件中。\n\n"
            "### Handoff（2026-09-02，子段一）\n"
            "- **谁做的**：执行方\n- **改了什么**：子段一正文\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无\n\n"
            "### Handoff（2026-09-03，子段二）\n"
            "- **谁做的**：执行方\n- **改了什么**：子段二正文\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无\n"
        )
        write(lp_h23 / "STATUS.md", h23_orig)
        rc_c23, out_c23, _ = run_archiver(lp_h23, "--keep", "1", "--max-bytes", "0")
        check(rc_c23 == 0 and "已归档 2 段" in out_c23 and "保留 1 段" in out_c23, f"#5c H2+H3 archive mismatch:\n{out_c23}")
        kept_h23 = (lp_h23 / "STATUS.md").read_text(encoding="utf-8")
        arch_h23 = (lp_h23 / "文档" / "STATUS_归档_至2026-09-02.md").read_text(encoding="utf-8")
        check("阶段二分组容器" in kept_h23 and "阶段二分组容器" not in arch_h23, "#5c container heading must appear ONLY in kept STATUS.md")
        check("唯一说明文字" in kept_h23 and "唯一说明文字" not in arch_h23, "#5c container prose must appear ONLY in kept STATUS.md")
        # Exact non-empty line Counter check (excluding newly added > archive ref line and 2-line archive header)
        orig_c = Counter(ln.strip() for ln in h23_orig.splitlines() if ln.strip())
        kept_lines_no_ref = [ln.strip() for ln in kept_h23.splitlines() if ln.strip() and "STATUS_归档_至2026-09-02.md" not in ln]
        arch_lines_no_hdr = [
            ln.strip()
            for ln in arch_h23.splitlines()
            if ln.strip() and not ln.startswith("# STATUS 归档") and not ln.startswith("> 自 `STATUS.md` 原样移出")
        ]
        check(Counter(kept_lines_no_ref) + Counter(arch_lines_no_hdr) == orig_c, "#5c exact non-empty line Counter must match 1:1")

    # --- #6: BOM files at A003 exact disk byte boundaries (40,001 / 25,001 / 10,001 / 20,001 B) ---
    with tempfile.TemporaryDirectory() as temp:
        line_bom = build(Path(temp) / "bom_a003")
        base_ag = (line_bom / "AGENTS.md").read_text(encoding="utf-8")
        base_st = (line_bom / "STATUS.md").read_text(encoding="utf-8")
        base_idx = "# 任务卡索引\n\n| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n|---|---|---|---|---|\n"

        def _pad_with_bom(text: str, total_disk_bytes: int) -> bytes:
            norm = text.replace("\r\n", "\n")
            raw = b"\xef\xbb\xbf" + norm.encode("utf-8")
            need = total_disk_bytes - len(raw)
            check(need >= 10, f"need >=10B slack, got {need}")
            out = raw + ("\n<!-- " + ("b" * (need - 10)) + " -->").encode("utf-8")
            check(len(out) == total_disk_bytes, f"BOM disk size mismatch: {len(out)} vs {total_disk_bytes}")
            return out

        (line_bom / "AGENTS.md").write_bytes(_pad_with_bom(base_ag, 25_001))
        (line_bom / "STATUS.md").write_bytes(_pad_with_bom(base_st, 40_001))
        rc_bh, out_bh = run(line_bom)
        check(rc_bh == 1 and "[A003] ❌" in out_bh and "25001B" in out_bh and "40001B" in out_bh,
              f"#6 BOM 25,001B AGENTS & 40,001B STATUS must FAIL A003 with exact disk sizes:\n{out_bh}")

        write(line_bom / "AGENTS.md", base_ag)
        write(line_bom / "STATUS.md", base_st)
        (line_bom / "文档").mkdir(parents=True, exist_ok=True)
        (line_bom / "文档" / "任务卡_README.md").write_bytes(_pad_with_bom(base_idx, 10_001))
        (line_bom / "文档" / "关键数字.md").write_bytes(_pad_with_bom("# 关键数字\n", 20_001))
        (line_bom / "文档" / "环境坑.md").write_bytes(_pad_with_bom("# 环境坑\n", 20_001))
        rc_bs, out_bs = run(line_bom)
        check(rc_bs == 0 and "[A003] ⚠️" in out_bs and "10001B" in out_bs and "20001B" in out_bs,
              f"#6 BOM 10,001B index & 20,001B ref tables must soft-WARN A003:\n{out_bs}")

    # --- #7: Extreme JSON configs (5,000-digit int ValueError & 1,100-level nested list RecursionError)
    #         + os.fdopen failure in write_with_eol closes fd before unlink (0 .tmp residue on Windows) ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        for cname, payload_txt in (
            ("int5000", '{"status_max_bytes": ' + ("9" * 5000) + "}\n"),
            ("nest1100", '{"status_keep_blocks": ' + ("[" * 1100) + "1" + ("]" * 1100) + "}\n"),
        ):
            lp_ex = build(td / f"extreme_{cname}")
            (lp_ex / "handoff_config.json").write_text(payload_txt, encoding="utf-8")
            c_ex = hl_mod.load_handoff_config(lp_ex)
            check(bool(c_ex.warnings) and "解析失败" in c_ex.warnings[0], f"#7 {cname} must warn and fallback: {c_ex.warnings}")
            check(c_ex.status_keep_blocks == 5 and c_ex.status_max_bytes == 15000, f"#7 {cname} must return defaults")
            rc_ck, out_ck = run(lp_ex)
            check(rc_ck == 0 and "解析失败" in out_ck, f"#7 check_handoff on {cname} must not crash:\n{out_ck}")
            rc_ar, out_ar, _ = run_archiver(lp_ex, "--dry-run")
            check(rc_ar == 0 and "解析失败" in out_ar, f"#7 archive_status on {cname} must not crash:\n{out_ar}")
            r_sb_ex = subprocess.run(
                [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(lp_ex)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )
            check(r_sb_ex.returncode == 0 and "解析失败" in r_sb_ex.stderr, f"#7 sync_board on {cname} must not crash:\n{r_sb_ex.stderr}")

        # 7b. Fault injection: os.fdopen fails -> original file intact AND 0 .tmp residue (even on Windows)
        fd_dir = td / "fdopen_fail"
        fd_dir.mkdir()
        target_fp = fd_dir / "target.md"
        target_fp.write_bytes(b"original-content\n")
        with mock.patch.object(os, "fdopen", side_effect=OSError("injected fdopen failure")):
            raised = False
            try:
                hl_mod.write_with_eol(target_fp, "new-content\n", "\n")
            except OSError:
                raised = True
            check(raised, "#7b write_with_eol must propagate OSError when os.fdopen fails")
        check(target_fp.read_bytes() == b"original-content\n", "#7b target file must remain intact")
        leftover_tmps = list(fd_dir.glob("*.tmp"))
        check(not leftover_tmps, f"#7b Windows must leave 0 .tmp files after fdopen failure, found: {leftover_tmps}")


def test_061_archive_interrupt_and_crash_recovery() -> None:
    """0.6.1 interrupt & crash recovery regressions:
    - KeyboardInterrupt on return event of 2nd replace (committed -> never delete archive) & 1st replace (half-write -> rollback or retain txn);
    - Real child process os._exit(73) after archive replace leaves zero lock deadlock;
    - External non-cooperative append at atomic_write_bytes entry and after temp file creation is caught before os.replace;
    - Missing / empty cards_dir keeps rc=0 and board content intact while disabling --auto-archive."""
    import shutil as _shutil
    import time as _time
    from datetime import date as _date
    from unittest import mock

    def _mk_block(day: int, tag: str, pad_chars: int = 20) -> str:
        return (
            f"## Handoff（2026-09-{day:02d}，{tag}）\n"
            "- **谁做的**：执行方\n"
            f"- **改了什么**：第 {day} 轮 {tag} {'数' * pad_chars}\n"
            "- **怎么验证的**：脚本通过\n"
            "- **没做什么**：无\n"
            "- **不确定处**：无"
        )

    # --- R3 #1a & #1b & #1c: KeyboardInterrupt on real atomic_write_bytes return events ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        segs_7 = [_mk_block(d, f"T1 样本{d}", 25) for d in range(1, 8)]
        orig_7 = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_7) + "\n"

        # 1a: Interrupt on return event of 2nd replace (STATUS.md already committed on disk -> MUST keep archive 5+2=7!)
        lp_2nd = build(td / "ki_after_2nd_replace")
        write(lp_2nd / "STATUS.md", orig_7)
        st_2nd = (lp_2nd / "STATUS.md").resolve()
        fired_2nd = [False]

        def _trace_2nd(frame: object, event: str, arg: object) -> object:
            co = getattr(frame, "f_code", None)
            if co is not None and co.co_name == "atomic_write_bytes" and event == "return":
                p = getattr(frame, "f_locals", {}).get("path")
                if p is not None and Path(p).resolve() == st_2nd and not fired_2nd[0]:
                    fired_2nd[0] = True
                    raise KeyboardInterrupt("injected after STATUS.md replace")
            return _trace_2nd

        cfg_2nd = hl_mod.load_handoff_config(lp_2nd)
        got_ki = False
        sys.settrace(_trace_2nd)
        try:
            archiver_mod.archive_status_file(lp_2nd, cfg_2nd, keep=5, max_bytes=0, today=_date(2026, 9, 20))
        except KeyboardInterrupt:
            got_ki = True
        finally:
            sys.settrace(None)
        check(got_ki and fired_2nd[0], "#1a trace must inject KeyboardInterrupt on STATUS.md replace return")
        kept_2nd = hl_mod.handoff_blocks((lp_2nd / "STATUS.md").read_text(encoding="utf-8"))
        arch_files_2nd = list((lp_2nd / "文档").glob("STATUS_归档_*.md"))
        check(len(arch_files_2nd) == 1, f"#1a committed archive MUST NOT be deleted after 2nd-replace interrupt, got {arch_files_2nd}")
        arch_2nd = hl_mod.handoff_blocks(arch_files_2nd[0].read_text(encoding="utf-8"))
        check(len(kept_2nd) == 5 and len(arch_2nd) == 2, f"#1a must preserve 5+2=7 blocks, got {len(kept_2nd)}+{len(arch_2nd)}")
        check(not (lp_2nd / "文档" / hl_mod.STATUS_TXN_FILENAME).exists(), "#1a committed txn journal must be cleaned")
        rc_re2, out_re2, _ = run_archiver(lp_2nd, "--keep", "5", "--max-bytes", "0")
        check(rc_re2 == 0 and "无需归档" in out_re2, f"#1a rerun must succeed with no-op:\n{out_re2}")
        check(len(hl_mod.handoff_blocks(arch_files_2nd[0].read_text(encoding="utf-8"))) == 2, "#1a rerun must keep 2 archived blocks")

        # 1b: Interrupt on return event of 1st replace (STATUS_归档_*.md committed, STATUS.md still 7 blocks -> rollback & rerun 5+2, NEVER 5+4!)
        lp_1st = build(td / "ki_after_1st_replace")
        write(lp_1st / "STATUS.md", orig_7)
        fired_1st = [False]

        def _trace_1st(frame: object, event: str, arg: object) -> object:
            co = getattr(frame, "f_code", None)
            if co is not None and co.co_name == "atomic_write_bytes" and event == "return":
                p = getattr(frame, "f_locals", {}).get("path")
                if p is not None and Path(p).name.startswith("STATUS_归档_") and not fired_1st[0]:
                    fired_1st[0] = True
                    raise KeyboardInterrupt("injected after archive replace")
            return _trace_1st

        cfg_1st = hl_mod.load_handoff_config(lp_1st)
        got_ki1 = False
        sys.settrace(_trace_1st)
        try:
            archiver_mod.archive_status_file(lp_1st, cfg_1st, keep=5, max_bytes=0, today=_date(2026, 9, 20))
        except KeyboardInterrupt:
            got_ki1 = True
        finally:
            sys.settrace(None)
        check(got_ki1 and fired_1st[0], "#1b trace must inject KeyboardInterrupt on archive replace return")
        check(len(hl_mod.handoff_blocks((lp_1st / "STATUS.md").read_text(encoding="utf-8"))) == 7, "#1b STATUS.md must still have 7 blocks")
        check(not list((lp_1st / "文档").glob("STATUS_归档_*.md")), "#1b half-written archive must be rolled back")
        check(not (lp_1st / "文档" / hl_mod.STATUS_TXN_FILENAME).exists(), "#1b txn cleaned only after verified rollback")
        rc_re1, _, _ = run_archiver(lp_1st, "--keep", "5", "--max-bytes", "0")
        check(rc_re1 == 0, "#1b rerun must succeed")
        kept_re1 = hl_mod.handoff_blocks((lp_1st / "STATUS.md").read_text(encoding="utf-8"))
        arch_re1 = hl_mod.handoff_blocks(list((lp_1st / "文档").glob("STATUS_归档_*.md"))[0].read_text(encoding="utf-8"))
        check(len(kept_re1) == 5 and len(arch_re1) == 2, f"#1b rerun must produce 5+2=7 (never 5+4), got {len(kept_re1)}+{len(arch_re1)}")

        # 1c: Interrupt on 1st replace + rollback fails -> txn journal MUST be retained so next run recovers to 5+2=7!
        lp_1c = build(td / "ki_1st_rollback_fail")
        write(lp_1c / "STATUS.md", orig_7)
        fired_1c = [False]

        def _trace_1c(frame: object, event: str, arg: object) -> object:
            co = getattr(frame, "f_code", None)
            if co is not None and co.co_name == "atomic_write_bytes" and event == "return":
                p = getattr(frame, "f_locals", {}).get("path")
                if p is not None and Path(p).name.startswith("STATUS_归档_") and not fired_1c[0]:
                    fired_1c[0] = True
                    raise KeyboardInterrupt("injected 1st replace")
            return _trace_1c

        cfg_1c = hl_mod.load_handoff_config(lp_1c)
        with mock.patch.object(archiver_mod, "_restore_archive_conditionally", return_value=(False, "simulated locked archive")):
            sys.settrace(_trace_1c)
            try:
                archiver_mod.archive_status_file(lp_1c, cfg_1c, keep=5, max_bytes=0, today=_date(2026, 9, 20))
            except KeyboardInterrupt:
                pass
            finally:
                sys.settrace(None)
        check((lp_1c / "文档" / hl_mod.STATUS_TXN_FILENAME).is_file(), "#1c failed rollback MUST retain txn journal for recovery")
        rc_re1c, _, _ = run_archiver(lp_1c, "--keep", "5", "--max-bytes", "0")
        check(rc_re1c == 0, "#1c recovery rerun must succeed")
        kept_1c = hl_mod.handoff_blocks((lp_1c / "STATUS.md").read_text(encoding="utf-8"))
        arch_1c = hl_mod.handoff_blocks(list((lp_1c / "文档").glob("STATUS_归档_*.md"))[0].read_text(encoding="utf-8"))
        check(len(kept_1c) == 5 and len(arch_1c) == 2, f"#1c recovery must yield 5+2=7, got {len(kept_1c)}+{len(arch_1c)}")

    # --- R3 #2: Real child process os._exit(73) right after archive replace -> instant lock release & crash recovery ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        lp_exit = build(td / "hard_exit_73")
        segs_14 = [_mk_block(d, f"T1 第{d}段", 20) for d in range(1, 15)]
        write(lp_exit / "STATUS.md", "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_14) + "\n")
        crash_script = (
            "import os, sys\n"
            "from datetime import date\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(ASSETS_DIR)!r})\n"
            "import handoff_lib as hl, archive_status as ar\n"
            "root = Path(sys.argv[1])\n"
            "cfg = hl.load_handoff_config(root)\n"
            "orig_aw = hl.atomic_write_bytes\n"
            "def crash_after_arch(path, data, **kw):\n"
            "    orig_aw(path, data, **kw)\n"
            "    if Path(path).name.startswith('STATUS_归档_'):\n"
            "        os._exit(73)\n"
            "hl.atomic_write_bytes = crash_after_arch\n"
            "ar.archive_status_file(root, cfg, keep=5, max_bytes=0, today=date(2026, 9, 20))\n"
        )
        r_crash = subprocess.run(
            [sys.executable, "-B", "-c", crash_script, str(lp_exit)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_crash.returncode == 73, f"#2 child must hard-exit 73, got {r_crash.returncode}: {r_crash.stderr}")
        check(len(hl_mod.handoff_blocks((lp_exit / "STATUS.md").read_text(encoding="utf-8"))) == 14, "#2 pre-recovery STATUS must have 14 blocks")
        arch_pre = list((lp_exit / "文档").glob("STATUS_归档_*.md"))
        check(len(arch_pre) == 1 and len(hl_mod.handoff_blocks(arch_pre[0].read_text(encoding="utf-8"))) == 9, "#2 pre-recovery archive must have 9 blocks")
        check((lp_exit / "文档" / hl_mod.STATUS_TXN_FILENAME).is_file(), "#2 txn journal must exist after os._exit(73)")

        t0 = _time.monotonic()
        rc_rec2, out_rec2, err_rec2 = run_archiver(lp_exit, "--keep", "5", "--max-bytes", "0")
        elapsed = _time.monotonic() - t0
        check(rc_rec2 == 0, f"#2 rerun after os._exit(73) must succeed without stale lock block:\n{out_rec2}\n{err_rec2}")
        check(elapsed < 4.0, f"#2 kernel lock must release immediately without waiting 5s timeout (took {elapsed:.2f}s)")
        check(len(hl_mod.handoff_blocks((lp_exit / "STATUS.md").read_text(encoding="utf-8"))) == 5, "#2 post-recovery STATUS must have 5 blocks")
        check(len(hl_mod.handoff_blocks(arch_pre[0].read_text(encoding="utf-8"))) == 9, "#2 post-recovery archive must have 9 blocks (0 dup)")
        check(not (lp_exit / "文档" / hl_mod.STATUS_TXN_FILENAME).exists(), "#2 txn journal must be cleaned after recovery")

    # --- R3 #3: External non-cooperative append at atomic_write_bytes entry (before temp file) & after temp file creation ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        segs_7 = [_mk_block(d, f"T1 样本{d}", 25) for d in range(1, 8)]
        orig_7 = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_7) + "\n"
        ext_seg_8 = "\n" + _mk_block(8, "T1 外部第8段", 20) + "\n"

        for mode_label in ("at_entry_before_tmp", "after_tmp_before_replace"):
            lp_ext = build(td / f"ext_append_{mode_label}")
            st_fp = lp_ext / "STATUS.md"
            write(st_fp, orig_7)
            real_aw = hl_mod.atomic_write_bytes
            cfg_ext = hl_mod.load_handoff_config(lp_ext)

            def _ext_append_via_subprocess(target_st: Path) -> None:
                code = (
                    "from pathlib import Path; import sys\n"
                    "p = Path(sys.argv[1])\n"
                    "with open(p, 'ab') as f:\n"
                    "    f.write(sys.argv[2].encode('utf-8'))\n"
                )
                r_ap = subprocess.run([sys.executable, "-B", "-c", code, str(target_st), ext_seg_8], check=True)
                check(r_ap.returncode == 0, "external append helper failed")

            if mode_label == "at_entry_before_tmp":
                def _wrapped_aw(path: Path, data: bytes, **kw: object) -> None:
                    if Path(path).resolve() == st_fp.resolve():
                        _ext_append_via_subprocess(st_fp)
                    real_aw(path, data, **kw)  # type: ignore[arg-type]

                with mock.patch.object(hl_mod, "atomic_write_bytes", side_effect=_wrapped_aw):
                    raised = False
                    try:
                        archiver_mod.archive_status_file(lp_ext, cfg_ext, keep=5, max_bytes=0, today=_date(2026, 9, 20))
                    except RuntimeError as exc:
                        raised = "外部进程修改" in str(exc)
                    check(raised, f"#3 ({mode_label}) must detect external append and abort fail-closed")
            else:
                orig_pre_called = [False]

                def _wrapped_aw2(path: Path, data: bytes, **kw: object) -> None:
                    pre_cb = kw.get("pre_replace_check")
                    if Path(path).resolve() == st_fp.resolve() and callable(pre_cb):
                        def _cb_with_append() -> None:
                            orig_pre_called[0] = True
                            # Temp file already written & closed; external process appends right before pre_replace_check
                            _ext_append_via_subprocess(st_fp)
                            pre_cb()
                        kw = dict(kw)
                        kw["pre_replace_check"] = _cb_with_append
                    real_aw(path, data, **kw)  # type: ignore[arg-type]

                with mock.patch.object(hl_mod, "atomic_write_bytes", side_effect=_wrapped_aw2):
                    raised2 = False
                    try:
                        archiver_mod.archive_status_file(lp_ext, cfg_ext, keep=5, max_bytes=0, today=_date(2026, 9, 20))
                    except RuntimeError as exc:
                        raised2 = "外部进程修改" in str(exc)
                    check(raised2 and orig_pre_called[0], f"#3 ({mode_label}) must detect external append before os.replace")

            final_blks = hl_mod.handoff_blocks(st_fp.read_text(encoding="utf-8"))
            check(len(final_blks) == 8 and "外部第8段" in st_fp.read_text(encoding="utf-8"),
                  f"#3 ({mode_label}) external 8th block MUST survive, got {len(final_blks)} blocks")
            check(not list((lp_ext / "文档").glob("STATUS_归档_*.md")), f"#3 ({mode_label}) archive must roll back cleanly")
            check(not list(lp_ext.glob("*.tmp")), f"#3 ({mode_label}) 0 temp files may remain")
            check(not (lp_ext / "文档" / hl_mod.STATUS_TXN_FILENAME).exists(), f"#3 ({mode_label}) txn must clean after verified rollback")

    # --- R3 #5: Missing or empty cards_dir skips sync cleanly (rc=0, board untouched) AND disables --auto-archive ---
    with tempfile.TemporaryDirectory() as temp:
        td = Path(temp)
        segs_14_t8 = [
            _mk_block(1, "T8 进行中任务", 25),
            *[_mk_block(d, f"T1 历史{d}", 25) for d in range(2, 15)],
        ]
        st_14 = "# STATUS\n\n> 增量交接。\n\n" + "\n\n".join(segs_14_t8) + "\n"
        ag_t8 = (
            "# AGENTS\n\n> **Scope: line**\n\n"
            "## 3. 现在在哪\n- 2026-09-14：推进中\n\n"
            "## 4. 任务看板\n<!-- board:start -->\n- [ ] **T8 进行中任务** —— ⏳执行中\n<!-- board:end -->\n"
        )
        idx_t8 = (
            "# 任务卡索引\n\n"
            "<!-- cards:start -->\n"
            "| 编号 | 任务名 | 状态 | 依赖 | 文件 |\n"
            "|---|---|---|---|---|\n"
            "| T8 | 进行中任务 | ⏳执行中 | — | `任务卡/T8_进行中任务.md` |\n"
            "<!-- cards:end -->\n"
        )

        for case_name, remove_dir in (("missing_cards_dir", True), ("empty_cards_dir", False)):
            lp_nc = build(td / case_name)
            write(lp_nc / "AGENTS.md", ag_t8)
            write(lp_nc / "文档" / "任务卡_README.md", idx_t8)
            write(lp_nc / "STATUS.md", st_14)
            cdir = lp_nc / "文档" / "任务卡"
            if remove_dir:
                if cdir.exists():
                    _shutil.rmtree(cdir)
            else:
                cdir.mkdir(parents=True, exist_ok=True)
                for old_c in cdir.glob("*.md"):
                    old_c.unlink()
            r_aa = subprocess.run(
                [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(lp_nc), "--auto-archive"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )
            check(r_aa.returncode == 0, f"#5 ({case_name}) sync_board must preserve rc=0:\n{r_aa.stdout}\n{r_aa.stderr}")
            check("已禁用本次 STATUS.md 自动归档联动" in r_aa.stderr, f"#5 ({case_name}) must report auto-archive disabled:\n{r_aa.stderr}")
            check((lp_nc / "AGENTS.md").read_text(encoding="utf-8") == ag_t8, f"#5 ({case_name}) AGENTS board must stay untouched")
            check((lp_nc / "文档" / "任务卡_README.md").read_text(encoding="utf-8") == idx_t8, f"#5 ({case_name}) index must stay untouched")
            check((lp_nc / "STATUS.md").read_text(encoding="utf-8") == st_14, f"#5 ({case_name}) STATUS.md must NOT be archived")
            check(not list((lp_nc / "文档").glob("STATUS_归档_*.md")), f"#5 ({case_name}) 0 archive files allowed")
            r_chk = subprocess.run(
                [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(lp_nc), "--check"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
            )
            check(r_chk.returncode == 0, f"#5 ({case_name}) follow-up --check must still return 0:\n{r_chk.stdout}\n{r_chk.stderr}")

        # Control group: when T8 card exists & is readable, --auto-archive pins T8 block + keeps latest 5!
        lp_ctrl = build(td / "ctrl_with_t8_card")
        write(lp_ctrl / "AGENTS.md", ag_t8)
        write(lp_ctrl / "文档" / "任务卡_README.md", idx_t8)
        write(lp_ctrl / "STATUS.md", st_14)
        for old_c in (lp_ctrl / "文档" / "任务卡").glob("*.md"):
            old_c.unlink()
        write(lp_ctrl / "文档" / "任务卡" / "T8_进行中任务.md", "# T8 进行中任务\n> 依赖：无\n\n## 进度回写\n- 状态：⏳执行中\n")
        r_ctrl = subprocess.run(
            [sys.executable, "-B", str(ASSETS_DIR / "sync_board.py"), str(lp_ctrl), "--auto-archive"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=_clean_env(),
        )
        check(r_ctrl.returncode == 0 and "STATUS.md：已归档" in r_ctrl.stdout, f"#5 control must archive:\n{r_ctrl.stdout}\n{r_ctrl.stderr}")
        ctrl_st = (lp_ctrl / "STATUS.md").read_text(encoding="utf-8")
        check("T8 进行中任务" in ctrl_st, "#5 control must pin active T8 handoff block")


if __name__ == "__main__":
    raise SystemExit(main())
