#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_handoff.py — 收工交接自检（multi-agent-project skill 配套）

用法：
    python scripts/check_handoff.py                                  # 以当前目录为线级项目根（默认 --role controller）
    python scripts/check_handoff.py PATH --days 30                   # 指定根、放宽新鲜度窗口
    python scripts/check_handoff.py PATH --scope index               # 多线课题的根索引
    python scripts/check_handoff.py PATH --role executor --card T1   # 执行方/复核方收工自检（跳过 AGENTS.md）
    python scripts/check_handoff.py PATH --include-archived          # 全量扫描 archived_cards_dir 内历史归档卡与旧复核报告
    python scripts/check_handoff.py PATH --recent-closed 15          # 与 sync_board.py --recent-closed N 对齐进行 A007 校验
    python scripts/check_handoff.py --version                        # 查看脚本版本号

线级检查（--scope line，默认）：
  H001 AGENTS.md 存在且非空
  H002 线级入口没有声明 Scope: index（声明了就该用 --scope index）
  H003 §3「现在在哪」日期未落后 STATUS 最新交接超过 N 天
       （0.4.1 改：改为与 STATUS 最新交接日期比，有比 §3 新 N 天以上的交接而 §3 没跟上才失败，
        项目停工超 N 天不再失败；STATUS 没有交接时退回与今天比）
  H004 TL;DR 已填（不是模板占位符）
  H005 STATUS.md 存在、非模板、有真实日期（仅在标题、“现状”行、字段占位等模板位置判未填）
  H006 STATUS 最新交接日期 >= §3 最近日期
       （交接标题仅认 ## 或 ###，#### 及更深标题不算；须含 Handoff/交接，或以日期 / T<卡号>+日期 开头；
        “交回说明”等不算交接；日期支持 YYYY-MM-DD、YYYY/MM/DD、YYYY.MM.DD、YYYY年MM月DD日）
  H007 至少一个薄指针指向 AGENTS.md（没有薄指针也算通过）
  H008 §4 看板存在且有真实任务行（仅含模板占位行不算）
  H009 TL;DR 日期与 §3 不矛盾（任一方没日期则跳过）
  A001–A002、A004–A016、A018–A019 只提示不阻断；A003 与 A017 分级阻断：
       A001 决策登记表存在
       A002 多脚本同名口径常量集合一致（只看列表、集合、元组字面量，识别字符串与数字成员；自动排除 *_COLORS 等显示/配色常量，支持 # noqa: A002 与 handoff_config.json 的 a002_ignore_globs 豁免）
       A003 入口、索引与权威表体积分级门控（仅 --scope line 主控执行，--role executor/reviewer 豁免；硬红线 AGENTS >25KB / STATUS >40KB 在 a003_strict=true 时 ❌ FAIL、false 时降级 ⚠️ WARN；软预警 AGENTS/STATUS >15KB、索引 >10KB、关键数字/环境坑 >20KB 均为 ⚠️ WARN）
       A004 §4 看板至少勾了一项（模板占位行不算）
       A005 在用任务卡提示词齐备（格式整理/数据与出图可单段执行，其余含执行与复核；跳过 ✅/🗄️/⏸️）
       A006 在用任务卡 ≤15KB、提示词段 ≤3（超限时列最大三节；跳过 ✅/🗄️/⏸️）
       A007 卡面状态与 §4 看板／任务卡索引一致（状态行顶格写；只比收口与否，支持一行多卡内联状态及 --recent-closed 对齐 sync_board）
       A008 §3 ≤5 条、不挂已收口卡的“待审查”
       A009 在用任务卡“进度回写”单行 ≤400 字（支持多行 `复核方` 逐行核查；默认跳过 archived_cards_dir 及 ✅/🗄️/⏸️）
       A010 §3 单条 ≤600 字（顶层列表项连同缩进续行）
       A011 STATUS 最近 5 段交接（不足 5 段查全部）≤800 字且四节齐（阈值可在 handoff_config.json 用 handoff_max_chars 调整）
       A012 未收口或无对应卡的复核报告末尾有单独一行 PASS 或 NEEDS_FIX（跳过 ✅/🗄️ 对应卡报告）
       A013 §3.5 决策登记表无重复 ID 且取代链自洽（乙已迁出表外不报）
       A014 AGENTS.md 剩余【待填】按节统计，§5“不可混用的维度”未填单独点名
       A015 任务卡目录存在且非空（缺失或 0 张卡时提示卡类检查未做）
       A016 协作规矩文件存在、版本不低于脚本版本且正文哈希与首行一致（被改过提示）
       A017 受控枚举（分析建模/参数选定/头条数字/论文结论）、结构化 `复核要求` 及可选成员快照合规
            （支持 handoff_config.json 的 `custom_families` 与多行 `复核方` 家族并集校验；默认跳过 archived_cards_dir，可用 `--include-archived` 全量审计；
             结构化红线违例：UNKNOWN、跨家族集合重叠、显式成员快照缺失/格式错/漏报家族 -> ❌ FAIL 硬阻断 rc=1；历史空家族与自然语言兜底探测 -> ⚠️ WARN 只提示）
       A018 关键数字表（关键数字.md）与对外名称对照表（对外名称对照.md）存在（只提示存在性）
       A019 云端投递箱（cloud_drop_dir）无待合入任务包且在用卡可选 `运行载体` 枚举合法

根索引检查（--scope index）：
  I001 根 AGENTS.md 存在；I002 声明为索引；I003 表里列出的线级 AGENTS.md 都存在

退出码：0 = 没有阻断项失败；1 = 有阻断项失败；2 = 根目录不存在或缺依赖模块。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional, Sequence

sys.dont_write_bytecode = True

__version__ = "0.6.1"

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
try:
    import handoff_lib as hl
    from handoff_lib import handoff_blocks, pointer_ok, section  # noqa: F401
except ImportError as _exc:
    if isinstance(_exc, ModuleNotFoundError) and getattr(_exc, "name", None) == "handoff_lib":
        print("错误：未找到 handoff_lib.py，请把 handoff_lib.py 一起复制到同一目录。", file=sys.stderr)
        raise SystemExit(2)
    raise

DISPLAY_CONST_RE = re.compile(
    r"(?:^|_)(?:COLORS?|PALETTES?|CMAPS?|COLORMAPS?|STYLES?|FONTS?|MARKERS?|HATCH(?:ES)?|LINESTYLES?|ALPHAS?|SIZES?|WIDTHS?)$"
)
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{3,8}$")
SKIP_REVIEW_DIRS = {"决策记录", "原始资料", "_作废", "归档"}

A017_INDEP_ENUM: frozenset[str] = frozenset({"分析建模", "参数选定"})
A017_CROSS_ENUM: frozenset[str] = frozenset({"头条数字", "论文结论"})
_A017_INLINE_ADV_PAREN_RE = re.compile(
    r"[（(][ \t\u3000]*(可选|建议|推荐|非强制性?|非必须|视情况)[ \t\u3000]*[）)]"
)
_A017_TARGET_BRACKET_RE = re.compile(
    r"[【\[「『“\"‘']((?:跨模型家族|跨家族|异家族|不同模型家族|独立[ \t\u3000]*复核))[】\]」』”\"’']"
)
_A017_CLAUSE_SPLIT_RE = re.compile(
    r"[，,。；;！!？?\n（）()【】\[\]｜|]+|(?<!非)(?:但是|但|然而|不过|而是)|且(?=(?:须|必须|须要|需要))"
)
_A017_NEG_VERBS = r"(?:跳过|放弃|省略|省去|不做|免除|免去|取消|忽略|缺省|放任)"
_A017_POS_VERBS = r"(?:进行|开展|实施|安排|执行|做|走)"
_A017_DOUBLE_NEG_RE = re.compile(
    rf"(?:"
    rf"(?:不得|不能|不可|不应|切勿|严禁|禁止|绝不|决不|不要)[ \t\u3000]*{_A017_NEG_VERBS}"
    rf"|(?:不得不|不能不|不可不)[ \t\u3000]*{_A017_POS_VERBS}?(?![ \t\u3000]*{_A017_NEG_VERBS})"
    rf"|非得[ \t\u3000]*{_A017_POS_VERBS}(?![ \t\u3000]*{_A017_NEG_VERBS})"
    rf")"
)
_A017_NEG_OPERATOR_RE = re.compile(
    r"(?:"
    r"无须|无需|无需要"
    r"|不需要|不需|不须|不必|不用|不要求|不强制|不做|不走|不进行|不采用|不要|不(?=跨|异|独立)"
    r"|未要求|未强制"
    r"|免于|免做|免除|免去|(?<![避难未不幸任罢])免(?![费疫])"
    r"|跳过|放弃|省略|省去|取消|忽略|缺省|放任"
    r"|可不做|可不|可免"
    r"|非强制性|非强制|非必须|(?<![是无])非(?![常法但议难凡洲遗])"
    r"|严禁|禁止|不得|切勿|请勿|勿|(?<![特分识区类级判甄鉴辨告个性国派组差有无离临送道错])别(?![人的处样称名致出])"
    r"|建议|可选|推荐"
    r")"
)
_A017_TRAILING_NEG_RE = re.compile(
    r"^[ \t\u3000]*(?:的)?[ \t\u3000]*(?:独立)?[ \t\u3000]*(?:复核)?[ \t\u3000]*"
    r"(?:"
    r"[:：][ \t\u3000]*(?:无|否|无需|无须|不需要|不需|不必|不用|不要求|不强制|非必须|非强制性?|可选|建议|推荐|免除|免于|禁止|严禁|不得)"
    r"|(?:无需|无须|不需要|不需|不必|不用|不要求|不强制|非必须|非强制性?|免除|免于|可选(?!用|择|取))[ \t\u3000]*$"
    r")"
)
_A017_CROSS_TARGET_RE = re.compile(r"(?:跨模型家族|跨家族|异家族|不同模型家族)")
_A017_INDEP_TARGET_RE = re.compile(r"独立[ \t\u3000]*复核")
_A017_ANY_TARGET_RE = re.compile(r"(?:跨模型家族|跨家族|异家族|不同模型家族|独立[ \t\u3000]*复核)")
_A017_POS_MODAL_HEAD_RE = re.compile(r"^[ \t\u3000]*(?:须|必须|须要|需要)")
_A017_POS_INDEP_RE = re.compile(
    r"(?:须|必须|须要|需要)[ \t\u3000]*(?:[\u4e00-\u9fff/／]{0,4}[ \t\u3000]*)?独立[ \t\u3000]*复核$"
)


def _split_a017_clauses(text: str) -> list[str]:
    """Split declaration text into local clauses while preserving inline advisory modifiers and coordinated negations."""
    normalized = _A017_TARGET_BRACKET_RE.sub(r"\1", text)
    normalized = _A017_INLINE_ADV_PAREN_RE.sub(r" \1 ", normalized)
    clauses: list[str] = []
    for raw in _A017_CLAUSE_SPLIT_RE.split(normalized):
        raw = raw.strip()
        if not raw:
            continue
        if "、" not in raw:
            clauses.append(raw)
            continue
        subparts = [p.strip() for p in raw.split("、") if p.strip()]
        merged: list[str] = []
        for part in subparts:
            if (
                merged
                and _A017_NEG_OPERATOR_RE.search(merged[-1])
                and _A017_ANY_TARGET_RE.search(merged[-1])
                and not _A017_POS_MODAL_HEAD_RE.match(part)
            ):
                merged[-1] = f"{merged[-1]}、{part}"
            else:
                merged.append(part)
        clauses.extend(merged)
    return clauses


