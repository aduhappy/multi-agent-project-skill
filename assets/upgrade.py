#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""upgrade.py — 将已有 multi-agent-project 项目骨架升级到当前版本（默认仅预览，绝不动入口/任务卡/STATUS）

用法：
    python <skill>/assets/upgrade.py [PATH]                       # 默认只预览（同 --dry-run），不写盘
    python <skill>/assets/upgrade.py [PATH] --apply               # 执行升级（写盘前自动备份原有文件及 AGENTS.md 至 文档/_作废/升级前_<日期>/）
    python <skill>/assets/upgrade.py [ROOT] --all-lines [--apply] # 在多线课题根索引目录一次预览/升级全部工作线
    python <skill>/assets/upgrade.py [PATH] --migrate-card-heads  # 可选：只预览每张旧卡待插入的两行卡头（默认升级不调用）
    python <skill>/assets/upgrade.py [PATH] --migrate-card-heads --apply  # 备份原卡后仅插入两行卡头，其余字节不动
    python scripts/upgrade.py [PATH] --skill-dir DIR              # 从项目内调用时可显式指定技能仓库或 assets 目录
    python scripts/upgrade.py --version                           # 查看脚本版本号

四项自动操作（默认升级流程，仅 --apply 时写盘）：
  1. 替换 `scripts/` 下的技能配套脚本（handoff_lib.py、check_handoff.py、archive_status.py、sync_board.py、upgrade.py 等）
  2. 写入新版 `<docs_dir>/协作规矩.md`
  3. 将任务卡索引里旧的“## 卡面规矩”整节原样移存至 `<docs_dir>/_作废/卡面规矩_旧.md`，原处仅留一行指针
  4. 在任务卡索引的卡清单表上下加上 `<!-- cards:start -->` 与 `<!-- cards:end -->` 标记

硬性边界：
  - 默认升级流程**任何情况下绝不写入** `AGENTS.md`、已有任务卡（`<cards_dir>/*.md`）、`STATUS.md`（`--apply` 时仅将 `AGENTS.md` 复制一份进备份目录）。
  - 仅显式指定 `--migrate-card-heads --apply` 时允许为旧任务卡补写两行卡头（写盘前备份原卡，且绝不动卡内其他任何字节）。
  - `AGENTS.md` 需手工调整处仅打印核对清单（§5 与规矩文件重复可删的条目、§4 如何添加看板标记、>25KB 且 §3.5 为体积大头时迁全文提示）。
  - 幂等可重入：重复运行或中途中断后重跑不会重复修改，已是最新布局的项目运行无任何改动。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Optional, Sequence

sys.dont_write_bytecode = True

__version__ = "0.6.1"

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
try:
    import handoff_lib as hl
except ImportError as _exc:
    if isinstance(_exc, ModuleNotFoundError) and getattr(_exc, "name", None) == "handoff_lib":
        print("错误：未找到 handoff_lib.py，请把 handoff_lib.py 一起复制到同一目录。", file=sys.stderr)
        raise SystemExit(2)
    raise

try:
    import sync_board as sb
except ImportError as _sb_exc:
    if isinstance(_sb_exc, ModuleNotFoundError) and getattr(_sb_exc, "name", None) == "sync_board":
        sb = None  # type: ignore[assignment]
    else:
        raise


_SKILL_SCRIPT_NAMES: tuple[str, ...] = (
    "handoff_lib.py",
    "check_handoff.py",
    "archive_status.py",
    "sync_board.py",
    "upgrade.py",
    "fingerprint.py",
    "cloud_drop.py",
)

_DUP_SEC5_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("代码归位", re.compile(r"代码归位")),
    ("收工规矩", re.compile(r"收工规矩")),
    ("独立复核分级阀门", re.compile(r"独立复核分级阀门")),
    ("开跑先自证身份", re.compile(r"开跑先自证身份")),
    ("关键测量双源交叉", re.compile(r"关键测量双源交叉")),
    ("关键数字单一来源", re.compile(r"关键数字单一来源")),
    ("坏产物退役隔离", re.compile(r"坏产物退役隔离")),
)

_SUSPECT_RULES_KEYWORDS: tuple[str, ...] = (
    "规矩",
    "规范",
    "规则",
    "要求",
    "约束",
    "谁改",
    "纪律",
    "约定",
    "铁律",
    "须知",
    "守则",
)
_LEGACY_RULES_SIGNATURES: tuple[str, ...] = ("谁改卡面哪里", "停止条件分两类", "别让卡越写越大", "复核意见分两节")
_CN_HEADING_LEVELS: dict[int, str] = {1: "一", 3: "三", 4: "四", 5: "五", 6: "六"}


@dataclass(frozen=True)
class PlannedWrite:
    rel_path: str
    abs_path: Path
    new_bytes: bytes
    existed: bool
    summary: str
    backup_needed: bool = True


@dataclass(frozen=True)
class IndexTransformResult:
    new_bytes: bytes
    extracted_old_rules: Optional[bytes]
    changes: list[str]
    cards_status: str  # "added" | "already_marked" | "not_found" | "malformed" | "no_index"
    rules_status: str = "not_found"  # "migrated" | "already_pointer" | "not_found" | "no_index"
    suspected_rules_headings: tuple[str, ...] = ()
    wrapped_table_header: str = ""
    wrapped_table_lines: tuple[int, int] = (0, 0)
    cards_other_section_hint: str = ""


@dataclass(frozen=True)
class AgentsInspectInfo:
    dup_items: list[str]
    board_marker_state: str  # "missing" | "ok" | "malformed"
    needs_exception_subsec: bool
    needs_sec35_migration: bool = False
    agents_bytes: int = 0
    sec35_bytes: int = 0


@dataclass(frozen=True)
class PlannedCardHeaderMigration:
    card_id: str
    rel_path: str
    abs_path: Path
    insert_lines: tuple[str, ...]
    orig_bytes: bytes
    new_bytes: bytes


@dataclass(frozen=True)
class CardHeadMigrationReport:
    applied: bool
    items: list[PlannedCardHeaderMigration]
    skipped_new_cards: int
    backup_dir: Optional[Path]
    backed_up_files: list[str]


@dataclass(frozen=True)
class UpgradeReport:
    applied: bool
    writes: list[PlannedWrite]
    backup_dir: Optional[Path]
    backed_up_files: list[str]
    agents_dup_items: list[str]
    agents_needs_board_markers: bool
    agents_needs_exception_subsec: bool
    index_rel: str = "文档/任务卡_README.md"
    cards_status: str = "no_index"
    rules_status: str = "no_index"
    suspected_rules_headings: tuple[str, ...] = ()
    wrapped_table_header: str = ""
    wrapped_table_lines: tuple[int, int] = (0, 0)
    cards_other_section_hint: str = ""
    agents_board_state: str = "missing"
    agents_needs_sec35_migration: bool = False
    agents_bytes: int = 0
    agents_sec35_bytes: int = 0


def resolve_skill_assets(explicit_skill_dir: Optional[str] = None) -> Path:
    candidates: list[Path] = []
    if explicit_skill_dir:
        p = Path(explicit_skill_dir).expanduser().resolve()
        candidates.extend([p, p / "assets"])
    candidates.extend([_HERE, _HERE.parent / "assets"])
    home = Path.home()
    for sub in (
        ".agents/skills/multi-agent-project/assets",
        ".claude/skills/multi-agent-project/assets",
        ".gemini/skills/multi-agent-project/assets",
        ".codex/skills/multi-agent-project/assets",
    ):
        candidates.append((home / sub).resolve())
    for dot_assets in sorted(home.glob(".*/skills/multi-agent-project/assets")):
        res_dot = dot_assets.resolve()
        if res_dot not in candidates:
            candidates.append(res_dot)

    for cand in candidates:
        if (cand / hl.RULES_FILENAME).is_file() and (cand / "check_handoff.py").is_file():
            return cand
    raise FileNotFoundError(
        "未定位到技能仓库的 assets/ 目录（需含 协作规矩.md 与 check_handoff.py）；请通过 --skill-dir 指定技能目录。"
    )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _assert_never_protected(target: Path, root: Path, cfg: hl.HandoffConfig) -> None:
    resolved = target.resolve()
    agents_p = (root / "AGENTS.md").resolve()
    status_p = (root / "STATUS.md").resolve()
    cards_dir_p = (root / cfg.cards_dir).resolve()
    arch_cards_dir_p = (root / cfg.archived_cards_dir).resolve()
    if resolved == agents_p or resolved == status_p:
        raise RuntimeError(f"安全拦截：upgrade.py 严禁写入受保护文件 {resolved}")
    for protected_dir in (cards_dir_p, arch_cards_dir_p):
        try:
            resolved.relative_to(protected_dir)
        except ValueError:
            pass
        else:
            raise RuntimeError(f"安全拦截：upgrade.py 严禁写入任务卡目录内文件 {resolved}")


_PURE_DELETE_NOTE_RE = re.compile(
    r"(?:已删除|已删|已移除|已移走|已移出|已迁移|已迁出|已迁入)"
)
_PURE_REDIRECT_NOTE_RE = re.compile(
    r"(?:统一见|均见|已迁入|迁入|改见|请见)\s*`?[^。\n;；]*协作规矩\.md"
)
_LIVE_RULE_ACTION_RE = re.compile(
    r"(?:不得|禁止|严禁|必须|只改|停下|继续|返工|会出错|NEEDS_FIX|\bPASS\b|只是补充|仍按|照旧|保留原|有模板|模板在)"
)


