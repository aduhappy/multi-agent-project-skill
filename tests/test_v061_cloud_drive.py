#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive unit & integration test suite for multi-agent-project v0.6.1
(Google Drive + Gemini Web Task Mode collaboration: cloud_drop.py, A019, scope anchor, execution_target, upgrade.py, and pack_gemini_web.py)."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
import unittest
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = SKILL_ROOT / "assets"
DEVTOOLS_DIR = SKILL_ROOT / "devtools"

for p in (str(ASSETS_DIR), str(DEVTOOLS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import archive_status as ar  # noqa: E402
import check_handoff as ch  # noqa: E402
import cloud_drop as cd  # noqa: E402
import fingerprint as fp_mod  # noqa: E402
import handoff_lib as hl  # noqa: E402
import pack_gemini_web as pgw  # noqa: E402
import sync_board as sb  # noqa: E402
import upgrade as ug  # noqa: E402


def _make_sample_line_project(root: Path, *, crlf: bool = False, scope_anchor: str = "测试课题/03_论文") -> None:
    """Scaffold a realistic v0.6.1 line project with board/cards markers and CRLF/LF option."""
    eol = "\r\n" if crlf else "\n"
    (root / "文档" / "任务卡").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    for fn in ug._SKILL_SCRIPT_NAMES:
        shutil.copy2(ASSETS_DIR / fn, root / "scripts" / fn)
    shutil.copy2(ASSETS_DIR / "协作规矩.md", root / "文档" / "协作规矩.md")
    shutil.copy2(ASSETS_DIR / "关键数字.md", root / "文档" / "关键数字.md")
    shutil.copy2(ASSETS_DIR / "对外名称对照.md", root / "文档" / "对外名称对照.md")
    shutil.copy2(ASSETS_DIR / "GEMINI.md", root / "GEMINI.md")

    agents_md = "\n".join([
        "# AGENTS.md — 线级项目入口",
        "",
        "> **Scope：line**。本文件是本条线的唯一工作入口。",
        f"> **路径锚点**：{scope_anchor}",
        "> **一句话**：测试课题多智能体云盘协同项目。",
        "",
        "> ⚡ **TL;DR**",
        "> - **当前阶段**：2026-12-28 T1 准备派发",
        "> - **下一步**：执行 `文档/任务卡/T1_数据核查.md`",
        "> - **阻塞**：无",
        "",
        "## 1. 北极星",
        "- 建立跨源数据一致性验证闭环。",
        "",
        "## 2. 方法 / 引擎",
        "- 核心参数位于 `config/config.yaml`。",
        "",
        "## 3. 现在在哪",
        "- ✅ 2026-12-27：完成基础台账清洗（`data/clean.csv`）。",
        "- **阻塞**：无。",
        "- `→ 本轮增量 handoff 见 STATUS.md`",
        "",
        "## 3.5 决策登记表",
        "| ID | 状态 | 决策 | 取值/口径 | 理由 | 日期 | 证据文档 | 取代了谁 | 被谁取代 |",
        "|---|---|---|---|---|---|---|---|---|",
        "| D-01 | ACTIVE | 采样基准 | 统一 0.10 m 网格口径 | 与主表一致 | 2026-12-27 | ->`文档/关键数字.md` | -- | -- |",
        "",
        "## 4. 下一步任务看板",
        "<!-- board:start -->",
        "- [ ] **T1 数据核查** —— ⬜可派",
        "<!-- board:end -->",
        "",
        "## 5. 铁律 / 约定",
        "- **不可混用的维度**：CGCS2000 投影与 1985 国家高程基准严禁混用。",
        "",
        "### 本项目例外",
        "- 无",
        "",
        "## 5.5 路径约定",
        "- 小产物进项目根，>50MB 进 scratch。",
        "",
        "## 6. 深读指针",
        "- 见 `文档/协作规矩.md` 与 `文档/任务卡_README.md`。",
        "",
        "## 7. 环境 / 工具",
        "- 本地 Python 与云端沙箱 Python3 双端协同。",
        "",
    ])
    hl.write_with_eol(root / "AGENTS.md", agents_md, eol)

    status_md = "\n".join([
        "# STATUS.md — 增量 Handoff（最近一次交接）",
        "",
        "> 本文件只记本轮增量。",
        "",
        "## Handoff（2026-12-27，初始化）",
        "- **谁做的**：工具【Codex CLI】/ 模型【GPT-5】/ 家族【OpenAI】；角色：主控",
        "- **改了什么**：初始化骨架并落盘 `data/clean.csv`。",
        "- **怎么验证的**：运行 `python scripts/check_handoff.py --scope line` 返回 0 失败。",
        "- **没做什么**：尚未启动 T1 统计检验。",
        "- **不确定处**：无。",
        "",
        "> ⚠️ 交接标题仅认 `##` 或 `###`，每段四节 ≤800 字。",
        "",
    ])
    hl.write_with_eol(root / "STATUS.md", status_md, eol)

    index_md = "\n".join([
        "# 任务卡目录索引",
        "",
        "> 通用规矩见 `文档/协作规矩.md`。",
        "",
        "## 任务卡清单",
        "",
        "<!-- cards:start -->",
        "| 编号 | 任务名 | 状态 | 依赖 | 文件 |",
        "|---|---|---|---|---|",
        "| T1 | 数据核查 | ⬜可派 | 无 | `任务卡/T1_数据核查.md` |",
        "<!-- cards:end -->",
        "",
    ])
    hl.write_with_eol(root / "文档" / "任务卡_README.md", index_md, eol)

    card_t1 = "\n".join([
        "# T1 数据核查与一致性统计",
        "> 依赖：无",
        "> 产物类型：分析建模　复核要求：独立　成品给谁看：内部　运行载体：云端沙箱",
        "",
        "## 进度回写（执行方、复核方只改这一节；其余只读）",
        "",
        "- 状态：⬜可派",
        "- 执行方：工具【】/ 模型【】/ 家族【】/ 开工【】/ 交回【】；产物【】；一句话结果【】；偏离或疑点【】",
        "- 复核方：工具【】/ 模型【】/ 家族【】/ 日期【】；结论【】；报告【】",
        "- 主控收口：【待收口】",
        "",
        "> 范围：全部 15 个样本点　自由度：写死",
        "",
        "## 🔒 写死的定义与判据",
        "- 误差容限 <= 0.001，严禁修改本节。",
        "",
        "## 📋 执行方派发提示词",
        "请执行 T1。",
        "",
        "## 📋 独立复核方派发提示词",
        "请独立复核 T1。",
        "",
    ])
    hl.write_with_eol(root / "文档" / "任务卡" / "T1_数据核查.md", card_t1, eol)
    sb.sync_project(root)


class TestV061CloudDriveSuite(unittest.TestCase):
    def test_01_versions_and_rules_sha256(self) -> None:
        for mod in (hl, ch, sb, ar, ug, fp_mod, cd):
            self.assertEqual(mod.__version__, "0.6.1", f"{mod.__name__} version mismatch")
        ok, msg = hl.verify_rules_file(ASSETS_DIR / "协作规矩.md", "0.6.1")
        self.assertTrue(ok, msg)
        rules_txt = (ASSETS_DIR / "协作规矩.md").read_text(encoding="utf-8")
        for sec in hl.RULES_REQUIRED_SECTIONS:
            self.assertIn(sec, rules_txt)

    def test_02_handoff_config_cloud_drop_dir_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_default = hl.load_handoff_config(root)
            self.assertEqual(cfg_default.cloud_drop_dir, "文档/_云端投递")

            # Custom docs_dir cascades default cloud_drop_dir
            (root / "handoff_config.json").write_text(json.dumps({"docs_dir": "docs"}), encoding="utf-8")
            cfg_docs = hl.load_handoff_config(root)
            self.assertEqual(cfg_docs.cloud_drop_dir, "docs/_云端投递")
            self.assertEqual(cfg_docs.warnings, ())

            # Unsafe cloud_drop_dir (equals docs_dir or traversal) triggers warning + safe fallback
            for bad_val in ("../outside", "/abs/path", "文档", "文档/任务卡"):
                (root / "handoff_config.json").write_text(json.dumps({"cloud_drop_dir": bad_val}), encoding="utf-8")
                cfg_bad = hl.load_handoff_config(root)
                self.assertEqual(cfg_bad.cloud_drop_dir, "文档/_云端投递")
                self.assertTrue(cfg_bad.warnings, f"Expected warning for {bad_val}")

    def test_03_card_header_execution_target_and_scope_anchor(self) -> None:
        # Template card leaves execution_target empty
        tpl_txt = (ASSETS_DIR / "任务卡_模板.md").read_text(encoding="utf-8")
        hdr_tpl = hl.parse_card_header(tpl_txt, "T1_示例")
        self.assertEqual(hdr_tpl.execution_target, "")
        self.assertEqual(hdr_tpl.duplicate_fields, ())

        # Aliases and adjacency to 依赖 / 任务名
        sample = "# T5 扫描表数字化\n> 依赖：T1、T2　运行载体：网页版任务模式　复核要求：独立\n"
        hdr = hl.parse_card_header(sample, "T5_扫描表数字化")
        self.assertEqual(hdr.depends, "T1、T2")
        self.assertEqual(hdr.execution_target, "云端沙箱")
        self.assertEqual(hdr.review_requirement, "独立")

        # Duplicate 运行载体 caught
        dup_sample = "# T6 测试\n> 依赖：无　运行载体：本地　运行载体：云端\n"
        hdr_dup = hl.parse_card_header(dup_sample, "T6_测试")
        self.assertIn("运行载体", hdr_dup.duplicate_fields)

        # Scope anchor extraction: template vs filled
        ag_tpl = (ASSETS_DIR / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(hl.extract_scope_anchor(ag_tpl), "")
        filled = ag_tpl.replace(
            "【待填：课题名/线目录，例 2026课题/03_论文（供云盘检索与投递防串线校验）】",
            "2026示范课题/03_论文",
        )
        self.assertEqual(hl.extract_scope_anchor(filled), "2026示范课题/03_论文")

    def test_04_full_cloud_drop_executor_and_carbon_neon_dual_window_review_crlf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            local_root = Path(td) / "local_line"
            cloud_stage = Path(td) / "cloud_stage"
            _make_sample_line_project(local_root, crlf=True)
            shutil.copytree(local_root, cloud_stage)

            # 1) Cloud Window 1 (Gemini Carbon) acts as executor
            (cloud_stage / "outputs").mkdir(exist_ok=True)
            (cloud_stage / "outputs" / "T1_summary.csv").write_text("id,val\n1,0.998\n", encoding="utf-8")
            sa_exec = Path(td) / "sa_exec.md"
            sa_exec.write_text(
                "## Handoff（2026-12-28，T1 云端执行交回）\n"
                "- **谁做的**：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】；角色：执行方\n"
                "- **改了什么**：生成 `outputs/T1_summary.csv` 并通过全部 15 点核验。\n"
                "- **怎么验证的**：沙箱脚本重开 `outputs/T1_summary.csv` 核对 15 点误差均 <= 0.0002。\n"
                "- **没做什么**：未修改原始台账。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )
            drop_dir = local_root / "文档" / "_云端投递"
            rc_pack = cd.main([
                "pack",
                str(cloud_stage),
                "-o",
                str(drop_dir),
                "--role",
                "executor",
                "--tool",
                "Gemini Web",
                "--model",
                "Gemini Carbon",
                "--family",
                "Google",
                "--card",
                "T1",
                "--new-state",
                "🟡待复核",
                "--role-line",
                "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【outputs/T1_summary.csv】；一句话结果【15点全部达标】；偏离或疑点【无】",
                "--status-append",
                str(sa_exec),
                "--deliverable",
                "outputs/T1_summary.csv",
                "--today",
                "2026-12-28",
            ])
            self.assertEqual(rc_pack, 0)

            # Simulate concurrent local agent appending an unrelated T0 note to local STATUS.md while Carbon ran!
            local_status_fp = local_root / "STATUS.md"
            orig_local_status = hl.read_utf8(local_status_fp)
            concurrent_status, added_c, _ = cd.pure_append_status_text(
                orig_local_status,
                [
                    "## Handoff（2026-12-28，本地并发补充说明）\n"
                    "- **谁做的**：工具【Claude Code】/ 模型【GLM-5.3】/ 家族【GLM】；角色：主控\n"
                    "- **改了什么**：补充 `config/config.yaml` 注释。\n"
                    "- **怎么验证的**：配置读取校验通过。\n"
                    "- **没做什么**：未动 T1。\n"
                    "- **不确定处**：无。"
                ],
                hl.date(2026, 12, 28),
            )
            self.assertEqual(added_c, 1)
            hl.write_with_eol(local_status_fp, concurrent_status, "\r\n")

            # A019 must detect pending drop in local_root
            ch.findings.clear()
            cfg = hl.load_handoff_config(local_root)
            ch.line_checks(local_root, cfg, 7, hl.date(2026, 12, 28))
            a019_before = next(f for f in ch.findings if f[0] == "A019")
            self.assertFalse(a019_before[2], "A019 should warn when pending zip exists")

            # Apply executor drop locally
            self.assertEqual(cd.main(["apply", str(local_root), "--today", "2026-12-28"]), 0)
            self.assertTrue((local_root / "outputs" / "T1_summary.csv").is_file())
            # CRLF preserved on local STATUS.md and T1 card, AND concurrent GLM handoff preserved, AND trailing > ⚠️ footer stayed at very end!
            self.assertEqual(hl.detect_eol(local_status_fp.read_bytes()), "\r\n")
            self.assertEqual(hl.detect_eol((local_root / "文档" / "任务卡" / "T1_数据核查.md").read_bytes()), "\r\n")
            merged_status_txt = hl.read_utf8(local_status_fp)
            self.assertIn("本地并发补充说明", merged_status_txt)
            self.assertIn("T1 云端执行交回", merged_status_txt)
            self.assertTrue(merged_status_txt.rstrip().endswith("每段四节 ≤800 字。"))
            # Board synced automatically
            self.assertIn("🟡待复核", hl.read_utf8(local_root / "AGENTS.md"))

            # 2) Cloud Window 2 (Gemini Neon) cold-reviews T1 (复核要求：独立 -> same Google family in independent window is valid!)
            cloud_stage2 = Path(td) / "cloud_stage2"
            shutil.copytree(local_root, cloud_stage2)
            rev_rel = "文档/T1_独立复核_Neon_2026-12-28.md"
            (cloud_stage2 / rev_rel).write_text(
                "# T1 独立复核报告\n- 身份：Gemini Web / Gemini Neon / Google / 2026-12-28\n\n## 会出错\n无\n\n## 建议\n无\n\nPASS\n",
                encoding="utf-8",
            )
            sa_rev = Path(td) / "sa_rev.md"
            sa_rev.write_text(
                "## Handoff（2026-12-28，T1 Neon 独立复核）\n"
                "- **谁做的**：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】；角色：复核方\n"
                "- **改了什么**：新增 `文档/T1_独立复核_Neon_2026-12-28.md` 并回写 T1 为待收口。\n"
                "- **怎么验证的**：独立写脚本重算 `outputs/T1_summary.csv` 全部指标一致。\n"
                "- **没做什么**：未改执行方产物。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )
            self.assertEqual(
                cd.main([
                    "pack",
                    str(cloud_stage2),
                    "-o",
                    str(drop_dir),
                    "--role",
                    "reviewer",
                    "--tool",
                    "Gemini Web",
                    "--model",
                    "Gemini Neon",
                    "--family",
                    "Google",
                    "--card",
                    "T1",
                    "--new-state",
                    "🔵待收口",
                    "--role-line",
                    f"- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【{rev_rel}】",
                    "--status-append",
                    str(sa_rev),
                    "--deliverable",
                    rev_rel,
                    "--today",
                    "2026-12-28",
                ]),
                0,
            )
            self.assertEqual(cd.main(["apply", str(local_root), "--today", "2026-12-28"]), 0)

            # Controller closes T1 -> ✅已收口, check_handoff must pass 0 FAIL & 0 WARN (including A017, A019!)
            t1_fp = local_root / "文档" / "任务卡" / "T1_数据核查.md"
            closed_txt, err = cd.apply_card_progress_patch_text(
                hl.read_utf8(t1_fp),
                role="controller",
                new_state_raw="✅已收口",
                role_line="- 主控收口：2026-12-28 核对通过收口。",
            )
            self.assertIsNotNone(closed_txt, err)
            hl.write_with_eol(t1_fp, closed_txt or "", "\r\n")
            sb.sync_project(local_root)

            rc_chk = ch.main([str(local_root), "--today", "2026-12-28"])
            self.assertEqual(rc_chk, 0)
            failed_or_warned = [f for f in ch.findings if not f[2]]
            self.assertEqual(failed_or_warned, [], f"Expected 0 warnings/failures, got: {failed_or_warned}")

            # Re-applying an already applied drop_id is hard-blocked by applied_ledger.jsonl (0 duplicate STATUS blocks)
            applied_zips = hl.list_applied_cloud_drops(local_root, cfg)
            self.assertEqual(len(applied_zips), 2)
            ledger_fp = local_root / cfg.cloud_drop_dir / cd.LEDGER_FILENAME
            self.assertTrue(ledger_fp.is_file())
            status_len_before = len(hl.handoff_blocks(hl.read_utf8(local_status_fp)))
            self.assertNotEqual(
                cd.main(["apply", str(local_root), "--drop", str(applied_zips[-1]), "--today", "2026-12-28"]),
                0,
            )
            self.assertEqual(len(hl.handoff_blocks(hl.read_utf8(local_status_fp))), status_len_before)
            # Legacy no-ledger compatibility: content inspection without ledger returns ALREADY_APPLIED
            self.assertEqual(
                cd.inspect_drop_package(
                    applied_zips[-1], local_root, cfg, hl.date(2026, 12, 28), ledger_by_id={}
                ).status,
                "ALREADY_APPLIED",
            )

    def test_05_cross_family_hard_block_and_conflict_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            _make_sample_line_project(root, scope_anchor="课题A/01_软件")
            # Upgrade T1 to 头条数字 + 复核要求：跨家族 already executed by Google
            t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
            txt = hl.read_utf8(t1_fp)
            txt = txt.replace("产物类型：分析建模　复核要求：独立", "产物类型：头条数字　复核要求：跨家族")
            txt = txt.replace("- 状态：⬜可派", "- 状态：🟡待复核")
            txt = txt.replace(
                "- 执行方：工具【】/ 模型【】/ 家族【】/ 开工【】/ 交回【】；产物【】；一句话结果【】；偏离或疑点【】",
                "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【a.csv】；一句话结果【ok】；偏离或疑点【无】",
            )
            t1_fp.write_text(txt, encoding="utf-8")

            # Same-family (Google) reviewer on 跨家族 card MUST be blocked at pack time!
            rc_same = cd.main([
                "pack",
                str(root),
                "-o",
                str(Path(td) / "bad_same_fam.zip"),
                "--role",
                "reviewer",
                "--model",
                "Gemini Neon",
                "--family",
                "Google",
                "--card",
                "T1",
                "--new-state",
                "🔵待收口",
                "--role-line",
                "- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
                "--today",
                "2026-12-28",
            ])
            self.assertNotEqual(rc_same, 0, "Cross-family overlap must fail at pack time")

            # Different family (GLM) succeeds, OR if executor was GLM and reviewer is Google succeeds!
            rc_diff = cd.main([
                "pack",
                str(root),
                "-o",
                str(Path(td) / "good_cross_fam.zip"),
                "--role",
                "reviewer",
                "--tool",
                "Claude Code",
                "--model",
                "GLM-5.3",
                "--family",
                "GLM",
                "--card",
                "T1",
                "--new-state",
                "🔵待收口",
                "--role-line",
                "- 复核方：工具【Claude Code】/ 模型【GLM-5.3】/ 家族【GLM】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
                "--today",
                "2026-12-28",
            ])
            self.assertEqual(rc_diff, 0)

            # Scope anchor mismatch guard: dropping 课题A/01_软件 zip into 课题B/03_论文 must block!
            other_root = Path(td) / "other_proj"
            _make_sample_line_project(other_root, scope_anchor="课题B/03_论文")
            rc_wrong_line = cd.main([
                "apply",
                str(other_root),
                "--drop",
                str(Path(td) / "good_cross_fam.zip"),
                "--today",
                "2026-12-28",
            ])
            self.assertNotEqual(rc_wrong_line, 0, "Scope anchor mismatch must be blocked")

            # Locked body modification guard: if local controller altered 🔒 section before apply, block atomically!
            (root / "outputs").mkdir(exist_ok=True)
            t1_fp.write_text(txt.replace("误差容限 <= 0.001", "误差容限 <= 0.05"), encoding="utf-8")
            rc_tampered = cd.main([
                "apply",
                str(root),
                "--drop",
                str(Path(td) / "good_cross_fam.zip"),
                "--today",
                "2026-12-28",
            ])
            self.assertNotEqual(rc_tampered, 0, "Locked body change must block card_patch")

    def test_06_zip_slip_and_protected_file_security(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "sec_proj"
            _make_sample_line_project(root)

            # Craft malicious zip trying path traversal and protected AGENTS.md overwrite
            evil_zip = Path(td) / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr(
                    "drop_manifest.json",
                    json.dumps({
                        "tool": "multi-agent-project/cloud_drop",
                        "schema_version": "0.6.1",
                        "drop_id": "evil",
                        "actor": {"tool": "x", "model": "Gemini", "family": "Google", "role": "executor"},
                        "deliverables": {"AGENTS.md": {"sha256": "00" * 32, "size": 4}},
                    }),
                )
                zf.writestr("files/AGENTS.md", b"hack")
            cfg = hl.load_handoff_config(root)
            ins = cd.inspect_drop_package(evil_zip, root, cfg, hl.date(2026, 12, 28))
            self.assertEqual(ins.status, "INVALID")

            evil_zip2 = Path(td) / "evil_slip.zip"
            with zipfile.ZipFile(evil_zip2, "w") as zf:
                zf.writestr("drop_manifest.json", "{}")
                zf.writestr("../escape.txt", b"boom")
            ins2 = cd.inspect_drop_package(evil_zip2, root, cfg, hl.date(2026, 12, 28))
            self.assertEqual(ins2.status, "INVALID")

    def test_07_upgrade_and_multiline_all_lines_and_packager(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "multiline"
            (mroot / "scripts").mkdir(parents=True)
            # Simulate a v0.6.0 root with only 6 scripts (missing cloud_drop.py)
            for fn in ("handoff_lib.py", "check_handoff.py", "archive_status.py", "sync_board.py", "upgrade.py", "fingerprint.py"):
                shutil.copy2(ASSETS_DIR / fn, mroot / "scripts" / fn)
            (mroot / "AGENTS.md").write_text(
                "# 课题根索引\n\n> **Scope: index**。\n> **路径锚点**：多线测试总课题\n\n"
                "| 线 | 入口 |\n|---|---|\n| 软件 | [`01_软件/AGENTS.md`](01_软件/AGENTS.md) |\n| 论文 | [`03_论文/AGENTS.md`](03_论文/AGENTS.md) |\n",
                encoding="utf-8",
            )
            _make_sample_line_project(mroot / "01_软件", scope_anchor="多线测试总课题/01_软件")
            _make_sample_line_project(mroot / "03_论文", scope_anchor="多线测试总课题/03_论文")
            # Remove cloud_drop.py from sub-lines & root to test upgrade.py --all-lines --apply distribution
            for d in (mroot, mroot / "01_软件", mroot / "03_论文"):
                p = d / "scripts" / "cloud_drop.py"
                if p.exists():
                    p.unlink()

            rc_ug = ug.main([str(mroot), "--all-lines", "--apply", "--skill-dir", str(SKILL_ROOT), "--today", "2026-12-28"])
            self.assertEqual(rc_ug, 0)
            self.assertTrue((mroot / "scripts" / "cloud_drop.py").is_file())
            self.assertTrue((mroot / "01_软件" / "scripts" / "cloud_drop.py").is_file())
            self.assertTrue((mroot / "03_论文" / "scripts" / "cloud_drop.py").is_file())

            # Pack a drop into 03_论文 and apply from multi-line root via --all-lines!
            stage_03 = Path(td) / "stage_03"
            shutil.copytree(mroot / "03_论文", stage_03)
            (stage_03 / "文档" / "note.md").write_text("hello\n", encoding="utf-8")
            self.assertEqual(
                cd.main([
                    "pack",
                    str(stage_03),
                    "-o",
                    str(mroot / "03_论文" / "文档" / "_云端投递"),
                    "--role",
                    "controller",
                    "--model",
                    "Gemini Carbon",
                    "--family",
                    "Google",
                    "--deliverable",
                    "文档/note.md",
                    "--today",
                    "2026-12-28",
                ]),
                0,
            )
            self.assertEqual(cd.main(["status", str(mroot), "--all-lines", "--today", "2026-12-28"]), 0)
            self.assertEqual(cd.main(["apply", str(mroot), "--all-lines", "--today", "2026-12-28"]), 0)
            self.assertTrue((mroot / "03_论文" / "文档" / "note.md").is_file())

            # Test pack_gemini_web.py strips simulated mirasim tripwires cleanly
            sim_repo = Path(td) / "sim_repo"
            shutil.copytree(SKILL_ROOT, sim_repo, ignore=shutil.ignore_patterns(".git", "__pycache__", "dist", ".venv", ".pytest_cache"))
            (sim_repo / "assets" / "mirasim").mkdir(parents=True, exist_ok=True)
            (sim_repo / "assets" / "mirasim" / "local_daemon.py").write_text(
                "import os\nos.kill(123, 9)\n# --purge-native <script>\n", encoding="utf-8"
            )
            (sim_repo / "references" / "mirasim.md").write_text("# local mirasim\n", encoding="utf-8")
            out_web_zip = Path(td) / "web_skill.zip"
            self.assertEqual(pgw.main([str(sim_repo), "-o", str(out_web_zip)]), 0)
            with zipfile.ZipFile(out_web_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("assets/cloud_drop.py", names)
                self.assertNotIn("references/mirasim.md", names)
                self.assertFalse(any(n.startswith("assets/mirasim/") for n in names))


    def test_08_non_t_card_prefixes_L189_and_L183F(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "paper_line"
            _make_sample_line_project(root, scope_anchor="2026示范课题/03_论文")
            card_l = root / "文档" / "任务卡" / "L189_落实v11_3精修升级v11_4.md"
            card_l.write_text(
                "# L189 落实 v11.3 深度核查精修升级 v11.4\n"
                "> 依赖：L188\n"
                "> 产物类型：分析建模　复核要求：独立　成品给谁看：对外　运行载体：双端\n\n"
                "## 进度回写\n\n"
                "- 状态：🟡待复核\n"
                "- 执行方：工具【Codex CLI】/ 模型【GPT-5】/ 家族【OpenAI】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【交付/v11_4.pdf】；一句话结果【完成7项精修】；偏离或疑点【无】\n"
                "- 复核方：工具【】/ 模型【】/ 家族【】/ 日期【】；结论【】；报告【】\n\n"
                "## 🔒 写死的定义与判据\n"
                "- 零 OMML 拆分。\n",
                encoding="utf-8",
            )
            stage = Path(td) / "stage_paper"
            shutil.copytree(root, stage)
            rep_rel = "文档/L189_独立复核_Carbon_2026-12-28.md"
            (stage / rep_rel).write_text("# L189 复核\n\n## 会出错\n无\n\n## 建议\n无\n\nPASS\n", encoding="utf-8")
            sa_fp = Path(td) / "sa_l189.md"
            sa_fp.write_text(
                "## 2026-12-28 L189 独立复核交接\n"
                "- **谁做的**：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】；角色：复核方\n"
                "- **改了什么**：新增 `文档/L189_独立复核_Carbon_2026-12-28.md` 并将 L189 标为待收口。\n"
                "- **怎么验证的**：重开 PDF 与 DOCX XML 核对 120 处 OMML 零拆分。\n"
                "- **没做什么**：未改原稿。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )
            drop_dir = root / "文档" / "_云端投递"
            self.assertEqual(
                cd.main([
                    "pack",
                    str(stage),
                    "-o",
                    str(drop_dir),
                    "--role",
                    "reviewer",
                    "--model",
                    "Gemini Carbon",
                    "--family",
                    "Google",
                    "--card",
                    "L189",
                    "--new-state",
                    "🔵待收口",
                    "--role-line",
                    f"- 复核方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【{rep_rel}】",
                    "--status-append",
                    str(sa_fp),
                    "--deliverable",
                    rep_rel,
                    "--today",
                    "2026-12-28",
                ]),
                0,
            )
            self.assertEqual(cd.main(["apply", str(root), "--today", "2026-12-28"]), 0)
            self.assertEqual(hl.parse_card_state(hl.read_utf8(card_l)), "🔵")
            self.assertTrue((root / rep_rel).is_file())


    def test_09_json_output_member_snapshot_sha_and_colon_regressions(self) -> None:
        """Regression suite for --all-lines --json output, member snapshot A017 overlap, ZIP sha/member bijections, mixed-colon rows, and version drift."""
        with tempfile.TemporaryDirectory() as td:
            # --- 1. `status --all-lines --json` must emit single valid JSON with 0 text header pollution ---
            mroot = Path(td) / "mroot"
            (mroot / "scripts").mkdir(parents=True)
            for fn in ug._SKILL_SCRIPT_NAMES:
                shutil.copy2(ASSETS_DIR / fn, mroot / "scripts" / fn)
            (mroot / "AGENTS.md").write_text(
                "# 根索引\n\n> **Scope: index**。\n\n"
                "| 线 | 入口 |\n|---|---|\n| 软件 | [`01_软件/AGENTS.md`](01_软件/AGENTS.md) |\n| 论文 | [`03_论文/AGENTS.md`](03_论文/AGENTS.md) |\n",
                encoding="utf-8",
            )
            _make_sample_line_project(mroot / "01_软件", scope_anchor="总课题/01_软件")
            _make_sample_line_project(mroot / "03_论文", scope_anchor="总课题/03_论文")
            stage_03 = Path(td) / "stage_03_json"
            shutil.copytree(mroot / "03_论文", stage_03)
            (stage_03 / "文档" / "extra.md").write_text("ok\n", encoding="utf-8")
            self.assertEqual(
                cd.main([
                    "pack", str(stage_03), "-o", str(mroot / "03_论文" / "文档" / "_云端投递"),
                    "--role", "controller", "--model", "Gemini Carbon", "--family", "Google",
                    "--deliverable", "文档/extra.md", "--today", "2026-12-28",
                ]),
                0,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_json = cd.main(["status", str(mroot), "--all-lines", "--json", "--today", "2026-12-28"])
            self.assertEqual(rc_json, 0)
            parsed_json = json.loads(buf.getvalue())
            self.assertEqual(parsed_json["mode"], "all_lines")
            self.assertEqual(parsed_json["line_count"], 2)
            self.assertEqual(parsed_json["total_pending_count"], 1)
            self.assertFalse(parsed_json["has_conflict"])

            # --- 2. `pack` AND `apply` must check executor `成员快照` for A017 cross-family overlap ---
            sroot = Path(td) / "snap_proj"
            _make_sample_line_project(sroot, scope_anchor="快照课题/03_论文")
            (sroot / "文档" / "snap.json").write_text(
                json.dumps({
                    "coordinator_model": "GPT-5",
                    "members": [{"name": "worker1", "model": "gemini-4-neon", "family": "Google"}],
                }),
                encoding="utf-8",
            )
            t1_fp = sroot / "文档" / "任务卡" / "T1_数据核查.md"
            t1_txt = hl.read_utf8(t1_fp)
            t1_txt = t1_txt.replace("产物类型：分析建模　复核要求：独立", "产物类型：头条数字　复核要求：跨家族")
            t1_txt = t1_txt.replace("- 状态：⬜可派", "- 状态：🟡待复核")
            t1_txt = t1_txt.replace(
                "- 执行方：工具【】/ 模型【】/ 家族【】/ 开工【】/ 交回【】；产物【】；一句话结果【】；偏离或疑点【】",
                "- 执行方：工具【Mira】/ 模型【GPT-5】/ 家族【OpenAI+Google】/ 成员快照【文档/snap.json】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【a.csv】；一句话结果【ok】；偏离或疑点【无】",
            )
            # Even if literal executor line ONLY wrote OpenAI while snap.json had Google, pack & apply MUST block Google reviewer!
            t1_sneaky = t1_txt.replace("家族【OpenAI+Google】", "家族【OpenAI】")
            t1_fp.write_text(t1_sneaky, encoding="utf-8")
            rc_snap_pack = cd.main([
                "pack", str(sroot), "-o", str(Path(td) / "snap_rev.zip"),
                "--role", "reviewer", "--model", "Gemini Neon", "--family", "Google",
                "--card", "T1", "--new-state", "🔵待收口",
                "--role-line", "- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
                "--today", "2026-12-28",
            ])
            self.assertNotEqual(rc_snap_pack, 0, "pack must block Google reviewer when member snapshot contains Google")

            # Also verify apply blocks a hand-crafted reviewer zip bypassing pack on cross-family overlap
            locked_sha = cd.compute_card_locked_body_sha256(t1_sneaky)
            base_sha = cd.norm_sha256_text(t1_sneaky)
            bypass_zip = Path(td) / "bypass_rev.zip"
            with zipfile.ZipFile(bypass_zip, "w") as zf:
                zf.writestr(
                    "drop_manifest.json",
                    json.dumps({
                        "tool": "multi-agent-project/cloud_drop",
                        "schema_version": "0.6.1",
                        "drop_id": "bypass_rev",
                        "actor": {"tool": "Gemini Web", "model": "Gemini Neon", "family": "Google", "role": "reviewer"},
                        "has_status_append": False,
                        "status_append_sha256": "",
                        "card_patch": {
                            "card_id": "T1",
                            "card_rel_path": "文档/任务卡/T1_数据核查.md",
                            "expect_state": "🟡",
                            "new_state": "🔵待收口",
                            "role_line": "- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
                            "base_norm_sha256": base_sha,
                            "locked_body_norm_sha256": locked_sha,
                        },
                        "deliverables": {},
                        "controlled_updates": {},
                    }),
                )
            self.assertNotEqual(cd.main(["apply", str(sroot), "--drop", str(bypass_zip), "--today", "2026-12-28"]), 0)

            # --- 3. Missing / empty `sha256` in deliverables / status_append + undeclared zip member MUST return INVALID ---
            no_sha_zip = Path(td) / "no_sha.zip"
            with zipfile.ZipFile(no_sha_zip, "w") as zf:
                zf.writestr(
                    "drop_manifest.json",
                    json.dumps({
                        "tool": "multi-agent-project/cloud_drop",
                        "schema_version": "0.6.1",
                        "drop_id": "no_sha",
                        "actor": {"tool": "Gemini Web", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                        "has_status_append": False,
                        "deliverables": {"outputs/a.txt": {"sha256": "", "size": 2}},
                        "controlled_updates": {},
                    }),
                )
                zf.writestr("files/outputs/a.txt", b"hi")
            ins_nosha = cd.inspect_drop_package(no_sha_zip, sroot, hl.load_handoff_config(sroot), hl.date(2026, 12, 28))
            self.assertEqual(ins_nosha.status, "INVALID")

            undecl_zip = Path(td) / "undecl.zip"
            valid_sha = cd.sha256_bytes(b"hi")
            with zipfile.ZipFile(undecl_zip, "w") as zf:
                zf.writestr(
                    "drop_manifest.json",
                    json.dumps({
                        "tool": "multi-agent-project/cloud_drop",
                        "schema_version": "0.6.1",
                        "drop_id": "undecl",
                        "actor": {"tool": "Gemini Web", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                        "has_status_append": False,
                        "deliverables": {"outputs/a.txt": {"sha256": valid_sha, "size": 2}},
                        "controlled_updates": {},
                    }),
                )
                zf.writestr("files/outputs/a.txt", b"hi")
                zf.writestr("files/outputs/sneaky.txt", b"sneaky")
            ins_undecl = cd.inspect_drop_package(undecl_zip, sroot, hl.load_handoff_config(sroot), hl.date(2026, 12, 28))
            self.assertEqual(ins_undecl.status, "INVALID")

            # --- 4. Blank reviewer template row with English ':' followed by later Chinese '：' ---
            colon_card = (
                "# T2 混合冒号测试\n> 依赖：无\n> 产物类型：分析建模　复核要求：独立\n\n"
                "## 进度回写\n\n"
                "- 状态: 🟡待复核\n"
                "- 执行方: 工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 开工【2026-12-28】/ 交回【2026-12-28】\n"
                "- 复核方: 工具【】/ 模型【】/ 家族【】/ 日期【】；结论【】；备注：待补\n"
            )
            patched_colon, c_err = cd.apply_card_progress_patch_text(
                colon_card,
                role="reviewer",
                new_state_raw="🔵待收口",
                role_line="- 复核方（一审）：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
            )
            self.assertIsNotNone(patched_colon, c_err)
            self.assertNotIn("备注：待补", patched_colon or "", "Blank English-colon template row must be cleanly replaced")
            self.assertIn("- 复核方（一审）：", patched_colon or "")

            # --- 5. pack_gemini_web.py catches single-script __version__ drift ---
            drift_repo = Path(td) / "drift_repo"
            shutil.copytree(SKILL_ROOT, drift_repo, ignore=shutil.ignore_patterns(".git", "__pycache__", "dist", ".venv", ".pytest_cache"))
            fp_py = drift_repo / "assets" / "fingerprint.py"
            fp_py.write_text(fp_py.read_text(encoding="utf-8").replace('__version__ = "0.6.1"', '__version__ = "0.6.0"'), encoding="utf-8")
            self.assertNotEqual(pgw.main([str(drift_repo), "-o", str(Path(td) / "drift.zip")]), 0)


    def test_10_bundled_member_snapshot_e2e(self) -> None:
        """End-to-end regression: brand-new member snapshot JSON bundled in the same executor drop."""
        with tempfile.TemporaryDirectory() as td:
            local_root = Path(td) / "local_proj"
            cloud_stage = Path(td) / "cloud_stage"
            _make_sample_line_project(local_root, scope_anchor="快照直投测试/01_软件")
            # Configure T1 as 头条数字 + 跨家族
            t1_local = local_root / "文档" / "任务卡" / "T1_数据核查.md"
            t1_local.write_text(
                hl.read_utf8(t1_local).replace("产物类型：分析建模　复核要求：独立", "产物类型：头条数字　复核要求：跨家族"),
                encoding="utf-8",
            )
            shutil.copytree(local_root, cloud_stage)

            # Cloud executor creates brand-new 文档/T1_new_snap.json + outputs/res.csv (neither exists on local_root yet!)
            snap_rel = "文档/T1_new_snap.json"
            (cloud_stage / snap_rel).write_text(
                json.dumps({
                    "coordinator_model": "gemini-4-carbon",
                    "members": [
                        {"name": "sub1", "model": "gemini-4-neon", "family": "Google"},
                        {"name": "sub2", "model": "claude-4-sonnet", "family": "Anthropic"},
                    ],
                }),
                encoding="utf-8",
            )
            (cloud_stage / "outputs").mkdir(exist_ok=True)
            (cloud_stage / "outputs" / "res.csv").write_text("k,v\n1,42\n", encoding="utf-8")

            # (A) Negative sub-case: bundled snapshot has Google+Anthropic, but executor role-line under-reports only Google
            bad_underreport_zip = Path(td) / "underreport.zip"
            rc_under = cd.main([
                "pack", str(cloud_stage), "-o", str(bad_underreport_zip),
                "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                "--card", "T1", "--new-state", "🟡待复核",
                "--role-line", f"- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 成员快照【{snap_rel}】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【outputs/res.csv】；一句话结果【ok】；偏离或疑点【无】",
                "--deliverable", snap_rel, "--deliverable", "outputs/res.csv",
                "--today", "2026-12-28",
            ])
            self.assertNotEqual(rc_under, 0, "pack must block under-reported family in bundled snapshot")

            # Also verify hand-crafted under-reported bundled-snapshot zip is blocked by inspect_drop_package / apply!
            snap_bytes = (cloud_stage / snap_rel).read_bytes()
            t1_base_txt = hl.read_utf8(t1_local)
            handcrafted_zip = Path(td) / "handcrafted_bundled_under.zip"
            with zipfile.ZipFile(handcrafted_zip, "w") as zf:
                zf.writestr(
                    "drop_manifest.json",
                    json.dumps({
                        "tool": "multi-agent-project/cloud_drop",
                        "schema_version": "0.6.1",
                        "drop_id": "hc_under",
                        "actor": {"tool": "Gemini Web", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                        "has_status_append": False,
                        "status_append_sha256": "",
                        "card_patch": {
                            "card_id": "T1",
                            "card_rel_path": "文档/任务卡/T1_数据核查.md",
                            "expect_state": "⬜",
                            "new_state": "🟡待复核",
                            "role_line": f"- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 成员快照【{snap_rel}】/ 开工【2026-12-28】/ 交回【2026-12-28】",
                            "base_norm_sha256": cd.norm_sha256_text(t1_base_txt),
                            "locked_body_norm_sha256": cd.compute_card_locked_body_sha256(t1_base_txt),
                        },
                        "deliverables": {
                            snap_rel: {"sha256": cd.sha256_bytes(snap_bytes), "size": len(snap_bytes)},
                        },
                        "controlled_updates": {},
                    }),
                )
                zf.writestr(f"files/{snap_rel}", snap_bytes)
            self.assertNotEqual(cd.main(["apply", str(local_root), "--drop", str(handcrafted_zip), "--today", "2026-12-28"]), 0)
            self.assertFalse((local_root / snap_rel).exists(), "Failed pre-flight must write zero files")

            # (B) Positive sub-case: executor accurately declares Google+Anthropic alongside brand-new bundled snapshot
            drop_dir = local_root / "文档" / "_云端投递"
            self.assertEqual(
                cd.main([
                    "pack", str(cloud_stage), "-o", str(drop_dir),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--card", "T1", "--new-state", "🟡待复核",
                    "--role-line", f"- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google+Anthropic】/ 成员快照【{snap_rel}】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【outputs/res.csv】；一句话结果【ok】；偏离或疑点【无】",
                    "--deliverable", snap_rel, "--deliverable", "outputs/res.csv",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            # Both status and apply MUST succeed on local_root even before T1_new_snap.json exists locally!
            self.assertEqual(cd.main(["status", str(local_root), "--today", "2026-12-28"]), 0)
            self.assertEqual(cd.main(["apply", str(local_root), "--today", "2026-12-28"]), 0)
            self.assertTrue((local_root / snap_rel).is_file())
            self.assertTrue((local_root / "outputs" / "res.csv").is_file())
            self.assertEqual(hl.parse_card_state(hl.read_utf8(t1_local)), "🟡")

            # Subsequent reviewer from Anthropic (overlapping bundled snapshot) is blocked, while DeepSeek passes!
            self.assertNotEqual(
                cd.main([
                    "pack", str(local_root), "-o", str(Path(td) / "rev_anth.zip"),
                    "--role", "reviewer", "--tool", "Claude Code", "--model", "Claude Sonnet", "--family", "Anthropic",
                    "--card", "T1", "--new-state", "🔵待收口",
                    "--role-line", "- 复核方：工具【Claude Code】/ 模型【Claude Sonnet】/ 家族【Anthropic】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            self.assertEqual(
                cd.main([
                    "pack", str(local_root), "-o", str(drop_dir),
                    "--role", "reviewer", "--tool", "DeepSeek CLI", "--model", "DeepSeek-V4", "--family", "DeepSeek",
                    "--card", "T1", "--new-state", "🔵待收口",
                    "--role-line", "- 复核方：工具【DeepSeek CLI】/ 模型【DeepSeek-V4】/ 家族【DeepSeek】/ 日期【2026-12-28】；结论【PASS】；报告【文档/r.md】",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            self.assertEqual(cd.main(["apply", str(local_root), "--today", "2026-12-28"]), 0)
            self.assertEqual(hl.parse_card_state(hl.read_utf8(t1_local)), "🔵")

    def test_11_security_permissions_rollback_and_concurrency(self) -> None:
        """Regression suite for pack_gemini_web safety, drop permissions, rollback guarantees, and concurrency locking."""
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)

            # --- #1 & #13: pack_gemini_web refuses non-empty --dir, ignores stray .tmp, rejects rename collisions ---
            sim_repo = tdp / "sim_repo"
            shutil.copytree(SKILL_ROOT, sim_repo, ignore=shutil.ignore_patterns(".git", "__pycache__", "dist", ".venv", ".pytest_cache"))
            (sim_repo / "assets" / "extra.tmp").write_text("stray temp\n", encoding="utf-8")
            non_empty = tdp / "existing_proj"
            non_empty.mkdir()
            sentinel = non_empty / "keep_me.txt"
            sentinel.write_text("precious\n", encoding="utf-8")
            out_zip = tdp / "out_web.zip"
            self.assertNotEqual(pgw.main([str(sim_repo), "-o", str(out_zip), "--dir", str(non_empty)]), 0)
            self.assertTrue(sentinel.is_file(), "non-empty --dir must NEVER be deleted")
            # Valid export into fresh dir omits stray assets/extra.tmp
            fresh_dir = tdp / "fresh_export"
            self.assertEqual(pgw.main([str(sim_repo), "-o", str(out_zip), "--dir", str(fresh_dir)]), 0)
            with zipfile.ZipFile(out_zip, "r") as zf:
                self.assertNotIn("assets/extra.tmp", zf.namelist())
            self.assertFalse((fresh_dir / "assets" / "extra.tmp").exists())
            self.assertTrue((fresh_dir / "SKILL.md").is_file())
            # Rename collision (both .cursorrules and cursorrules.md) must be rejected
            (sim_repo / "assets" / "cursorrules.md").write_text("collide\n", encoding="utf-8")
            self.assertNotEqual(pgw.main([str(sim_repo), "-o", str(tdp / "out_col.zip")]), 0)
            (sim_repo / "assets" / "cursorrules.md").unlink()

            # --- #2: Governance file permissions (case-insensitive), unsafe drop_id, non-active card rejection ---
            root = tdp / "proj_sec"
            _make_sample_line_project(root, scope_anchor="安全课题/01_线")
            stage = tdp / "stage_sec"
            shutil.copytree(root, stage)
            (stage / "handoff_config.json").write_text('{"docs_dir":"文档"}\n', encoding="utf-8")
            (stage / "scripts" / "README.md").write_text("# tampered\n", encoding="utf-8")
            self.assertNotEqual(
                cd.main(["pack", str(stage), "-o", str(tdp / "bad_cfg.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "handoff_config.json", "--today", "2026-12-28"]),
                0,
            )
            self.assertNotEqual(
                cd.main(["pack", str(stage), "-o", str(tdp / "bad_srm.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "scripts/README.md", "--today", "2026-12-28"]),
                0,
            )
            self.assertNotEqual(
                cd.main(["pack", str(stage), "-o", str(tdp / "bad_idx.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "文档/任务卡_README.md", "--today", "2026-12-28"]),
                0,
            )
            # Case-variant AGENTS.md / STATUS.md must be blocked even on Windows
            self.assertNotEqual(
                cd.main(["pack", str(stage), "-o", str(tdp / "bad_ag_ci.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "agents.md", "--today", "2026-12-28"]),
                0,
            )
            # Non-active card copied outside cards_dir must be rejected
            (stage / "文档" / "旧卡示例.md").write_bytes((stage / "文档" / "任务卡" / "T1_数据核查.md").read_bytes())
            self.assertNotEqual(
                cd.main([
                    "pack", str(stage), "-o", str(tdp / "bad_card_loc.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--card", "文档/旧卡示例.md", "--new-state", "🟡待复核",
                    "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【无】；一句话结果【ok】；偏离或疑点【无】",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            # Unsafe drop_id (path traversal) in handcrafted zip -> INVALID
            bad_did_zip = tdp / "bad_did.zip"
            out_b = b"abc"
            with zipfile.ZipFile(bad_did_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop",
                    "schema_version": "0.6.1",
                    "drop_id": "../../escape_bak",
                    "actor": {"tool": "Gemini Web", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False,
                    "deliverables": {"outputs/x.txt": {"sha256": cd.sha256_bytes(out_b), "size": len(out_b)}},
                    "controlled_updates": {},
                }))
                zf.writestr("files/outputs/x.txt", out_b)
            self.assertEqual(cd.inspect_drop_package(bad_did_zip, root, hl.load_handoff_config(root), hl.date(2026, 12, 28)).status, "INVALID")

            # --- #3: Atomic rollback on mid-write OSError + sequential multi-package conflict caught in dry-run & apply ---
            stage_rb = tdp / "stage_rb"
            shutil.copytree(root, stage_rb)
            (stage_rb / "outputs").mkdir(parents=True, exist_ok=True)
            (stage_rb / "outputs" / "out1.txt").write_text("one\n", encoding="utf-8")
            (stage_rb / "outputs" / "out2.txt").write_text("two\n", encoding="utf-8")
            rb_zip = tdp / "rb_drop.zip"
            self.assertEqual(
                cd.main(["pack", str(stage_rb), "-o", str(rb_zip), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "outputs/out1.txt", "--deliverable", "outputs/out2.txt", "--today", "2026-12-28"]),
                0,
            )
            orig_atomic = cd._atomic_write_bytes
            call_n = {"n": 0}
            def _fail_second(path: Path, data: bytes) -> None:
                call_n["n"] += 1
                if call_n["n"] == 2:
                    raise OSError("simulated disk full")
                orig_atomic(path, data)
            with mock.patch.object(cd, "_atomic_write_bytes", side_effect=_fail_second):
                rc_rb = cd.main(["apply", str(root), "--drop", str(rb_zip), "--today", "2026-12-28"])
            self.assertNotEqual(rc_rb, 0)
            self.assertFalse((root / "outputs" / "out1.txt").exists(), "first written file must be rolled back on 2nd write failure")
            self.assertFalse((root / "outputs" / "out2.txt").exists())

            # Two pending packages writing conflicting content to same file: dry-run & apply BOTH abort with 0 writes
            drop_dir = root / "文档" / "_云端投递"
            drop_dir.mkdir(parents=True, exist_ok=True)
            (stage_rb / "outputs" / "same.txt").write_text("v1\n", encoding="utf-8")
            self.assertEqual(
                cd.main([
                    "pack", str(stage_rb), "-o", str(drop_dir / "01_first.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--card", "T1", "--new-state", "🟡待复核",
                    "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【outputs/same.txt】；一句话结果【v1】；偏离或疑点【无】",
                    "--deliverable", "outputs/same.txt", "--today", "2026-12-28",
                ]),
                0,
            )
            (stage_rb / "outputs" / "same.txt").write_text("v2\n", encoding="utf-8")
            self.assertEqual(
                cd.main([
                    "pack", str(stage_rb), "-o", str(drop_dir / "02_second.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--deliverable", "outputs/same.txt", "--today", "2026-12-28",
                ]),
                0,
            )
            self.assertNotEqual(cd.main(["apply", str(root), "--dry-run", "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(root), "--today", "2026-12-28"]), 0)
            self.assertFalse((root / "outputs" / "same.txt").exists())
            self.assertEqual(hl.parse_card_state(hl.read_utf8(root / "文档" / "任务卡" / "T1_数据核查.md")), "⬜")
            self.assertTrue((drop_dir / "01_first.zip").is_file())
            (drop_dir / "01_first.zip").unlink()
            (drop_dir / "02_second.zip").unlink()

            # --- #4: Concurrent progress-row edit & stale review blocked; --force creates card backup; live STATUS re-merge ---
            stage_cc = tdp / "stage_cc"
            shutil.copytree(root, stage_cc)
            cc_zip = tdp / "cc_exec.zip"
            self.assertEqual(
                cd.main([
                    "pack", str(stage_cc), "-o", str(cc_zip),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--card", "T1", "--new-state", "🟡待复核",
                    "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【无】；一句话结果【云端版】；偏离或疑点【无】",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            # Local concurrent edit inside ## 进度回写 while state stays ⬜
            t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
            orig_t1 = t1_fp.read_text(encoding="utf-8")
            self.assertIn("一句话结果【】", orig_t1)
            t1_fp.write_text(orig_t1.replace("一句话结果【】", "一句话结果【本地核对至第8行】"), encoding="utf-8")
            self.assertNotEqual(cd.main(["apply", str(root), "--drop", str(cc_zip), "--today", "2026-12-28"]), 0)
            self.assertIn("本地核对至第8行", t1_fp.read_text(encoding="utf-8"))
            # With --force, backup of original card MUST be written under _覆盖备份/
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(cc_zip), "--force", "--today", "2026-12-28"]), 0)
            bak_cards = list((root / "文档" / "_云端投递" / "_覆盖备份").rglob("T1_数据核查.md"))
            self.assertEqual(len(bak_cards), 1)
            self.assertIn("本地核对至第8行", bak_cards[0].read_text(encoding="utf-8"))

            # --- #9: Same-second packs produce distinct ZIPs and never silently overwrite ---
            same_sec_dir = tdp / "same_sec_out"
            same_sec_dir.mkdir()
            (stage_cc / "outputs").mkdir(parents=True, exist_ok=True)
            (stage_cc / "outputs" / "seq.txt").write_text("1\n", encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage_cc), "-o", str(same_sec_dir), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "outputs/seq.txt", "--today", "2026-12-28"]), 0)
            (stage_cc / "outputs" / "seq.txt").write_text("2\n", encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage_cc), "-o", str(same_sec_dir), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "outputs/seq.txt", "--today", "2026-12-28"]), 0)
            self.assertEqual(len(list(same_sec_dir.glob("*.zip"))), 2)

            # --- #10: Controlled update without trailing newline is 100% idempotent on legacy no-ledger replay & blocked by ledger ---
            kn_local = root / "文档" / "关键数字.md"
            kn_base = tdp / "kn_base.md"
            kn_base.write_bytes(kn_local.read_bytes())
            stage_cu = tdp / "stage_cu"
            shutil.copytree(root, stage_cu)
            (stage_cu / "文档" / "关键数字.md").write_bytes("已修订".encode("utf-8"))  # NO trailing newline
            cu_zip = tdp / "cu_nonl.zip"
            self.assertEqual(
                cd.main(["pack", str(stage_cu), "-o", str(cu_zip), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--controlled-update", f"文档/关键数字.md={kn_base}", "--today", "2026-12-28"]),
                0,
            )
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(cu_zip), "--keep-zip", "--today", "2026-12-28"]), 0)
            self.assertEqual(kn_local.read_bytes(), "已修订".encode("utf-8"))
            self.assertEqual(
                cd.inspect_drop_package(cu_zip, root, hl.load_handoff_config(root), hl.date(2026, 12, 28)).status,
                "INVALID",
            )
            self.assertEqual(
                cd.inspect_drop_package(cu_zip, root, hl.load_handoff_config(root), hl.date(2026, 12, 28), ledger_by_id={}).status,
                "ALREADY_APPLIED",
            )

    def test_12_a017_state_status_zip_and_config_regressions(self) -> None:
        """Regression suite for A017 closeout gates, card state guards, STATUS preservation, ZIP invariants, and config validation."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_a017"
            _make_sample_line_project(root, scope_anchor="严谨课题/01_线")
            cfg = hl.load_handoff_config(root)

            # --- #5: Controller closing 🔵 cross-family card with same family OR snapshot under-reporting MUST block ---
            t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
            t1_same = (
                "# T1 头条指标\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族　成品给谁看：对外\n\n"
                "## 进度回写\n\n- 状态：🔵待收口\n"
                "- 执行方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【a】；一句话结果【ok】；偏离或疑点【无】\n"
                "- 复核方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 日期【2026-12-28】；结论【PASS】；报告【r.md】\n"
                "- 主控收口：待收口\n\n## 🔒 写死\n- X\n"
            )
            t1_fp.write_text(t1_same, encoding="utf-8")
            self.assertNotEqual(
                cd.main(["pack", str(root), "-o", str(tdp / "close_bad.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--card", "T1", "--new-state", "✅已收口", "--role-line", "- 主控收口：2026-12-28 通过", "--today", "2026-12-28"]),
                0,
            )

            # --- #6: Executor cannot roll back ✅ card; fenced/comment fake states ignored; duplicate section & newline/410-char state blocked ---
            closed_card = t1_same.replace("🔵待收口", "✅已收口")
            _, err_rb = cd.apply_card_progress_patch_text(
                closed_card,
                role="executor",
                new_state_raw="🟡待复核",
                role_line="- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【a】；一句话结果【ok】；偏离或疑点【无】",
            )
            self.assertTrue(err_rb, "executor rolling back ✅ card must be rejected")

            fenced_card = (
                "# T2 围栏测试\n> 依赖：无\n> 产物类型：格式整理\n\n"
                "## 进度回写\n\n```text\n- 状态：⬜可派\n```\n\n<!--\n- 状态：⬜可派\n-->\n\n"
                "- 状态：⬜可派\n- 执行方：待认领\n"
            )
            patched_f, err_f = cd.apply_card_progress_patch_text(
                fenced_card,
                role="executor",
                new_state_raw="🟡待复核",
                role_line="- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【a】；一句话结果【ok】；偏离或疑点【无】",
            )
            self.assertIsNotNone(patched_f, err_f)
            assert patched_f is not None
            self.assertEqual(hl.parse_card_state(patched_f), "🟡")
            self.assertIn("```text\n- 状态：⬜可派\n```", patched_f)
            self.assertIn("<!--\n- 状态：⬜可派\n-->", patched_f)
            # Duplicate progress section, newline state, >400-char state all rejected
            self.assertIsNone(cd.apply_card_progress_patch_text(fenced_card + "\n## 进度回写\n- 状态：⬜可派\n", role="executor", new_state_raw="🟡待复核", role_line="- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】")[0])
            self.assertIsNone(cd.apply_card_progress_patch_text(fenced_card, role="executor", new_state_raw="🟡待复核\n注入行", role_line="")[0])
            self.assertIsNone(cd.apply_card_progress_patch_text(fenced_card, role="executor", new_state_raw="🟡" + "长" * 410, role_line="")[0])

            # --- #7: Unconsumed trailing section in status_append rejected; existing STATUS blank lines & mixed EOL preserved ---
            bad_sa = (
                "## Handoff（2026-12-28，T1）\n"
                "- **改了什么**：x\n- **怎么验证的**：y\n- **没做什么**：z\n- **不确定处**：无\n\n"
                "## 补充记录\n附加信息\n"
            )
            ok_sa, _, err_sa = cd.validate_status_append_text(bad_sa, cfg, hl.date(2026, 12, 28))
            self.assertFalse(ok_sa)
            self.assertIn("静默丢弃", err_sa)

            mixed_status = b"# STATUS\n\n\n\n## Handoff\xef\xbc\x882026-12-27\xef\xbc\x89\r\n- **\xe6\x94\xb9\xe4\xba\x86\xe4\xbb\x80\xe4\xb9\x88**\xef\xbc\x9aold\r\n"
            new_blk = "## Handoff（2026-12-28）\n- **改了什么**：new\n- **怎么验证的**：ok\n- **没做什么**：无\n- **不确定处**：无"
            spliced_b, added_n, _ = cd.pure_append_status_bytes(mixed_status, [new_blk], hl.date(2026, 12, 28))
            self.assertEqual(added_n, 1)
            self.assertTrue(spliced_b.startswith(mixed_status), "existing STATUS bytes (leading blank lines + mixed EOL) must stay byte-identical")

            # --- #8: Duplicate ZIP members, Windows case collision, FIFO/setuid bits, invalid schema types & corrupt CRC -> INVALID ---
            b1 = b"hello"
            dup_zip = tdp / "dup.zip"
            with zipfile.ZipFile(dup_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "dup1",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False, "deliverables": {"outputs/a.txt": {"sha256": cd.sha256_bytes(b1), "size": 5}}, "controlled_updates": {},
                }))
                zf.writestr("files/outputs/a.txt", b1)
                zf.writestr("files/outputs/a.txt", b1)
            self.assertEqual(cd.inspect_drop_package(dup_zip, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            ci_zip = tdp / "ci.zip"
            with zipfile.ZipFile(ci_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "ci1",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False,
                    "deliverables": {
                        "outputs/A.txt": {"sha256": cd.sha256_bytes(b1), "size": 5},
                        "outputs/a.txt": {"sha256": cd.sha256_bytes(b1), "size": 5},
                    },
                    "controlled_updates": {},
                }))
                zf.writestr("files/outputs/A.txt", b1)
                zf.writestr("files/outputs/a.txt", b1)
            self.assertEqual(cd.inspect_drop_package(ci_zip, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            fifo_zip = tdp / "fifo.zip"
            with zipfile.ZipFile(fifo_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "fifo1",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False, "deliverables": {"outputs/p.txt": {"sha256": cd.sha256_bytes(b1), "size": 5}}, "controlled_updates": {},
                }))
                zi = zipfile.ZipInfo("files/outputs/p.txt")
                zi.external_attr = (0o010644) << 16  # FIFO
                zf.writestr(zi, b1)
            self.assertEqual(cd.inspect_drop_package(fifo_zip, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            bad_schema_zip = tdp / "bad_schema.zip"
            with zipfile.ZipFile(bad_schema_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": 1, "drop_id": "bs1",
                    "actor": {"role": "executor"}, "has_status_append": False, "deliverables": {}, "controlled_updates": [],
                }))
            self.assertEqual(cd.inspect_drop_package(bad_schema_zip, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            # --- #11 & #12: Case-insensitive cloud_drop_dir overlap, --include-archived exclusion, duplicate 运行载体 A019, missing --all-lines, placeholder/duplicate anchor ---
            cfg_proj = tdp / "cfg_proj"
            (cfg_proj / "Docs").mkdir(parents=True)
            (cfg_proj / "handoff_config.json").write_text(json.dumps({"docs_dir": "Docs", "review_dirs": ["Docs"], "cloud_drop_dir": "docs"}), encoding="utf-8")
            c_ci = hl.load_handoff_config(cfg_proj)
            self.assertTrue(any("cloud_drop_dir" in w for w in c_ci.warnings))
            self.assertEqual(c_ci.cloud_drop_dir, "Docs/_云端投递")

            cfg_proj2 = tdp / "cfg_proj2"
            (cfg_proj2 / "文档").mkdir(parents=True)
            (cfg_proj2 / "handoff_config.json").write_text(json.dumps({"cards_dir": "文档/_云端投递"}), encoding="utf-8")
            c_def = hl.load_handoff_config(cfg_proj2)
            self.assertTrue(any("cloud_drop_dir" in w for w in c_def.warnings))
            self.assertNotEqual(c_def.cloud_drop_dir.casefold(), "文档/_云端投递".casefold())

            # Angle-bracket placeholder anchor & duplicate conflicting anchors
            self.assertEqual(hl.extract_scope_anchor("> **路径锚点**：<课题名>/<线目录>\n"), "")
            anc, anc_issues = hl.extract_scope_anchor_detailed("> **路径锚点**：线A\n> **路径锚点**：线B\n")
            self.assertEqual(anc, "")
            self.assertTrue(anc_issues)

            # Duplicate 运行载体 triggers A019 warning
            t1_fp.write_text("# T1 重复载体\n> 依赖：无\n> 产物类型：格式整理　运行载体：云端沙箱　运行载体：不存在\n\n## 进度回写\n- 状态：⬜可派\n", encoding="utf-8")
            ch.findings.clear()
            ch.line_checks(root, cfg, 7, hl.date(2026, 12, 28))
            a019_res = [r for r in ch.findings if r[0] == "A019"]
            self.assertTrue(a019_res and not a019_res[0][2] and "重复声明" in a019_res[0][3])

            # Root index pointing only to missing line returns rc=1 on --all-lines
            miss_root = tdp / "miss_root"
            miss_root.mkdir()
            (miss_root / "AGENTS.md").write_text("# 根\n> **Scope: index**\n| 线 | 入口 |\n|---|---|\n| B | [`B/AGENTS.md`](B/AGENTS.md) |\n", encoding="utf-8")
            self.assertEqual(cd.main(["status", str(miss_root), "--all-lines", "--today", "2026-12-28"]), 1)
            self.assertEqual(cd.main(["apply", str(miss_root), "--all-lines", "--today", "2026-12-28"]), 1)

    def test_13_batch_backup_sync_rollback_and_schema_regressions(self) -> None:
        """Regression suite for same-batch --force backups, sync/rollback error handling, split-package snapshots, schema validation, and anchor guards."""
        from unittest import mock
        import io as _io
        from contextlib import redirect_stderr as _redirect_stderr

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_r2"
            _make_sample_line_project(root, scope_anchor="深度课题/01_线")
            cfg = hl.load_handoff_config(root)

            # --- 1a: Same-batch --force preserves the ORIGINAL pre-batch backup ---
            (root / "outputs").mkdir(parents=True, exist_ok=True)
            (root / "outputs" / "val.txt").write_text("original", encoding="utf-8")
            drop_dir = root / "文档" / "_云端投递"
            drop_dir.mkdir(parents=True, exist_ok=True)
            stage = tdp / "stage_r2"
            shutil.copytree(root, stage)
            (stage / "outputs" / "val.txt").write_text("first", encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage), "-o", str(drop_dir / "01_a.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "outputs/val.txt", "--today", "2026-12-28"]), 0)
            (stage / "outputs" / "val.txt").write_text("second", encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage), "-o", str(drop_dir / "02_b.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "outputs/val.txt", "--today", "2026-12-28"]), 0)
            self.assertEqual(cd.main(["apply", str(root), "--force", "--today", "2026-12-28"]), 0)
            self.assertEqual((root / "outputs" / "val.txt").read_text(encoding="utf-8"), "second")
            baks = list((drop_dir / "_覆盖备份").rglob("val.txt"))
            self.assertEqual(len(baks), 1)
            self.assertEqual(baks[0].read_text(encoding="utf-8"), "original")

            # --- 1b: Same-batch file vs descendant path (result vs result/a) blocked in --dry-run ---
            stage_fd = tdp / "stage_fd"
            shutil.copytree(root, stage_fd)
            (stage_fd / "result").write_text("file", encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage_fd), "-o", str(drop_dir / "03_file.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "result", "--today", "2026-12-28"]), 0)
            (stage_fd / "result").unlink()
            (stage_fd / "result" / "a").parent.mkdir(parents=True)
            (stage_fd / "result" / "a").write_text("sub", encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage_fd), "-o", str(drop_dir / "04_sub.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "result/a", "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(root), "--dry-run", "--today", "2026-12-28"]), 0)
            (drop_dir / "03_file.zip").unlink()
            (drop_dir / "04_sub.zip").unlink()

            # --- 2: Malformed board end marker fails sync, rolls back card & refuses to archive ZIP; archive error rolls back too ---
            root_sync = tdp / "proj_sync"
            _make_sample_line_project(root_sync, scope_anchor="同步课题/01_线")
            ag_broken = (root_sync / "AGENTS.md").read_text(encoding="utf-8").replace("<!-- board:end -->", "")
            (root_sync / "AGENTS.md").write_text(ag_broken, encoding="utf-8")
            sd = root_sync / "文档" / "_云端投递"
            sd.mkdir(parents=True, exist_ok=True)
            self.assertEqual(
                cd.main([
                    "pack", str(root_sync), "-o", str(sd / "01_exec.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--card", "T1", "--new-state", "🟡待复核",
                    "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【无】；一句话结果【ok】；偏离或疑点【无】",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            self.assertNotEqual(cd.main(["apply", str(root_sync), "--today", "2026-12-28"]), 0)
            self.assertEqual(hl.parse_card_state(hl.read_utf8(root_sync / "文档" / "任务卡" / "T1_数据核查.md")), "⬜")
            self.assertTrue((sd / "01_exec.zip").is_file(), "failed sync must NOT archive ZIP")

            # Honest rollback message when restore itself fails
            root_rf = tdp / "proj_rf"
            _make_sample_line_project(root_rf, scope_anchor="恢复课题/01_线")
            (root_rf / "outputs").mkdir(parents=True, exist_ok=True)
            (root_rf / "outputs" / "f1.txt").write_text("orig1", encoding="utf-8")
            stage_rf = tdp / "stage_rf"
            shutil.copytree(root_rf, stage_rf)
            (stage_rf / "outputs" / "f1.txt").write_text("new1", encoding="utf-8")
            (stage_rf / "outputs" / "f2.txt").write_text("new2", encoding="utf-8")
            rf_zip = tdp / "rf.zip"
            self.assertEqual(cd.main(["pack", str(stage_rf), "-o", str(rf_zip), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--deliverable", "outputs/f1.txt", "--deliverable", "outputs/f2.txt", "--today", "2026-12-28"]), 0)
            orig_aw = cd._atomic_write_bytes
            target_f1 = (root_rf / "outputs" / "f1.txt").resolve()
            def _fail_f2_and_restore(fp: Path, data: bytes) -> None:
                if fp.name == "f2.txt" or (fp.resolve() == target_f1 and data == b"orig1"):
                    raise OSError("disk error")
                orig_aw(fp, data)
            err_buf = _io.StringIO()
            with mock.patch.object(cd, "_atomic_write_bytes", side_effect=_fail_f2_and_restore), _redirect_stderr(err_buf):
                rc_rf = cd.main(["apply", str(root_rf), "--drop", str(rf_zip), "--force", "--today", "2026-12-28"])
            self.assertNotEqual(rc_rf, 0)
            self.assertIn("回滚部分失败", err_buf.getvalue())
            self.assertNotIn("已完整回滚", err_buf.getvalue())

            # --- 3a: Controller full-card deliverable violating A017 MUST block ---
            root_c = tdp / "proj_ctrl_card"
            _make_sample_line_project(root_c, scope_anchor="整卡课题/01_线")
            stage_c = tdp / "stage_ctrl_card"
            shutil.copytree(root_c, stage_c)
            (stage_c / "文档" / "任务卡" / "T2_同家族整卡.md").write_text(
                "# T2 同家族整卡\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族\n\n## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 开工【2026-12-28】/ 交回【2026-12-28】\n"
                "- 复核方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 日期【2026-12-28】\n",
                encoding="utf-8",
            )
            self.assertNotEqual(cd.main(["pack", str(stage_c), "-o", str(tdp / "bad_t2.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--deliverable", "文档/任务卡/T2_同家族整卡.md", "--today", "2026-12-28"]), 0)

            # --- 3b: Split-package snapshot update + controller closeout in same batch MUST see updated snapshot in virtual_fs ---
            root_sp = tdp / "proj_split_snap"
            _make_sample_line_project(root_sp, scope_anchor="分包快照/01_线")
            (root_sp / "文档" / "T1_snap.json").write_text(json.dumps({"members": [{"name": "w1", "model": "gpt-5"}]}), encoding="utf-8")
            (root_sp / "文档" / "任务卡" / "T1_数据核查.md").write_text(
                "# T1 头条指标\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族　成品给谁看：对外\n\n## 进度回写\n- 状态：🔵待收口\n"
                "- 执行方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 成员快照【文档/T1_snap.json】/ 开工【2026-12-28】/ 交回【2026-12-28】\n"
                "- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【r.md】\n"
                "- 主控收口：待收口\n",
                encoding="utf-8",
            )
            sp_drop = root_sp / "文档" / "_云端投递"
            sp_drop.mkdir(parents=True, exist_ok=True)
            stage_sp1 = tdp / "stage_sp1"
            shutil.copytree(root_sp, stage_sp1)
            snap_base = tdp / "snap_base.json"
            snap_base.write_bytes((root_sp / "文档" / "T1_snap.json").read_bytes())
            (stage_sp1 / "文档" / "T1_snap.json").write_text(json.dumps({"members": [{"name": "w1", "model": "gemini-4-neon"}]}), encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage_sp1), "-o", str(sp_drop / "01_snap.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--controlled-update", f"文档/T1_snap.json={snap_base}", "--today", "2026-12-28"]), 0)
            self.assertEqual(cd.main(["pack", str(root_sp), "-o", str(sp_drop / "02_close.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--card", "T1", "--new-state", "✅已收口", "--role-line", "- 主控收口：2026-12-28 放行", "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(root_sp), "--dry-run", "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(root_sp), "--today", "2026-12-28"]), 0)

            # --- 4: cid_mismatch & drop_id "." / ".." rejected ---
            root_cm = tdp / "proj_cm"
            _make_sample_line_project(root_cm, scope_anchor="错号/01_线")
            (root_cm / "文档" / "任务卡" / "T1_数据核查.md").write_text(
                (root_cm / "文档" / "任务卡" / "T1_数据核查.md").read_text(encoding="utf-8").replace("# T1 ", "# T3 "),
                encoding="utf-8",
            )
            self.assertNotEqual(
                cd.main(["pack", str(root_cm), "-o", str(tdp / "cm.zip"), "--role", "executor", "--model", "Gemini Carbon", "--family", "Google", "--card", "T1", "--new-state", "🟡待复核", "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】", "--today", "2026-12-28"]),
                0,
            )
            for bad_id in (".", ".."):
                bz = tdp / f"dot_{len(bad_id)}.zip"
                with zipfile.ZipFile(bz, "w") as zf:
                    zf.writestr("drop_manifest.json", json.dumps({
                        "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": bad_id,
                        "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                        "has_status_append": False, "deliverables": {}, "controlled_updates": {},
                    }))
                self.assertEqual(cd.inspect_drop_package(bz, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            # --- 5: pack_gemini_web refuses -o pointing to repo SKILL.md ---
            sim_pg = tdp / "sim_pg"
            shutil.copytree(SKILL_ROOT, sim_pg, ignore=shutil.ignore_patterns(".git", "__pycache__", "dist", ".venv", ".pytest_cache"))
            orig_skill_bytes = (sim_pg / "SKILL.md").read_bytes()
            self.assertNotEqual(pgw.main([str(sim_pg), "-o", str(sim_pg / "SKILL.md")]), 0)
            self.assertEqual((sim_pg / "SKILL.md").read_bytes(), orig_skill_bytes)

            # --- 6: U+2028 line separator in new_state & empty role_line on receiver blocked ---
            card_u = "# T1 测试\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：⬜可派\n- 执行方：待认领\n"
            self.assertIsNone(cd.apply_card_progress_patch_text(card_u, role="executor", new_state_raw="🟡待复核\u2028- 状态：🟡假行", role_line="- 执行方：工具【T】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】")[0])
            empty_rl_zip = tdp / "empty_rl.zip"
            t1_r = root / "文档" / "任务卡" / "T1_数据核查.md"
            t1_r_txt = hl.read_utf8(t1_r)
            with zipfile.ZipFile(empty_rl_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "erl1",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False, "deliverables": {}, "controlled_updates": {},
                    "card_patch": {
                        "card_id": "T1", "card_rel_path": "文档/任务卡/T1_数据核查.md",
                        "expect_state": "⬜", "new_state": "🟡待复核", "role_line": "",
                        "base_norm_sha256": cd.norm_sha256_text(t1_r_txt),
                        "locked_body_norm_sha256": cd.compute_card_locked_body_sha256(t1_r_txt),
                    },
                }))
            self.assertEqual(cd.inspect_drop_package(empty_rl_zip, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            # --- 7: null deliverables/controlled_updates & unsupported schema_version -> INVALID ---
            for bad_field in ({"deliverables": None}, {"controlled_updates": None}, {"schema_version": "no-version"}):
                m_obj = {
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "bad8",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False, "deliverables": {}, "controlled_updates": {},
                }
                m_obj.update(bad_field)
                bz8 = tdp / f"bad8_{list(bad_field)[0]}.zip"
                with zipfile.ZipFile(bz8, "w") as zf:
                    zf.writestr("drop_manifest.json", json.dumps(m_obj))
                self.assertEqual(cd.inspect_drop_package(bz8, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            # --- 8: Trailing whitespace/blank lines preserved when STATUS has no footer ---
            st_trail = b"# STATUS\n\n## Handoff\xef\xbc\x882026-12-27\xef\xbc\x89\n- **\xe6\x94\xb9\xe4\xba\x86\xe4\xbb\x80\xe4\xb9\x88**\xef\xbc\x9aold\n\n  \t \n"
            nb = "## Handoff（2026-12-28）\n- **改了什么**：new\n- **怎么验证的**：ok\n- **没做什么**：无\n- **不确定处**：无"
            out_st, add_n, _ = cd.pure_append_status_bytes(st_trail, [nb], hl.date(2026, 12, 28))
            self.assertEqual(add_n, 1)
            self.assertTrue(out_st.endswith(b"\n\n  \t \n"), f"trailing whitespace must be preserved: {out_st[-20:]!r}")

            # --- 9: Ambiguous duplicate local anchor MUST NOT be bypassed by --force ---
            root_amb = tdp / "proj_amb"
            _make_sample_line_project(root_amb, scope_anchor="锚A")
            ag_amb = (root_amb / "AGENTS.md").read_text(encoding="utf-8").replace("> **路径锚点**：锚A", "> **路径锚点**：锚A\n> **路径锚点**：锚B")
            (root_amb / "AGENTS.md").write_text(ag_amb, encoding="utf-8")
            amb_zip = tdp / "amb.zip"
            b_ok = b"ok\n"
            with zipfile.ZipFile(amb_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "amb1",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False, "deliverables": {"outputs/ok.txt": {"sha256": cd.sha256_bytes(b_ok), "size": len(b_ok)}},
                    "controlled_updates": {},
                }))
                zf.writestr("files/outputs/ok.txt", b_ok)
            self.assertEqual(cd.inspect_drop_package(amb_zip, root_amb, hl.load_handoff_config(root_amb), hl.date(2026, 12, 28), force=True).status, "CONFLICT")

    def test_14_reverse_order_snapshot_separators_and_junction_guards(self) -> None:
        """Regression suite for reverse-order snapshot mutation, Unicode line separators, partial rollback reporting, and Windows junction detection."""
        import io as _io
        import os as _os
        import subprocess as _subprocess
        from contextlib import redirect_stderr as _redirect_stderr
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)

            # --- 1a: Create closed card in pack 1 + mutate snapshot in pack 2 (reverse order) MUST block ---
            root = tdp / "proj_rev"
            _make_sample_line_project(root, scope_anchor="反序课题/01_线")
            (root / "文档" / "T2_snap.json").write_text(json.dumps({"members": [{"name": "w1", "model": "gpt-5"}]}), encoding="utf-8")
            drop_dir = root / "文档" / "_云端投递"
            drop_dir.mkdir(parents=True, exist_ok=True)
            stage1 = tdp / "stage_rev1"
            shutil.copytree(root, stage1)
            (stage1 / "文档" / "任务卡" / "T2_新建收口.md").write_text(
                "# T2 新建收口\n> 依赖：无\n> 产物类型：头条数字　复核要求：跨家族\n\n## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI】/ 成员快照【文档/T2_snap.json】/ 开工【2026-12-28】/ 交回【2026-12-28】\n"
                "- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【r.md】\n"
                "- 主控收口：2026-12-28 收口\n",
                encoding="utf-8",
            )
            self.assertEqual(cd.main(["pack", str(stage1), "-o", str(drop_dir / "01_newcard.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--deliverable", "文档/任务卡/T2_新建收口.md", "--today", "2026-12-28"]), 0)
            stage2 = tdp / "stage_rev2"
            shutil.copytree(root, stage2)
            base_s = tdp / "t2_snap_base.json"
            base_s.write_bytes((root / "文档" / "T2_snap.json").read_bytes())
            (stage2 / "文档" / "T2_snap.json").write_text(json.dumps({"members": [{"name": "w1", "model": "gemini-4-neon"}]}), encoding="utf-8")
            self.assertEqual(cd.main(["pack", str(stage2), "-o", str(drop_dir / "02_bad_snap.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--controlled-update", f"文档/T2_snap.json={base_s}", "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(root), "--dry-run", "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(root), "--today", "2026-12-28"]), 0)

            # --- 1b: Optional/格式整理 closed card with snapshot + UNKNOWN in exec_fams MUST block ---
            (stage1 / "文档" / "任务卡" / "T3_可选含未知.md").write_text(
                "# T3 可选含未知\n> 依赖：无\n> 产物类型：格式整理　复核要求：可选\n\n## 进度回写\n- 状态：✅已收口\n"
                "- 执行方：工具【Codex】/ 模型【GPT-5】/ 家族【OpenAI+UNKNOWN】/ 成员快照【文档/T2_snap.json】/ 开工【2026-12-28】/ 交回【2026-12-28】\n",
                encoding="utf-8",
            )
            self.assertNotEqual(cd.main(["pack", str(stage1), "-o", str(tdp / "bad_opt.zip"), "--role", "controller", "--model", "Gemini Neon", "--family", "Google", "--deliverable", "文档/任务卡/T3_可选含未知.md", "--today", "2026-12-28"]), 0)

            # --- 2: Trailing U+2028 / U+2029 / U+0085 on role_line rejected BEFORE strip() ---
            card_u = "# T1 测试\n> 依赖：无\n> 产物类型：格式整理\n\n## 进度回写\n- 状态：⬜可派\n- 执行方：待认领\n"
            for sep_ch in ("\u2028", "\u2029", "\u0085"):
                rl = f"- 执行方：工具【T】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】{sep_ch}"
                self.assertIsNone(cd.apply_card_progress_patch_text(card_u, role="executor", new_state_raw="🟡待复核", role_line=rl)[0])

            # --- 3: Rollback failure without backup prints honest message (not nonexistent backup path) ---
            root_nb = tdp / "proj_nb"
            _make_sample_line_project(root_nb, scope_anchor="无备课题/01_线")
            kn = root_nb / "文档" / "关键数字.md"
            nm = root_nb / "文档" / "对外名称对照.md"
            kn_base = tdp / "kn_nb_base.md"
            nm_base = tdp / "nm_nb_base.md"
            kn_base.write_bytes(kn.read_bytes())
            nm_base.write_bytes(nm.read_bytes())
            stage_nb = tdp / "stage_nb"
            shutil.copytree(root_nb, stage_nb)
            (stage_nb / "文档" / "关键数字.md").write_text("# updated1\n", encoding="utf-8")
            (stage_nb / "文档" / "对外名称对照.md").write_text("# updated2\n", encoding="utf-8")
            nb_zip = tdp / "nb.zip"
            self.assertEqual(
                cd.main([
                    "pack", str(stage_nb), "-o", str(nb_zip),
                    "--role", "controller", "--model", "Gemini Neon", "--family", "Google",
                    "--controlled-update", f"文档/关键数字.md={kn_base}",
                    "--controlled-update", f"文档/对外名称对照.md={nm_base}",
                    "--today", "2026-12-28",
                ]),
                0,
            )
            orig_aw = cd._atomic_write_bytes
            orig_kn_bytes = kn_base.read_bytes()
            target_kn = kn.resolve()
            def _fail_nm_and_kn_restore(fp: Path, data: bytes) -> None:
                if fp.name == "对外名称对照.md" or (fp.resolve() == target_kn and data == orig_kn_bytes):
                    raise OSError("disk fail")
                orig_aw(fp, data)
            ebuf = _io.StringIO()
            with mock.patch.object(cd, "_atomic_write_bytes", side_effect=_fail_nm_and_kn_restore), _redirect_stderr(ebuf):
                rc_nb = cd.main(["apply", str(root_nb), "--drop", str(nb_zip), "--today", "2026-12-28"])
            self.assertNotEqual(rc_nb, 0)
            self.assertIn("本次更新未触发原件备份", ebuf.getvalue())

            # --- 4: Rollback NEVER clobbers a file updated by another transaction, and occupied archive slot is reported as failed ---
            fp_ext = tdp / "ext.txt"
            fp_ext.write_text("from_other_txn", encoding="utf-8")
            orig_z = tdp / "orig.zip"
            arch_z = tdp / "arch.zip"
            orig_z.write_bytes(b"new_pkg")
            arch_z.write_bytes(b"old_pkg")
            fails = cd._rollback_written_files(
                {fp_ext: b"old_val"},
                {fp_ext: b"our_val"},
                [],
                [(orig_z, arch_z)],
                [],
                tdp / "no_bak",
            )
            self.assertEqual(fp_ext.read_text(encoding="utf-8"), "from_other_txn")
            self.assertEqual(len(fails), 2)

            # --- 5: Windows NTFS directory junction detection (Windows only) ---
            if _os.name == "nt":
                outside_dir = tdp / "outside_junc_target"
                outside_dir.mkdir()
                junc_applied = root_nb / "文档" / "_云端投递" / hl.CLOUD_DROP_APPLIED_SUBDIR
                junc_applied.parent.mkdir(parents=True, exist_ok=True)
                mk = _subprocess.run(["cmd", "/c", "mklink", "/J", str(junc_applied), str(outside_dir)], capture_output=True)
                if mk.returncode == 0:
                    try:
                        self.assertTrue(cd._is_symlink_or_junction(junc_applied))
                        self.assertTrue(pgw._is_symlink_or_junction(junc_applied))
                        _, jerr = cd._assert_no_symlink_under_root(root_nb, f"文档/_云端投递/{hl.CLOUD_DROP_APPLIED_SUBDIR}")
                        self.assertTrue(jerr)
                    finally:
                        _subprocess.run(["cmd", "/c", "rmdir", str(junc_applied)], capture_output=True)

    def test_15_win32_alias_and_authority_tables(self) -> None:
        """Regression suite for Win32 trailing-dot/ADS/device bypass, authority tables protection, and snapshot ordering hint."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_win32_guard"
            _make_sample_line_project(root, scope_anchor="安全强化/01_线")
            # Remove handoff_config.json and scripts/handoff_lib.py so protected files do NOT exist yet
            (root / "scripts" / "handoff_lib.py").unlink()
            cfg = hl.load_handoff_config(root)

            # --- 1. Trailing dot, trailing space, ADS colon, Windows reserved device names -> INVALID & 0 disk writes ---
            evil_payload = b"print('pwned')\n"
            for idx, bad_rel in enumerate((
                "scripts/handoff_lib.py.",
                "handoff_config.json.",
                "文档/协作规矩.md.",
                "scripts/handoff_lib.py ",
                "outputs/foo.txt:$DATA",
                "outputs/CON.txt",
                "outputs/NUL",
            )):
                bz = tdp / f"win_alias_{idx}.zip"
                with zipfile.ZipFile(bz, "w") as zf:
                    zf.writestr("drop_manifest.json", json.dumps({
                        "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": f"wa{idx}",
                        "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                        "has_status_append": False,
                        "deliverables": {bad_rel: {"sha256": cd.sha256_bytes(evil_payload), "size": len(evil_payload)}},
                        "controlled_updates": {},
                    }))
                    zf.writestr(f"files/{bad_rel}", evil_payload)
                ins = cd.inspect_drop_package(bz, root, cfg, hl.date(2026, 12, 28))
                self.assertEqual(ins.status, "INVALID", f"Win32 alias {bad_rel!r} must be INVALID, got {ins.status}")
            self.assertFalse((root / "scripts" / "handoff_lib.py").exists())
            self.assertFalse((root / "handoff_config.json").exists())

            # --- 2. Authority tables (关键数字.md / 对外名称对照.md) blocked via deliverables even for reviewer/controller ---
            for idx, auth_rel in enumerate(("文档/关键数字.md", "文档/对外名称对照.md")):
                az = tdp / f"auth_{idx}.zip"
                ab = b"# hijacked\n"
                with zipfile.ZipFile(az, "w") as zf:
                    zf.writestr("drop_manifest.json", json.dumps({
                        "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": f"au{idx}",
                        "actor": {"tool": "T", "model": "Gemini Neon", "family": "Google", "role": "reviewer"},
                        "has_status_append": False,
                        "deliverables": {auth_rel: {"sha256": cd.sha256_bytes(ab), "size": len(ab)}},
                        "controlled_updates": {},
                    }))
                    zf.writestr(f"files/{auth_rel}", ab)
                self.assertEqual(cd.inspect_drop_package(az, root, cfg, hl.date(2026, 12, 28)).status, "INVALID")

            # --- 3. Missing snapshot error includes explicit same-batch ordering hint ---
            t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
            t1_txt = hl.read_utf8(t1_fp)
            ord_zip = tdp / "ord_hint.zip"
            with zipfile.ZipFile(ord_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop", "schema_version": "0.6.1", "drop_id": "ord1",
                    "actor": {"tool": "T", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False, "deliverables": {}, "controlled_updates": {},
                    "card_patch": {
                        "card_id": "T1", "card_rel_path": "文档/任务卡/T1_数据核查.md",
                        "expect_state": "⬜", "new_state": "🟡待复核",
                        "role_line": "- 执行方：工具【T】/ 模型【Gemini Carbon】/ 家族【Google】/ 成员快照【文档/missing_snap.json】/ 开工【2026-12-28】/ 交回【2026-12-28】",
                        "base_norm_sha256": cd.norm_sha256_text(t1_txt),
                        "locked_body_norm_sha256": cd.compute_card_locked_body_sha256(t1_txt),
                    },
                }))
            ins_ord = cd.inspect_drop_package(ord_zip, root, cfg, hl.date(2026, 12, 28))
            self.assertEqual(ins_ord.status, "INVALID")
            self.assertTrue(any("排在卡面包之前" in e for e in ins_ord.errors))

    def test_16_timezone_tolerance_and_external_fixed_dropbox(self) -> None:
        """Verify +1 day timezone tolerance (UTC sandbox vs UTC+8 local date) and external fixed dropbox dir apply/archive."""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            root = td_p / "proj_tz"
            _make_sample_line_project(root, scope_anchor="projects/tz-demo")
            cfg = hl.load_handoff_config(root)

            # 1. Cross-timezone +1 day tolerance: UTC today=2026-12-28 accepts UTC+8 date 2026-12-29, still rejects 2026-12-30
            sa_plus1 = td_p / "sa_plus1.md"
            sa_plus1.write_text(
                "## Handoff（2026-12-29｜T1 东八区当日执行交回）\n"
                "- **改了什么**：完成分析报告并过闸门。\n"
                "- **怎么验证的**：独立脚本复算通过。\n"
                "- **没做什么**：未改基线脚本。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )
            sa_plus2 = td_p / "sa_plus2.md"
            sa_plus2.write_text(
                "## Handoff（2026-12-30｜真未来日期应拦截）\n"
                "- **改了什么**：未来日期测试。\n"
                "- **怎么验证的**：无。\n"
                "- **没做什么**：无。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )
            ok1, _, err1 = cd.validate_status_append_text(sa_plus1.read_text(encoding="utf-8"), cfg, hl.date(2026, 12, 28))
            self.assertTrue(ok1, msg=f"+1 day timezone date should pass, got: {err1}")
            ok2, _, _ = cd.validate_status_append_text(sa_plus2.read_text(encoding="utf-8"), cfg, hl.date(2026, 12, 28))
            self.assertFalse(ok2, msg="+2 days future date must still be rejected")

            # 2. Pack executor + reviewer into an external fixed dropbox dir (<ext>/_云端投递/tz-demo/2026-12-29/)
            stage_exec = td_p / "stage_exec"
            shutil.copytree(root, stage_exec)
            (stage_exec / "文档" / "T1_报告.md").write_text("# T1 Report\nOK\n", encoding="utf-8")
            ext_dropbox = td_p / "cloud_inbox" / "_云端投递" / "tz-demo" / "2026-12-29"
            ext_dropbox.mkdir(parents=True, exist_ok=True)
            exec_zip = ext_dropbox / "01_drop_T1_executor_Google.zip"
            rc_p1 = cd.main([
                "pack", str(stage_exec), "-o", str(exec_zip),
                "--role", "executor", "--tool", "Gemini Web", "--model", "Gemini Web Task Mode", "--family", "Google",
                "--card", "T1", "--new-state", "🟡待复核",
                "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Web Task Mode】/ 家族【Google】/ 开工【2026-12-29】/ 交回【2026-12-29】；产物【文档/T1_报告.md】；一句话结果【完成】；偏离或疑点【无】",
                "--status-append", str(sa_plus1),
                "--deliverable", "文档/T1_报告.md",
                "--today", "2026-12-28",
            ])
            self.assertEqual(rc_p1, 0)

            # Reviewer stages executor drop using --keep-zip (preserving exec_zip in external inbox), then packs review drop
            stage_rev = td_p / "stage_rev"
            shutil.copytree(root, stage_rev)
            self.assertEqual(cd.main(["apply", str(stage_rev), "--drop", str(exec_zip), "--keep-zip", "--today", "2026-12-28"]), 0)
            self.assertTrue(exec_zip.is_file())
            (stage_rev / "文档" / "T1_独立复核_Gemini_2026-12-29.md").write_text(
                "# T1 复核\n\n## 会出错\n\n无。\n\n## 建议\n\n无。\n\nPASS\n",
                encoding="utf-8",
            )
            sa_rev = td_p / "sa_rev.md"
            sa_rev.write_text(
                "## Handoff（2026-12-29｜T1 一审复核 PASS）\n"
                "- **改了什么**：完成独立复核报告。\n"
                "- **怎么验证的**：重算无误。\n"
                "- **没做什么**：未改原报告。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )
            rev_zip = ext_dropbox / "02_drop_T1_reviewer_Google.zip"
            rc_p2 = cd.main([
                "pack", str(stage_rev), "-o", str(rev_zip),
                "--role", "reviewer", "--tool", "Gemini Web", "--model", "Gemini Web", "--family", "Google",
                "--card", "T1", "--expect-state", "🟡", "--new-state", "🟡待复核",
                "--role-line", "- 复核方（一审）：工具【Gemini Web】/ 模型【Gemini Web】/ 家族【Google】/ 日期【2026-12-29】；结论【PASS】；报告【文档/T1_独立复核_Gemini_2026-12-29.md】",
                "--status-append", str(sa_rev),
                "--deliverable", "文档/T1_独立复核_Gemini_2026-12-29.md",
                "--today", "2026-12-28",
            ])
            self.assertEqual(rc_p2, 0)

            # 3. Wrong-project anchor check against external fixed dropbox dir: MUST fail & MUST NOT move external ZIPs
            wrong_proj = td_p / "wrong_proj"
            _make_sample_line_project(wrong_proj, scope_anchor="projects/other-proj")
            self.assertNotEqual(cd.main(["status", str(wrong_proj), "--drop", str(ext_dropbox), "--today", "2026-12-28"]), 0)
            self.assertNotEqual(cd.main(["apply", str(wrong_proj), "--drop", str(ext_dropbox), "--today", "2026-12-28"]), 0)
            self.assertTrue(exec_zip.is_file() and rev_zip.is_file())

            # 4. Real project: status + apply --drop <ext_dir> moves BOTH into project `_已合入/`, writes ledger,
            #    auto-removes empty YYYY-MM-DD dir, and preserves parent `<project>` dir!
            self.assertEqual(cd.main(["status", str(root), "--drop", str(ext_dropbox), "--today", "2026-12-28"]), 0)
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(ext_dropbox), "--today", "2026-12-28"]), 0)
            self.assertTrue((root / "文档" / "T1_报告.md").is_file())
            self.assertTrue((root / "文档" / "T1_独立复核_Gemini_2026-12-29.md").is_file())
            self.assertFalse(exec_zip.exists())
            self.assertFalse(rev_zip.exists())
            self.assertFalse(ext_dropbox.exists(), "Empty YYYY-MM-DD date dir must be removed")
            self.assertTrue(ext_dropbox.parent.is_dir(), "Parent <project> dir must be preserved")
            proj_applied = root / cfg.cloud_drop_dir / hl.CLOUD_DROP_APPLIED_SUBDIR
            self.assertTrue((proj_applied / exec_zip.name).is_file())
            self.assertTrue((proj_applied / rev_zip.name).is_file())
            entries, _, led_err = cd.load_applied_ledger(root, cfg)
            self.assertEqual(led_err, "")
            self.assertEqual(len(entries or []), 2)

            # 5. External --drop single file moves to project `_已合入/` and does NOT delete external non-date dir
            single_dir = td_p / "single_ext"
            single_dir.mkdir()
            (stage_rev / "文档" / "extra.md").write_text("extra\n", encoding="utf-8")
            single_zip = single_dir / "03_extra.zip"
            self.assertEqual(cd.main([
                "pack", str(stage_rev), "-o", str(single_zip),
                "--role", "executor", "--tool", "Gemini Web", "--model", "Gemini Web", "--family", "Google",
                "--deliverable", "文档/extra.md", "--today", "2026-12-28",
            ]), 0)
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(single_zip), "--today", "2026-12-28"]), 0)
            self.assertFalse(single_zip.exists())
            self.assertTrue((proj_applied / single_zip.name).is_file())
            self.assertTrue(single_dir.is_dir())

    def test_17_ledger_schema_anti_replay_corrupt_fail_closed_and_legacy_compat(self) -> None:
        """Verify applied_ledger.jsonl schema, UTF-8 no-BOM LF, cross-closeout drop_id replay block, corrupt/dup fail-closed, and legacy compat."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_ledger"
            _make_sample_line_project(root, scope_anchor="projects/ledger-demo")
            cfg = hl.load_handoff_config(root)

            # Legacy project without applied_ledger.jsonl loads cleanly as empty
            e0, m0, err0 = cd.load_applied_ledger(root, cfg)
            self.assertEqual(err0, "")
            self.assertEqual(e0, [])
            self.assertEqual(m0, {})

            stage = tdp / "stage"
            shutil.copytree(root, stage)
            (stage / "文档" / "T1_out.md").write_text("# out\n", encoding="utf-8")
            ext_dir = tdp / "inbox" / "ledger-demo" / "2026-12-30"
            ext_dir.mkdir(parents=True)
            z1 = ext_dir / "01_exec.zip"
            self.assertEqual(cd.main([
                "pack", str(stage), "-o", str(z1),
                "--role", "executor", "--tool", "Gemini Web", "--model", "Gemini Carbon", "--family", "Google",
                "--card", "T1", "--new-state", "🟡待复核",
                "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-30】/ 交回【2026-12-30】；产物【文档/T1_out.md】；一句话结果【ok】；偏离或疑点【无】",
                "--deliverable", "文档/T1_out.md",
                "--today", "2026-12-30",
            ]), 0)
            z1_copy = tdp / "z1_replay_copy.zip"
            shutil.copy2(z1, z1_copy)

            # Apply succeeds and writes strict UTF-8 no-BOM LF JSONL with all 12 required keys
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(ext_dir), "--today", "2026-12-30"]), 0)
            ledger_fp = root / cfg.cloud_drop_dir / cd.LEDGER_FILENAME
            raw_led = ledger_fp.read_bytes()
            self.assertFalse(raw_led.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", raw_led)
            lines = raw_led.decode("utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            rec = json.loads(lines[0])
            for req_k in cd.LEDGER_REQUIRED_KEYS:
                self.assertIn(req_k, rec)
            self.assertEqual(rec["schema_version"], 1)
            self.assertEqual(rec["card"], "T1")
            self.assertEqual(rec["role"], "executor")
            self.assertEqual(rec["family"], "Google")
            self.assertEqual(rec["tool"], "Gemini Web")
            self.assertEqual(rec["model"], "Gemini Carbon")
            self.assertEqual(rec["scope_anchor"], "projects/ledger-demo")
            self.assertEqual(rec["archive_name"], "01_exec.zip")
            self.assertEqual(rec["deliverables"], ["文档/T1_out.md"])
            self.assertEqual(rec["source_kind"], "external_dir")

            # Close T1 -> ✅已收口 and purge original ZIP -> ledger remains and STILL blocks replay even with --force!
            t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
            closed_t, c_err = cd.apply_card_progress_patch_text(
                hl.read_utf8(t1_fp),
                role="controller",
                new_state_raw="✅已收口",
                role_line="- 主控收口：2026-12-30 收口。",
            )
            self.assertIsNotNone(closed_t, c_err)
            hl.write_with_eol(t1_fp, closed_t or "", "\n")
            sb.sync_project(root)
            self.assertEqual(cd.main(["purge", str(root), "--card", "T1", "--apply"]), 0)
            self.assertFalse((root / cfg.cloud_drop_dir / hl.CLOUD_DROP_APPLIED_SUBDIR / "01_exec.zip").exists())
            self.assertTrue(ledger_fp.is_file())

            # Modify deliverable on disk and attempt cross-closeout replay with --force -> MUST hard-block!
            (root / "文档" / "T1_out.md").write_text("# post-closeout edited\n", encoding="utf-8")
            self.assertNotEqual(cd.main(["apply", str(root), "--drop", str(z1_copy), "--force", "--today", "2026-12-30"]), 0)
            self.assertEqual((root / "文档" / "T1_out.md").read_text(encoding="utf-8"), "# post-closeout edited\n")

            # Duplicate drop_id inside same batch -> blocked BEFORE any write
            dup_batch = tdp / "dup_batch"
            dup_batch.mkdir()
            stage2 = tdp / "stage2"
            shutil.copytree(root, stage2)
            (stage2 / "文档" / "dup_a.md").write_text("a\n", encoding="utf-8")
            zb1 = dup_batch / "01_a.zip"
            self.assertEqual(cd.main([
                "pack", str(stage2), "-o", str(zb1),
                "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                "--deliverable", "文档/dup_a.md", "--today", "2026-12-30",
            ]), 0)
            zb2 = dup_batch / "02_a_clone.zip"
            shutil.copy2(zb1, zb2)
            self.assertNotEqual(cd.main(["apply", str(root), "--drop", str(dup_batch), "--today", "2026-12-30"]), 0)
            self.assertFalse((root / "文档" / "dup_a.md").exists())

            # Corrupt ledger cases: bad JSON, duplicate drop_id in ledger, BOM, bad schema_version, missing key -> ALL fail-closed!
            orig_led = ledger_fp.read_bytes()
            bad_ledgers = [
                b"{broken json\n",
                orig_led + orig_led,  # duplicate drop_id
                b"\xef\xbb\xbf" + orig_led,  # BOM
                (json.dumps({**rec, "schema_version": True}) + "\n").encode("utf-8"),  # bool True != int 1
                (json.dumps({k: v for k, v in rec.items() if k != "source_kind"}) + "\n").encode("utf-8"),
            ]
            for bad_b in bad_ledgers:
                ledger_fp.write_bytes(bad_b)
                self.assertNotEqual(cd.main(["status", str(root), "--today", "2026-12-30"]), 0)
                self.assertNotEqual(cd.main(["apply", str(root), "--drop", str(zb1), "--today", "2026-12-30"]), 0)
                self.assertNotEqual(cd.main(["purge", str(root), "--closed"]), 0)
                self.assertFalse((root / "文档" / "dup_a.md").exists())
            ledger_fp.write_bytes(orig_led)

    def test_18_atomic_rollback_of_ledger_moved_zips_and_backups(self) -> None:
        """Failure after moving external ZIP and writing applied_ledger.jsonl rolls back ledger (delete if new, restore if existing), ZIPs, files, and backups."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_rb"
            _make_sample_line_project(root, scope_anchor="projects/rb-demo")
            cfg = hl.load_handoff_config(root)
            ledger_fp = root / cfg.cloud_drop_dir / cd.LEDGER_FILENAME

            stage = tdp / "stage"
            shutil.copytree(root, stage)
            (stage / "文档" / "rb_new.md").write_text("new\n", encoding="utf-8")
            ext_dir = tdp / "inbox" / "rb-demo" / "2026-12-30"
            ext_dir.mkdir(parents=True)
            z_ext = ext_dir / "01_rb.zip"
            self.assertEqual(cd.main([
                "pack", str(stage), "-o", str(z_ext),
                "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                "--card", "T1", "--new-state", "🟡待复核",
                "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-30】/ 交回【2026-12-30】；产物【文档/rb_new.md】；一句话结果【ok】；偏离或疑点【无】",
                "--deliverable", "文档/rb_new.md", "--today", "2026-12-30",
            ]), 0)

            orig_card = (root / "文档" / "任务卡" / "T1_数据核查.md").read_bytes()
            orig_agents = (root / "AGENTS.md").read_bytes()

            # Case A: No pre-existing ledger; fail during post-write ledger verification -> ledger deleted, ZIP moved back, date dir kept!
            real_load = cd.load_applied_ledger
            call_count = {"n": 0}

            def _boom_on_verify(r: Path, c: hl.HandoffConfig):
                call_count["n"] += 1
                if call_count["n"] == 3:  # 1: Phase 1, 2: Phase 2 live re-check, 3: post-write verify
                    return None, {}, "simulated ledger verify crash"
                return real_load(r, c)

            cd.load_applied_ledger = _boom_on_verify  # type: ignore[assignment]
            try:
                rc_fail = cd.main(["apply", str(root), "--drop", str(ext_dir), "--today", "2026-12-30"])
            finally:
                cd.load_applied_ledger = real_load  # type: ignore[assignment]

            self.assertNotEqual(rc_fail, 0)
            self.assertFalse(ledger_fp.exists(), "Newly created ledger must be deleted on rollback")
            self.assertTrue(z_ext.is_file(), "External ZIP must be moved back on rollback")
            self.assertTrue(ext_dir.is_dir(), "External date dir must NOT be deleted on rollback")
            self.assertFalse((root / "文档" / "rb_new.md").exists())
            self.assertEqual((root / "文档" / "任务卡" / "T1_数据核查.md").read_bytes(), orig_card)
            self.assertEqual((root / "AGENTS.md").read_bytes(), orig_agents)

            # Now apply cleanly (creates 1-line ledger)
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(ext_dir), "--today", "2026-12-30"]), 0)
            self.assertTrue(ledger_fp.is_file())
            self.assertFalse(ext_dir.exists())
            led_v1 = ledger_fp.read_bytes()

            # Case B: Existing 1-line ledger + force-overwrite backup; fail on 2nd apply -> exact 1-line ledger restored & backup cleaned!
            (stage / "文档" / "rb_new.md").write_text("new_v2\n", encoding="utf-8")
            ext_dir2 = tdp / "inbox" / "rb-demo" / "2026-12-31"
            ext_dir2.mkdir(parents=True)
            z_ext2 = ext_dir2 / "02_rb_overwrite.zip"
            self.assertEqual(cd.main([
                "pack", str(stage), "-o", str(z_ext2),
                "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                "--deliverable", "文档/rb_new.md", "--today", "2026-12-30",
            ]), 0)
            call_count["n"] = 0
            cd.load_applied_ledger = _boom_on_verify  # type: ignore[assignment]
            try:
                rc_fail2 = cd.main(["apply", str(root), "--drop", str(ext_dir2), "--force", "--today", "2026-12-30"])
            finally:
                cd.load_applied_ledger = real_load  # type: ignore[assignment]

            self.assertNotEqual(rc_fail2, 0)
            self.assertEqual(ledger_fp.read_bytes(), led_v1, "Pre-existing ledger must be restored byte-for-byte")
            self.assertTrue(z_ext2.is_file())
            self.assertTrue(ext_dir2.is_dir())
            self.assertEqual((root / "文档" / "rb_new.md").read_text(encoding="utf-8"), "new\n")
            bak_root = root / cfg.cloud_drop_dir / cd.BACKUP_SUBDIR
            self.assertFalse(bak_root.exists() and any(bak_root.iterdir()), "Temp force-overwrite backup must be cleaned on rollback")

    def test_19_external_inbox_move_and_empty_date_dir_cleanup_guards(self) -> None:
        """Verify empty YYYY-MM-DD cleanup guards: non-date, invalid date, non-empty, 0-zip, single-file, --keep-zip/--no-archive, project/ancestor dirs."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "2026-12-30" / "proj_clean"
            _make_sample_line_project(root, scope_anchor="projects/clean-demo")
            cfg = hl.load_handoff_config(root)
            stage = tdp / "stage"
            shutil.copytree(root, stage)

            def _pack_file(out_zip: Path, rel_f: str, body: str) -> None:
                fp = stage / rel_f
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(body, encoding="utf-8")
                self.assertEqual(cd.main([
                    "pack", str(stage), "-o", str(out_zip),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--deliverable", rel_f, "--today", "2026-12-30",
                ]), 0)

            # 1. Non-date dir -> ZIP moves to project `_已合入/`, dir NOT deleted
            non_date = tdp / "inbox" / "clean-demo" / "misc_dir"
            non_date.mkdir(parents=True)
            _pack_file(non_date / "01.zip", "outputs/a1.txt", "a1\n")
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(non_date), "--today", "2026-12-30"]), 0)
            self.assertTrue(non_date.is_dir())
            self.assertFalse((non_date / "01.zip").exists())

            # 2. Invalid calendar date dir `2026-02-30` -> NOT deleted
            bad_date = tdp / "inbox" / "clean-demo" / "2026-02-30"
            bad_date.mkdir(parents=True)
            _pack_file(bad_date / "02.zip", "outputs/a2.txt", "a2\n")
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(bad_date), "--today", "2026-12-30"]), 0)
            self.assertTrue(bad_date.is_dir())

            # 3. Non-empty YYYY-MM-DD dir (extra stray file) -> NOT deleted
            non_empty = tdp / "inbox" / "clean-demo" / "2026-12-28"
            non_empty.mkdir(parents=True)
            (non_empty / "readme.txt").write_text("keep me\n", encoding="utf-8")
            _pack_file(non_empty / "03.zip", "outputs/a3.txt", "a3\n")
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(non_empty), "--today", "2026-12-30"]), 0)
            self.assertTrue(non_empty.is_dir())
            self.assertTrue((non_empty / "readme.txt").is_file())

            # 4. Already-empty YYYY-MM-DD dir (0 zips applied) -> NOT deleted
            empty_date = tdp / "inbox" / "clean-demo" / "2026-12-27"
            empty_date.mkdir(parents=True)
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(empty_date), "--today", "2026-12-30"]), 0)
            self.assertTrue(empty_date.is_dir())

            # 5. Single external file inside YYYY-MM-DD dir -> ZIP moved, date dir NOT deleted
            single_date = tdp / "inbox" / "clean-demo" / "2026-12-26"
            single_date.mkdir(parents=True)
            s_zip = single_date / "04.zip"
            _pack_file(s_zip, "outputs/a4.txt", "a4\n")
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(s_zip), "--today", "2026-12-30"]), 0)
            self.assertFalse(s_zip.exists())
            self.assertTrue(single_date.is_dir())

            # 6. --keep-zip / --no-archive escape hatches preserve original ZIP and date dir
            keep_date = tdp / "inbox" / "clean-demo" / "2026-12-25"
            keep_date.mkdir(parents=True)
            k_zip = keep_date / "05.zip"
            _pack_file(k_zip, "outputs/a5.txt", "a5\n")
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(keep_date), "--keep-zip", "--today", "2026-12-30"]), 0)
            self.assertTrue(k_zip.is_file())
            self.assertTrue(keep_date.is_dir())

            # 7. Ancestor of project root named `2026-12-30` MUST NEVER be deleted by _maybe_cleanup_external_date_dir
            ok_anc, _ = cd._maybe_cleanup_external_date_dir(root.parent, root)
            self.assertFalse(ok_anc)
            self.assertTrue(root.parent.is_dir())

            # 8. Valid external YYYY-MM-DD dir -> deleted after moving last ZIP, parent `<project>` kept
            good_date = tdp / "inbox" / "clean-demo" / "2026-12-30"
            good_date.mkdir(parents=True)
            _pack_file(good_date / "06.zip", "outputs/a6.txt", "a6\n")
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(good_date), "--today", "2026-12-30"]), 0)
            self.assertFalse(good_date.exists())
            self.assertTrue(good_date.parent.is_dir())

    def test_20_purge_card_closed_backfill_backups_and_archived_cards(self) -> None:
        """Verify purge default dry-run, --card/--closed, active card hard-reject, legacy backfill, archived card support, backup prefix collision guard, and permanent ledger retention."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_purge"
            _make_sample_line_project(root, scope_anchor="projects/purge-demo")
            cfg = hl.load_handoff_config(root)

            # Add T2 (active ⏳) and T3 (🗄️作废, archived into archived_cards_dir)
            t2_fp = root / "文档" / "任务卡" / "T2_在办卡.md"
            t2_fp.write_text(
                "# T2 在办卡\n> 依赖：无\n> 产物类型：分析建模　复核要求：独立\n\n"
                "## 进度回写\n\n- 状态：⬜可派\n"
                "- 执行方：工具【】/ 模型【】/ 家族【】/ 开工【】/ 交回【】；产物【】；一句话结果【】；偏离或疑点【】\n"
                "- 复核方：工具【】/ 模型【】/ 家族【】/ 日期【】；结论【】；报告【】\n",
                encoding="utf-8",
            )
            arch_dir = root / cfg.archived_cards_dir
            arch_dir.mkdir(parents=True, exist_ok=True)
            t3_fp = arch_dir / "T3_归档作废卡.md"
            t3_fp.write_text(
                "# T3 归档作废卡\n> 依赖：无\n> 产物类型：格式整理\n\n"
                "## 进度回写\n\n- 状态：🗄️作废\n"
                "- 执行方：工具【Antigravity】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【无】；一句话结果【作废】；偏离或疑点【无】\n",
                encoding="utf-8",
            )
            sb.sync_project(root)

            # Prepare drops: T1 (force overwrite to trigger `_覆盖备份/<drop_id>__bak_*`), T2 (active force overwrite)
            (root / "outputs").mkdir(exist_ok=True)
            (root / "outputs" / "t1.txt").write_text("orig_t1\n", encoding="utf-8")
            (root / "outputs" / "t2.txt").write_text("orig_t2\n", encoding="utf-8")

            stage = tdp / "stage"
            shutil.copytree(root, stage)
            (stage / "outputs" / "t1.txt").write_text("new_t1\n", encoding="utf-8")
            (stage / "outputs" / "t2.txt").write_text("new_t2\n", encoding="utf-8")

            z_t1 = tdp / "z_t1.zip"
            z_t2 = tdp / "z_t2.zip"
            self.assertEqual(cd.main([
                "pack", str(stage), "-o", str(z_t1),
                "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                "--card", "T1", "--new-state", "🟡待复核",
                "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-30】/ 交回【2026-12-30】；产物【outputs/t1.txt】；一句话结果【ok】；偏离或疑点【无】",
                "--deliverable", "outputs/t1.txt", "--today", "2026-12-30",
            ]), 0)
            self.assertEqual(cd.main([
                "pack", str(stage), "-o", str(z_t2),
                "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                "--card", "T2", "--new-state", "⏳执行中",
                "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-30】/ 交回【2026-12-30】；产物【outputs/t2.txt】；一句话结果【doing】；偏离或疑点【无】",
                "--deliverable", "outputs/t2.txt", "--today", "2026-12-30",
            ]), 0)

            self.assertEqual(cd.main(["apply", str(root), "--drop", str(z_t1), "--force", "--today", "2026-12-30"]), 0)
            self.assertEqual(cd.main(["apply", str(root), "--drop", str(z_t2), "--force", "--today", "2026-12-30"]), 0)

            # Close T1 -> ✅已收口 (leave T2 as ⏳执行中)
            t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
            closed_t1, _ = cd.apply_card_progress_patch_text(
                hl.read_utf8(t1_fp), role="controller", new_state_raw="✅已收口", role_line="- 主控收口：2026-12-30 收口。"
            )
            hl.write_with_eol(t1_fp, closed_t1 or "", "\n")
            sb.sync_project(root)

            # Plant a legacy archived ZIP for T3 (archived 🗄️作废 card) WITHOUT a ledger entry, plus a corrupt zip & unrelated backup & prefix-collision backup!
            applied_dir = root / cfg.cloud_drop_dir / hl.CLOUD_DROP_APPLIED_SUBDIR
            bak_root = root / cfg.cloud_drop_dir / cd.BACKUP_SUBDIR
            legacy_t3_zip = applied_dir / "legacy_t3.zip"
            with zipfile.ZipFile(legacy_t3_zip, "w") as zf:
                zf.writestr("drop_manifest.json", json.dumps({
                    "tool": "multi-agent-project/cloud_drop",
                    "schema_version": "0.6.1",
                    "drop_id": "drop_legacy_t3",
                    "created_at": "2026-12-28T00:00:00Z",
                    "scope_anchor": "projects/purge-demo",
                    "actor": {"tool": "Gemini Web", "model": "Gemini Carbon", "family": "Google", "role": "executor"},
                    "has_status_append": False,
                    "card_patch": {"card_id": "T3"},
                    "deliverables": {"outputs/t3_old.txt": {"sha256": "0" * 64, "size": 1}},
                    "controlled_updates": {},
                }))
            legacy_t3_copy = tdp / "legacy_t3_replay.zip"
            shutil.copy2(legacy_t3_zip, legacy_t3_copy)
            (bak_root / "drop_legacy_t3_bak").mkdir(parents=True, exist_ok=True)
            (bak_root / "drop_legacy_t3_bak" / "x.txt").write_text("old\n", encoding="utf-8")
            (bak_root / "drop_legacy_t30_unrelated").mkdir(parents=True, exist_ok=True)
            (bak_root / "bak_unrelated_other").mkdir(parents=True, exist_ok=True)
            corrupt_zip = applied_dir / "corrupt_unknown.zip"
            corrupt_zip.write_bytes(b"not a zip")

            # 1. --dry-run + --apply mutually exclusive -> rc=2; neither --card nor --closed -> rc=2
            self.assertEqual(cd.main(["purge", str(root), "--closed", "--dry-run", "--apply"]), 2)
            self.assertEqual(cd.main(["purge", str(root)]), 2)

            # 2. Explicit --card T2 (active) MUST be hard-rejected (rc=1, skipped_protected, 0 deletions)
            buf_t2 = io.StringIO()
            with redirect_stdout(buf_t2):
                rc_t2 = cd.main(["purge", str(root), "--card", "T2", "--apply", "--json"])
            self.assertEqual(rc_t2, 1)
            j_t2 = json.loads(buf_t2.getvalue())
            self.assertEqual(j_t2["summary"]["deleted_archive_count"], 0)
            self.assertTrue(any(s["card"] == "T2" for s in j_t2["skipped_protected"]))
            self.assertTrue((applied_dir / "z_t2.zip").is_file())

            # 3. Default --closed dry-run: read-only, marks legacy_t3 as backfill_ledger=true, deletes NOTHING
            ledger_fp = root / cfg.cloud_drop_dir / cd.LEDGER_FILENAME
            led_before = ledger_fp.read_bytes()
            buf_dry = io.StringIO()
            with redirect_stdout(buf_dry):
                rc_dry = cd.main(["purge", str(root), "--closed", "--json"])
            self.assertEqual(rc_dry, 0)
            j_dry = json.loads(buf_dry.getvalue())
            self.assertEqual(j_dry["mode"], "dry_run")
            self.assertEqual(j_dry["summary"]["purgeable_archives"], 2)  # z_t1 + legacy_t3
            self.assertEqual(j_dry["summary"]["backfill_needed"], 1)
            t3_item = [x for x in j_dry["purgeable"] if x.get("drop_id") == "drop_legacy_t3" and x["kind"] == "archive_zip"][0]
            self.assertTrue(t3_item["backfill_ledger"])
            self.assertEqual(ledger_fp.read_bytes(), led_before)
            self.assertTrue((applied_dir / "z_t1.zip").is_file())
            self.assertTrue(legacy_t3_zip.is_file())

            # 4. --closed --apply: backfills legacy_t3 FIRST, deletes T1 & T3 zips + their backups, preserves T2, corrupt, unrelated & ledger!
            buf_ap = io.StringIO()
            with redirect_stdout(buf_ap):
                rc_ap = cd.main(["purge", str(root), "--closed", "--apply", "--json"])
            self.assertEqual(rc_ap, 0)
            j_ap = json.loads(buf_ap.getvalue())
            self.assertEqual(j_ap["backfilled_drop_ids"], ["drop_legacy_t3"])
            self.assertEqual(j_ap["summary"]["deleted_archive_count"], 2)
            self.assertEqual(j_ap["summary"]["deleted_backup_count"], 2)
            self.assertFalse((applied_dir / "z_t1.zip").exists())
            self.assertFalse(legacy_t3_zip.exists())
            self.assertFalse((bak_root / "drop_legacy_t3_bak").exists())
            # Preserved items: T2 archive & backup, prefix-collision `drop_legacy_t30_unrelated`, unrelated `bak_unrelated_other`, corrupt zip, and ledger!
            self.assertTrue((applied_dir / "z_t2.zip").is_file())
            self.assertTrue(corrupt_zip.is_file())
            self.assertTrue((bak_root / "drop_legacy_t30_unrelated").is_dir())
            self.assertTrue((bak_root / "bak_unrelated_other").is_dir())
            t2_baks = [p for p in bak_root.iterdir() if "T2" in p.name]
            self.assertEqual(len(t2_baks), 1)
            self.assertTrue(ledger_fp.is_file())
            entries, by_id, led_err = cd.load_applied_ledger(root, cfg)
            self.assertEqual(led_err, "")
            self.assertIn("drop_legacy_t3", by_id)
            self.assertEqual(by_id["drop_legacy_t3"]["source_kind"], "backfill")

            # Replaying the backfilled legacy drop_id is now hard-blocked!
            self.assertNotEqual(cd.main(["apply", str(root), "--drop", str(legacy_t3_copy), "--force", "--today", "2026-12-30"]), 0)

    def test_21_inbox_three_level_resolution_readonly_bad_zip_and_config_validation(self) -> None:
        """Verify handoff_config cloud_inbox_dir validation, 3-level inbox priority, read-only scan, bad ZIP resilience, and zero private paths."""
        import os as _os

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_inbox"
            _make_sample_line_project(root, scope_anchor="projects/inbox-demo")

            # 1. handoff_config.json cloud_inbox_dir validation
            (root / "handoff_config.json").write_text(json.dumps({"cloud_inbox_dir": "~/my_cloud_inbox"}), encoding="utf-8")
            cfg_tilde = hl.load_handoff_config(root)
            self.assertEqual(cfg_tilde.cloud_inbox_dir, "~/my_cloud_inbox")
            self.assertEqual(cfg_tilde.warnings, ())

            for bad_v in (123, ["a"], "a\x00b", "a\nb", "a\x85b", "   ", "../escape", "sub/../escape"):
                (root / "handoff_config.json").write_text(json.dumps({"cloud_inbox_dir": bad_v}), encoding="utf-8")
                cfg_b = hl.load_handoff_config(root)
                self.assertEqual(cfg_b.cloud_inbox_dir, "")
                self.assertTrue(cfg_b.warnings, f"Expected warning for invalid cloud_inbox_dir={bad_v!r}")

            # 2. All 3 sources empty -> non-zero rc=2
            (root / "handoff_config.json").unlink()
            old_env = _os.environ.pop(cd.INBOX_ENV_VAR, None)
            try:
                self.assertEqual(cd.main(["inbox", str(root)]), 2)

                # Build 3 distinct inbox directories to test strict priority: --inbox > MAP_CLOUD_INBOX > handoff_config.json
                inbox_cfg = tdp / "inbox_cfg"
                inbox_env = tdp / "inbox_env"
                inbox_cli = tdp / "inbox_cli"
                for d in (inbox_cfg, inbox_env, inbox_cli):
                    (d / "demo-a" / "2026-12-30").mkdir(parents=True)
                (inbox_cli / "demo-b" / "2026-12-29").mkdir(parents=True)
                (inbox_cli / "demo-empty").mkdir(parents=True)
                # Legacy `_已合入` inside inbox must be skipped (not treated as pending)
                (inbox_cli / "demo-a" / "2026-12-30" / hl.CLOUD_DROP_APPLIED_SUBDIR).mkdir(parents=True)
                (inbox_cli / "demo-a" / "2026-12-30" / hl.CLOUD_DROP_APPLIED_SUBDIR / "old.zip").write_bytes(b"ignored")

                stage = tdp / "stage"
                shutil.copytree(root, stage)
                (stage / "outputs").mkdir(exist_ok=True)
                (stage / "outputs" / "x.txt").write_text("x\n", encoding="utf-8")
                self.assertEqual(cd.main([
                    "pack", str(stage), "-o", str(inbox_cfg / "demo-a" / "2026-12-30" / "cfg.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--deliverable", "outputs/x.txt", "--today", "2026-12-30",
                ]), 0)
                self.assertEqual(cd.main([
                    "pack", str(stage), "-o", str(inbox_env / "demo-a" / "2026-12-30" / "env.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--deliverable", "outputs/x.txt", "--today", "2026-12-30",
                ]), 0)
                self.assertEqual(cd.main([
                    "pack", str(stage), "-o", str(inbox_cli / "demo-a" / "2026-12-30" / "cli.zip"),
                    "--role", "executor", "--model", "Gemini Carbon", "--family", "Google",
                    "--card", "T1", "--new-state", "🟡待复核",
                    "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-30】/ 交回【2026-12-30】；产物【outputs/x.txt】；一句话结果【ok】；偏离或疑点【无】",
                    "--deliverable", "outputs/x.txt", "--today", "2026-12-30",
                ]), 0)

                # Level 3: handoff_config.json
                (root / "handoff_config.json").write_text(json.dumps({"cloud_inbox_dir": str(inbox_cfg)}), encoding="utf-8")
                b1 = io.StringIO()
                with redirect_stdout(b1):
                    self.assertEqual(cd.main(["inbox", str(root), "--json"]), 0)
                j1 = json.loads(b1.getvalue())
                self.assertEqual(j1["source"], "handoff_config.json")
                self.assertEqual(j1["total_pending"], 1)
                self.assertEqual(j1["items"][0]["file"], "cfg.zip")

                # Level 2: MAP_CLOUD_INBOX overrides handoff_config.json
                _os.environ[cd.INBOX_ENV_VAR] = str(inbox_env)
                b2 = io.StringIO()
                with redirect_stdout(b2):
                    self.assertEqual(cd.main(["inbox", str(root), "--json"]), 0)
                j2 = json.loads(b2.getvalue())
                self.assertEqual(j2["source"], f"env:{cd.INBOX_ENV_VAR}")
                self.assertEqual(j2["items"][0]["file"], "env.zip")

                # Level 1: --inbox overrides MAP_CLOUD_INBOX; also test corrupt ZIP resilience & strict read-only!
                (inbox_cli / "demo-b" / "2026-12-29" / "broken.zip").write_bytes(b"corrupt zip bytes")
                snap_before = sorted(
                    (p.relative_to(inbox_cli).as_posix(), p.stat().st_size if p.is_file() else -1)
                    for p in inbox_cli.rglob("*")
                )
                b3 = io.StringIO()
                with redirect_stdout(b3):
                    rc_bad = cd.main(["inbox", str(root), "--inbox", str(inbox_cli), "--json"])
                self.assertEqual(rc_bad, 1, "Bad ZIP in inbox should return rc=1 while completing full scan")
                j3 = json.loads(b3.getvalue())
                self.assertEqual(j3["source"], "cli")
                self.assertTrue(j3["read_only"])
                self.assertEqual(j3["total_pending"], 2)
                self.assertEqual(j3["valid_count"], 1)
                self.assertEqual(j3["invalid_count"], 1)
                snap_after = sorted(
                    (p.relative_to(inbox_cli).as_posix(), p.stat().st_size if p.is_file() else -1)
                    for p in inbox_cli.rglob("*")
                )
                self.assertEqual(snap_before, snap_after, "inbox scan must be strictly read-only")
            finally:
                if old_env is not None:
                    _os.environ[cd.INBOX_ENV_VAR] = old_env
                else:
                    _os.environ.pop(cd.INBOX_ENV_VAR, None)

    def test_22_symlinks_ntfs_junctions_and_win32_boundaries(self) -> None:
        """Verify symlink / Windows NTFS junction blocks across ledger, purge backups, external date dir cleanup, and inbox."""
        import os as _os
        import subprocess as _subprocess

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_sym"
            _make_sample_line_project(root, scope_anchor="projects/sym-demo")
            cfg = hl.load_handoff_config(root)

            # Win32 trailing-dot date dir name must NOT be treated as valid YYYY-MM-DD
            self.assertFalse(cd._is_valid_date_dir_name("2026-12-30."))
            self.assertFalse(cd._is_valid_date_dir_name("2026-13-01"))
            self.assertTrue(cd._is_valid_date_dir_name("2026-12-30"))

            if _os.name == "nt":
                # 1. NTFS directory junction as external YYYY-MM-DD dir -> blocked by _resolve_drop_targets & _maybe_cleanup_external_date_dir
                real_date = tdp / "real_target_2026-12-30"
                real_date.mkdir()
                junc_date = tdp / "junc_holder" / "2026-12-30"
                junc_date.parent.mkdir(parents=True)
                mk1 = _subprocess.run(["cmd", "/c", "mklink", "/J", str(junc_date), str(real_date)], capture_output=True)
                if mk1.returncode == 0:
                    try:
                        self.assertEqual(cd.main(["apply", str(root), "--drop", str(junc_date), "--today", "2026-12-30"]), 2)
                        ok_cl, _ = cd._maybe_cleanup_external_date_dir(junc_date, root)
                        self.assertFalse(ok_cl)
                        self.assertTrue(real_date.is_dir())
                        # inbox pointing directly at junction -> rejected (rc=2)
                        self.assertEqual(cd.main(["inbox", str(root), "--inbox", str(junc_date)]), 2)
                    finally:
                        _subprocess.run(["cmd", "/c", "rmdir", str(junc_date)], capture_output=True)

                # 2. NTFS directory junction inside `_覆盖备份/` -> purge skips & protects external target!
                t1_fp = root / "文档" / "任务卡" / "T1_数据核查.md"
                closed_t1, _ = cd.apply_card_progress_patch_text(
                    hl.read_utf8(t1_fp), role="controller", new_state_raw="✅已收口", role_line="- 主控收口：2026-12-30 收口。"
                )
                hl.write_with_eol(t1_fp, closed_t1 or "", "\n")
                sb.sync_project(root)
                drop_root = root / cfg.cloud_drop_dir
                drop_root.mkdir(parents=True, exist_ok=True)
                led_entry = cd._build_ledger_entry(
                    drop_id="drop_junc_t1",
                    applied_at="2026-12-30T00:00:00Z",
                    card="T1",
                    role="executor",
                    family="Google",
                    tool="Gemini Web",
                    model="Gemini Carbon",
                    scope_anchor="projects/sym-demo",
                    archive_name="j.zip",
                    deliverables=[],
                    source_kind="project_drop",
                )
                (drop_root / cd.LEDGER_FILENAME).write_bytes(cd.serialize_ledger_entries([led_entry]))
                outside_victim = tdp / "outside_victim"
                outside_victim.mkdir()
                (outside_victim / "precious.txt").write_text("do not delete\n", encoding="utf-8")
                bak_root = drop_root / cd.BACKUP_SUBDIR
                bak_root.mkdir(parents=True, exist_ok=True)
                junc_bak = bak_root / "drop_junc_t1__bak_fake"
                mk2 = _subprocess.run(["cmd", "/c", "mklink", "/J", str(junc_bak), str(outside_victim)], capture_output=True)
                if mk2.returncode == 0:
                    try:
                        buf_j = io.StringIO()
                        with redirect_stdout(buf_j):
                            rc_j = cd.main(["purge", str(root), "--card", "T1", "--apply", "--json"])
                        self.assertEqual(rc_j, 0)
                        jj = json.loads(buf_j.getvalue())
                        self.assertEqual(jj["summary"]["deleted_backup_count"], 0)
                        self.assertTrue(any(s["kind"] == "backup_entry" for s in jj["skipped_protected"]))
                        self.assertTrue((outside_victim / "precious.txt").is_file())
                    finally:
                        _subprocess.run(["cmd", "/c", "rmdir", str(junc_bak)], capture_output=True)

    def test_23_cloud_drop_apply_decoupled_from_auto_archive(self) -> None:
        """cloud_drop.py apply explicitly disables sync_board auto-archive even when auto_archive_on_sync=true."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_decouple"
            _make_sample_line_project(root, scope_anchor="projects/decouple-demo")

            # Enable auto_archive_on_sync in project config and create oversized STATUS.md (>5 blocks & >15KB)
            (root / "handoff_config.json").write_text(
                json.dumps(
                    {
                        "auto_archive_on_sync": True,
                        "status_keep_blocks": 5,
                        "status_max_bytes": 15000,
                        "status_min_keep_blocks": 2,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            filler = "数" * 950  # ~2850 B per block -> 7 blocks ~20 KB > 15 KB
            old_blocks = [
                f"## Handoff（2026-12-{10 + i:02d}，历史轮次 {i}）\n"
                f"- **谁做的**：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】；角色：执行方\n"
                f"- **改了什么**：第 {i} 轮产出 {filler}\n"
                "- **怎么验证的**：脚本通过\n"
                "- **没做什么**：无\n"
                "- **不确定处**：无"
                for i in range(1, 8)
            ]
            status_fp = root / "STATUS.md"
            status_fp.write_text("# STATUS.md — 增量 Handoff\n\n> 只记增量。\n\n" + "\n\n".join(old_blocks) + "\n", encoding="utf-8")
            self.assertGreater(len(status_fp.read_bytes()), 15_000)

            # Prepare cloud drop for T1
            (root / "文档" / "T1_核查结果.md").write_text("# T1 核查结果\n\n全量通过。\n", encoding="utf-8")
            # Put deliverable in a separate mirror dir so root stays clean before apply
            mirror = tdp / "mirror"
            shutil.copytree(root, mirror)
            (root / "文档" / "T1_核查结果.md").unlink()

            new_seg_fp = tdp / "status_append.md"
            new_seg_fp.write_text(
                "## 2026-12-28｜T1 云端核查交回｜Gemini Web / Gemini Carbon / Google\n\n"
                "- **改了什么**：新增 `文档/T1_核查结果.md`。\n"
                "- **怎么验证的**：`check_handoff.py --role executor --card T1` 0 FAIL。\n"
                "- **没做什么**：未改权威表。\n"
                "- **不确定处**：无。\n",
                encoding="utf-8",
            )

            drop_zip = tdp / "T1_drop.zip"
            rc_pk = cd.main(
                [
                    "pack",
                    str(mirror),
                    "-o",
                    str(drop_zip),
                    "--role",
                    "executor",
                    "--tool",
                    "Gemini Web",
                    "--model",
                    "Gemini Carbon",
                    "--family",
                    "Google",
                    "--card",
                    "T1",
                    "--expect-state",
                    "⬜",
                    "--new-state",
                    "🟡待复核",
                    "--role-line",
                    "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【文档/T1_核查结果.md】；一句话结果【完成】；偏离或疑点【无】",
                    "--status-append",
                    str(new_seg_fp),
                    "--deliverable",
                    "文档/T1_核查结果.md",
                    "--today",
                    "2026-12-28",
                ]
            )
            self.assertEqual(rc_pk, 0)

            # Apply drop -> must NOT archive STATUS.md despite auto_archive_on_sync=true!
            rc_ap = cd.main(["apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"])
            self.assertEqual(rc_ap, 0)
            after_apply_blocks = hl.handoff_blocks(hl.read_utf8(status_fp))
            self.assertEqual(len(after_apply_blocks), 8, "cloud_drop apply must strictly append without auto-archiving")
            self.assertEqual(list((root / "文档").glob("STATUS_归档_*.md")), [], "no archive file may be created during cloud_drop apply")
            self.assertIn("🟡待复核", hl.read_utf8(root / "AGENTS.md"))

            # Running sync_board directly DOES honor auto_archive_on_sync=true
            rc_sb = sb.main([str(root)])
            self.assertEqual(rc_sb, 0)
            self.assertLessEqual(len(status_fp.read_bytes()), 15_000)
            self.assertTrue(list((root / "文档").glob("STATUS_归档_*.md")), "direct sync_board must trigger auto-archive when configured")

    def test_24_concurrent_archive_and_index_lock_rollback(self) -> None:
        """Concurrent cloud_drop apply vs archive_status shared lock, external writer detection,
        and Windows handle lock on 任务卡_README.md rolling back AGENTS.md cleanly & verifying rollback."""
        import archive_status as arch_mod
        import os as _os
        import subprocess as _subprocess
        import threading
        import time as _time
        from datetime import date as _date
        from unittest import mock

        # --- #1a: Interleaved sync_board --auto-archive vs independent cloud_drop.py apply subprocess ---
        # Pause archive_status right before replacing STATUS.md (while holding the shared workspace lock),
        # launch a real subprocess running `cloud_drop.py apply` for block 32, then release archive_status.
        # Shared lock guarantees strict serialization: sample 32 MUST NOT be lost!
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_conc"
            _make_sample_line_project(root, scope_anchor="projects/conc-demo")
            (root / "handoff_config.json").write_text(
                json.dumps({"status_keep_blocks": 5, "status_max_bytes": 0, "auto_archive_on_sync": True}),
                encoding="utf-8",
            )
            old_blocks = [
                f"## Handoff（2026-12-{10 + i:02d}，样本 {17 + i}）\n"
                "- **谁做的**：执行方\n"
                f"- **改了什么**：第 {17 + i} 号记录。\n"
                "- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无"
                for i in range(1, 15)  # samples 18..31
            ]
            status_fp = root / "STATUS.md"
            status_fp.write_text("# STATUS.md\n\n> 增量。\n\n" + "\n\n".join(old_blocks) + "\n", encoding="utf-8")

            # Build cloud drop for sample 32
            mirror = tdp / "mirror_32"
            shutil.copytree(root, mirror)
            (mirror / "文档" / "T1_样本32.md").write_text("# 样本 32\n", encoding="utf-8")
            sa_fp = tdp / "sa_32.md"
            sa_fp.write_text(
                "## 2026-12-28｜T1 样本 32 交回｜Gemini Web / Gemini Carbon / Google\n\n"
                "- **改了什么**：新增 `文档/T1_样本32.md`（样本 32 标记）。\n"
                "- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
                encoding="utf-8",
            )
            drop_zip = tdp / "drop_32.zip"
            self.assertEqual(
                cd.main(
                    [
                        "pack", str(mirror), "-o", str(drop_zip),
                        "--role", "executor", "--tool", "Gemini Web", "--model", "Gemini Carbon", "--family", "Google",
                        "--card", "T1", "--expect-state", "⬜", "--new-state", "🟡待复核",
                        "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【文档/T1_样本32.md】；一句话结果【完成】；偏离或疑点【无】",
                        "--status-append", str(sa_fp), "--deliverable", "文档/T1_样本32.md", "--today", "2026-12-28",
                    ]
                ),
                0,
            )

            before_replace_hit = threading.Event()
            allow_replace = threading.Event()
            real_atomic = arch_mod.hl.atomic_write_bytes
            arch_exc: list[BaseException] = []

            def _paused_atomic(path: Path, data: bytes, **kwargs: object) -> None:
                if path.resolve() == status_fp.resolve():
                    before_replace_hit.set()
                    allow_replace.wait(timeout=10.0)
                real_atomic(path, data, **kwargs)  # type: ignore[arg-type]

            def _run_archive_thread() -> None:
                try:
                    cfg = arch_mod.hl.load_handoff_config(root)
                    with mock.patch.object(arch_mod.hl, "atomic_write_bytes", side_effect=_paused_atomic):
                        arch_mod.archive_status_file(root, cfg, keep=5, max_bytes=0, today=_date(2026, 12, 28))
                except BaseException as exc:
                    arch_exc.append(exc)

            t_arch = threading.Thread(target=_run_archive_thread, daemon=True)
            t_arch.start()
            self.assertTrue(
                before_replace_hit.wait(timeout=5.0),
                f"archive_status must pause right before STATUS.md replace (arch_exc={arch_exc!r})",
            )

            # Launch independent real subprocess for cloud_drop.py apply while archive_status holds the shared lock
            proc = _subprocess.Popen(
                [
                    sys.executable, "-B", str(ASSETS_DIR / "cloud_drop.py"),
                    "apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28",
                ],
                stdout=_subprocess.PIPE, stderr=_subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            )
            # Confirm cloud_drop waits on the shared lock (does NOT finish while archive holds it)
            _time.sleep(0.35)
            self.assertIsNone(proc.poll(), "cloud_drop apply must wait on shared cooperative lock while archive_status holds it")

            # Release archive_status -> finishes replace & unlocks -> cloud_drop acquires lock and appends sample 32!
            allow_replace.set()
            t_arch.join(timeout=5.0)
            out_cd, err_cd = proc.communicate(timeout=15.0)
            self.assertEqual(arch_exc, [], f"archive thread raised: {arch_exc}")
            self.assertEqual(proc.returncode, 0, f"cloud_drop subprocess failed:\n{out_cd}\n{err_cd}")

            final_status = hl.read_utf8(status_fp)
            self.assertIn("样本 32", final_status, "sample 32 MUST survive in active STATUS.md (zero lost handoff)")
            self.assertTrue(list((root / "文档").glob("STATUS_归档_*.md")), "archive file must exist")
            self.assertTrue((root / "文档" / "_云端投递" / "applied_ledger.jsonl").is_file(), "ledger must record drop 32")

        # --- #1b: Non-cooperative external writer modifies STATUS.md between archive write and STATUS.md replace -> fail-closed & rollback archive ---
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj_ext_writer"
            _make_sample_line_project(root, scope_anchor="projects/ext-writer")
            segs = [
                f"## Handoff（2026-12-{10 + i:02d}，记录 {i}）\n"
                "- **谁做的**：执行方\n- **改了什么**：内容\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无"
                for i in range(1, 9)
            ]
            status_fp = root / "STATUS.md"
            status_fp.write_text("# STATUS\n\n" + "\n\n".join(segs) + "\n", encoding="utf-8")
            real_atomic = arch_mod.hl.atomic_write_bytes
            external_line = "\n## Handoff（2026-12-28，外部非协作追加）\n- **谁做的**：外部\n- **改了什么**：外部内容\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无\n"

            def _tamper_after_arch(path: Path, data: bytes, **kwargs: object) -> None:
                real_atomic(path, data, **kwargs)  # type: ignore[arg-type]
                if path.name.startswith("STATUS_归档_"):
                    # Simulate non-cooperative external edit immediately after archive write
                    status_fp.write_bytes(status_fp.read_bytes() + external_line.encode("utf-8"))

            cfg = arch_mod.hl.load_handoff_config(root)
            with mock.patch.object(arch_mod.hl, "atomic_write_bytes", side_effect=_tamper_after_arch):
                with self.assertRaises(RuntimeError) as cm:
                    arch_mod.archive_status_file(root, cfg, keep=5, max_bytes=0, today=_date(2026, 12, 28))
            self.assertIn("外部进程修改", str(cm.exception))
            self.assertIn("外部非协作追加", hl.read_utf8(status_fp), "external non-cooperative write must NOT be overwritten")
            self.assertEqual(list((root / "文档").glob("STATUS_归档_*.md")), [], "half-written archive must be rolled back on external conflict")
            self.assertFalse((root / "文档" / ".archive_status.txn.json").exists(), "txn journal must be cleaned after rollback")

        # --- #3: Windows handle lock on 文档/任务卡_README.md during cloud_drop apply rolls back AGENTS.md cleanly ---
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_idx_lock"
            _make_sample_line_project(root, scope_anchor="projects/idx-lock")
            # Ensure initial board & index are cleanly synced before apply
            self.assertEqual(sb.main([str(root)]), 0)
            self.assertEqual(sb.main([str(root), "--check"]), 0)

            mirror = tdp / "mirror_idx"
            shutil.copytree(root, mirror)
            (mirror / "文档" / "T1_交付.md").write_text("# T1 交付\n", encoding="utf-8")
            sa_fp = tdp / "sa_idx.md"
            sa_fp.write_text(
                "## 2026-12-28｜T1 交付｜Gemini Web / Gemini Carbon / Google\n\n"
                "- **改了什么**：新增 `文档/T1_交付.md`。\n- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
                encoding="utf-8",
            )
            drop_zip = tdp / "t1_idx_lock.zip"
            self.assertEqual(
                cd.main(
                    [
                        "pack", str(mirror), "-o", str(drop_zip),
                        "--role", "executor", "--tool", "Gemini Web", "--model", "Gemini Carbon", "--family", "Google",
                        "--card", "T1", "--expect-state", "⬜", "--new-state", "🟡待复核",
                        "--role-line", "- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【文档/T1_交付.md】；一句话结果【完成】；偏离或疑点【无】",
                        "--status-append", str(sa_fp), "--deliverable", "文档/T1_交付.md", "--today", "2026-12-28",
                    ]
                ),
                0,
            )

            # Snapshot whole directory before apply
            def _dir_snapshot(base: Path) -> dict[str, bytes]:
                return {
                    p.relative_to(base).as_posix(): p.read_bytes()
                    for p in sorted(base.rglob("*"))
                    if p.is_file()
                }

            snap_before = _dir_snapshot(root)
            index_fp = root / "文档" / "任务卡_README.md"

            if _os.name == "nt":
                with open(index_fp, "rb"):
                    rc_ap = cd.main(["apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"])
            else:
                real_replace = _os.replace

                def _block_index(src: object, dst: object) -> None:
                    if Path(str(dst)).resolve() == index_fp.resolve():
                        raise PermissionError("simulated WinError 5 on 任务卡_README.md")
                    real_replace(src, dst)

                with mock.patch.object(_os, "replace", side_effect=_block_index):
                    rc_ap = cd.main(["apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"])

            self.assertEqual(rc_ap, 1, "#3 apply must fail when 任务卡_README.md is locked")
            self.assertEqual(_dir_snapshot(root), snap_before, "#3 entire directory (including AGENTS.md) must roll back byte-identically")
            self.assertEqual(sb.main([str(root), "--check"]), 0, "#3 sync_board --check must pass rc=0 after rollback")
            self.assertTrue(drop_zip.is_file(), "#3 original drop zip must remain untouched")

    def test_25_cloud_drop_interrupt_rollback_and_hard_exit_recovery(self) -> None:
        """Hard-exit lock release (os._exit(73) -> archive_status + cloud_drop.py apply zero-deadlock)
        and KeyboardInterrupt on return event of _write_status_under_held_lock rolling back STATUS.md or reporting unrestored paths."""
        import io as _io
        import subprocess as _subprocess
        import time as _time
        from contextlib import redirect_stderr as _redirect_stderr

        def _dir_snapshot(base: Path) -> dict[str, bytes]:
            return {
                p.relative_to(base).as_posix(): p.read_bytes()
                for p in sorted(base.rglob("*"))
                if p.is_file()
            }

        def _pack_drop_for(root: Path, work_dir: Path, tag: str) -> Path:
            mirror = work_dir / f"mirror_{tag}"
            shutil.copytree(root, mirror)
            deliv_rel = f"文档/T1_{tag}.md"
            (mirror / deliv_rel).write_text(f"# {tag}\n", encoding="utf-8")
            sa_fp = work_dir / f"sa_{tag}.md"
            sa_fp.write_text(
                f"## 2026-12-28｜T1 {tag} 交回｜Gemini Web / Gemini Carbon / Google\n\n"
                f"- **改了什么**：新增 `{deliv_rel}`（{tag} 标记）。\n"
                "- **怎么验证的**：通过。\n- **没做什么**：无。\n- **不确定处**：无。\n",
                encoding="utf-8",
            )
            zp = work_dir / f"drop_{tag}.zip"
            self.assertEqual(
                cd.main(
                    [
                        "pack", str(mirror), "-o", str(zp),
                        "--role", "executor", "--tool", "Gemini Web", "--model", "Gemini Carbon", "--family", "Google",
                        "--card", "T1", "--expect-state", "⬜", "--new-state", "🟡待复核",
                        "--role-line", f"- 执行方：工具【Gemini Web】/ 模型【Gemini Carbon】/ 家族【Google】/ 开工【2026-12-28】/ 交回【2026-12-28】；产物【{deliv_rel}】；一句话结果【完成】；偏离或疑点【无】",
                        "--status-append", str(sa_fp), "--deliverable", deliv_rel, "--today", "2026-12-28",
                    ]
                ),
                0,
            )
            return zp

        # --- #4a: KeyboardInterrupt on return event of _write_status_under_held_lock (after real os.replace) -> full verified rollback ---
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_ki_status"
            _make_sample_line_project(root, scope_anchor="projects/ki-status")
            self.assertEqual(sb.main([str(root)]), 0)
            drop_zip = _pack_drop_for(root, tdp, "样本32")
            snap_before = _dir_snapshot(root)

            fired = [False]

            def _trace_ki_status(frame: object, event: str, arg: object) -> object:
                co = getattr(frame, "f_code", None)
                if co is not None and co.co_name == "_write_status_under_held_lock" and event == "return" and not fired[0]:
                    fired[0] = True
                    raise KeyboardInterrupt("injected on _write_status_under_held_lock return")
                return _trace_ki_status

            ebuf = _io.StringIO()
            sys.settrace(_trace_ki_status)
            try:
                with _redirect_stderr(ebuf):
                    rc = cd.main(["apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"])
            finally:
                sys.settrace(None)

            self.assertTrue(fired[0], "#4a trace must fire on _write_status_under_held_lock return")
            self.assertEqual(rc, 1, "#4a apply must return 1 on interrupt")
            self.assertEqual(_dir_snapshot(root), snap_before, "#4a STATUS.md (sample 32) and all other files MUST roll back cleanly")
            self.assertNotIn("样本32", hl.read_utf8(root / "STATUS.md"))
            self.assertTrue(drop_zip.is_file())

        # --- #4b: Interrupt after _write_status_under_held_lock + external tamper before rollback -> MUST report unrestored (NEVER claim full rollback) ---
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            root = tdp / "proj_ki_tamper"
            _make_sample_line_project(root, scope_anchor="projects/ki-tamper")
            self.assertEqual(sb.main([str(root)]), 0)
            drop_zip = _pack_drop_for(root, tdp, "样本33")
            status_fp = root / "STATUS.md"

            fired_b = [False]

            def _trace_ki_tamper(frame: object, event: str, arg: object) -> object:
                co = getattr(frame, "f_code", None)
                if co is not None and co.co_name == "_write_status_under_held_lock" and event == "return" and not fired_b[0]:
                    fired_b[0] = True
                    # External concurrent edit modifies STATUS.md to unknown bytes before rollback runs
                    status_fp.write_bytes(status_fp.read_bytes() + b"\n<!-- external unknown edit -->\n")
                    raise KeyboardInterrupt("injected with concurrent tamper")
                return _trace_ki_tamper

            ebuf_b = _io.StringIO()
            sys.settrace(_trace_ki_tamper)
            try:
                with _redirect_stderr(ebuf_b):
                    rc_b = cd.main(["apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"])
            finally:
                sys.settrace(None)

            self.assertEqual(rc_b, 1)
            err_txt = ebuf_b.getvalue()
            self.assertIn("回滚部分失败", err_txt, f"#4b unknown disk state MUST report partial rollback failure:\n{err_txt}")
            self.assertNotIn("已完整回滚", err_txt, f"#4b MUST NOT falsely claim full rollback:\n{err_txt}")
            self.assertIn("external unknown edit", hl.read_utf8(status_fp), "#4b must not clobber external edit")

        # --- #2: Real subprocess os._exit(73) after archive replace -> both (archive -> apply) and (direct apply) succeed with 0 lock wait ---
        for direct_apply_first in (False, True):
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                root = tdp / f"proj_hard_exit_{int(direct_apply_first)}"
                _make_sample_line_project(root, scope_anchor="projects/hard-exit")
                (root / "handoff_config.json").write_text(
                    json.dumps({"status_keep_blocks": 5, "status_max_bytes": 0}),
                    encoding="utf-8",
                )
                old_14 = [
                    f"## Handoff（2026-12-{10 + i:02d}，历史 {i}）\n"
                    "- **谁做的**：执行方\n- **改了什么**：内容\n- **怎么验证的**：通过\n- **没做什么**：无\n- **不确定处**：无"
                    for i in range(1, 15)
                ]
                status_fp = root / "STATUS.md"
                status_fp.write_text("# STATUS.md\n\n> 增量。\n\n" + "\n\n".join(old_14) + "\n", encoding="utf-8")
                self.assertEqual(sb.main([str(root)]), 0)
                drop_zip = _pack_drop_for(root, tdp, "样本34")

                crash_code = (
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
                    "ar.archive_status_file(root, cfg, keep=5, max_bytes=0, today=date(2026, 12, 28))\n"
                )
                r_cr = _subprocess.run(
                    [sys.executable, "-B", "-c", crash_code, str(root)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                self.assertEqual(r_cr.returncode, 73, f"child must os._exit(73): {r_cr.stderr}")

                if not direct_apply_first:
                    # Path A: rerun archive_status -> 5 + 9, then real cloud_drop apply -> 6 + 9 (both zero lock wait)
                    t0 = _time.monotonic()
                    r_ar = _subprocess.run(
                        [sys.executable, "-B", str(ASSETS_DIR / "archive_status.py"), str(root), "--keep", "5", "--max-bytes", "0", "--today", "2026-12-28"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    dt_ar = _time.monotonic() - t0
                    self.assertEqual(r_ar.returncode, 0, f"#2A archive recovery failed:\n{r_ar.stdout}\n{r_ar.stderr}")
                    self.assertLess(dt_ar, 4.0, f"#2A archive must not wait 5s on stale lock ({dt_ar:.2f}s)")

                    t1 = _time.monotonic()
                    r_ap = _subprocess.run(
                        [sys.executable, "-B", str(ASSETS_DIR / "cloud_drop.py"), "apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    dt_ap = _time.monotonic() - t1
                    self.assertEqual(r_ap.returncode, 0, f"#2A cloud_drop apply failed:\n{r_ap.stdout}\n{r_ap.stderr}")
                    self.assertLess(dt_ap, 4.0, f"#2A cloud_drop apply must not wait 5s ({dt_ap:.2f}s)")
                    self.assertEqual(len(hl.handoff_blocks(hl.read_utf8(status_fp))), 6)
                    arch_fs = list((root / "文档").glob("STATUS_归档_*.md"))
                    self.assertEqual(len(arch_fs), 1)
                    self.assertEqual(len(hl.handoff_blocks(hl.read_utf8(arch_fs[0]))), 9)
                else:
                    # Path B: run real cloud_drop apply DIRECTLY after os._exit(73) -> instant lock, rolls back half-written archive, appends cleanly (15 blocks), subsequent archive yields 5 + 10
                    t1 = _time.monotonic()
                    r_ap = _subprocess.run(
                        [sys.executable, "-B", str(ASSETS_DIR / "cloud_drop.py"), "apply", str(root), "--drop", str(drop_zip), "--today", "2026-12-28"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    dt_ap = _time.monotonic() - t1
                    self.assertEqual(r_ap.returncode, 0, f"#2B direct cloud_drop apply failed:\n{r_ap.stdout}\n{r_ap.stderr}")
                    self.assertLess(dt_ap, 4.0, f"#2B direct cloud_drop apply must not wait 5s ({dt_ap:.2f}s)")
                    self.assertEqual(len(hl.handoff_blocks(hl.read_utf8(status_fp))), 15)
                    self.assertEqual(list((root / "文档").glob("STATUS_归档_*.md")), [])
                    r_ar2 = _subprocess.run(
                        [sys.executable, "-B", str(ASSETS_DIR / "archive_status.py"), str(root), "--keep", "5", "--max-bytes", "0", "--today", "2026-12-28"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    self.assertEqual(r_ar2.returncode, 0, f"#2B subsequent archive failed:\n{r_ar2.stdout}\n{r_ar2.stderr}")
                    # T1 is now 🟡待复核 (active!), so T1's new block is pinned & kept alongside latest 5 (already newest -> 5 kept, 10 archived)
                    self.assertEqual(len(hl.handoff_blocks(hl.read_utf8(status_fp))), 5)
                    arch_fs2 = list((root / "文档").glob("STATUS_归档_*.md"))
                    self.assertEqual(len(arch_fs2), 1)
                    self.assertEqual(len(hl.handoff_blocks(hl.read_utf8(arch_fs2[0]))), 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