def _eval_a017_clause_polarity(text: str) -> tuple[bool, bool]:
    """Evaluate clause-level polarity of explicit A017 cross-family / independent-review declarations."""
    explicit_cross = False
    explicit_indep = False
    for clause in _split_a017_clauses(text):
        for m in _A017_CROSS_TARGET_RE.finditer(clause):
            prefix = _A017_DOUBLE_NEG_RE.sub("必须", clause[: m.start()])
            if _A017_NEG_OPERATOR_RE.search(prefix):
                continue
            if _A017_TRAILING_NEG_RE.search(clause[m.end() :]):
                continue
            explicit_cross = True
            break
        for m in _A017_INDEP_TARGET_RE.finditer(clause):
            prefix = _A017_DOUBLE_NEG_RE.sub("必须", clause[: m.start()])
            if _A017_NEG_OPERATOR_RE.search(prefix):
                continue
            if _A017_TRAILING_NEG_RE.search(clause[m.end() :]):
                continue
            if _A017_POS_INDEP_RE.search(prefix + clause[m.start() : m.end()]):
                explicit_indep = True
                break
        if explicit_cross:
            break
    return explicit_cross, explicit_indep


def classify_card_a017_detailed(text: str, hdr: hl.CardHeaderInfo) -> tuple[bool, bool, str, bool]:
    """Classify a closed card for A017: return (in_scope, need_cross_family, label, is_structured).
    Structured fields (card-header `复核要求` and controlled `产物类型` enums) drive hard-blocking;
    natural-language clause polarity fallback is advisory-only (is_structured=False)."""
    art = (hdr.artifact_type or "").strip()
    rev_req = (hdr.review_requirement or "").strip()

    if rev_req == "跨家族":
        return True, True, art or "复核要求:跨家族", True
    if art in A017_CROSS_ENUM:
        return True, True, art, True
    if rev_req == "独立":
        return True, False, art or "复核要求:独立", True
    if art in A017_INDEP_ENUM:
        return True, False, art, True
    if rev_req == "可选":
        return False, False, "", True

    doc = hl.parse_markdown(text, strip_comments=True)
    decl_parts: list[str] = []

    # 1. Card header blocks before first H2
    for b in doc.blocks:
        if b.kind == "heading" and b.level == 2:
            break
        if b.kind not in ("fenced_code", "indented_code", "html_comment", "html_raw"):
            decl_parts.append(b.visible_text(include_code=True))

    # 2. Blockquote metadata lines directly inside 进度回写 (e.g. `> 范围：...`)
    for b in hl.extract_progress_blocks(doc):
        if b.kind == "paragraph":
            for ln in b.visible_lines(include_code=True):
                if ln.lstrip().startswith(">"):
                    decl_parts.append(ln)

    # 3. Rule sections whose heading contains 🔒 (excludes 📋 prompt sections & changelog)
    in_locked_sec = False
    locked_lvl = 2
    for b in doc.blocks:
        if b.kind == "heading":
            if "🔒" in b.title:
                in_locked_sec = True
                locked_lvl = b.level
                decl_parts.append(b.title)
                continue
            if in_locked_sec and b.level <= locked_lvl:
                in_locked_sec = False
        if in_locked_sec and b.kind not in ("fenced_code", "indented_code", "html_comment", "html_raw"):
            decl_parts.append(b.visible_text(include_code=True))

    joined_decl = "\n".join(decl_parts)
    if art and art not in joined_decl:
        joined_decl = f"{art}\n{joined_decl}" if joined_decl else art
    explicit_cross, explicit_indep = _eval_a017_clause_polarity(joined_decl)

    if explicit_cross:
        return True, True, art or "显式跨家族", False
    if explicit_indep:
        return True, False, art or "显式独立复核", False
    return False, False, "", False


def classify_card_a017(text: str, hdr: hl.CardHeaderInfo) -> tuple[bool, bool, str]:
    """Backward-compatible 3-tuple wrapper around classify_card_a017_detailed()."""
    in_scope, need_cross, label, _ = classify_card_a017_detailed(text, hdr)
    return in_scope, need_cross, label


findings: list[tuple[str, str, bool, str, bool]] = []  # code, name, ok, detail, advisory


def add(code: str, name: str, ok: bool, detail: str = "", advisory: bool = False) -> None:
    findings.append((code, name, ok, detail, advisory))


def _is_unfilled_placeholder_value(val: str) -> bool:
    """True when a non-empty field value is still a template prompt or consists solely of placeholder spans."""
    if not val:
        return False
    if hl.STATUS_TEMPLATE_PROMPT_RE.search(val):
        return True
    return not hl.strip_placeholder_spans(val).strip(" \t—–-:：;；,，。/|.·()（）[]【】<>")


def check_status_h005(status: str, today: date) -> tuple[bool, str]:
    if not status.strip():
        return False, "STATUS.md 不存在或为空"

    doc = hl.parse_markdown(status)
    active_blocks = [b for b in doc.blocks if b.kind not in ("fenced_code", "html_comment", "html_raw")]
    unfenced_text = "\n".join(b.visible_text(include_code=True) for b in active_blocks)

    reasons: list[str] = []
    if len(status.strip()) <= 50:
        reasons.append(f"内容过短（{len(status.strip())} 字，需 >50 字）")

    all_valid, invalid_tokens = hl.scan_dates(unfenced_text)
    le_today = [d for d in all_valid if d <= today]
    future_dates = [d for d in all_valid if d > today]
    if not le_today:
        if future_dates:
            reasons.append(f"缺少不晚于 today（{today}）的真实日期（仅检测到未来日期 {future_dates[0]}）")
        elif invalid_tokens:
            reasons.append(f"缺少有效真实日期（检测到非法日历日期「{invalid_tokens[0]}」）")
        else:
            reasons.append("未找到真实日期（支持 YYYY-MM-DD、YYYY/MM/DD、YYYY.MM.DD、YYYY年MM月DD日）")

    for b in active_blocks:
        if b.kind == "heading" and b.level >= 2:
            no_code = b.non_code_text().strip()
            has_real_date = bool(hl.scan_dates(no_code)[0])
            if hl.DATE_PLACEHOLDER_RE.search(no_code) and not has_real_date:
                reasons.append(f"标题仍含日期占位符「{b.title[:28]}」")
            elif hl.STATUS_FIELD_PLACEHOLDER_RE.search(no_code) and not has_real_date:
                reasons.append(f"标题仍含模板占位符「{b.title[:28]}」")
            continue

        if b.kind == "indented_code":
            continue

        raw_lines = b.visible_lines(include_code=True)
        nocode_lines = b.visible_lines(include_code=False)
        for ln_raw, ln_nc in zip(raw_lines, nocode_lines):
            snap_m = re.match(
                r"^\s*>\s*\**(阶段|当前阶段|底座(?:/关键数字)?|关键数字|唯一闸门(?:/阻塞)?|阻塞)\**\s*[:：]\s*(.*)$",
                ln_nc,
            )
            if snap_m:
                val = snap_m.group(2).strip()
                if not val or _is_unfilled_placeholder_value(val):
                    reasons.append(f"“现状”行「{snap_m.group(1)}」仍为占位符或未填")
                continue

            if re.match(r"^\s*[-*+]\s*(?:【待填[^】]*】|\[TODO\]|<TODO>|YYYY[-/.]MM[-/.]DD)\s*$", ln_raw, re.I):
                reasons.append("交接条目仍为未填模板占位符")
                continue

            fld_m = re.match(
                r"^\s*(?:[-*+]|\d+[.)])?\s*\**(谁做的|改了什么|怎么验证(?:的)?|没做什么|不确定处|本次做了什么)\**\s*[:：]\s*(.*)$",
                ln_nc,
            )
            if fld_m:
                raw_val = fld_m.group(2).strip()
                if _is_unfilled_placeholder_value(raw_val):
                    reasons.append(f"交接字段「{fld_m.group(1)}」仍含模板占位符")

    if not reasons:
        return True, "已填"
    dedup: list[str] = []
    for r in reasons:
        if r not in dedup:
            dedup.append(r)
    return False, "；".join(dedup[:4])


def _is_same_or_under(fp_res: Path, dir_res: Path) -> bool:
    fp_nc = os.path.normcase(str(fp_res))
    dir_nc = os.path.normcase(str(dir_res)).rstrip(os.sep)
    return fp_nc == dir_nc or fp_nc.startswith(dir_nc + os.sep)


def collect_review_files(
    root: Path,
    cfg: hl.HandoffConfig,
    include_archived: bool = False,
) -> list[Path]:
    found: list[Path] = []
    seen_paths: set[str] = set()
    cards_resolved = (root / cfg.cards_dir).resolve()
    archived_resolved = (root / cfg.archived_cards_dir).resolve()
    cloud_drop_resolved = (root / cfg.cloud_drop_dir).resolve()
    for sub in cfg.review_dirs:
        base = root / sub
        if not base.is_dir():
            continue
        for fp in sorted(base.rglob("*.md")):
            fp_res = fp.resolve()
            fp_key = os.path.normcase(str(fp_res))
            if fp_key in seen_paths:
                continue
            if _is_same_or_under(fp_res, cards_resolved):
                continue
            if _is_same_or_under(fp_res, cloud_drop_resolved):
                continue
            if not include_archived and _is_same_or_under(fp_res, archived_resolved):
                continue
            rel_parts = fp.relative_to(base).parts[:-1]
            if any(
                p in SKIP_REVIEW_DIRS or p.startswith("_") or p.endswith("_DEPRECATED")
                for p in rel_parts
            ):
                continue
            if fp.stem.endswith("_DEPRECATED"):
                continue
            if "复核" in fp.stem:
                seen_paths.add(fp_key)
                found.append(fp)
    if include_archived:
        arch_dir = root / cfg.archived_cards_dir
        if arch_dir.is_dir():
            for fp in sorted(arch_dir.rglob("*.md")):
                fp_res = fp.resolve()
                fp_key = os.path.normcase(str(fp_res))
                if fp_key in seen_paths:
                    continue
                if _is_same_or_under(fp_res, cloud_drop_resolved):
                    continue
                rel_parts = fp.relative_to(arch_dir).parts[:-1]
                if any(p.endswith("_DEPRECATED") for p in rel_parts):
                    continue
                if fp.stem.endswith("_DEPRECATED"):
                    continue
                if "复核" in fp.stem:
                    seen_paths.add(fp_key)
                    found.append(fp)
    return found