def _line_has_live_legacy_rules_sig(line: str) -> bool:
    """Fail-closed check: True if line contains a legacy rules signature unless it is purely a short deletion/redirect note."""
    hit_sigs = [sig for sig in _LEGACY_RULES_SIGNATURES if sig in line]
    if not hit_sigs:
        return False
    # Any actionable rule language or definition structure (colon / parenthesized enum / copula) is ALWAYS live
    if _LIVE_RULE_ACTION_RE.search(line):
        return True
    for sig in hit_sigs:
        if re.search(rf"{re.escape(sig)}[ \t\u3000]*(?:[:：]|[（(]|为|是|指|即)", line):
            return True
    # Otherwise exempt ONLY short pure deletion/migration notes or explicit redirect pointers to 协作规矩.md
    if len(line.strip()) <= 100 and (
        bool(_PURE_DELETE_NOTE_RE.search(line)) or bool(_PURE_REDIRECT_NOTE_RE.search(line))
    ):
        return False
    return True


def _is_already_rules_pointer(sec_lines: list[str]) -> bool:
    body_non_empty = [ln.strip() for ln in sec_lines[1:] if ln.strip()]
    if not body_non_empty or len(body_non_empty) > 3:
        return False
    joined = "\n".join(body_non_empty)
    if "协作规矩.md" not in joined:
        return False
    if _LIVE_RULE_ACTION_RE.search(joined):
        return False
    return not any(_line_has_live_legacy_rules_sig(ln) for ln in body_non_empty)


def _index_has_rules_pointer(doc: hl.ParsedDoc) -> bool:
    """Return True when the index body already points to 协作规矩.md outside code/comments without live legacy rules text."""
    vis_lines: list[str] = []
    for b in doc.blocks:
        if b.kind in ("fenced_code", "indented_code", "html_comment"):
            continue
        vis_lines.extend(b.visible_lines(include_code=True))
    if not any(hl.RULES_FILENAME in ln for ln in vis_lines):
        return False
    return not any(_line_has_live_legacy_rules_sig(ln) for ln in vis_lines)


def _sanitize_root_line_relpath(raw_p: str, *, url_decode: bool = False) -> Optional[str]:
    """Validate and normalize a relative `<line>/AGENTS.md` path strictly inside root; return None if unsafe."""
    s = raw_p.strip()
    if not s or any(ch in s for ch in ("【", "】", "<", ">")):
        return None
    candidates = [s]
    if url_decode and "%" in s:
        decoded = urllib.parse.unquote(s)
        if not decoded or any(ch in decoded for ch in ("【", "】", "<", ">")):
            return None
        candidates.append(decoded)
    for cand in candidates:
        p_slash = cand.replace("\\", "/")
        # Reject POSIX absolute, UNC (//...), Windows drive letters, and any '..' segment BEFORE collapsing '.'
        if p_slash.startswith("/") or re.match(r"^[A-Za-z]:", p_slash):
            return None
        if ".." in p_slash.split("/"):
            return None
    final_slash = candidates[-1].replace("\\", "/")
    parts = [seg for seg in final_slash.split("/") if seg and seg != "."]
    if len(parts) < 2 or ".." in parts or parts[-1] != "AGENTS.md":
        return None
    return "/".join(parts)


def _extract_and_blank_md_links(text: str) -> tuple[list[str], str]:
    """Parse CommonMark inline link spans `](...)` (supporting `<dest>`, balanced parens, single-newline whitespace,
    and `\"...\"`/`'...'`/`(...)` titles), returning (destinations_ending_with_agents_md, text_with_all_link_spans_blanked)."""
    dests: list[str] = []
    chars = list(text)
    n = len(text)
    i = 0

    def _skip_opt_ws_one_nl(pos: int) -> int:
        seen_nl = False
        while pos < n:
            ch = text[pos]
            if ch in (" ", "\t"):
                pos += 1
            elif ch == "\r":
                if seen_nl:
                    break
                seen_nl = True
                pos += 2 if (pos + 1 < n and text[pos + 1] == "\n") else 1
            elif ch == "\n":
                if seen_nl:
                    break
                seen_nl = True
                pos += 1
            else:
                break
        return pos

    while i < n - 1:
        # Skip inline code spans so we don't misparse `](...)` inside code
        if text[i] == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            ticks = text[i:j]
            end_code = text.find(ticks, j)
            if end_code != -1:
                i = end_code + len(ticks)
                continue
        if text[i] == "]" and text[i + 1] == "(":
            span_start = i
            p = _skip_opt_ws_one_nl(i + 2)
            dest = ""
            ok = False
            if p < n and text[p] == "<":
                q = p + 1
                while q < n and text[q] not in (">", "\r", "\n"):
                    if text[q] == "\\" and q + 1 < n:
                        q += 2
                        continue
                    q += 1
                if q < n and text[q] == ">":
                    dest = text[p + 1 : q].strip()
                    p = q + 1
                    ok = True
            else:
                q = p
                depth = 0
                while q < n and text[q] not in (" ", "\t", "\r", "\n"):
                    ch = text[q]
                    if ch == "\\" and q + 1 < n:
                        q += 2
                        continue
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        if depth == 0:
                            break
                        depth -= 1
                    q += 1
                if q > p and depth == 0:
                    dest = text[p:q].strip()
                    p = q
                    ok = True
            if ok:
                p = _skip_opt_ws_one_nl(p)
                # Optional CommonMark title: "...", '...', or (...) (may span lines without blank line)
                if p < n and text[p] in ('"', "'", "("):
                    closer = ")" if text[p] == "(" else text[p]
                    p += 1
                    while p < n and text[p] != closer:
                        if text[p] == "\n" and p + 1 < n and text[p + 1] == "\n":
                            break
                        if text[p] == "\\" and p + 1 < n:
                            p += 2
                            continue
                        p += 1
                    if p < n and text[p] == closer:
                        p += 1
                        p = _skip_opt_ws_one_nl(p)
                    else:
                        ok = False
                if ok and p < n and text[p] == ")":
                    span_end = p + 1
                    if dest and re.search(r"[/\\]AGENTS\.md$", dest):
                        dests.append(dest)
                    for k in range(span_start, span_end):
                        if chars[k] not in ("\r", "\n"):
                            chars[k] = " "
                    i = span_end
                    continue
            # Fail-closed: blank unparsed/unterminated `](...` to closing `)` or end-of-line so bare fallback never slices inside it
            line_end = text.find("\n", i + 2)
            if line_end == -1:
                line_end = n
            close_p = text.find(")", i + 2, line_end)
            blank_end = (close_p + 1) if close_p != -1 else line_end
            for k in range(span_start, blank_end):
                if chars[k] not in ("\r", "\n"):
                    chars[k] = " "
            i = blank_end
            continue
        i += 1
    return dests, "".join(chars)


_REF_DEF_LINE_RE = re.compile(
    r"^[ \t]{0,3}\[([^\]\r\n]+)\]:[ \t]*(?:<([^>\r\n]+)>|([^\s\r\n]+))(?:[ \t]+(?:\"[^\r\n]*\"|'[^\r\n]*'|\([^\r\n]*\)))?[ \t]*$"
)


def _norm_ref_label(label: str) -> str:
    return re.sub(r"\s+", " ", label.strip()).casefold()


def discover_root_index_lines(root: Path) -> tuple[bool, list[tuple[str, Path]], list[str]]:
    """Inspect root/AGENTS.md as a Scope: index root and return (is_root_index, existing_lines, missing_rels)."""
    ag_fp = root / "AGENTS.md"
    if not ag_fp.is_file():
        return False, [], []
    text = hl.read_utf8(ag_fp)
    if not text.strip():
        return False, [], []
    doc = hl.parse_markdown(text)
    has_scope_idx = any(
        re.match(r"^>\s*\*\*Scope[:：]\s*index\*\*", ln, re.I)
        for b in doc.blocks
        if b.kind == "paragraph"
        for ln in b.lines
    )
    is_root_idx = has_scope_idx or bool(
        re.search(r"根索引|课题总索引|本文件只是索引|root\s+index", text, re.I)
        and not hl.find_section_range(doc, "3", {"现在在哪"})
    )
    if not is_root_idx:
        return False, [], []

    root_res = root.resolve()
    raw_matches: list[tuple[str, bool]] = []  # (raw_path, is_md_link)
    seen_raw: set[tuple[str, bool]] = set()

    def _add_match(val: str, is_link: bool) -> None:
        v = val.strip()
        key = (v, is_link)
        if v and key not in seen_raw:
            seen_raw.add(key)
            raw_matches.append(key)

    def _consume(pattern: str, buf: str, *, is_link: bool = False) -> str:
        def _repl(m: re.Match[str]) -> str:
            _add_match(m.group(1), is_link)
            return " " * (m.end() - m.start())

        return re.sub(pattern, _repl, buf)

    # Pass 0: collect CommonMark link reference definitions `[label]: <dest>` and strip those lines from visible block texts
    ref_defs: dict[str, str] = {}
    cleaned_blocks: list[str] = []
    for b in doc.blocks:
        if b.kind in ("fenced_code", "indented_code", "html_comment"):
            continue
        kept_lines: list[str] = []
        for ln in b.visible_lines(include_code=True):
            m_ref = _REF_DEF_LINE_RE.match(ln)
            if m_ref:
                lbl = _norm_ref_label(m_ref.group(1))
                dest = (m_ref.group(2) or m_ref.group(3) or "").strip()
                if lbl and lbl not in ref_defs and dest:
                    ref_defs[lbl] = dest
                continue
            kept_lines.append(ln)
        if kept_lines:
            cleaned_blocks.append("\n".join(kept_lines))

    # Resolve referenced [text][label], [label][], and shortcut [label] links against ref_defs
    if ref_defs:
        all_vis = "\n".join(cleaned_blocks)
        for m in re.finditer(r"\[([^\]\r\n]+)\](?:\[([^\]\r\n]*)\])?", all_vis):
            # Ignore inline links `[text](...)`
            if m.end() < len(all_vis) and all_vis[m.end()] == "(":
                continue
            lbl_raw = m.group(2) if (m.group(2) is not None and m.group(2).strip()) else m.group(1)
            norm_lbl = _norm_ref_label(lbl_raw)
            if norm_lbl in ref_defs:
                dest = ref_defs[norm_lbl]
                if re.search(r"[/\\]AGENTS\.md$", dest):
                    _add_match(dest, True)

    for work in cleaned_blocks:
        # 1) CommonMark inline links `](...)` (handles <space>, multiline titles, "..."/'...'/(...) titles, fail-closed blanking)
        link_dests, work = _extract_and_blank_md_links(work)
        for ld in link_dests:
            _add_match(ld, True)
        # 2) Inline backtick code spans: `path/AGENTS.md`
        work = _consume(r"`([^`\r\n]+[/\\]AGENTS\.md)`", work, is_link=False)
        # 3) Blank any remaining `<...>` spans so bare fallback never slices suffixes from angle-bracketed paths
        work = re.sub(r"<[^>\r\n]+>", lambda m: " " * (m.end() - m.start()), work)
        # 4) Whole bare non-whitespace token (preserves leading /, ../, C:/ so unsafe paths are rejected, never sliced)
        _consume(r"(?:^|(?<=[\s(\[<>`'\"|，,；;]))([^\s()\[\]<>`'\"|，,；;]+[/\\]AGENTS\.md)(?=$|[\s)\[<>`'\"|，,；;。])", work, is_link=False)

    existing: list[tuple[str, Path]] = []
    missing: list[str] = []
    seen_dirs: set[Path] = set()
    for raw_p, is_link in sorted(raw_matches):
        rel_cand = _sanitize_root_line_relpath(raw_p, url_decode=is_link)
        if rel_cand is None:
            continue
        cand_ag = (root_res / rel_cand).resolve()
        try:
            rel_ag = cand_ag.relative_to(root_res)
        except ValueError:
            continue
        line_dir = cand_ag.parent
        if line_dir == root_res or line_dir in seen_dirs:
            continue
        seen_dirs.add(line_dir)
        rel_dir = rel_ag.parent.as_posix()
        if cand_ag.is_file():
            existing.append((rel_dir, line_dir))
        else:
            missing.append(rel_ag.as_posix())
    return True, existing, missing


def _format_handoff_draft(
    today: date,
    version: str,
    writes_count: int,
    backup_rel: str,
    *,
    rules_rel: str = "文档/协作规矩.md",
    check_cmd: str = "python scripts/check_handoff.py --scope line",
    scope_note: str = "",
) -> str:
    extra = f"（{scope_note}）" if scope_note else ""
    bak_txt = f"，旧件备份于 `{backup_rel}`" if backup_rel else ""
    return "\n".join(
        [
            f"## Handoff（{today.isoformat()}，协同骨架升级至 v{version}{extra}）",
            "- **谁做的**：主控（`upgrade.py --apply`）",
            f"- **改了什么**：将协同脚本与 `{rules_rel}` 升级至 v{version}（变更 {writes_count} 项{bak_txt}）。",
            f"- **怎么验证的**：待跑 `{check_cmd}`（确认 0 FAIL 且 `[A016] ✅`）。",
            "- **没做什么**：未修改 `AGENTS.md`、已有任务卡与历史交接段；未做无关业务清理。",
            "- **不确定处**：无。",
        ]
    )


def _collect_suspected_rules_headings(doc: hl.ParsedDoc, lines: list[str]) -> tuple[str, ...]:
    """Find H1+ headings suspected to be renamed/demoted rules sections when `## 卡面规矩` is absent."""
    suspects: list[str] = []
    seen_starts: set[int] = set()
    for b in doc.blocks:
        if b.kind == "heading" and b.level >= 1:
            if any(kw in b.title for kw in _SUSPECT_RULES_KEYWORDS):
                seen_starts.add(b.start_line)
                hashes = "#" * b.level
                if b.level == 2:
                    suspects.append(f"`{hashes} {b.title}`（第 {b.start_line + 1} 行）")
                else:
                    lvl_cn = _CN_HEADING_LEVELS.get(b.level, str(b.level))
                    suspects.append(f"`{hashes} {b.title}`（{lvl_cn}级标题，第 {b.start_line + 1} 行）")

    # Fallback: scan H1/H2 sections whose non-code/non-comment body contains live legacy rules signatures
    top_headings = [b for b in doc.blocks if b.kind == "heading" and b.level <= 2]
    for idx, hb in enumerate(top_headings):
        if hb.start_line in seen_starts:
            continue
        sec_end = top_headings[idx + 1].start_line if idx + 1 < len(top_headings) else len(lines)
        sec_vis_lines: list[str] = []
        for b in doc.blocks:
            if b.start_line < hb.start_line or b.start_line >= sec_end:
                continue
            if b.kind in ("fenced_code", "indented_code", "html_comment"):
                continue
            sec_vis_lines.extend(b.visible_lines(include_code=True))
        if any(_line_has_live_legacy_rules_sig(ln) for ln in sec_vis_lines):
            hashes = "#" * hb.level
            if hb.level == 2:
                suspects.append(f"`{hashes} {hb.title}`（第 {hb.start_line + 1} 行，正文含旧规矩内容）")
            else:
                lvl_cn = _CN_HEADING_LEVELS.get(hb.level, str(hb.level))
                suspects.append(f"`{hashes} {hb.title}`（{lvl_cn}级标题，第 {hb.start_line + 1} 行，正文含旧规矩内容）")
    return tuple(suspects)


def _group_contiguous_tables(blocks: Sequence[hl.Block], start_ln: int, end_ln: int) -> list[list[hl.Block]]:
    tbl_rows = [
        b for b in blocks if b.kind == "table_row" and start_ln <= b.start_line and b.end_line <= end_ln
    ]
    tables: list[list[hl.Block]] = []
    for row in tbl_rows:
        if tables and row.start_line == tables[-1][-1].end_line:
            tables[-1].append(row)
        else:
            tables.append([row])
    return tables


def _enclosing_section_label(doc: hl.ParsedDoc, line_idx: int, orig_line_nums: Sequence[int]) -> str:
    chosen_h: Optional[hl.Block] = None
    for b in doc.blocks:
        if b.kind == "heading" and b.level <= 2 and b.start_line <= line_idx:
            chosen_h = b
        elif b.start_line > line_idx:
            break
    if chosen_h is None:
        return "文件开头（无标题节）"
    orig_ln = (
        orig_line_nums[chosen_h.start_line]
        if chosen_h.start_line < len(orig_line_nums) and orig_line_nums[chosen_h.start_line]
        else (chosen_h.start_line + 1)
    )
    return f"`{'#' * chosen_h.level} {chosen_h.title}`（第 {orig_ln} 行）"


def _non_rules_matching_tables(doc: hl.ParsedDoc, total_lines: int) -> list[list[hl.Block]]:
    excluded_ranges: list[tuple[int, int]] = []
    cur_excl: Optional[int] = None
    for b in doc.blocks:
        if b.kind == "heading" and b.level <= 2:
            if cur_excl is not None:
                excluded_ranges.append((cur_excl, b.start_line))
                cur_excl = None
            if b.level == 2 and any(k in b.title for k in ("卡面规矩", "规矩", "规范", "规则", "要求", "谁改")):
                cur_excl = b.start_line
    if cur_excl is not None:
        excluded_ranges.append((cur_excl, total_lines))
    non_rules_blocks = [
        b
        for b in doc.blocks
        if not any(es <= b.start_line and b.end_line <= ee for es, ee in excluded_ranges)
    ]
    cand_tables = _group_contiguous_tables(non_rules_blocks, 0, total_lines)
    return [
        tbl
        for tbl in cand_tables
        if len(tbl) >= 2
        and not tbl[0].is_separator
        and tbl[1].is_separator
        and hl.is_cards_table_header(tbl[0].cells)
    ]