def review_card_id(fp: Path, states: dict[str, tuple[str, str]]) -> Optional[str]:
    if not states:
        return None
    stem = fp.stem
    ci_map = {cid.upper(): cid for cid in states}
    head = stem.split("_")[0].upper()
    if head in ci_map:
        return ci_map[head]
    for cid in sorted(states, key=len, reverse=True):
        if re.match(rf"^{re.escape(cid)}(?:(?![A-Za-z0-9])|[Rr]\d+(?![A-Za-z0-9]))", stem, re.I):
            return cid
    return None


def check_decision_chain_a013(agents: str) -> tuple[bool, str]:
    tables = hl.parse_decision_tables(agents, all_sections=True)
    if not tables:
        doc = hl.parse_markdown(agents)
        has_sec = any(
            b.kind == "heading"
            and b.level in (2, 3)
            and (re.match(r"^3\.5(?:\.(?!\d)|\s|$)", b.title) or "决策登记表" in b.title)
            for b in doc.blocks
        )
        return (True, "0 条已登记决策") if has_sec else (True, "未设 §3.5 表")

    issues: list[str] = []
    if len(tables) > 1:
        issues.append(f"检测到 {len(tables)} 张决策登记表（应合并为唯一一张表）")

    rows = [r for tbl in tables for r in tbl.rows]
    if not rows:
        if issues:
            return False, f"{len(issues)} 处不一致：" + "；".join(issues)
        return True, "0 条已登记决策"

    seen_ids: dict[str, int] = {}
    by_id: dict[str, hl.DecisionRow] = {}
    for r in rows:
        seen_ids[r.norm_id] = seen_ids.get(r.norm_id, 0) + 1
        if seen_ids[r.norm_id] == 2:
            issues.append(f"重复 ID：{r.disp_id}")
        by_id.setdefault(r.norm_id, r)

    for tbl in tables:
        if not (tbl.has_status_col and tbl.has_replaced_by_col):
            continue
        reported_pairs: set[tuple[str, str]] = set()
        for r in tbl.rows:
            is_rep_by_empty = r.raw_replaced_by.strip(" *`").lower() in hl.EMPTY_CELL_VALUES
            if r.status == "SUPERSEDED" and not r.replaced_by_ids:
                issues.append(f"{r.disp_id} 为 SUPERSEDED 但未填“被谁取代”")
            elif r.status == "ACTIVE" and not is_rep_by_empty:
                issues.append(f"{r.disp_id} 为 ACTIVE 但填了“被谁取代”（{r.raw_replaced_by}）")

            if tbl.has_replaces_col:
                for target in r.replaces_ids:
                    if target not in by_id:
                        continue  # 乙不在表内（已迁出）不报
                    tr = by_id[target]
                    if tr.status != "SUPERSEDED" or r.norm_id not in tr.replaced_by_ids:
                        reported_pairs.add((r.norm_id, target))
                        issues.append(
                            f"{r.disp_id}／{tr.disp_id}（{r.disp_id} 写取代 {tr.disp_id}，但 {tr.disp_id} 状态={tr.status or '空'}、被谁取代={tr.raw_replaced_by or '空'}）"
                        )
                if r.status == "SUPERSEDED":
                    for newer in r.replaced_by_ids:
                        if newer not in by_id or (newer, r.norm_id) in reported_pairs:
                            continue
                        nr = by_id[newer]
                        if r.norm_id not in nr.replaces_ids:
                            reported_pairs.add((newer, r.norm_id))
                            issues.append(
                                f"{nr.disp_id}／{r.disp_id}（{r.disp_id} 写被 {nr.disp_id} 取代，但 {nr.disp_id} 取代了谁={nr.raw_replaces or '空'}）"
                            )

    if issues:
        return False, f"{len(issues)} 处不一致：" + "；".join(issues[:6]) + ("…" if len(issues) > 6 else "")
    return True, f"{len(rows)} 条决策链自洽"


def check_agents_placeholders_a014(agents: str) -> tuple[bool, str]:
    doc = hl.parse_markdown(agents)
    cur_sec = "顶部/TL;DR"
    sec_order: list[str] = [cur_sec]
    sec_counts: dict[str, int] = {cur_sec: 0}

    for b in doc.blocks:
        if b.kind in ("fenced_code", "html_raw"):
            continue
        if b.kind == "heading" and b.level == 2 and b.indent == 0:
            m_num = re.match(r"^(\d+(?:\.\d+)?)\b", b.title)
            cur_sec = f"§{m_num.group(1)}" if m_num else b.title[:14]
            if cur_sec not in sec_counts:
                sec_order.append(cur_sec)
                sec_counts[cur_sec] = 0
            sec_counts[cur_sec] += b.raw_text.count("【待填")
        else:
            sec_counts[cur_sec] += b.raw_text.count("【待填")

    non_zero = [(s, sec_counts[s]) for s in sec_order if sec_counts[s] > 0]
    total = sum(c for _, c in non_zero)

    sec5_blocks = hl.extract_section_blocks(doc, "5", {"铁律 / 约定", "铁律/约定", "铁律"})
    dim_unfilled = False
    for b in sec5_blocks[1:]:
        if b.kind in ("fenced_code", "html_comment", "html_raw"):
            continue
        b_txt = b.visible_text(include_code=True)
        if re.search(r"不可混用的?维度", b_txt):
            if hl.PLACEHOLDER_RE.search(b_txt):
                dim_unfilled = True
            else:
                cleaned = re.sub(
                    r"^[-*+]\s*\**不可混用的?维度\**(?:（[^）]*）|\([^)]*\))?\s*[:：]?\s*",
                    "",
                    b_txt,
                ).strip()
                if not cleaned:
                    dim_unfilled = True
            break

    if total == 0 and not dim_unfilled:
        return True, ""

    parts: list[str] = []
    if total > 0:
        parts.append(f"剩余 {total} 处【待填】（" + "、".join(f"{s}: {c}" for s, c in non_zero) + "）")
    if dim_unfilled:
        parts.append("§5“不可混用的维度”尚未填写")
    return False, "；".join(parts)


def card_re(cid: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9-]){re.escape(cid)}(?![A-Za-z0-9-])", re.I)


def subject_card(line: str, states: dict[str, tuple[str, str]]) -> Optional[str]:
    """这一条说的是哪张卡：第一段加粗里最先出现的卡号；没有加粗才看整行。"""
    bold = re.search(r"\*\*(.+?)\*\*", line)
    text = bold.group(1) if bold else line
    hits = [(m.start(), cid) for cid in states for m in [card_re(cid).search(text)] if m]
    return min(hits)[1] if hits else None


def _mask_parens_for_sec4(text: str, states: dict[str, tuple[str, str]]) -> str:
    """屏蔽括号内的依赖/接续说明（如“（依赖 T10）”“（由 T12g 接续）”），保留纯状态括号（如“（✅）”）。"""
    def _repl(m: re.Match[str]) -> str:
        inner = m.group(0)
        if hl.GENERIC_TASK_RE.search(inner) or any(card_re(cid).search(inner) for cid in states):
            return " " * len(inner)
        return "".join(ch if hl.STATE_RE.match(ch) else " " for ch in inner)

    return re.sub(r"（[^（）]*）|\([^()]*\)", _repl, text)


def _sec4_item_groups(body: str, states: dict[str, tuple[str, str]]) -> tuple[str, list[tuple[int, int, list[str]]]]:
    """提取单条 §4 勾选子句中的卡号组 [(start, end, [cid, ...]), ...]。"""
    masked = _mask_parens_for_sec4(body, states)
    bold_spans = [m.span() for m in re.finditer(r"\*\*(.+?)\*\*", masked)]

    def _in_bold(pos: int) -> bool:
        return any(bs <= pos < be for bs, be in bold_spans)

    def _allowed_unbolded(start: int) -> bool:
        prev_seps = [m.end() for m in hl.CLAUSE_SEP_RE.finditer(masked[:start])]
        clause_start = prev_seps[-1] if prev_seps else 0
        prefix_in_clause = masked[clause_start:start]
        if re.fullmatch(r"[\s🟠⬜⏳🟡🔵✅⛔🗄⏸\ufe0f]*", prefix_in_clause):
            return True
        if not bold_spans and re.search(r"[🟠⬜⏳🟡🔵✅⛔🗄⏸]\ufe0f?\s*$", masked[:start]):
            return True
        return False

    raw_hits: list[tuple[int, int, list[str]]] = []
    for m in hl.SLASH_CARDS_RE.finditer(masked):
        s, e = m.span()
        if _in_bold(s) or _allowed_unbolded(s):
            base = m.group(1)
            raw_hits.append((s, e, [f"{base}{ch}" for ch in m.group(2).split("/")]))

    for cid in sorted(states, key=len, reverse=True):
        for m in card_re(cid).finditer(masked):
            s, e = m.span()
            if _in_bold(s) or _allowed_unbolded(s):
                raw_hits.append((s, e, [cid]))

    for m in hl.GENERIC_TASK_RE.finditer(masked):
        s, e = m.span()
        if _in_bold(s) or _allowed_unbolded(s):
            raw_hits.append((s, e, [m.group(0)]))

    raw_hits.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    groups: list[tuple[int, int, list[str]]] = []
    last_e = -1
    for s, e, cids in raw_hits:
        if s >= last_e:
            groups.append((s, e, cids))
            last_e = e
    return masked, groups


def sec4_card_drifts(board_items: list[hl.BoardItem], states: dict[str, tuple[str, str]]) -> list[str]:
    """核对 §4 看板与卡面收口状态（卡号比对不分大小写）：单卡行看行首勾选框；一行多卡时优先看各卡同子句的内联状态符号。"""
    drifts: list[str] = []
    ci_states = {k.upper(): (k, v[0], v[1]) for k, v in states.items()}
    for item in board_items:
        for box_done, body_raw, body_nc in item.sub_items:
            if hl.is_template_task_body(body_raw):
                continue
            masked, groups = _sec4_item_groups(body_nc, states)
            if not groups:
                continue
            if sum(len(g[2]) for g in groups) <= 1:
                raw_cid = groups[0][2][0]
                hit = ci_states.get(raw_cid.upper())
                if hit is not None and box_done != (hit[1] in hl.CLOSED):
                    drifts.append(f"{hit[0]} 卡面 {hit[1]}／§4 {'已勾' if box_done else '未勾'}")
                continue

            for idx, (s, e, cids) in enumerate(groups):
                next_s = groups[idx + 1][0] if idx + 1 < len(groups) else len(masked)
                after = masked[e:next_s]
                if idx + 1 < len(groups):
                    sep = hl.CLAUSE_SEP_RE.search(after)
                    own_after = after[: sep.start()] if sep else after
                else:
                    own_after = after
                mark_m = hl.STATE_RE.search(own_after)
                if not mark_m:
                    prev_e = groups[idx - 1][1] if idx > 0 else 0
                    before = masked[prev_e:s]
                    if idx == 0:
                        own_before = before
                    else:
                        seps = list(hl.CLAUSE_SEP_RE.finditer(before))
                        own_before = before[seps[-1].end() :] if seps else ""
                    mark_m = hl.STATE_RE.search(own_before)

                for raw_cid in cids:
                    hit = ci_states.get(raw_cid.upper())
                    if hit is None:
                        continue
                    canon_cid, card_st, _ = hit
                    if mark_m:
                        inline_st = mark_m.group(0)
                        if (inline_st in hl.CLOSED) != (card_st in hl.CLOSED):
                            drifts.append(f"{canon_cid} 卡面 {card_st}／§4 {inline_st}")
                    elif box_done != (card_st in hl.CLOSED):
                        drifts.append(f"{canon_cid} 卡面 {card_st}／§4 {'已勾' if box_done else '未勾'}")
    return drifts