def _transform_index_file(
    raw_bytes: bytes,
    cfg: hl.HandoffConfig,
) -> IndexTransformResult:
    """Transform index file: archive old rules section & wrap matching card checklist table."""
    eol_str = hl.detect_eol(raw_bytes)
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    text = raw_bytes.decode("utf-8-sig")
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    trailing_nl = norm.endswith("\n")
    lines = norm.splitlines()
    orig_line_nums = list(range(1, len(lines) + 1))
    changes: list[str] = []
    extracted_old_rules: Optional[bytes] = None

    # Step A: Move old `## 卡面规矩` section to 卡面规矩_旧.md and leave 1-line pointer
    doc = hl.parse_markdown("\n".join(lines))
    rules_start: Optional[int] = None
    rules_end: Optional[int] = None
    for b in doc.blocks:
        if b.kind == "heading" and b.level <= 2:
            if rules_start is None:
                if b.level == 2 and b.title.startswith("卡面规矩"):
                    rules_start = b.start_line
            else:
                rules_end = b.start_line
                break
    if rules_start is not None and rules_end is None:
        rules_end = len(lines)

    if rules_start is not None and rules_end is not None:
        sec_slice = lines[rules_start:rules_end]
        if _is_already_rules_pointer(sec_slice):
            rules_status = "already_pointer"
            suspected_headings: tuple[str, ...] = ()
        else:
            rules_status = "migrated"
            suspected_headings = ()
            old_trimmed = list(sec_slice)
            while old_trimmed and not old_trimmed[-1].strip():
                old_trimmed.pop()
            extracted_old_rules = (eol_str.join(old_trimmed) + eol_str).encode("utf-8")
            heading_ln = sec_slice[0]
            pointer_ln = (
                f"> 卡面规矩、通用铁律与各角色须知已迁入 `{cfg.docs_dir}/{hl.RULES_FILENAME}`"
                f"（唯一出处，项目不改它；旧版原文存档于 `{cfg.docs_dir}/_作废/卡面规矩_旧.md`）。"
            )
            replacement = [heading_ln, "", pointer_ln]
            if rules_end < len(lines):
                replacement.append("")
            orig_head_ln = orig_line_nums[rules_start]
            lines = lines[:rules_start] + replacement + lines[rules_end:]
            orig_line_nums = (
                orig_line_nums[:rules_start]
                + [orig_head_ln]
                + [0] * (len(replacement) - 1)
                + orig_line_nums[rules_end:]
            )
            changes.append(f"将旧“卡面规矩”节迁出至 {cfg.docs_dir}/_作废/卡面规矩_旧.md 并留指针")
    else:
        suspected_headings = _collect_suspected_rules_headings(doc, lines)
        if (
            not suspected_headings
            and not hl.has_legacy_rules_table_in_index("\n".join(lines))
            and _index_has_rules_pointer(doc)
        ):
            rules_status = "already_pointer"
        else:
            rules_status = "not_found"

    # Step B: Wrap card checklist table (must contain '编号', '任务名', '状态') with <!-- cards:start/end -->
    current_bytes_probe = ("\n".join(lines) + ("\n" if trailing_nl else "")).encode("utf-8")
    if sb is not None:
        marker_state = sb.find_marker_span_bytes(current_bytes_probe, "cards").state
    else:
        marker_state = "ok" if re.search(r"<!--\s*cards:(?:start|end)\s*-->", "\n".join(lines)) else "missing"

    cards_status = "already_marked" if marker_state == "ok" else ("malformed" if marker_state == "malformed" else "not_found")
    wrapped_hdr = ""
    wrapped_span = (0, 0)
    other_sec_hint = ""

    doc2 = hl.parse_markdown("\n".join(lines))
    sec_start = 0
    sec_end = len(lines)
    found_list_sec = False
    for b in doc2.blocks:
        if b.kind == "heading" and b.level <= 2:
            if not found_list_sec and b.level == 2 and ("任务卡清单" in b.title or "卡清单" in b.title):
                found_list_sec = True
                sec_start = b.start_line
            elif found_list_sec:
                sec_end = b.start_line
                break

    if marker_state == "missing":
        if found_list_sec:
            cand_tables = _group_contiguous_tables(doc2.blocks, sec_start, sec_end)
            matching_tables = [
                tbl
                for tbl in cand_tables
                if len(tbl) >= 2
                and not tbl[0].is_separator
                and tbl[1].is_separator
                and hl.is_cards_table_header(tbl[0].cells)
            ]
        else:
            matching_tables = _non_rules_matching_tables(doc2, len(lines))

        if matching_tables:
            chosen = matching_tables[0]
            first_tbl_ln = chosen[0].start_line
            last_tbl_ln = chosen[-1].end_line
            orig_s = orig_line_nums[first_tbl_ln] or (first_tbl_ln + 1)
            orig_e = orig_line_nums[last_tbl_ln - 1] or last_tbl_ln
            wrapped_hdr = lines[first_tbl_ln].strip()
            wrapped_span = (orig_s, orig_e)
            if not found_list_sec:
                sec_lbl = _enclosing_section_label(doc2, first_tbl_ln, orig_line_nums)
                other_sec_hint = f"索引中无“任务卡清单”节，卡清单表位于 {sec_lbl}（第 {orig_s}–{orig_e} 行）"
            cards_status = "added"
            lines = (
                lines[:first_tbl_ln]
                + ["<!-- cards:start -->"]
                + lines[first_tbl_ln:last_tbl_ln]
                + ["<!-- cards:end -->"]
                + lines[last_tbl_ln:]
            )
            changes.append(
                "在任务卡清单表上下添加 <!-- cards:start --> 与 <!-- cards:end --> 标记"
                f"（第 {orig_s}–{orig_e} 行，表头第 {orig_s} 行：{wrapped_hdr}）"
            )
        else:
            cards_status = "not_found"
            if found_list_sec:
                outside_tables = [
                    tbl
                    for tbl in _non_rules_matching_tables(doc2, len(lines))
                    if not (sec_start <= tbl[0].start_line and tbl[-1].end_line <= sec_end)
                ]
                if outside_tables:
                    ot = outside_tables[0]
                    o_s = orig_line_nums[ot[0].start_line] or (ot[0].start_line + 1)
                    o_e = orig_line_nums[ot[-1].end_line - 1] or ot[-1].end_line
                    o_sec = _enclosing_section_label(doc2, ot[0].start_line, orig_line_nums)
                    o_hdr = lines[ot[0].start_line].strip()
                    other_sec_hint = f"卡清单表不在“任务卡清单”节内，而位于 {o_sec}（第 {o_s}–{o_e} 行，表头：{o_hdr}）"
    elif marker_state == "ok":
        start_ln_idx = next(
            (idx for idx, ln in enumerate(lines) if re.match(r"^\s*<!--\s*cards:start\s*-->\s*$", ln)),
            None,
        )
        if start_ln_idx is not None and (not found_list_sec or not (sec_start <= start_ln_idx < sec_end)):
            o_sec = _enclosing_section_label(doc2, start_ln_idx, orig_line_nums)
            other_sec_hint = f"卡清单表不在“任务卡清单”节内，而位于 {o_sec}"

    if not changes:
        return IndexTransformResult(
            new_bytes=raw_bytes,
            extracted_old_rules=None,
            changes=[],
            cards_status=cards_status,
            rules_status=rules_status,
            suspected_rules_headings=suspected_headings,
            wrapped_table_header=wrapped_hdr,
            wrapped_table_lines=wrapped_span,
            cards_other_section_hint=other_sec_hint,
        )

    rebuilt = eol_str.join(lines) + (eol_str if trailing_nl else "")
    out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + rebuilt.encode("utf-8")
    return IndexTransformResult(
        new_bytes=out_bytes,
        extracted_old_rules=extracted_old_rules,
        changes=changes,
        cards_status=cards_status,
        rules_status=rules_status,
        suspected_rules_headings=suspected_headings,
        wrapped_table_header=wrapped_hdr,
        wrapped_table_lines=wrapped_span,
        cards_other_section_hint=other_sec_hint,
    )