def card_states(cards: list[Path]) -> dict[str, tuple[str, str]]:
    """卡号 → （“进度回写”节里“状态：”行的状态符号, 文件名），同卡号（忽略大小写）保留首个文件。"""
    states: dict[str, tuple[str, str]] = {}
    seen_upper: set[str] = set()
    for fp in cards:
        mark = hl.parse_card_state(hl.read_utf8(fp))
        if mark:
            cid = hl.extract_card_id(fp.stem)
            cu = cid.upper()
            if cu not in seen_upper:
                seen_upper.add(cu)
                states[cid] = (mark, fp.name)
    return states


_ROOT_INDEX_H1_RE = re.compile(r"(?:课题总索引|多线根索引|多线总索引|项目总索引|根索引)")
_SCOPE_INDEX_RE = re.compile(r"^ {0,3}>(?:[ \t]? {0,3})\*\*Scope[:：][ \t]*index\*\*", re.I)
_SCOPE_LINE_RE = re.compile(r"^ {0,3}>(?:[ \t]? {0,3})\*\*Scope[:：][ \t]*line\*\*", re.I)


def line_checks(
    root: Path,
    cfg: hl.HandoffConfig,
    days: int,
    today: date,
    include_archived: bool = False,
    recent_closed: Optional[int] = None,
) -> None:
    agents = hl.read_utf8(root / "AGENTS.md")
    status = hl.read_utf8(root / "STATUS.md")
    agents_doc = hl.parse_markdown(agents)

    add("H001", "AGENTS.md 存在且非空", len(agents.strip()) > 100, f"{len(agents)} chars" if agents else "missing")
    declared_index = any(
        _SCOPE_INDEX_RE.match(ln)
        for b in agents_doc.blocks
        if b.kind == "paragraph"
        for ln in b.visible_lines(include_code=False)
    )
    declared_line = any(
        _SCOPE_LINE_RE.match(ln)
        for b in agents_doc.blocks
        if b.kind == "paragraph"
        for ln in b.visible_lines(include_code=False)
    )
    legacy_index_h1 = ""
    if not declared_index and not declared_line:
        for b in agents_doc.blocks:
            if b.kind == "heading" and b.level == 1:
                h1_vis = b.non_code_text().strip()
                if _ROOT_INDEX_H1_RE.search(h1_vis):
                    legacy_index_h1 = b.title.strip()
                    break
    if declared_index:
        h002_ok, h002_detail = False, "请改用 --scope index"
    elif legacy_index_h1:
        h002_ok = False
        h002_detail = (
            f"一级标题「{legacy_index_h1[:36]}」疑似老多线根索引且未声明 Scope：line；"
            "请补 > **Scope：index** 并改用 --scope index"
        )
    else:
        h002_ok, h002_detail = True, "line scope"
    add("H002", "线级入口未声明为根索引", h002_ok, h002_detail)

    s3 = hl.extract_sec3_info(agents, today)
    sec3_date = s3.latest_date
    sec3_is_placeholder = s3.is_placeholder
    sec3_missing_msg = s3.missing_msg

    blocks = hl.handoff_blocks(status)
    handoff_date = hl.handoffs_latest_date(blocks, today)

    if handoff_date is not None:
        h003_ok = bool(sec3_date and sec3_date >= handoff_date - timedelta(days=days))
        h003_detail = f"§3 {sec3_date} vs STATUS 最新交接 {handoff_date}" if sec3_date else sec3_missing_msg
    else:
        h003_ok = bool(sec3_date and sec3_date >= today - timedelta(days=days))
        h003_detail = (
            f"§3 {sec3_date} vs today {today}（STATUS 无交接，退回与今天比）"
            if sec3_date
            else sec3_missing_msg
        )
    add("H003", f"§3 日期未落后最新交接超 {days} 天", h003_ok, h003_detail)

    tldr_info = hl.extract_tldr_info(agents, today)
    add(
        "H004",
        "TL;DR 已填（非占位符）",
        not tldr_info.unfilled,
        "已填" if not tldr_info.unfilled else "缺失或仍含占位符",
    )

    h005_ok, h005_detail = check_status_h005(status, today)
    add("H005", "STATUS.md 存在且非模板", h005_ok, h005_detail)

    fb_date, fb_valid, fb_invalid, fb_src = hl.status_fallback_scan(status, today)
    used_fallback = handoff_date is None and fb_date is not None
    status_date = handoff_date or fb_date
    h006_ok = bool(status_date and sec3_date and status_date >= sec3_date)
    if h006_ok:
        if used_fallback:
            h006_detail = f"STATUS {status_date}（来自 {fb_src}兜底，未找到交接段） vs §3 {sec3_date}"
        else:
            h006_detail = f"STATUS {status_date} vs §3 {sec3_date}"
    else:
        if blocks:
            blk_vis = "\n".join(
                hl.non_code_blocks_text(list(hl.parse_markdown(seg).blocks), include_inline_code=False)
                for seg in blocks
            )
            st_valid, st_invalid = hl.scan_dates(blk_vis)
        else:
            st_valid, st_invalid = fb_valid, fb_invalid
        st_future = [d for d in st_valid if d > today]
        if status_date is None and sec3_date is None:
            h006_detail = f"STATUS 未读出有效交接日期，且 {sec3_missing_msg}"
        elif status_date is None:
            if not status.strip():
                h006_detail = f"STATUS.md 不存在或为空（vs §3 {sec3_date}）"
            elif st_future:
                h006_detail = f"STATUS 日期晚于 today（{st_future[0]} > {today}，vs §3 {sec3_date}）"
            elif st_invalid:
                h006_detail = f"STATUS 含非法日历日期「{st_invalid[0]}」（vs §3 {sec3_date}）"
            elif blocks:
                h006_detail = f"STATUS 已识别 {len(blocks)} 段交接但无有效日期（vs §3 {sec3_date}）"
            else:
                h006_detail = f"STATUS 未找到交接段或正文有效日期（vs §3 {sec3_date}）"
        elif sec3_date is None:
            src_note = f"STATUS {status_date}，来自 {fb_src}兜底" if used_fallback else f"STATUS 最新交接 {status_date}"
            h006_detail = f"{sec3_missing_msg}（{src_note}）"
        elif used_fallback:
            h006_detail = f"STATUS 兜底日期（来自 {fb_src}）落后于 §3（{fb_src} {status_date} < §3 {sec3_date}，未找到交接段）"
        else:
            h006_detail = f"STATUS 最新交接日期落后于 §3（STATUS {status_date} < §3 {sec3_date}）"
    add("H006", "STATUS 最新交接日期 >= §3 日期", h006_ok, h006_detail)

    pointers = [root / n for n in ("CLAUDE.md", "GEMINI.md", ".cursorrules", ".github/copilot-instructions.md")]
    if (root / ".cursor" / "rules").is_dir():
        pointers += sorted((root / ".cursor" / "rules").glob("*.mdc"))
    existing = [p for p in pointers if p.is_file()]
    valid = [p.relative_to(root).as_posix() for p in existing if pointer_ok(hl.read_utf8(p))]
    add(
        "H007",
        "薄指针至少一个指向 AGENTS.md",
        not existing or bool(valid),
        ", ".join(valid) if valid else ("未生成薄指针" if not existing else "没有有效指针"),
    )

    board_items = hl.parse_board_items(agents)
    real_board_items = [it for it in board_items if not it.is_template]
    h008_detail = (
        f"{len(real_board_items)} 行任务"
        if real_board_items
        else ("仅含模板占位行，请替换为真实任务" if board_items else "未找到任务行")
    )
    add("H008", "§4 看板存在且有任务行", bool(real_board_items), h008_detail)

    tldr_date = tldr_info.latest_date
    conflict = bool(tldr_date and sec3_date and tldr_date < sec3_date - timedelta(days=1))
    h009_rhs = f"§3 {sec3_date}" if sec3_date else (sec3_missing_msg if sec3_is_placeholder else "§3 None")
    add("H009", "TL;DR 日期与 §3 不矛盾", not conflict, f"TL;DR {tldr_date} vs {h009_rhs}")

    advisories(
        root,
        cfg,
        agents,
        agents_doc,
        s3,
        board_items,
        status,
        blocks,
        today,
        include_archived=include_archived,
        recent_closed=recent_closed,
    )


def _compute_synced_bytes(
    sb_mod: object,
    raw_bytes: bytes,
    span: object,
    tag: str,
    rows: list[object],
    root: Path,
    cfg: hl.HandoffConfig,
    recent_closed: Optional[int] = None,
) -> bytes:
    try:
        return sb_mod.compute_synced_bytes(
            raw_bytes, span, tag, rows, root=root, cfg=cfg, recent_closed=recent_closed
        )  # type: ignore[attr-defined]
    except TypeError as exc:
        if "unexpected keyword argument" not in str(exc):
            raise
        return sb_mod.compute_synced_bytes(raw_bytes, span, tag, rows)  # type: ignore[attr-defined]


def check_script_constants_a002(root: Path, ignore_globs: Sequence[str] = ()) -> tuple[bool, str]:
    """检查 scripts/*.py 多脚本同名常量集合是否一致：只看列表、集合、元组字面量（含单层 {} 字面量），同时识别字符串与数字成员。"""
    const_re = re.compile(
        r"^([A-Z][A-Z0-9_]{2,})\s*=\s*(\{[^{}]*\}|\[[^\[\]]*\]|\([^()]*,[^()]*\))([^\n]*)$",
        re.M,
    )
    seen: dict[str, dict[tuple[str, ...], list[str]]] = {}
    scripts = root / "scripts"
    for fp in sorted(scripts.rglob("*.py")) if scripts.is_dir() else []:
        rel_root = fp.relative_to(root).as_posix()
        rel_scripts = fp.relative_to(scripts).as_posix()
        if ignore_globs and any(
            hl.glob_match_relpath(rel_root, pat) or hl.glob_match_relpath(rel_scripts, pat)
            for pat in ignore_globs
        ):
            continue
        script_text = hl.read_utf8(fp)
        for m in const_re.finditer(script_text):
            cname, cbody = m.group(1), m.group(2)
            full_stmt = m.group(0)
            if re.search(r"#\s*(?:noqa(?:\s*:\s*A002)?|a002\s*:\s*ignore|check_handoff\s*:\s*ignore)\b", full_stmt, re.I):
                continue
            if DISPLAY_CONST_RE.search(cname):
                continue
            quoted = re.findall(r"['\"]([^'\"]+)['\"]", cbody)
            unquoted = re.sub(r"'[^']*'|\"[^\"]*\"", " ", cbody)
            unquoted = re.sub(r"#[^\n]*", " ", unquoted)
            nums = re.findall(r"(?<![A-Za-z0-9_.])-?\d+(?:\.\d+)?(?![A-Za-z0-9_.])", unquoted)
            members = tuple(sorted([*quoted, *nums]))
            if not members:
                continue
            if all(HEX_COLOR_RE.match(x) for x in members):
                continue
            if cbody.lstrip().startswith("{") and ":" in cbody:
                dict_vals = re.findall(r":\s*['\"]([^'\"]+)['\"]", cbody)
                if dict_vals and len(dict_vals) == cbody.count(":") and all(HEX_COLOR_RE.match(v) for v in dict_vals):
                    continue
            rel_name = fp.relative_to(scripts).as_posix()
            seen.setdefault(cname, {}).setdefault(members, []).append(rel_name)
    drift_consts = [f"{name}: {list(v.values())}" for name, v in seen.items() if len(v) > 1]
    return not drift_consts, "; ".join(drift_consts)


def advisories(
    root: Path,
    cfg: hl.HandoffConfig,
    agents: str,
    agents_doc: hl.ParsedDoc,
    s3: hl.Sec3Info,
    board_items: list[hl.BoardItem],
    status: str,
    blocks: list[str],
    today: date,
    include_archived: bool = False,
    recent_closed: Optional[int] = None,
) -> None:
    registry = "决策登记表" in agents or "决策登记表" in status or (root / cfg.docs_dir / "决策登记表.md").is_file()
    add("A001", "决策登记表存在", registry, "" if registry else "具约束力的决策应收口到一张可 grep 的表", True)

    a002_ok, a002_detail = check_script_constants_a002(root, cfg.a002_ignore_globs)
    add("A002", "多脚本同名常量集合一致", a002_ok, a002_detail, True)

    def _disk_byte_size(fp: Path) -> int:
        try:
            return fp.stat().st_size if fp.is_file() else 0
        except OSError:
            return 0

    index_path = root / cfg.index_file
    index = hl.read_utf8(index_path)
    index_disp = Path(cfg.index_file).name
    agents_sz = _disk_byte_size(root / "AGENTS.md")
    status_sz = _disk_byte_size(root / "STATUS.md")
    index_sz = _disk_byte_size(index_path)
    key_nums_path = root / cfg.docs_dir / "关键数字.md"
    env_pitfalls_path = root / cfg.docs_dir / "环境坑.md"
    key_nums_sz = _disk_byte_size(key_nums_path)
    env_pitfalls_sz = _disk_byte_size(env_pitfalls_path)

    hard_items: list[str] = []
    soft_items: list[str] = []
    a003_hints: list[str] = []

    if agents_sz > 25_000:
        hard_items.append(f"AGENTS.md {agents_sz}B（硬线 25,000B）")
        a003_hints.append(
            "AGENTS 超限多半在 §3.5 决策登记表，可跑 python scripts/archive_status.py --archive-decisions 归档 SUPERSEDED 旧行，"
            "并按决策表规矩把全文原样迁到 文档/决策记录/决策登记表_全文.md、§3.5 改短行索引"
            "（若在 §3 快照超 5 条，也可跑 archive_status.py 归档 §3 旧条）"
        )
    elif agents_sz > 15_000:
        soft_items.append(f"AGENTS.md {agents_sz}B（软线 15,000B）")
        a003_hints.append(
            "AGENTS 已超 15KB 软预警线（硬红线 25KB），建议精简 §3 或按需迁出 §3.5 至 文档/决策记录/决策登记表_全文.md"
        )

    if status_sz > 40_000:
        hard_items.append(f"STATUS.md {status_sz}B（硬线 40,000B）")
        a003_hints.append(
            "STATUS 超限可运行 python scripts/archive_status.py 归档旧交接段"
            "（原样移到 文档/STATUS_归档_至<日期>.md，入口留一行 > 引用，不要写成带日期的标题）"
        )
    elif status_sz > 15_000:
        soft_items.append(f"STATUS.md {status_sz}B（软线 15,000B）")
        a003_hints.append(
            "STATUS 已超 15KB 软预警线（硬红线 40KB），建议运行 python scripts/archive_status.py 归档旧交接段"
        )

    if index_sz > 10_000:
        soft_items.append(f"{index_disp} {index_sz}B（软线 10,000B）")
        if index_sz > 15_000:
            a003_hints.append(
                "任务卡索引超限请精简表内细节（细节留各卡或运行 archive_status.py --archive-cards 与 sync_board.py --recent-closed 归档已收口旧批）"
            )
        else:
            a003_hints.append("任务卡索引已超 10KB 软预警线，建议精简表内细节或按需归档已收口旧批")

    ref_over: list[str] = []
    if key_nums_sz > 20_000:
        ref_over.append(f"{cfg.docs_dir}/关键数字.md {key_nums_sz}B（软线 20,000B）")
    if env_pitfalls_sz > 20_000:
        ref_over.append(f"{cfg.docs_dir}/环境坑.md {env_pitfalls_sz}B（软线 20,000B）")
    if ref_over:
        soft_items.extend(ref_over)
        a003_hints.append(
            "权威参考表已超 20KB 软预警线，建议按冷热分片（热表仅留 ACTIVE 权威条目，历史批次迁入归档分片）并清理过时条目"
        )

    a003_parts: list[str] = []
    if hard_items:
        a003_parts.append("硬超限：" + ", ".join(hard_items))
    if soft_items:
        a003_parts.append("软预警：" + ", ".join(soft_items))
    a003_parts.extend(a003_hints)
    if hard_items and not cfg.a003_strict:
        a003_parts.append("（handoff_config.json 已设 a003_strict=false，硬超限已降级为 WARN）")

    a003_ok = not hard_items and not soft_items
    a003_advisory = (not hard_items) or (not cfg.a003_strict)
    add(
        "A003",
        "入口、索引与权威表体积分级门控（硬线 AGENTS ≤25KB / STATUS ≤40KB；软线 15KB / 索引 10KB / 参考表 20KB）",
        a003_ok,
        "；".join(a003_parts) if a003_parts else "",
        a003_advisory,
    )

    real_board_items = [it for it in board_items if not it.is_template]
    tpl_box_cnt = len(board_items) - len(real_board_items)
    checked = sum(1 for it in real_board_items if it.checked)
    unchecked = len(real_board_items) - checked
    a004_ok = checked > 0 or (not real_board_items and not tpl_box_cnt)
    a004_detail = f"{checked} 勾 / {unchecked} 未勾" + (f"（忽略 {tpl_box_cnt} 行模板占位）" if tpl_box_cnt else "")
    add("A004", "§4 看板至少勾了一项", a004_ok, a004_detail, True)

    cards_dir = root / cfg.cards_dir
    cards_dir_exists = cards_dir.is_dir()
    cards_dir_resolved = cards_dir.resolve()
    archived_dir_resolved = (root / cfg.archived_cards_dir).resolve()
    archived_is_ancestor_of_cards = archived_dir_resolved in cards_dir_resolved.parents
    archived_cards = hl.list_archived_cards(root, cfg)

    raw_cards_all = sorted(cards_dir.glob("*.md")) if cards_dir_exists else []
    raw_cards: list[Path] = []
    for fp in raw_cards_all:
        if fp.name == hl.ARCHIVED_INDEX_FILENAME:
            continue
        fp_res = fp.resolve()
        if not archived_is_ancestor_of_cards and (
            fp_res == archived_dir_resolved
            or fp_res.parent == archived_dir_resolved
            or archived_dir_resolved in fp_res.parents
        ):
            continue
        raw_cards.append(fp)
    misplaced_reviews = [fp for fp in raw_cards if "复核" in fp.stem]
    cards = [fp for fp in raw_cards if "复核" not in fp.stem]
    if include_archived:
        scan_cards: list[Path] = []
        seen_scan: set[Path] = set()
        for fp in [*cards, *archived_cards]:
            fp_res = fp.resolve()
            if fp_res not in seen_scan:
                seen_scan.add(fp_res)
                scan_cards.append(fp)
    else:
        scan_cards = list(cards)

    active_cards: list[tuple[Path, str]] = []
    unparsed_cards: list[str] = []
    lacking: list[str] = []
    unfenced: list[str] = []
    closed_cnt = 0
    paused_cnt = 0
    for fp in scan_cards:
        text = hl.read_utf8(fp)
        st_mark = hl.parse_card_state(text)
        if st_mark is None:
            unparsed_cards.append(fp.name)
        elif st_mark in hl.CLOSED:
            closed_cnt += 1
            continue
        elif st_mark in hl.PAUSED:
            paused_cnt += 1
            continue
        active_cards.append((fp, text))
        hdr = hl.parse_card_header(text, fp.stem)
        heads = hl.extract_prompt_headings(text)
        has_exec = any("执行" in h for h in heads)
        has_rev = any("复核" in h for h in heads)
        if hdr.duplicate_fields:
            needs_rev = True
        elif hdr.review_requirement in ("独立", "跨家族"):
            needs_rev = True
        elif hdr.review_requirement and hdr.review_requirement not in hl.VALID_REVIEW_REQUIREMENTS:
            needs_rev = True
        elif hdr.review_requirement == "可选" and hdr.artifact_type not in (A017_CROSS_ENUM | A017_INDEP_ENUM):
            needs_rev = False
        else:
            needs_rev = hdr.artifact_type not in hl.SELF_CHECK_OK_TYPES
        if not has_exec or (needs_rev and not has_rev):
            lacking.append(fp.name)
        missing_fence_titles = hl.find_prompt_sections_without_fence(text)
        if missing_fence_titles:
            titles_str = "、".join(missing_fence_titles[:3]) + ("…" if len(missing_fence_titles) > 3 else "")
            unfenced.append(f"{fp.name}（{titles_str}）")
    skip_parts: list[str] = []
    if closed_cnt:
        skip_parts.append(f"{closed_cnt} 张收口/作废")
    if paused_cnt:
        skip_parts.append(f"{paused_cnt} 张暂缓")
    skip_clause = f"（跳过 {'、'.join(skip_parts)}）" if skip_parts else ""
    unparsed_note = (
        f"（其中状态行无法解析、暂按在用卡检查：{'、'.join(unparsed_cards[:5])}）"
        if unparsed_cards
        else ""
    )
    empty_cards_note = (
        f"0 张活跃卡（另有 {len(archived_cards)} 张已归档卡，默认跳过）"
        if archived_cards
        else "无任务卡（未检查）"
    )
    skip_note = (
        f"{len(active_cards)} 张在用卡{skip_clause}{unparsed_note}"
        if skip_parts
        else (f"{len(active_cards)} 张卡{unparsed_note}" if scan_cards else empty_cards_note)
    )
    a005_ok = not lacking and not unfenced
    a005_issue_parts: list[str] = []
    if lacking:
        a005_issue_parts.append(
            f"{len(lacking)} 张缺："
            + "、".join(lacking[:5])
            + ("…" if len(lacking) > 5 else "")
        )
    if unfenced:
        a005_issue_parts.append(
            f"{len(unfenced)} 张提示词缺闭合非空围栏："
            + "；".join(unfenced[:5])
            + ("…" if len(unfenced) > 5 else "")
        )
    add(
        "A005",
        "在用卡提示词齐备且含闭合非空围栏（格式整理/数据与出图或复核要求：可选可单段执行，其余含执行与复核）",
        a005_ok,
        (
            "；".join(a005_issue_parts)
            + unparsed_note
            + "；一个任务一张卡，需复核的卡把复核写在同一张卡里，且每段提示词正文须含闭合非空围栏代码块（格式整理/数据与出图或复核要求：可选可只留执行提示词；已收口 ✅、作废 🗄️ 与暂缓 ⏸️ 卡不查）"
        )
        if not a005_ok
        else skip_note,
        True,
    )

    bloated = []
    for fp, text in active_cards:
        size = len(text.encode("utf-8"))
        prompts = len(hl.extract_prompt_headings(text))
        if size > 15_000:
            bloated.append(f"{fp.name}（{size // 1000}KB，{prompts} 段提示词；最大三节：{hl.top_card_sections(text)}）")
        elif prompts > 3:
            bloated.append(f"{fp.name}（{size // 1000}KB，{prompts} 段提示词）")
    add(
        "A006",
        "任务卡 ≤15KB、提示词段 ≤3",
        not bloated,
        (
            f"{len(bloated)} 张在用卡超限{skip_clause}{unparsed_note}："
            + "；".join(bloated[:6])
            + ("…" if len(bloated) > 6 else "")
            + "；超限部分该挪到 STATUS 或开新卡，就地改并删用过的提示词（见 任务卡_README.md 卡面规矩）"
        )
        if bloated
        else skip_note,
        True,
    )

    active_dir_states = card_states(cards)
    archived_states = card_states(archived_cards)
    states = card_states(scan_cards)
    by_cid_files: dict[str, list[str]] = {}
    by_cid_disp: dict[str, str] = {}
    for fp in scan_cards:
        cid = hl.extract_card_id(fp.stem)
        cu = cid.upper()
        by_cid_disp.setdefault(cu, cid)
        by_cid_files.setdefault(cu, []).append(fp.name)
    dup_card_issues = [
        f"卡号重复（{by_cid_disp[cu]}）：{'、'.join(fnames)}"
        for cu, fnames in by_cid_files.items()
        if len(fnames) > 1
    ]

    try:
        import sync_board as _sb
    except ImportError as _sb_exc:
        if getattr(_sb_exc, "name", None) in (None, "sync_board"):
            _sb = None  # type: ignore[assignment]
        else:
            raise

    agents_fp = root / "AGENTS.md"
    index_fp = root / cfg.index_file
    agents_raw = agents_fp.read_bytes() if agents_fp.is_file() else b""
    index_raw = index_fp.read_bytes() if index_fp.is_file() else b""

    drift: list[str] = []
    used_sync_board = False
    if _sb is not None:
        board_span = _sb.find_marker_span_bytes(agents_raw, "board") if agents_raw else _sb.MarkerSpan(state="missing")
        cards_span = _sb.find_marker_span_bytes(index_raw, "cards") if index_raw else _sb.MarkerSpan(state="missing")
        if board_span.state != "missing" or cards_span.state != "missing":
            used_sync_board = True
            sb_rows, sb_dups, _ = _sb.collect_cards(root, cfg)
            for d_msg in sb_dups:
                if d_msg not in dup_card_issues:
                    dup_card_issues.append(d_msg)
        else:
            sb_rows = []
    else:
        board_span = None
        cards_span = None
        sb_rows = []
        if re.search(r"<!--\s*(?:board|cards):(?:start|end)\s*-->", agents + "\n" + index):
            drift.append("检测到看板标记但未找到 sync_board.py（请将 sync_board.py 一起复制到 scripts/）")

    # 1) 任务卡索引：有 cards 标记时调用 sync_board --check 逻辑；无标记时沿用 0.4.2 行为
    effective_recent = recent_closed if recent_closed is not None else cfg.board_recent_closed
    has_syncable_cards = bool(sb_rows) or bool(effective_recent > 0 and archived_cards)
    if cards_span is not None and cards_span.state != "missing":
        if cards_span.state == "malformed":
            drift.append(f"{index_disp} 标记错误：{cards_span.detail}")
        else:
            hdr_ok, hdr_err = _sb.validate_cards_marker_region(index_raw, cards_span)
            if not hdr_ok:
                drift.append(f"{index_disp} {hdr_err}")
            elif has_syncable_cards and _compute_synced_bytes(_sb, index_raw, cards_span, "cards", sb_rows, root, cfg, recent_closed=recent_closed) != index_raw:
                drift.append(f"{index_disp} cards 标记区与卡面不一致（请运行 python scripts/sync_board.py）")
    else:
        idx_doc = hl.parse_markdown(index)
        for b in idx_doc.blocks:
            if b.kind != "table_row" or b.is_separator:
                continue
            row_raw = b.lines[0]
            cells = [c.strip(" *`") for c in b.cells]
            for cid, (state, name) in states.items():
                mark = hl.STATE_RE.search("|".join(cells[1:]))
                if (
                    (cells[0].upper() == cid.upper() or name.lower() in row_raw.lower())
                    and mark
                    and (mark.group(0) in hl.CLOSED) != (state in hl.CLOSED)
                ):
                    drift.append(f"{cid} 卡面 {state}／索引 {mark.group(0)}")

    # 2) AGENTS.md §4：有 board 标记时调用 sync_board --check 逻辑；无标记时沿用 0.4.2 行为
    if board_span is not None and board_span.state != "missing":
        if board_span.state == "malformed":
            drift.append(f"AGENTS.md 标记错误：{board_span.detail}")
        else:
            b_ok, b_err = _sb.validate_board_marker_region(agents_raw, board_span)
            if not b_ok:
                drift.append(f"AGENTS.md {b_err}")
            elif has_syncable_cards and _compute_synced_bytes(_sb, agents_raw, board_span, "board", sb_rows, root, cfg, recent_closed=recent_closed) != agents_raw:
                drift.append("AGENTS.md §4 board 标记区与卡面不一致（请运行 python scripts/sync_board.py）")
    else:
        drift.extend(sec4_card_drifts(board_items, states))

    a007_issues: list[str] = []
    if dup_card_issues:
        a007_issues.extend(dup_card_issues)
    if unparsed_cards:
        a007_issues.append(
            "状态行无法解析：" + "、".join(unparsed_cards[:5]) + ("…" if len(unparsed_cards) > 5 else "")
        )
    if drift:
        a007_issues.append("；".join(drift[:6]) + ("…" if len(drift) > 6 else ""))
    a007_title = (
        "卡面状态与 §4 看板、任务卡索引一致（sync_board 标记比对）"
        if used_sync_board
        else "卡面状态与 §4 看板、任务卡索引一致（只比收口与否）"
    )
    add(
        "A007",
        a007_title,
        not a007_issues,
        ("；".join(a007_issues) + "；对不上以卡面为准，主控收口时同步 §4 与索引")
        if a007_issues
        else (f"{len(states)} 张卡有“进度回写”" if scan_cards else empty_cards_note),
        True,
    )

    sec3_blocks = hl.extract_section_blocks(agents_doc, "3", {"现在在哪", "Where We Are Now"})
    non_ptr_entries = [
        blk_lines
        for _, blk_lines in s3.entries
        if blk_lines and not re.match(r"^[-*+]\s+`?→", blk_lines[0])
    ]
    sec3_vis_lines = [
        ln
        for b in sec3_blocks[1:]
        if b.kind not in ("fenced_code", "indented_code", "html_comment", "html_raw")
        for ln in b.visible_lines(include_code=True)
    ]
    stale = sorted(
        {
            cid
            for ln in sec3_vis_lines
            if re.search(r"待审查|待复核|待收口|已交回|🟡|🔵", ln)
            for cid in [subject_card(ln, states)]
            if cid and states[cid][0] in hl.CLOSED
        }
    )
    add(
        "A008",
        "§3 ≤5 条、不挂已收口卡的“待审查”",
        len(non_ptr_entries) <= 5 and not stale,
        f"§3 {len(non_ptr_entries)} 条"
        + (f"；卡面已收口仍挂待审查：{'、'.join(stale)}" if stale else "")
        + ("；§3 只留 1–5 条累计快照，旧条移到归档" if len(non_ptr_entries) > 5 or stale else ""),
        True,
    )

    long_rows = []
    for fp, text in active_cards:
        for label, n_chars, _ in hl.extract_card_progress_rows(text):
            if n_chars > 400:
                long_rows.append(f"{fp.name}「{label}」行 {n_chars} 字")
    add(
        "A009",
        "“进度回写”每行 ≤400 字",
        not long_rows,
        (
            "；".join(long_rows[:4])
            + ("…" if len(long_rows) > 4 else "")
            + skip_clause
            + unparsed_note
            + "；一句话结果之外的细节写进 STATUS 或结果说明"
        )
        if long_rows
        else skip_note,
        True,
    )

    sizes = [len("\n".join(e).strip()) for e in non_ptr_entries]
    wordy = [
        f"第 {i} 条（{e[0].lstrip('-*+ ')[:14]}…）{n} 字"
        for i, (e, n) in enumerate(zip(non_ptr_entries, sizes), 1)
        if n > 600
    ]
    add(
        "A010",
        "§3 每条 ≤600 字",
        not wordy,
        (
            "；".join(wordy[:4])
            + ("…" if len(wordy) > 4 else "")
            + "；细节写进 STATUS，§3 只留累计快照；不要往 §3 追加执行方交回长段"
        )
        if wordy
        else "",
        True,
    )

    max_handoff_chars = cfg.handoff_max_chars
    if not blocks:
        add(
            "A011",
            f"STATUS 最近 5 段交接 ≤{max_handoff_chars} 字且四节齐",
            False,
            "未找到交接段（仅认 ## 或 ### 标题，#### 及更深标题不算；须含 Handoff/交接，或以日期 / T<卡号>+日期 开头；“交回说明”等不算交接）",
            True,
        )
    else:
        d_first = hl.block_latest_date(blocks[0], today)
        d_last = hl.block_latest_date(blocks[-1], today)
        rev_order = bool(d_first and d_last and d_first > d_last)
        recent_blocks = blocks[:5] if rev_order else blocks[-5:]
        bad_segs: list[str] = []
        for seg in recent_blocks:
            seg_doc = hl.parse_markdown(seg)
            seg_title = (
                seg_doc.blocks[0].title[:36]
                if seg_doc.blocks and seg_doc.blocks[0].kind == "heading"
                else seg.splitlines()[0].lstrip("#").strip()[:36]
            )
            seg_len = len(seg.strip())
            missing_secs = hl.missing_handoff_sections(seg)
            if seg_len > max_handoff_chars or missing_secs:
                seg_issues = [f"{seg_len} 字" + (f"（超 {max_handoff_chars} 字）" if seg_len > max_handoff_chars else "")]
                if missing_secs:
                    seg_issues.append("缺节：" + "、".join(missing_secs))
                bad_segs.append(f"「{seg_title}」" + "，".join(seg_issues))
        latest_seg = recent_blocks[0] if rev_order else recent_blocks[-1]
        latest_len = len(latest_seg.strip())
        a011_ok = not bad_segs
        if a011_ok:
            a011_detail = f"最近 {len(recent_blocks)} 段均合规（最新 {latest_len} 字，四节齐）"
        else:
            a011_detail = (
                f"最近 {len(recent_blocks)} 段中 {len(bad_segs)} 段不合规："
                + "；".join(bad_segs)
                + f"；须含“改了什么 / 怎么验证的 / 没做什么 / 不确定处”四节且 ≤{max_handoff_chars} 字"
            )
        add("A011", f"STATUS 最近 5 段交接 ≤{max_handoff_chars} 字且四节齐", a011_ok, a011_detail, True)

    review_files = collect_review_files(root, cfg, include_archived=include_archived)
    checked_reviews: list[Path] = []
    skipped_reviews = 0
    bad_reviews: list[str] = []
    if include_archived:
        a012_skip_states = active_dir_states
    else:
        a012_skip_states = dict(states)
        seen_a012 = {k.upper() for k in a012_skip_states}
        for cid, val in archived_states.items():
            if cid.upper() not in seen_a012:
                a012_skip_states[cid] = val
                seen_a012.add(cid.upper())
    for fp in review_files:
        fp_res = fp.resolve()
        in_archived_dir = (
            fp_res.parent == archived_dir_resolved or archived_dir_resolved in fp_res.parents
        )
        if not (include_archived and in_archived_dir):
            rcid = review_card_id(fp, a012_skip_states)
            if rcid is not None and a012_skip_states[rcid][0] in hl.CLOSED:
                skipped_reviews += 1
                continue
        checked_reviews.append(fp)
        non_empty = [ln.strip() for ln in hl.read_utf8(fp).splitlines() if ln.strip()]
        if not non_empty or non_empty[-1] not in ("PASS", "NEEDS_FIX"):
            bad_reviews.append(fp.name)
    if not review_files:
        a012_ok_detail = "暂无复核报告"
    elif skipped_reviews:
        a012_ok_detail = f"{len(checked_reviews)} 份复核报告（跳过 {skipped_reviews} 份收口/作废卡报告）"
    else:
        a012_ok_detail = f"{len(checked_reviews)} 份复核报告"
    add(
        "A012",
        "复核报告末尾有单独一行 PASS 或 NEEDS_FIX",
        not bad_reviews,
        (
            f"{len(bad_reviews)} 份缺结论行"
            + (f"（已跳过 {skipped_reviews} 份收口/作废卡报告）" if skipped_reviews else "")
            + "："
            + "、".join(bad_reviews[:5])
            + ("…" if len(bad_reviews) > 5 else "")
            + "；复核报告末尾须单独一行只写 PASS 或 NEEDS_FIX"
        )
        if bad_reviews
        else a012_ok_detail,
        True,
    )

    a013_ok, a013_detail = check_decision_chain_a013(agents)
    add("A013", "§3.5 决策登记表无重复 ID 且取代链自洽", a013_ok, a013_detail, True)

    a014_ok, a014_detail = check_agents_placeholders_a014(agents)
    add("A014", "AGENTS.md 无遗留【待填】且“不可混用的维度”已填", a014_ok, a014_detail, True)

    misplaced_note = (
        f"；复核报告放错目录：{'、'.join(p.name for p in misplaced_reviews[:5])}"
        + ("…" if len(misplaced_reviews) > 5 else "")
        + f"（文件名含“复核”不当任务卡查，请移出 {cfg.cards_dir}/）"
        if misplaced_reviews
        else ""
    )
    if not cards_dir_exists:
        a015_ok, a015_detail = False, f"未找到 {cfg.cards_dir}/ 目录，卡类检查（A005—A009）均未执行"
    elif not cards and archived_cards:
        if misplaced_reviews:
            a015_ok = False
            a015_detail = f"0 张活跃卡（另有 {len(archived_cards)} 张已归档卡）{misplaced_note}"
        else:
            a015_ok = True
            a015_detail = f"0 张活跃卡（另有 {len(archived_cards)} 张已归档卡）"
    elif not cards:
        a015_ok, a015_detail = False, f"{cfg.cards_dir}/ 下有 0 张任务卡，卡类检查（A005—A009）均未执行{misplaced_note}"
    elif misplaced_reviews:
        a015_ok, a015_detail = False, f"{len(cards)} 张任务卡{misplaced_note}"
    elif archived_cards:
        a015_ok, a015_detail = True, f"{len(cards)} 张任务卡（另有 {len(archived_cards)} 张已归档卡）"
    else:
        a015_ok, a015_detail = True, f"{len(cards)} 张任务卡"
    add("A015", "任务卡目录存在且非空", a015_ok, a015_detail, True)

    rules_rel = f"{cfg.docs_dir}/{hl.RULES_FILENAME}"
    rules_fp = root / cfg.docs_dir / hl.RULES_FILENAME
    a016_ok, a016_detail = hl.verify_rules_file(rules_fp, __version__, display_path=rules_rel)
    if rules_fp.is_file() and hl.has_legacy_rules_table_in_index(index):
        residual_msg = (
            f"{index_disp} 中仍残留旧“谁改卡面哪里”规矩表，请主控人工移至 "
            f"{cfg.docs_dir}/_作废/卡面规矩_旧.md 并只留一行指向 `{rules_rel}` 的指针"
        )
        if a016_ok:
            a016_ok = False
            a016_detail = f"{a016_detail}；但 {residual_msg}"
        else:
            a016_detail = f"{a016_detail}；且 {residual_msg}"
    add("A016", "协作规矩文件存在、版本匹配且未被改动", a016_ok, a016_detail, True)

    a017_hard_issues: list[str] = []
    a017_warn_issues: list[str] = []
    typed_closed_cnt = 0
    for fp in scan_cards:
        text = hl.read_utf8(fp)
        st_mark = hl.parse_card_state(text)
        if st_mark != "✅":
            continue
        hdr = hl.parse_card_header(text, fp.stem)
        in_scope, need_cross, type_label, is_structured = classify_card_a017_detailed(text, hdr)
        snap = hl.parse_member_snapshot_families(text, root, custom_families=cfg.custom_families)
        invalid_rev_req = bool(hdr.review_requirement and hdr.review_requirement not in hl.VALID_REVIEW_REQUIREMENTS)
        has_dup_hdr = bool(hdr.duplicate_fields)
        if not in_scope and not snap.has_snapshot and not invalid_rev_req and not has_dup_hdr:
            continue

        typed_closed_cnt += 1
        cid_label = hdr.card_id or fp.stem
        type_disp = (type_label[:24] + "…") if len(type_label) > 24 else (type_label or "成员快照")
        if has_dup_hdr:
            a017_hard_issues.append(
                f"{cid_label} 卡头重复声明受控字段（{'、'.join(hdr.duplicate_fields)}），每项仅允许出现一次"
            )
        if invalid_rev_req:
            a017_hard_issues.append(
                f"{cid_label} 复核要求「{hdr.review_requirement}」不在受控枚举（可选｜独立｜跨家族）内，请修正拼写"
            )
        exec_fams = hl.extract_card_role_families(text, "executor", custom_families=cfg.custom_families)
        rev_fams = hl.extract_card_role_families(text, "reviewer", custom_families=cfg.custom_families)
        effective_exec_fams = set(exec_fams)
        exec_unknown_reported = False

        if snap.has_snapshot:
            if snap.errors:
                a017_hard_issues.append(f"{cid_label}（{type_disp}）成员快照校验失败：{'；'.join(snap.errors)}")
            if "UNKNOWN" in exec_fams:
                a017_hard_issues.append(f"{cid_label}（{type_disp}）执行方家族含 UNKNOWN（不算通过）")
                exec_unknown_reported = True
            valid_ev = snap.evidence_fams - {"UNKNOWN"}
            effective_exec_fams |= valid_ev
            if valid_ev:
                missing_fams = valid_ev - exec_fams
                if missing_fams:
                    bad_members = [
                        f"{m_name}({m_model}->{m_fam})"
                        for m_name, m_model, m_fam in snap.member_records
                        if m_fam in missing_fams
                    ]
                    mem_txt = "、".join(bad_members[:4]) + ("…" if len(bad_members) > 4 else "")
                    a017_hard_issues.append(
                        f"{cid_label}（{type_disp}）执行方家族漏报成员快照家族（漏报：{'+'.join(sorted(missing_fams))}；涉及成员：{mem_txt}）"
                    )

        if in_scope:
            target_bucket = a017_hard_issues if is_structured else a017_warn_issues
            nlp_hint = "" if is_structured else "（自然语言探测仅提示；如需硬阻断请在卡头标 复核要求：跨家族/独立）"
            if not rev_fams:
                a017_warn_issues.append(f"{cid_label}（{type_disp}）复核方家族为空")
            else:
                if "UNKNOWN" in rev_fams:
                    target_bucket.append(f"{cid_label}（{type_disp}）复核方家族含 UNKNOWN（不算通过）{nlp_hint}")
                incomplete_rev_rows = hl.find_incomplete_reviewer_rows(text, custom_families=cfg.custom_families)
                if incomplete_rev_rows:
                    if is_structured and need_cross:
                        a017_hard_issues.append(
                            f"{cid_label}（{type_disp}）多行复核存在已填但家族为空的行（{'、'.join(incomplete_rev_rows)}），无法核验跨家族复核"
                        )
                    else:
                        a017_warn_issues.append(
                            f"{cid_label}（{type_disp}）多行复核存在已填但家族为空的行（{'、'.join(incomplete_rev_rows)}）{nlp_hint}"
                        )
            if "UNKNOWN" in exec_fams and not exec_unknown_reported:
                target_bucket.append(f"{cid_label}（{type_disp}）执行方家族含 UNKNOWN（不算通过）{nlp_hint}")
                exec_unknown_reported = True
            if need_cross:
                valid_exec = effective_exec_fams - {"UNKNOWN"}
                valid_rev = rev_fams - {"UNKNOWN"}
                if not valid_exec and not exec_unknown_reported:
                    a017_warn_issues.append(f"{cid_label}（{type_disp}）执行方家族为空，无法核验跨家族复核")
                elif valid_rev and valid_exec:
                    overlap = valid_rev & valid_exec
                    if overlap:
                        target_bucket.append(
                            f"{cid_label}（{type_disp}）复核方与执行方同家族（重叠：{'+'.join(sorted(overlap))}），须跨模型家族独立复核{nlp_hint}"
                        )
    a017_issues = [*a017_hard_issues, *a017_warn_issues]
    a017_advisory = not bool(a017_hard_issues)
    add(
        "A017",
        "受检已收口卡复核方家族、跨家族集合互斥与可选成员快照合规",
        not a017_issues,
        ("；".join(a017_issues[:6]) + ("…" if len(a017_issues) > 6 else ""))
        if a017_issues
        else (f"{typed_closed_cnt} 张受检已收口卡合规" if typed_closed_cnt else "暂无受检已收口卡"),
        a017_advisory,
    )

    missing_tables = [
        f"{cfg.docs_dir}/{fn}"
        for fn in ("关键数字.md", "对外名称对照.md")
        if not (root / cfg.docs_dir / fn).is_file()
    ]
    add(
        "A018",
        "关键数字表与对外名称对照表存在",
        not missing_tables,
        ("缺少 " + "、".join(missing_tables) + "（可从技能 assets/ 复制模板）")
        if missing_tables
        else "关键数字.md、对外名称对照.md 均存在",
        True,
    )

    pending_drops = hl.list_pending_cloud_drops(root, cfg)
    applied_drops = hl.list_applied_cloud_drops(root, cfg)
    bad_exec_targets: list[str] = []
    for fp, text in active_cards:
        hdr = hl.parse_card_header(text, fp.stem)
        cid_lbl = hdr.card_id or fp.stem
        if "运行载体" in hdr.duplicate_fields:
            bad_exec_targets.append(f"{cid_lbl} 卡头重复声明「运行载体」，每张卡仅允许出现一次")
        if hdr.execution_target and hdr.execution_target not in hl.VALID_EXECUTION_TARGETS:
            bad_exec_targets.append(
                f"{cid_lbl} 运行载体「{hdr.execution_target}」不在受控枚举（本地｜云端沙箱｜双端）内"
            )
    a019_issues: list[str] = []
    if pending_drops:
        names = "、".join(p.name for p in pending_drops[:4]) + ("…" if len(pending_drops) > 4 else "")
        a019_issues.append(
            f"{cfg.cloud_drop_dir}/ 下有 {len(pending_drops)} 个待合入云端投递包（{names}），"
            "请运行 python scripts/cloud_drop.py status 查看并执行 python scripts/cloud_drop.py apply 合入"
        )
    if bad_exec_targets:
        a019_issues.extend(bad_exec_targets[:4])
    a019_ok_detail = (
        f"无待合入云端投递包（已合入归档 {len(applied_drops)} 个）"
        if applied_drops
        else "无待合入云端投递包"
    )
    add(
        "A019",
        "云端投递箱无待合入任务包且运行载体标注合规",
        not a019_issues,
        "；".join(a019_issues) if a019_issues else a019_ok_detail,
        True,
    )