def inspect_agents_info(root: Path) -> AgentsInspectInfo:
    """Read AGENTS.md without modifying it; inspect §5 duplicates, §4 board marker state, and §3.5 size share."""
    ag_fp = root / "AGENTS.md"
    if not ag_fp.is_file():
        return AgentsInspectInfo(
            dup_items=[],
            board_marker_state="missing",
            needs_exception_subsec=True,
            needs_sec35_migration=False,
            agents_bytes=0,
            sec35_bytes=0,
        )
    raw = ag_fp.read_bytes()
    agents_bytes = len(raw)
    txt = hl.read_utf8(ag_fp)
    doc = hl.parse_markdown(txt, strip_comments=False)

    sec5_blocks = hl.extract_section_blocks(doc, "5", {"铁律 / 约定", "铁律/约定", "铁律"})
    dup_items: list[str] = []
    has_exc_subsec = False
    for b in sec5_blocks[1:]:
        vis = b.visible_text(include_code=True)
        if "本项目例外" in vis:
            has_exc_subsec = True
        if b.kind == "list_item" and b.indent == 0:
            first_ln = b.visible_lines(include_code=True)[0] if b.visible_lines(include_code=True) else ""
            for label, pat in _DUP_SEC5_PATTERNS:
                if pat.search(first_ln) and label not in dup_items:
                    dup_items.append(label)

    if sb is not None:
        board_state = sb.find_marker_span_bytes(raw, "board").state
    else:
        board_state = "ok" if re.search(r"<!--\s*board:start\s*-->", txt) else "missing"

    # Check if AGENTS.md > 25 KB and §3.5 决策登记表 is the largest section by UTF-8 byte count
    s35_start: Optional[int] = None
    s35_end: int = len(doc.lines)
    s35_lvl: int = 2
    for b in doc.blocks:
        if b.kind == "heading" and b.level in (2, 3):
            if s35_start is None:
                if re.match(r"^3\.5(?:\b|\s|$)", b.title) or "决策登记表" in b.title:
                    s35_start = b.start_line
                    s35_lvl = b.level
            elif b.level <= s35_lvl:
                s35_end = b.start_line
                break

    sec35_bytes = 0
    needs_sec35 = False
    if s35_start is not None:
        sec35_bytes = len("\n".join(doc.lines[s35_start:s35_end]).encode("utf-8"))
        h2_headings = [b for b in doc.blocks if b.kind == "heading" and b.level == 2]
        max_other_bytes = 0
        if h2_headings and h2_headings[0].start_line > 0:
            intro_end = h2_headings[0].start_line
            max_other_bytes = max(max_other_bytes, len("\n".join(doc.lines[:intro_end]).encode("utf-8")))
        for idx, hb in enumerate(h2_headings):
            h_end = h2_headings[idx + 1].start_line if idx + 1 < len(h2_headings) else len(doc.lines)
            if hb.start_line == s35_start:
                continue
            seg_lines = [
                doc.lines[ln_i]
                for ln_i in range(hb.start_line, h_end)
                if not (s35_start <= ln_i < s35_end)
            ]
            seg_sz = len("\n".join(seg_lines).encode("utf-8"))
            if seg_sz > max_other_bytes:
                max_other_bytes = seg_sz
        needs_sec35 = (agents_bytes > 25_000) and (sec35_bytes > 0) and (sec35_bytes >= max_other_bytes)

    return AgentsInspectInfo(
        dup_items=dup_items,
        board_marker_state=board_state,
        needs_exception_subsec=not has_exc_subsec,
        needs_sec35_migration=needs_sec35,
        agents_bytes=agents_bytes,
        sec35_bytes=sec35_bytes,
    )


def inspect_agents_readonly(root: Path) -> tuple[list[str], bool, bool]:
    """Read AGENTS.md without modifying it; return (dup_sec5_items, needs_board_markers, needs_exception_subsec)."""
    info = inspect_agents_info(root)
    return info.dup_items, (info.board_marker_state == "missing"), info.needs_exception_subsec


def _splice_card_header_bytes(raw_bytes: bytes, insert_lines: Sequence[str]) -> bytes:
    """Insert `insert_lines` right after H1 (or at top if no H1) while leaving every existing byte untouched."""
    if not insert_lines:
        return raw_bytes
    default_eol = b"\r\n" if hl.detect_eol(raw_bytes) == "\r\n" else b"\n"
    raw_lines = raw_bytes.splitlines(keepends=True)
    text = raw_bytes.decode("utf-8-sig")
    doc = hl.parse_markdown(text, strip_comments=True)

    h1_block: Optional[hl.Block] = None
    for b in doc.blocks:
        if b.kind == "heading" and b.level == 2:
            break
        if b.kind == "heading" and b.level == 1:
            h1_block = b
            break

    if h1_block is not None and 0 < h1_block.end_line <= len(raw_lines):
        ins_idx = h1_block.end_line
        prev_ln = raw_lines[ins_idx - 1]
        if prev_ln.endswith(b"\r\n"):
            line_eol = b"\r\n"
            prefix = b"".join(raw_lines[:ins_idx])
        elif prev_ln.endswith(b"\n"):
            line_eol = b"\n"
            prefix = b"".join(raw_lines[:ins_idx])
        else:
            line_eol = default_eol
            prefix = b"".join(raw_lines[:ins_idx]) + line_eol
        suffix = b"".join(raw_lines[ins_idx:])
        inserted = b"".join(ln.encode("utf-8") + line_eol for ln in insert_lines)
        return prefix + inserted + suffix

    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    body = raw_bytes[3:] if has_bom else raw_bytes
    inserted = b"".join(ln.encode("utf-8") + default_eol for ln in insert_lines)
    return (b"\xef\xbb\xbf" if has_bom else b"") + inserted + body


def migrate_card_headers(
    root: Path,
    *,
    apply: bool = False,
    today: Optional[date] = None,
) -> CardHeadMigrationReport:
    """Preview or apply 2-line card header insertion for legacy cards (only entry allowed to touch existing cards)."""
    if sb is None:
        raise RuntimeError("未找到 sync_board.py，无法解析索引行以回写卡头（请确保 sync_board.py 在同一目录）。")

    cfg = hl.load_handoff_config(root)
    for w in cfg.warnings:
        print(f"提示：{w}", file=sys.stderr)

    cur_day = today or datetime.now().date()
    cards_dir = root / cfg.cards_dir
    if not cards_dir.is_dir():
        return CardHeadMigrationReport(
            applied=apply,
            items=[],
            skipped_new_cards=0,
            backup_dir=None,
            backed_up_files=[],
        )

    idx_fp = root / cfg.index_file
    idx_bytes = idx_fp.read_bytes() if idx_fp.is_file() else b""
    notices: list[str] = []
    idx_by_id, idx_by_id_file = sb.parse_existing_index_cards(
        idx_bytes,
        index_disp=cfg.index_file,
        notices_out=notices,
    )

    raw_cards = sorted(fp for fp in cards_dir.glob("*.md") if "复核" not in fp.stem)
    parsed_cards: list[tuple[Path, bytes, hl.CardHeaderInfo, str]] = []
    for fp in raw_cards:
        orig_bytes = fp.read_bytes()
        text = orig_bytes.decode("utf-8-sig")
        hdr = hl.parse_card_header(text, fp.stem)
        stem_valid_cid = hl.extract_valid_card_id(fp.stem)
        cid = (hdr.card_id or hl.extract_card_id(fp.stem)).strip()
        if hdr.cid_mismatch and stem_valid_cid and hdr.h1_card_id:
            notices.append(
                f"提示：{fp.name} 一级标题卡号「{hdr.h1_card_id}」与文件名卡号「{stem_valid_cid}」不一致，"
                f"已以文件名卡号「{stem_valid_cid}」为准"
            )
        parsed_cards.append((fp, orig_bytes, hdr, cid))

    for msg in notices:
        print(msg, file=sys.stderr)

    parsed_cards.sort(key=lambda item: sb.natural_card_sort_key(item[3], item[0].name))
    idx_row_map = sb.match_cards_to_index_rows(
        [(cid, fp) for fp, _, _, cid in parsed_cards], idx_by_id, idx_by_id_file
    )

    items: list[PlannedCardHeaderMigration] = []
    skipped_new = 0

    for fp, orig_bytes, hdr, cid in parsed_cards:
        if hdr.has_dep_line and hdr.has_type_line:
            skipped_new += 1
            continue

        idx_row = idx_row_map.get(fp)
        tname, dep_conv1 = sb.resolve_card_fields(hdr, fp, idx_row)
        dep_for_hdr = "未标注" if (not dep_conv1 or dep_conv1 == "—") else dep_conv1

        ins_lines: list[str] = []
        if not hdr.has_dep_line:
            h1_norm = sb.normalize_task_name(hdr.h1_task_name)
            if tname and tname != h1_norm:
                ins_lines.append(f"> 依赖：{dep_for_hdr}\u3000任务名：{tname}")
            else:
                ins_lines.append(f"> 依赖：{dep_for_hdr}")
        if not hdr.has_type_line:
            ins_lines.append("> 产物类型：未标注")

        new_bytes = _splice_card_header_bytes(orig_bytes, ins_lines)
        rel_p = fp.relative_to(root).as_posix()
        items.append(
            PlannedCardHeaderMigration(
                card_id=cid,
                rel_path=rel_p,
                abs_path=fp,
                insert_lines=tuple(ins_lines),
                orig_bytes=orig_bytes,
                new_bytes=new_bytes,
            )
        )

    backup_dir: Optional[Path] = None
    backed_up: list[str] = []
    if apply and items:
        backup_dir = root / cfg.docs_dir / "_作废" / f"升级前_{cur_day.isoformat()}"
        _assert_never_protected(backup_dir, root, cfg)
        cards_dir_resolved = cards_dir.resolve()
        for it in items:
            b_dst = backup_dir / it.rel_path
            _assert_never_protected(b_dst, root, cfg)
            if not b_dst.exists():
                _atomic_write_bytes(b_dst, it.orig_bytes)
            backed_up.append(b_dst.relative_to(root).as_posix())
        for it in items:
            if it.abs_path.resolve().parent != cards_dir_resolved or "复核" in it.abs_path.stem:
                raise RuntimeError(f"安全拦截：目标不在任务卡目录内 {it.abs_path}")
            _atomic_write_bytes(it.abs_path, it.new_bytes)

    return CardHeadMigrationReport(
        applied=apply,
        items=items,
        skipped_new_cards=skipped_new,
        backup_dir=backup_dir,
        backed_up_files=backed_up,
    )