def index_checks(root: Path) -> None:
    text = hl.read_utf8(root / "AGENTS.md")
    doc = hl.parse_markdown(text)
    add("I001", "根 AGENTS.md 存在", bool(text.strip()))
    has_scope_idx = any(
        _SCOPE_INDEX_RE.match(ln)
        for b in doc.blocks
        if b.kind == "paragraph"
        for ln in b.visible_lines(include_code=False)
    )
    declared = has_scope_idx or bool(
        re.search(r"根索引|课题总索引|本文件只是索引|root\s+index", text, re.I)
        and not hl.find_section_range(doc, "3", {"现在在哪"})
    )
    add("I002", "根 AGENTS.md 声明为索引", declared, "" if declared else "缺少 Scope: index 标记，或混入了线级 §3")
    paths = sorted(
        {
            p.replace("\\", "/")
            for b in doc.blocks
            if b.kind not in ("fenced_code", "html_raw")
            for p in re.findall(r"([\w.\-一-鿿/\\]+/AGENTS\.md)", b.raw_text)
        }
    )
    missing = [p for p in paths if not (root / p).is_file()]
    add(
        "I003",
        "列出的线级 AGENTS.md 都存在",
        bool(paths) and not missing,
        ("missing: " + ", ".join(missing)) if missing else f"{len(paths)} 条线" if paths else "没列出线级入口",
    )


def role_checks(root: Path, cfg: hl.HandoffConfig, role: str, card_arg: Optional[str], today: date) -> None:
    """Checks for --role executor / reviewer: never reads or checks AGENTS.md."""
    status = hl.read_utf8(root / "STATUS.md")
    h005_ok, h005_detail = check_status_h005(status, today)
    add("H005", "STATUS.md 存在且非模板", h005_ok, h005_detail, False)

    max_handoff_chars = cfg.handoff_max_chars
    blocks = hl.handoff_blocks(status)
    if not blocks:
        add(
            "A011",
            f"STATUS 最近交接段 ≤{max_handoff_chars} 字且四节齐",
            False,
            "未找到交接段（仅认 ## 或 ### 标题，#### 及更深标题不算；须含 Handoff/交接，或以日期 / T<卡号>+日期 开头；“交回说明”等不算交接）",
            False,
        )
    else:
        d_first = hl.block_latest_date(blocks[0], today)
        d_last = hl.block_latest_date(blocks[-1], today)
        rev_order = bool(d_first and d_last and d_first > d_last)
        latest_seg = blocks[0] if rev_order else blocks[-1]
        seg_doc = hl.parse_markdown(latest_seg)
        seg_title = (
            seg_doc.blocks[0].title[:36]
            if seg_doc.blocks and seg_doc.blocks[0].kind == "heading"
            else latest_seg.splitlines()[0].lstrip("#").strip()[:36]
        )
        seg_len = len(latest_seg.strip())
        missing_secs = hl.missing_handoff_sections(latest_seg)
        if seg_len > max_handoff_chars or missing_secs:
            seg_issues = [f"{seg_len} 字" + (f"（超 {max_handoff_chars} 字）" if seg_len > max_handoff_chars else "")]
            if missing_secs:
                seg_issues.append("缺节：" + "、".join(missing_secs))
            add(
                "A011",
                f"STATUS 最近交接段 ≤{max_handoff_chars} 字且四节齐",
                False,
                f"「{seg_title}」" + "，".join(seg_issues) + f"；须含“改了什么 / 怎么验证的 / 没做什么 / 不确定处”四节且 ≤{max_handoff_chars} 字",
                False,
            )
        else:
            add("A011", f"STATUS 最近交接段 ≤{max_handoff_chars} 字且四节齐", True, f"最新段合规（{seg_len} 字，四节齐）", False)

    if card_arg:
        target_id = card_arg.strip()
        cards_dir = root / cfg.cards_dir
        cards = (
            [
                fp
                for fp in sorted(cards_dir.glob("*.md"))
                if "复核" not in fp.stem and fp.name != hl.ARCHIVED_INDEX_FILENAME
            ]
            if cards_dir.is_dir()
            else []
        )
        matched = [fp for fp in cards if hl.extract_card_id(fp.stem).upper() == target_id.upper()]
        if not matched:
            matched = [fp for fp in cards if fp.stem.upper() == target_id.upper() or fp.name.upper() == target_id.upper()]
        role_label = "执行方" if role == "executor" else "复核方"
        if not matched:
            add("A007", f"任务卡 {target_id} 状态行与{role_label}身份已填", False, f"未找到任务卡 {target_id}", False)
            add("A009", "本卡“进度回写”每行 ≤400 字", False, f"未找到任务卡 {target_id}", False)
        else:
            fp = matched[0]
            card_text = hl.read_utf8(fp)
            st_mark = hl.parse_card_state(card_text)
            id_ok, id_detail = hl.check_card_role_identity(card_text, role)
            card_issues: list[str] = []
            if st_mark is None:
                card_issues.append(f"状态行无法解析：{fp.name}")
            if not id_ok:
                card_issues.append(f"{fp.name}：{id_detail}")
            add(
                "A007",
                f"任务卡 {target_id} 状态行与{role_label}身份已填",
                not card_issues,
                "；".join(card_issues) if card_issues else f"{fp.name} 状态 {st_mark}，{id_detail}",
                False,
            )
            long_rows = [
                f"{fp.name}「{label}」行 {n_chars} 字"
                for label, n_chars, _ in hl.extract_card_progress_rows(card_text)
                if n_chars > 400
            ]
            add(
                "A009",
                "本卡“进度回写”每行 ≤400 字",
                not long_rows,
                ("；".join(long_rows) + "；一句话结果之外的细节写进 STATUS 或结果说明") if long_rows else f"{fp.name} 合规",
                False,
            )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="收工交接自检")
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--days", "-d", type=int, default=7)
    parser.add_argument("--scope", choices=("line", "index"), default="line")
    parser.add_argument("--role", choices=("controller", "executor", "reviewer"), default="controller")
    parser.add_argument("--card", help="指定任务卡卡号（如 T1），配合 --role executor/reviewer 检查本卡")
    parser.add_argument(
        "--include-archived",
        action="store_true",
        default=False,
        help="全量扫描 archived_cards_dir 内历史归档卡与旧复核报告（默认跳过）",
    )
    parser.add_argument(
        "--recent-closed",
        type=int,
        default=None,
        help="与 sync_board.py --recent-closed N 对齐进行 A007 校验（优先级：命令行 > handoff_config.json > 0）",
    )
    parser.add_argument("--today", help="YYYY-MM-DD，覆盖检查日期（测试用）")
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    if args.recent_closed is not None and args.recent_closed < 0:
        print("[H000] ❌ FAIL --recent-closed 必须为非负整数（>= 0）", file=sys.stderr)
        return 2
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"[H000] ❌ FAIL 项目根不是目录：{root}", file=sys.stderr)
        return 2
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    cfg = hl.load_handoff_config(root)
    for w in cfg.warnings:
        print(f"提示：{w}")

    findings.clear()
    if args.role in ("executor", "reviewer"):
        card_note = f"与任务卡 {args.card}" if args.card else "（未传 --card，跳过单卡检查）"
        print(
            f"角色={args.role}（已跳过 AGENTS.md 全部检查项 H001–H004/H006–H009 及主控全局项，仅查 STATUS.md 最近交接段{card_note}）"
        )
        role_checks(root, cfg, args.role, args.card, today)
        print("=" * 60)
        print(f"  收工交接自检 | role={args.role}" + (f" | card={args.card}" if args.card else "") + f" | today={today}")
        print("=" * 60)
    else:
        if args.scope == "index":
            index_checks(root)
        else:
            line_checks(
                root,
                cfg,
                args.days,
                today,
                include_archived=args.include_archived,
                recent_closed=args.recent_closed,
            )
        print("=" * 60)
        print(
            f"  收工交接自检 | scope={args.scope}"
            + (" | include_archived" if args.include_archived else "")
            + (f" | recent_closed={args.recent_closed}" if args.recent_closed is not None else "")
            + f" | today={today}"
        )
        print("=" * 60)
    failed = 0
    warned = 0
    for code, name, ok, detail, advisory in findings:
        mark = "✅ PASS" if ok else ("⚠️ WARN" if advisory else "❌ FAIL")
        if not ok:
            if advisory:
                warned += 1
            else:
                failed += 1
        print(f"  [{code}] {mark}  {name}" + (f"\n             {detail}" if detail else ""))
    print("=" * 60)
    if failed == 0 and warned == 0:
        print("  0 项失败，0 条提示（全部通过）。")
    elif failed == 0:
        print(f"  0 项失败，{warned} 条提示。")
    else:
        print(f"  {failed} 项失败，{warned} 条提示。")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