def plan_and_run_upgrade(
    root: Path,
    *,
    apply: bool = False,
    skill_assets: Optional[Path] = None,
    today: Optional[date] = None,
    include_scripts: bool = True,
) -> UpgradeReport:
    cfg = hl.load_handoff_config(root)
    for w in cfg.warnings:
        print(f"提示：{w}", file=sys.stderr)

    assets_dir = skill_assets if skill_assets is not None else resolve_skill_assets()
    cur_day = today or datetime.now().date()
    planned: list[PlannedWrite] = []

    # 1. Scripts in scripts/
    if include_scripts:
        scripts_dir = root / "scripts"
        for fn in _SKILL_SCRIPT_NAMES:
            src_fp = assets_dir / fn
            if not src_fp.is_file():
                continue
            dst_fp = scripts_dir / fn
            _assert_never_protected(dst_fp, root, cfg)
            src_bytes = src_fp.read_bytes()
            existed = dst_fp.is_file()
            if existed and dst_fp.read_bytes() == src_bytes:
                continue
            rel = dst_fp.relative_to(root).as_posix()
            planned.append(
                PlannedWrite(
                    rel_path=rel,
                    abs_path=dst_fp,
                    new_bytes=src_bytes,
                    existed=existed,
                    summary=("更新脚本 " if existed else "新增脚本 ") + rel,
                    backup_needed=existed,
                )
            )

    # 2. <docs_dir>/协作规矩.md
    rules_src = assets_dir / hl.RULES_FILENAME
    rules_dst = root / cfg.docs_dir / hl.RULES_FILENAME
    _assert_never_protected(rules_dst, root, cfg)
    rules_bytes = rules_src.read_bytes()
    rules_existed = rules_dst.is_file()
    if not rules_existed or rules_dst.read_bytes() != rules_bytes:
        rel = rules_dst.relative_to(root).as_posix()
        planned.append(
            PlannedWrite(
                rel_path=rel,
                abs_path=rules_dst,
                new_bytes=rules_bytes,
                existed=rules_existed,
                summary=("更新规矩文件 " if rules_existed else "新增规矩文件 ") + rel,
                backup_needed=rules_existed,
            )
        )

    # 3 & 4. <index_file>: move old ## 卡面规矩 to <docs_dir>/_作废/卡面规矩_旧.md + add cards markers
    index_fp = root / cfg.index_file
    index_rel = cfg.index_file
    cards_status = "no_index"
    rules_status = "no_index"
    suspected_headings: tuple[str, ...] = ()
    wrapped_hdr = ""
    wrapped_span = (0, 0)
    other_sec_hint = ""
    if index_fp.is_file():
        _assert_never_protected(index_fp, root, cfg)
        index_rel = index_fp.relative_to(root).as_posix()
        idx_orig = index_fp.read_bytes()
        idx_res = _transform_index_file(idx_orig, cfg)
        cards_status = idx_res.cards_status
        rules_status = idx_res.rules_status
        suspected_headings = idx_res.suspected_rules_headings
        wrapped_hdr = idx_res.wrapped_table_header
        wrapped_span = idx_res.wrapped_table_lines
        other_sec_hint = idx_res.cards_other_section_hint
        if idx_res.extracted_old_rules is not None:
            archive_old_fp = root / cfg.docs_dir / "_作废" / "卡面规矩_旧.md"
            _assert_never_protected(archive_old_fp, root, cfg)
            old_existed = archive_old_fp.is_file()
            if not old_existed or archive_old_fp.read_bytes() != idx_res.extracted_old_rules:
                rel_old = archive_old_fp.relative_to(root).as_posix()
                planned.append(
                    PlannedWrite(
                        rel_path=rel_old,
                        abs_path=archive_old_fp,
                        new_bytes=idx_res.extracted_old_rules,
                        existed=old_existed,
                        summary=f"归档旧卡面规矩至 {rel_old}",
                        backup_needed=old_existed,
                    )
                )
        if idx_res.new_bytes != idx_orig:
            planned.append(
                PlannedWrite(
                    rel_path=index_rel,
                    abs_path=index_fp,
                    new_bytes=idx_res.new_bytes,
                    existed=True,
                    summary=f"修改 {index_rel}（{'；'.join(idx_res.changes)}）",
                    backup_needed=True,
                )
            )

    ag_info = inspect_agents_info(root)

    backup_dir: Optional[Path] = None
    backed_up: list[str] = []
    if apply and planned:
        backup_dir = root / cfg.docs_dir / "_作废" / f"升级前_{cur_day.isoformat()}"
        _assert_never_protected(backup_dir, root, cfg)
        # Copy AGENTS.md into backup_dir (copy only, never modify AGENTS.md) so coordinator has a snapshot before manual §5/§3.5 edits
        ag_fp = root / "AGENTS.md"
        if ag_fp.is_file():
            b_ag = backup_dir / "AGENTS.md"
            _assert_never_protected(b_ag, root, cfg)
            if not b_ag.exists():
                _atomic_write_bytes(b_ag, ag_fp.read_bytes())
            backed_up.append(b_ag.relative_to(root).as_posix())

        existing_to_backup = [pw for pw in planned if pw.existed and pw.backup_needed]
        for pw in existing_to_backup:
            b_dst = backup_dir / pw.rel_path
            _assert_never_protected(b_dst, root, cfg)
            # Preserve earliest pre-upgrade backup if interrupted and re-run on the same day
            if not b_dst.exists():
                _atomic_write_bytes(b_dst, pw.abs_path.read_bytes())
            backed_up.append(b_dst.relative_to(root).as_posix())

        for pw in planned:
            _assert_never_protected(pw.abs_path, root, cfg)
            _atomic_write_bytes(pw.abs_path, pw.new_bytes)

    return UpgradeReport(
        applied=apply,
        writes=planned,
        backup_dir=backup_dir,
        backed_up_files=backed_up,
        agents_dup_items=ag_info.dup_items,
        agents_needs_board_markers=(ag_info.board_marker_state == "missing"),
        agents_needs_exception_subsec=ag_info.needs_exception_subsec,
        index_rel=index_rel,
        cards_status=cards_status,
        rules_status=rules_status,
        suspected_rules_headings=suspected_headings,
        wrapped_table_header=wrapped_hdr,
        wrapped_table_lines=wrapped_span,
        cards_other_section_hint=other_sec_hint,
        agents_board_state=ag_info.board_marker_state,
        agents_needs_sec35_migration=ag_info.needs_sec35_migration,
        agents_bytes=ag_info.agents_bytes,
        agents_sec35_bytes=ag_info.sec35_bytes,
    )


def _has_skill_scripts(dir_path: Path) -> bool:
    sdir = dir_path / "scripts"
    return sdir.is_dir() and any((sdir / fn).is_file() for fn in _SKILL_SCRIPT_NAMES)


def _plan_and_run_root_scripts_only(
    root: Path,
    apply: bool,
    assets_dir: Path,
    cur_day: date,
) -> tuple[list[PlannedWrite], Optional[Path]]:
    """Upgrade shared root/scripts/ in multi-line workspaces without creating root 协作规矩.md."""
    cfg = hl.load_handoff_config(root)
    scripts_dir = root / "scripts"
    planned: list[PlannedWrite] = []
    for fn in _SKILL_SCRIPT_NAMES:
        src_fp = assets_dir / fn
        if not src_fp.is_file():
            continue
        dst_fp = scripts_dir / fn
        _assert_never_protected(dst_fp, root, cfg)
        src_bytes = src_fp.read_bytes()
        existed = dst_fp.is_file()
        if existed and dst_fp.read_bytes() == src_bytes:
            continue
        rel = dst_fp.relative_to(root).as_posix()
        planned.append(
            PlannedWrite(
                rel_path=rel,
                abs_path=dst_fp,
                new_bytes=src_bytes,
                existed=existed,
                summary=("更新脚本 " if existed else "新增脚本 ") + rel,
                backup_needed=existed,
            )
        )
    backup_dir: Optional[Path] = None
    if apply and planned:
        backup_dir = root / cfg.docs_dir / "_作废" / f"升级前_{cur_day.isoformat()}"
        _assert_never_protected(backup_dir, root, cfg)
        for pw in planned:
            if pw.existed and pw.backup_needed:
                b_dst = backup_dir / pw.rel_path
                _assert_never_protected(b_dst, root, cfg)
                if not b_dst.exists():
                    _atomic_write_bytes(b_dst, pw.abs_path.read_bytes())
        for pw in planned:
            _assert_never_protected(pw.abs_path, root, cfg)
            _atomic_write_bytes(pw.abs_path, pw.new_bytes)
    return planned, backup_dir


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="将已有 multi-agent-project 项目升级到当前布局（默认只预览，--apply 才写盘；默认流程绝不写 AGENTS.md / 任务卡 / STATUS.md）"
    )
    parser.add_argument("path", nargs="?", default=".", help="待升级的项目或线级根目录（默认当前目录）")
    parser.add_argument("--apply", action="store_true", help="实际写盘执行（默认仅预览）")
    parser.add_argument("--dry-run", action="store_true", help="只预览不写盘（默认行为）")
    parser.add_argument(
        "--all-lines",
        action="store_true",
        help="多线课题模式：从根索引 AGENTS.md 解析全部线目录并批量预览/升级（不可与 --migrate-card-heads 同用）",
    )
    parser.add_argument(
        "--migrate-card-heads",
        action="store_true",
        help="可选：为旧格式任务卡补写两行卡头（默认只预览；加 --apply 先备份原卡再插入两行，其余字节不动；状态备注只存在索引表里，回写卡头不带它）",
    )
    parser.add_argument("--skill-dir", help="技能仓库根目录或 assets/ 目录（自动探测不到时指定）")
    parser.add_argument("--today", help="备份目录日期覆盖 YYYY-MM-DD（仅测试用）")
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    if args.apply and args.dry_run:
        print("错误：--apply 与 --dry-run 不能同时指定。", file=sys.stderr)
        return 2
    if args.all_lines and args.migrate_card_heads:
        print("错误：--all-lines 与 --migrate-card-heads 不能同时指定。", file=sys.stderr)
        return 2

    root = Path(args.path).resolve()
    if not root.is_dir():
        print(f"错误：目录不存在：{root}", file=sys.stderr)
        return 2

    cur_day = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else datetime.now().date()

    if args.migrate_card_heads:
        try:
            mrep = migrate_card_headers(root, apply=args.apply, today=cur_day)
        except RuntimeError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        cfg = hl.load_handoff_config(root)
        m_mode = "已回写旧卡卡头（--migrate-card-heads --apply）" if mrep.applied else "旧卡卡头回写预览（默认只读，加 --apply 才写盘）"
        print(f"=== {m_mode} | 目标：{root} ===")
        if not mrep.items:
            print(f"待补卡头旧卡：0 张（跳过已有新卡头 {mrep.skipped_new_cards} 张，无需改动）。")
            print("说明：状态备注只存在索引表里，回写卡头不带它（请勿清空索引表已有行的状态备注）。")
            return 0
        verb = "已插入两行卡头" if mrep.applied else "待插入两行卡头"
        print(f"{verb}（共 {len(mrep.items)} 张旧卡；跳过已有新卡头 {mrep.skipped_new_cards} 张）：")
        for it in mrep.items:
            print(f"  - [{it.card_id}] {it.rel_path}")
            for ln in it.insert_lines:
                print(f"      {ln}")
        if mrep.applied and mrep.backup_dir is not None:
            print(
                f"原卡备份目录：{mrep.backup_dir.relative_to(root).as_posix()}/（共 {len(mrep.backed_up_files)} 张原卡；每张卡仅插入上述卡头行，其余字节未动）"
            )
        else:
            print(f"写盘前将把原卡复制进：{cfg.docs_dir}/_作废/升级前_{cur_day.isoformat()}/（只插入上述两行卡头，不动卡内其他任何字节）")
        print("说明：状态备注只存在索引表里，回写卡头不带它（若清空索引表重建，手写状态备注将无法从卡头恢复）。")
        return 0

    try:
        assets_dir = resolve_skill_assets(args.skill_dir)
    except FileNotFoundError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    if args.all_lines:
        is_idx, found_lines, missing_lines = discover_root_index_lines(root)
        if not is_idx:
            print(f"错误：{root / 'AGENTS.md'} 不是多线课题根索引（缺少 Scope: index 声明或含线级 §3），无法使用 --all-lines。", file=sys.stderr)
            return 2
        if not found_lines and not missing_lines:
            print(f"错误：{root / 'AGENTS.md'} 中未列出任何线级 AGENTS.md，无法使用 --all-lines。", file=sys.stderr)
            return 2

        batch_mode = "多线批量升级已执行（--all-lines --apply）" if args.apply else "多线批量升级预览（默认只读，加 --apply 才写盘）"
        print(f"=== {batch_mode} | 根索引：{root}（共 {len(found_lines)} 条有效线） ===")
        print("受保护不写文件：各线 AGENTS.md、STATUS.md、已有任务卡（均未触碰；--apply 仅将各线 AGENTS.md 复制进备份目录）")
        print("| 线目录 | 文件变更 | 规矩迁移 | 卡清单标记 | 提示/告警 |")
        print("|---|---|---|---|---|")

        total_writes = 0
        changed_lines: list[str] = []
        changed_line_drafts: list[tuple[str, int, str, str, bool]] = []  # (rel_dir, writes, docs_dir, backup_rel, uses_parent_scripts)
        warn_details: list[str] = []
        has_shared_root_scripts = _has_skill_scripts(root)
        root_writes_cnt = 0
        root_backup_rel = ""
        if has_shared_root_scripts:
            root_writes, root_bak_dir = _plan_and_run_root_scripts_only(root, apply=args.apply, assets_dir=assets_dir, cur_day=cur_day)
            root_writes_cnt = len(root_writes)
            total_writes += root_writes_cnt
            if root_writes:
                changed_lines.append("scripts/(根共享)")
                if root_bak_dir is not None:
                    root_backup_rel = root_bak_dir.relative_to(root).as_posix() + "/"
            print(f"| `scripts/`（根共享） | {root_writes_cnt} 项 | — | — | 无 |")
        for rel_dir, line_dir in found_lines:
            inc_scripts = (not has_shared_root_scripts) or _has_skill_scripts(line_dir)
            line_cfg = hl.load_handoff_config(line_dir)
            lrep = plan_and_run_upgrade(
                line_dir, apply=args.apply, skill_assets=assets_dir, today=cur_day, include_scripts=inc_scripts
            )
            total_writes += len(lrep.writes)
            if lrep.writes:
                changed_lines.append(rel_dir)
                lbak_rel = (lrep.backup_dir.relative_to(line_dir).as_posix() + "/") if lrep.backup_dir is not None else ""
                uses_parent_scripts = has_shared_root_scripts and (not inc_scripts)
                changed_line_drafts.append((rel_dir, len(lrep.writes), line_cfg.docs_dir, lbak_rel, uses_parent_scripts))
            r_map = {"migrated": "已迁出" if lrep.applied else "待迁出", "already_pointer": "已完成", "not_found": "未做", "no_index": "无索引"}
            c_map = {"added": "待加标记" if not lrep.applied else "已加标记", "already_marked": "已有标记", "not_found": "未找到", "malformed": "格式有误", "no_index": "无索引"}
            alerts: list[str] = []
            if lrep.rules_status == "not_found":
                alerts.append("⚠️旧规矩未迁出")
                warn_details.append(f"[{rel_dir}] 旧规矩未迁出（{lrep.index_rel} 未找到 `## 卡面规矩` 且无有效规矩指针）")
            if lrep.cards_status == "malformed":
                alerts.append("⚠️cards标记有误")
                warn_details.append(f"[{rel_dir}] {lrep.index_rel} 的 cards 标记格式有误")
            if lrep.agents_board_state == "malformed":
                alerts.append("⚠️board标记有误")
                warn_details.append(f"[{rel_dir}] AGENTS.md 的 board 标记格式有误")
            alert_cell = "、".join(alerts) if alerts else "无"
            print(f"| `{rel_dir}` | {len(lrep.writes)} 项 | {r_map.get(lrep.rules_status, lrep.rules_status)} | {c_map.get(lrep.cards_status, lrep.cards_status)} | {alert_cell} |")

        if missing_lines:
            print("\n⚠️ 根索引列出的以下线入口文件不存在（已跳过）：" + "、".join(missing_lines))
        if warn_details:
            print("\n需人工关注项：")
            for wd in warn_details:
                print(f"  - {wd}")
        print(f"\n多线汇总：扫描 {len(found_lines)} 条线，累计文件变更 {total_writes} 项" + (f"（涉及：{'、'.join(changed_lines)}）" if changed_lines else "（全部已是最新状态）") + "。")
        if args.apply and total_writes > 0:
            if root_writes_cnt > 0:
                print(
                    f"\n根目录共享脚本说明：`scripts/` 更新 {root_writes_cnt} 项"
                    + (f"（备份于 `{root_backup_rel}`）" if root_backup_rel else "")
                    + "；请在课题根目录运行 `python scripts/check_handoff.py --scope index` 自检根索引。"
                )
            if changed_line_drafts:
                print("\n--- 可直接粘贴的各线 STATUS.md 交接段草稿 ---")
                for rel_dir, lwrites, ldocs_dir, lbak_rel, uses_parent_scripts in changed_line_drafts:
                    depth_prefix = "../" * len(Path(rel_dir).parts)
                    chk_cmd = f"python {depth_prefix}scripts/check_handoff.py --scope line" if uses_parent_scripts else "python scripts/check_handoff.py --scope line"
                    extra_note = ""
                    if uses_parent_scripts and root_writes_cnt > 0:
                        extra_note = f"根共享 scripts/ 同步升级 {root_writes_cnt} 项" + (f"（备份于 `{depth_prefix}{root_backup_rel}`）" if root_backup_rel else "")
                    print(f"\n### 供 `{rel_dir}/STATUS.md` 粘贴：")
                    line_draft = _format_handoff_draft(
                        cur_day,
                        __version__,
                        lwrites,
                        lbak_rel,
                        rules_rel=f"{ldocs_dir}/{hl.RULES_FILENAME}",
                        check_cmd=chk_cmd,
                        scope_note=rel_dir,
                    )
                    if extra_note:
                        line_draft = line_draft.replace(
                            f"（变更 {lwrites} 项",
                            f"（本线变更 {lwrites} 项，{extra_note}",
                        )
                    print(line_draft)
        return 0

    is_idx_hint, hint_lines, missing_hint_lines = discover_root_index_lines(root)
    if is_idx_hint:
        if hint_lines:
            line_names = "、".join(rel for rel, _ in hint_lines[:6]) + ("…" if len(hint_lines) > 6 else "")
            summary_clause = f"含 {len(hint_lines)} 条线：{line_names}"
        elif missing_hint_lines:
            miss_names = "、".join(missing_hint_lines[:6]) + ("…" if len(missing_hint_lines) > 6 else "")
            summary_clause = f"已登记 {len(missing_hint_lines)} 条缺失线：{miss_names}，暂无可升级的已建工作线"
        else:
            summary_clause = "暂未发现已登记的工作线"
        if args.apply:
            print(
                f"错误：检测到 {root / 'AGENTS.md'} 为多线课题根索引（{summary_clause}），"
                "禁止在根目录按单线写入 scripts/ 与 协作规矩.md；请改用 `--all-lines --apply` 批量升级工作线。",
                file=sys.stderr,
            )
            return 2
        print(
            f"ℹ️ 提示：检测到 {root / 'AGENTS.md'} 为多线课题根索引（{summary_clause}），"
            "不会在根目录按单线写入文件；如需一次预览/升级全部工作线请加 `--all-lines`（写盘加 `--all-lines --apply`）。"
        )
        return 0

    rep = plan_and_run_upgrade(root, apply=args.apply, skill_assets=assets_dir, today=cur_day)
    mode_str = "已执行升级（--apply）" if rep.applied else "升级预览（默认只读，加 --apply 才写盘）"
    print(f"=== {mode_str} | 目标：{root} ===")
    print("受保护不写文件：AGENTS.md、STATUS.md、已有任务卡（均未触碰；--apply 仅将 AGENTS.md 复制进备份目录）")

    cfg = hl.load_handoff_config(root)
    if not rep.writes:
        print("文件变更：0 项（已是最新状态，无需改动）。")
    else:
        print(f"文件变更（共 {len(rep.writes)} 项）：")
        for pw in rep.writes:
            print(f"  - {pw.summary}")
        if rep.applied and rep.backup_dir is not None:
            print(f"升级前备份目录：{rep.backup_dir.relative_to(root).as_posix()}/（共 {len(rep.backed_up_files)} 个文件，含 AGENTS.md 备份）")
        elif not rep.applied:
            print(f"写盘前将备份原有文件（含 AGENTS.md 副本）至：{cfg.docs_dir}/_作废/升级前_{cur_day.isoformat()}/")

    rules_sum_map = {
        "migrated": "已迁出" if rep.applied else "待迁出",
        "already_pointer": "已完成",
        "not_found": "未做",
        "no_index": "无索引",
    }
    cards_sum_map = {
        "added": f"已圈定第 {rep.wrapped_table_lines[0]}–{rep.wrapped_table_lines[1]} 行（表头：{rep.wrapped_table_header}）",
        "already_marked": "已有标记",
        "not_found": "未找到卡清单表（需人工加标记）",
        "malformed": "已有标记但格式有误（请运行 python scripts/sync_board.py --check 查看具体错误）",
        "no_index": "无索引",
    }
    board_malformed_tail = (
        "｜看板标记：已有标记但格式有误（请运行 python scripts/sync_board.py --check 查看具体错误）"
        if rep.agents_board_state == "malformed"
        else ""
    )
    print(
        f"汇总：文件变更 {len(rep.writes)} 项｜规矩迁移：{rules_sum_map.get(rep.rules_status, rep.rules_status)}"
        f"｜卡清单标记：{cards_sum_map.get(rep.cards_status, rep.cards_status)}{board_malformed_tail}"
    )

    if rep.cards_status == "malformed":
        print(
            f"\n⚠️ 标记格式有误：{rep.index_rel} 中的 cards 标记不配对或顺序异常，请运行 `python scripts/sync_board.py --check` 查看具体错误并修复。"
        )

    if rep.cards_other_section_hint:
        print(f"\nℹ️ 提示：{rep.cards_other_section_hint}。")

    if rep.rules_status == "not_found":
        print(
            f"\n⚠️ 警告：旧规矩未迁出！在 {rep.index_rel} 中未找到 `## 卡面规矩` 二级标题节（规矩迁移：未做）。"
        )
        if rep.suspected_rules_headings:
            print("  索引中疑似规矩节的标题：" + "、".join(rep.suspected_rules_headings))
        else:
            print("  索引中未检出含“规矩 / 规范 / 规则 / 要求 / 谁改”等词的疑似标题。")
        print(
            f"  请主控人工移走旧规矩节（归档至 {cfg.docs_dir}/_作废/卡面规矩_旧.md），并在原处只留一行指向 `{cfg.docs_dir}/{hl.RULES_FILENAME}` 的指针。"
        )

    if rep.cards_status == "not_found":
        print(
            f"\n⚠️ 未找到卡清单表，请人工加标记：在 {rep.index_rel} 的“任务卡清单”节中未找到表头同时含“编号”“任务名”“状态”三列的表格，未自动加标记。"
            if rep.cards_other_section_hint
            else f"\n⚠️ 未找到卡清单表，请人工加标记：在 {rep.index_rel} 中未找到表头同时含“编号”“任务名”“状态”三列的表格，未自动加标记。"
        )
        if rep.cards_other_section_hint:
            print(f"  （{rep.cards_other_section_hint}）")
        print(f"  请在 {rep.index_rel} 的卡清单表上下手工添加如下标记写法：")
        print("    <!-- cards:start -->")
        print("    | 编号 | 任务名 | 状态 | 依赖 | 文件 |")
        print("    |---|---|---|---|---|")
        print("    ...")
        print("    <!-- cards:end -->")

    print("\n--- AGENTS.md 手工整理清单（脚本不自动修改 AGENTS.md） ---")
    if rep.agents_dup_items:
        print(
            "1. §5 与 `文档/协作规矩.md` 重复、可由主控手工删除并改为一行指针的通用条目："
            + "、".join(rep.agents_dup_items)
        )
    else:
        print("1. §5 未检出与 `文档/协作规矩.md` 重复的通用条目。")
    if rep.agents_needs_exception_subsec:
        print("2. §5 建议新增 `### 本项目例外` 小节（存放项目特有例外，不直接改 `文档/协作规矩.md`）。")
    else:
        print("2. §5 已含“本项目例外”。")
    if rep.agents_board_state == "malformed":
        print("3. ⚠️ §4 的 `<!-- board:start/end -->` 标记格式有误，请运行 `python scripts/sync_board.py --check` 查看具体错误并修复。")
    elif rep.agents_needs_board_markers:
        print("3. §4 任务看板列表上下可手工加上两行标记，之后运行 `python scripts/sync_board.py` 自动同步：")
        print("     <!-- board:start -->")
        print("     ...（将由 sync_board.py 从卡面自动生成）...")
        print("     <!-- board:end -->")
    else:
        print("3. §4 已含 `<!-- board:start --> … <!-- board:end -->` 标记，可直接运行 `python scripts/sync_board.py`。")
    if rep.agents_needs_sec35_migration:
        print(
            f"4. AGENTS.md 当前 {rep.agents_bytes / 1000:.1f} KB（>25 KB，§3.5 占 {rep.agents_sec35_bytes / 1000:.1f} KB 为体积大头）："
            f"可运行 `python scripts/archive_status.py --split-decisions` 自动按卷拆分并精简 §3.5，"
            f"或按 §3.5 规矩把决策表全文迁到 `{cfg.docs_dir}/决策记录/决策登记表_全文.md`，原处改留短行索引。"
        )
    print("注：第 1 条仅按字面短语匹配，§5 中措辞相近的重复条目请主控自查。")
    print("提示：如需为旧卡补写两行卡头可另跑 `upgrade.py --migrate-card-heads`（注意：状态备注只存在索引表里，回写卡头不带它）。")
    if rep.applied and rep.writes:
        bak_rel = (rep.backup_dir.relative_to(root).as_posix() + "/") if rep.backup_dir is not None else ""
        rules_rel = f"{cfg.docs_dir}/{hl.RULES_FILENAME}"
        if (root / "scripts" / "check_handoff.py").is_file():
            single_chk_cmd = "python scripts/check_handoff.py --scope line"
        elif (root.parent / "scripts" / "check_handoff.py").is_file():
            single_chk_cmd = "python ../scripts/check_handoff.py --scope line"
        else:
            single_chk_cmd = "python scripts/check_handoff.py --scope line"
        print("\n--- 可直接粘贴的 STATUS.md 交接段草稿 ---")
        print(
            _format_handoff_draft(
                cur_day,
                __version__,
                len(rep.writes),
                bak_rel,
                rules_rel=rules_rel,
                check_cmd=single_chk_cmd,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
